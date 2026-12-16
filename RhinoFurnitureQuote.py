#! python 3
# -*- coding: utf-8 -*-
"""Rhino 家具 BOM、真实开料利用率、包装和核价联动器。

Rhino 8 工具栏脚本。  首要规则：没有唯一板件名称时，不允许核价、
包装回填或导出。  源产品只会写入名称和 FQS_* 用户文本；包装结果仍由
RhinoPackOptimizer 在独立 RPO 图层中生成。
"""

import json
import importlib.util
import os
import sys
import traceback
import math
import copy
import hashlib
import shutil
import datetime

import Rhino
import Rhino.DocObjects as rd
import Rhino.UI
import Eto.Forms as forms
import Eto.Drawing as drawing
import rhinoscriptsyntax as rs
import scriptcontext as sc


PLUGIN_NAME = "RhinoFurnitureQuote"
PLUGIN_VERSION = "1.1.0"
LAST_QUOTE_KEY = "RhinoFurnitureQuote.LastQuote"
LAST_PACKAGE_KEY = "RhinoFurnitureQuote.LastPackage"
_DIMENSION_CACHE = {}

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if SCRIPT_DIR in sys.path:sys.path.remove(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

def _load_bundled_module(name, filename):
    """Always use this install's modules, even if Rhino cached an older copy."""
    path = os.path.join(SCRIPT_DIR, filename)
    if not os.path.isfile(path):
        raise ImportError("插件文件不完整：%s" % path)
    spec = importlib.util.spec_from_file_location("RhinoFurnitureQuoteBundled_" + name, path)
    if spec is None or spec.loader is None:
        raise ImportError("无法加载插件模块：%s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = _load_bundled_module("Core", "FurnitureQuoteCore.py")
core.pricebook = _load_bundled_module("PriceBook", "FurniturePriceBook.py")
core.pricebook.migration = _load_bundled_module("OrfordMigration", "OrfordPriceMigration.py")
catalog = _load_bundled_module('Catalog','FurnitureCatalog.py')
core.pricebook.catalog = catalog
policy = _load_bundled_module('Policy080','QuotePolicy080.py')
core.policy = core.pricebook.policy = catalog.policy = policy
bomchoices = _load_bundled_module('BOMChoices','FurnitureBOMChoices.py')
core.pricebook.bomchoices = bomchoices
edgepricing = _load_bundled_module('EdgePricing','FurnitureEdgePricing.py')
edgepricing.catalog = catalog
core.edgepricing = edgepricing
packer = _load_bundled_module("Packer", "RhinoPackOptimizer.py")
if packer.PLUGIN_VERSION != "1.6.2":
    raise ImportError("核价插件需要内置包装模块 1.6.2，当前为 %s；请完整覆盖安装文件夹。" % packer.PLUGIN_VERSION)


def _label(text):
    control = forms.Label()
    control.Text = str(text)
    control.Wrap = forms.WrapMode.Word
    control.VerticalAlignment = forms.VerticalAlignment.Center
    return control


def _button(text):
    control = forms.Button()
    control.Text = str(text)
    return control


def _textbox(value, width=None):
    control = forms.TextBox()
    control.Text = str(value)
    if width:
        control.Width = width
    return control


def _object_user_text(obj, key, fallback=""):
    try:
        value = obj.Attributes.GetUserString(key)
    except Exception:
        value = None
    return str(value if value is not None else fallback).strip()


def _as_bool(value, fallback=True):
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return bool(fallback)
    return text not in ("0", "false", "no", "否", "n")


def _as_float(value, label, fallback=0.0, minimum=0.0):
    if value is None or str(value).strip() == "":
        return float(fallback)
    try:
        number = float(value)
    except Exception:
        raise core.QuoteError("%s 必须是数字。" % label)
    if not math.isfinite(number):
        raise core.QuoteError("%s 必须是有限数字。" % label)
    if number < minimum:
        raise core.QuoteError("%s 不能小于 %s。" % (label, minimum))
    return number


def _model_to_mm(value):
    return packer._model_to_mm(value)


def _load_library():
    path = os.path.join(SCRIPT_DIR, "FurnitureQuotePriceLibrary.json")
    if not os.path.exists(path):
        raise core.QuoteError("找不到价格库：%s" % path)
    with open(path, "r", encoding="utf-8") as handle:
        value=json.load(handle)
    upgraded='catalog' not in value
    identities={}
    metadata_changed=False
    identity_path=os.path.join(SCRIPT_DIR,'FurnitureCatalogIdentityMap.json')
    if os.path.isfile(identity_path):
        with open(identity_path,encoding='utf-8') as handle:identity_map=json.load(handle)
        for key,record in identity_map.items():
            item=value.get('purchases',{}).get(key,{})
            if item.get('name')==record['name'] and item.get('unit')==record['unit']:
                identities[key]=record['identity']
                if not upgraded:
                    eid=value['catalog'].get('aliases',{}).get(key);e=value['catalog']['entities'].get(eid,{})
                    if e and 'source_brand' not in e:e['source_brand']=record['identity'].get('source_brand','');metadata_changed=True
    result=catalog.apply(catalog.ensure(core.normalize_library(value),identities))
    if upgraded or metadata_changed:_save_library(result,path)
    return result,path


def _save_library(library, path):
    backup = path + "." + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".bak"
    if os.path.isfile(path):
        shutil.copy2(path, backup)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(library, handle, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(temporary, path)


def _selected_product_ids(prompt):
    ids = rs.GetObjects(prompt, preselect=True, select=False)
    return list(packer.expand_group_selection(ids)) if ids else []


def _direct_objects(object_ids):
    objects = []
    blocks = []
    for object_id in object_ids:
        obj = sc.doc.Objects.FindId(object_id)
        if obj is None:
            raise core.QuoteError("捕捉的对象已被删除或替换。请点击“重新选择产品”，禁止静默漏算。")
        if isinstance(obj, rd.InstanceObject):
            blocks.append(str(object_id))
        else:
            objects.append(obj)
    if blocks:
        raise core.QuoteError(
            "选中内容包含 Block 实例。为了保证每块板都有唯一可追溯名称，"
            "请先在副本中转换为独立板件，或直接选择 Block 内的真实板件。"
        )
    if not objects:
        raise core.QuoteError("没有选到可命名的实体板件。")
    return objects


def _part_id(obj):
    return _object_user_text(obj, "FQS_PART_ID", obj.Attributes.Name or "")


def _active_document_objects():
    settings = rd.ObjectEnumeratorSettings()
    settings.ActiveObjects = True
    try:
        # Rhino 8 exposes this filter; retaining the fallback keeps the
        # uniqueness scan compatible with minor RhinoCommon variations.
        settings.NormalObjects = True
    except Exception:
        pass
    try:
        return list(sc.doc.Objects.GetObjectList(settings))
    except Exception:
        return []


def _reserved_board_ids(exclude_ids=None):
    excluded = set(str(item) for item in (exclude_ids or []))
    reserved = set()
    for obj in _active_document_objects():
        if str(obj.Id) in excluded:
            continue
        if obj.Attributes.Name:reserved.add(obj.Attributes.Name)
        part_id = _part_id(obj)
        if part_id:
            reserved.add(part_id)
    return reserved


def _modify_attributes(obj, part_id, defaults, overwrite_defaults=False):
    attributes = obj.Attributes.Duplicate()
    if obj.Attributes.Name and not attributes.GetUserString('FQS090_ORIGINAL'):
        attributes.SetUserString('FQS090_ORIGINAL',obj.Attributes.Name)
    attributes.Name = part_id
    attributes.SetUserString("FQS_PART_ID", part_id)
    attributes.SetUserString("FQS_PART_TYPE", _object_user_text(obj, "FQS_PART_TYPE", "BOARD") or "BOARD")
    for key, value in defaults.items():
        if overwrite_defaults or not _object_user_text(obj, key):
            attributes.SetUserString(key, str(value))
    if not sc.doc.Objects.ModifyAttributes(obj, attributes, True):
        raise core.QuoteError("无法写入板件名称：%s" % str(obj.Id))


def _write_unique_names(object_ids, product_code, defaults, overwrite_defaults=False):
    objects = _direct_objects(object_ids)
    selected_ids = [str(obj.Id) for obj in objects]
    reserved = _reserved_board_ids(selected_ids)
    plan = core.plan_unique_names(
        [{"object_id": str(obj.Id), "part_id": _part_id(obj)} for obj in objects],
        product_code,
    )
    current_ids = [item["part_id"] for item in plan["assignments"]]
    conflicts = sorted(set(name for name in current_ids if name in reserved))
    rebuilt = plan["needs_rebuild"] or bool(conflicts)
    if rebuilt:
        prefix = core._slug(product_code)
        assignments = []
        sequence = 1
        for obj in objects:
            while True:
                candidate = "%s-BRD-%03d" % (prefix, sequence)
                sequence += 1
                if candidate not in reserved:
                    reserved.add(candidate)
                    assignments.append({"object_id": str(obj.Id), "part_id": candidate})
                    break
    else:
        assignments = plan["assignments"]
    changed = 0
    for obj, assignment in zip(objects, assignments):
        old_id = _part_id(obj)
        new_id = assignment["part_id"]
        if old_id != new_id or obj.Attributes.Name != new_id:
            changed += 1
        _modify_attributes(obj, new_id, defaults, overwrite_defaults)
    sc.doc.Views.Redraw()
    return {
        "count": len(objects),
        "changed": changed,
        "duplicates": sorted(set(plan["duplicate_ids"] + conflicts)),
        "rebuilt": rebuilt,
    }


def _validate_unique_names(object_ids):
    names = []
    blank = []
    mismatched = []
    for obj in _direct_objects(object_ids):
        part_id = _part_id(obj)
        if not part_id:
            blank.append(str(obj.Id))
            continue
        if obj.Attributes.Name != part_id:
            mismatched.append(part_id)
        names.append(part_id)
    duplicated = set(name for name in names if names.count(name) > 1)
    selected_ids = set(str(obj.Id) for obj in _direct_objects(object_ids))
    owners = {}
    for obj in _active_document_objects():
        if not _object_user_text(obj, "FQS_PART_TYPE", ""):
            continue
        part_id = _part_id(obj)
        if part_id:
            owners.setdefault(part_id, set()).add(str(obj.Id))
    for name in names:
        if len(owners.get(name, set())) > 1:
            duplicated.add(name)
    duplicated = sorted(duplicated)
    if blank or duplicated or mismatched:
        messages = []
        if blank:
            messages.append("%d 块板件没有名称" % len(blank))
        if duplicated:
            messages.append("重复名称：%s" % "、".join(duplicated[:8]))
        if mismatched:
            messages.append("%d 块板件的 Rhino 名称与 FQS_PART_ID 不一致" % len(mismatched))
        raise core.QuoteError("命名检查未通过，已禁止核价。" + "；".join(messages))
    return names


def _dimensions_mm(obj):
    if _as_bool(_object_user_text(obj, "FQS_DIM_OVERRIDE", "False"), False):
        return tuple(_as_float(_object_user_text(obj, key), "手动核价尺寸", 0, .001)
                     for key in ("FQS_LENGTH_MM", "FQS_WIDTH_MM", "FQS_THICKNESS_MM"))
    key = (sc.doc.RuntimeSerialNumber, str(sc.doc.ModelUnitSystem), sc.doc.ModelAbsoluteTolerance, str(obj.Id), obj.Geometry.DataCRC(0))
    if key in _DIMENSION_CACHE:
        return _DIMENSION_CACHE[key]
    parts = packer.collect_parts([obj.Id], preserve_groups=False)
    if len(parts) != 1 or not packer.standardize_part(parts[0]):
        raise core.QuoteError("无法识别板件三维尺寸：%s" % _part_id(obj))
    part = parts[0]
    # The packer's axes are packaging-oriented, not guaranteed to be board
    # length/width/thickness. The thinnest envelope dimension is board thickness.
    dimensions = sorted([_model_to_mm(part.length), _model_to_mm(part.width),
                         _model_to_mm(part.height)], reverse=True)
    result = tuple(dimensions)
    if len(_DIMENSION_CACHE) >= 4096:
        _DIMENSION_CACHE.clear()
    _DIMENSION_CACHE[key] = result
    return result


def _source_fingerprint(object_ids):
    rows = []
    for obj in _direct_objects(object_ids):
        rows.append((str(obj.Id), obj.Geometry.DataCRC(0), _attribute_revision(obj)))
    return hashlib.sha256(repr((str(sc.doc.ModelUnitSystem),sorted(rows))).encode("utf-8")).hexdigest()


def _attribute_revision(obj):
    attributes = obj.Attributes
    strings = attributes.GetUserStrings()
    values = [(str(key), str(strings[key])) for key in (strings.AllKeys or [])] if strings is not None else []
    return hashlib.sha256(repr((attributes.Name, attributes.LayerIndex,
                               list(attributes.GetGroupList() or []), sorted(values))).encode("utf-8")).hexdigest()


def _scan_board_rows(object_ids):
    _validate_unique_names(object_ids)
    rows = []
    extras = {"internal": 0.0, "external": 0.0, "independent_internal": 0.0, "independent_external": 0.0, "weight_kg": 0.0}
    for obj in _direct_objects(object_ids):
        role = _object_user_text(obj, "FQS_PART_TYPE", "BOARD").upper() or "BOARD"
        quantity = core.positive_integer(_object_user_text(obj, "FQS_QTY", "1"), "%s 数量" % _part_id(obj))
        linked_purchase = role != "BOARD" and bool(_object_user_text(obj, "FQS_PURCHASE_ITEM"))
        for target, key in (("internal", "FQS_EXTRA_UNTAXED_INTERNAL"), ("external", "FQS_EXTRA_UNTAXED_EXTERNAL"),
                            ("independent_internal", "FQS_INDEPENDENT_INTERNAL"), ("independent_external", "FQS_INDEPENDENT_EXTERNAL")):
            if not linked_purchase:
                extras[target] += _as_float(_object_user_text(obj, key, "0"), "%s 附加/独立成本" % _part_id(obj), 0) * quantity
        if role != "BOARD":
            extras["weight_kg"] += _as_float(_object_user_text(obj, "FQS_EXTRA_WEIGHT_KG", "0"), "%s 附加重量" % _part_id(obj), 0.0) * quantity
            continue
        length, width, thickness = _dimensions_mm(obj)
        material = _object_user_text(obj, "FQS_MATERIAL")
        if not material:
            raise core.QuoteError("%s 未指定 FQS_MATERIAL；请先点击“命名并写默认属性”。" % _part_id(obj))
        rows.append({
            "object_id": str(obj.Id),
            "part_id": _part_id(obj),
            "length_mm": length,
            "width_mm": width,
            "thickness_mm": thickness,
            "quantity": quantity,
            "material": material,
            "finish": _object_user_text(obj, "FQS_FINISH"),
            "edge_rule": _object_user_text(obj, "FQS_EDGE_RULE", "无") or "无",
            "grain": _object_user_text(obj, "FQS_GRAIN", "不限") or "不限",
            "allow_rotate": _as_bool(_object_user_text(obj, "FQS_ALLOW_ROTATE", "True"), True),
            "dimension_basis": _object_user_text(obj, "FQS_DIM_BASIS", "LEGACY"),
            "edge_override_json": _object_user_text(obj, "FQS_EDGE_OVERRIDE"),
            "edge_geometry_json": _object_user_text(obj, "FQS_EDGE_GEOMETRY"),
        })
        # Only closed solids have a physically meaningful volume. Do not run
        # solid mass-property integration on every open surface preview.
        if getattr(obj.Geometry, "IsSolid", False):
            volume = Rhino.Geometry.VolumeMassProperties.Compute(obj.Geometry)
            if volume is not None:
                try:
                    rows[-1]["solid_volume_m3"] = abs(volume.Volume) * Rhino.RhinoMath.UnitScale(sc.doc.ModelUnitSystem, Rhino.UnitSystem.Meters) ** 3
                finally:
                    volume.Dispose()
        if _as_bool(_object_user_text(obj, "FQS_WEIGHT_OVERRIDE", "False"), False):
            rows[-1]["weight_override_kg"] = _as_float(_object_user_text(obj, "FQS_EXTRA_WEIGHT_KG", "0"), "单件重量", 0)
    return rows, extras


def _rough_packaging(object_ids):
    bbox = packer._selection_bbox(object_ids)
    if not bbox.IsValid:
        raise core.QuoteError("无法读取选中产品的外包络。")
    dimensions = sorted([
        _model_to_mm(bbox.Max.X - bbox.Min.X),
        _model_to_mm(bbox.Max.Y - bbox.Min.Y),
        _model_to_mm(bbox.Max.Z - bbox.Min.Z),
    ], reverse=True)
    return {
        "length_mm": dimensions[0] + 120.0,
        "width_mm": dimensions[1] + 85.0,
        "height_mm": dimensions[2] + 40.0,
        "source": "模型世界坐标包围盒估算；尚未运行包装优化器",
    }


def _transport_packaging(report):
    """Map the packer's shipping envelope to the quote core's mm fields."""
    shipping = report.get("shipping_mm") if isinstance(report, dict) else None
    if not isinstance(shipping, dict):
        raise core.QuoteError("包装结果缺少运输尺寸 shipping_mm，已停止核价。")
    dimensions = {}
    for key, label in (("length", "长"), ("width", "宽"), ("height", "高")):
        try:
            value = float(shipping[key])
        except (KeyError, TypeError, ValueError):
            raise core.QuoteError("包装结果的运输尺寸%s无效，已停止核价。" % label)
        if not math.isfinite(value) or value <= 0.0:
            raise core.QuoteError("包装结果的运输尺寸%s必须大于 0，已停止核价。" % label)
        dimensions[key + "_mm"] = value
    dimensions["source"] = "RhinoPackOptimizer 运输尺寸（含运输余量）"
    dimensions["packing_warnings"] = list(report.get("warnings") or [])
    return dimensions


def _last_packing_or_rough(object_ids):
    try:
        raw = sc.doc.Strings.GetValue(LAST_PACKAGE_KEY)
    except Exception:
        raw = None
    if raw:
        try:
            stored = json.loads(raw)
            stored_ids = set(str(item) for item in stored.get("source_object_ids", []))
            requested_ids = set(str(item) for item in object_ids)
            if stored_ids == requested_ids and stored.get("source_fingerprint") == _source_fingerprint(object_ids):
                return _transport_packaging(stored)
        except (ValueError, TypeError):
            pass
    return _rough_packaging(object_ids)


def _run_packing(object_ids):
    _validate_unique_names(object_ids)
    if any(core.positive_integer(_object_user_text(obj,'FQS_QTY','1'),'BOM数量')>1 for obj in _direct_objects(object_ids)):
        raise core.QuoteError('BOM数量与包装实体不一致：请补齐模型实体并将每对象数量设为1；开发预估可在BOM填写已确认运输外尺寸后快速核价。')
    # Pass the captured product directly: a second selection prompt can pick
    # another product and the old global import may load a standalone packer.
    result = packer.main(object_ids=list(object_ids), show_result=False, raise_errors=True)
    if not result or not result.get("shipping_mm"):
        raise core.QuoteError("包装优化器未完成；已停止精确核价，请检查缺件或组合尺寸。")
    # The optimizer's result is document-wide; attach the exact source selection
    # so another product cannot accidentally reuse this product's packing size.
    result["source_object_ids"] = [str(item) for item in object_ids]
    result["source_fingerprint"] = _source_fingerprint(object_ids)
    sc.doc.Strings.SetString(LAST_PACKAGE_KEY, json.dumps(result, ensure_ascii=False))
    return result


def _summary_text(result, library_path):
    cost = result["cost_per_product"]
    weight = result["weight_per_product"]
    missing_prices = any("真实采购价" in warning for warning in result["warnings"])
    lines = [
        "核价已计算，但采购/封边单价不完整；下列金额不可作为正式报价。" if missing_prices else "核价完成（每件产品）。",
        "价格库：%s" % library_path,
        "板件数量：%d；核价批量：%d" % (result["part_count_per_product"], result["batch_size"]),
        "",
        "内部未税出厂价：¥%.2f" % cost["untaxed_internal"],
        "内部含税出厂价：¥%.2f" % cost["taxed_internal"],
        "外部未税参考价：¥%.2f" % cost["untaxed_external"],
        "外部含税参考价：¥%.2f" % cost["taxed_external"],
        "",
        "板材净重：%.2f kg" % weight["board_kg"],
        "包装重量：%.2f kg" % weight["packaging_kg"],
        "预估毛重：%.2f kg" % weight["gross_kg"],
        "",
        "分厚度开料明细（张数/面积为整个核价批量；成本为每套）：",
    ]
    packaging = result.get("packaging") or {}
    if packaging:
        label = "运输尺寸" if "运输尺寸" in result.get("package_source", "") else "包装粗估尺寸"
        lines.insert(9, "%s：%.1f × %.1f × %.1f mm" % (
            label, packaging["length_mm"], packaging["width_mm"], packaging["height_mm"]
        ))
    for group in result["nesting"]:
        lines.append("- %s｜厚 %.3g mm｜花色 %s｜木纹 %s：%d 张，原板利用率 %.1f%%，未排入 %d 件" % (
            group["material"], group["thickness_mm"], group["finish"] or "未设置", group["grain"],
            group["sheet_count"], group["raw_yield"] * 100.0, group["unplaced_count"]
        ))
        lines.append("  锯切 %.4f m² / 原板 %.4f m²；单价 内 ¥%.2f / 外 ¥%.2f 每m²；每套板材 内 ¥%.2f / 外 ¥%.2f" % (
            group["part_area_m2"], group["raw_area_m2"], group["internal_price_per_m2"],
            group["external_price_per_m2"], group["material_internal_per_product"], group["material_external_per_product"]
        ))
    if result["warnings"]:
        lines.extend(["", "必须确认："] + ["- " + item for item in result["warnings"]])
    return "\n".join(lines)


class PriceDialog(forms.Dialog):
    """In-Rhino editor for material, factory-rate and packaging-rate inputs."""
    def __init__(self, library, library_path):
        super().__init__()
        self.Title = "核价参数中心（未税）"
        self.ClientSize = drawing.Size(800, 610)
        self.Resizable = True
        self._initialize_editor(library, library_path)

    def _initialize_editor(self, library, library_path):
        """Shared controls for the legacy dialog and the in-page Panel editor."""
        self.library = library
        self.library_path = library_path
        self.material_names = sorted(library.get("materials", {}).keys())
        self.Padding = drawing.Padding(12)

        self.material = forms.ComboBox()
        for name in self.material_names:
            self.material.Items.Add(name)
        self.material.SelectedIndex = 0 if self.material_names else -1
        self.raw_length = _textbox("2440", 100)
        self.raw_width = _textbox("1220", 100)
        self.density = _textbox("0", 100)
        self.internal_price = _textbox("0", 100)
        self.external_price = _textbox("0", 100)
        self.internal_edge = _textbox("0", 100)
        self.external_edge = _textbox("0", 100)
        self.spec_identity = _label("")
        self.new_family = _textbox("刨花板", 150)
        self.new_thickness = _textbox("18", 70)
        self.add_spec_button = _button("新增板材规格")
        self.save_material_button = _button("保存当前板材")
        self.save_rates_button = _button("保存工厂/包装参数")
        self.close_button = _button("关闭")
        self.material.SelectedIndexChanged += self._load_selected
        self.save_material_button.Click += self._save_selected
        self.save_rates_button.Click += self._save_rates
        self.add_spec_button.Click += self._add_spec
        self.close_button.Click += self._close

        quote = library.setdefault("quote", {})
        packaging = library.setdefault("packaging", {})
        settings = library.setdefault("settings", {})
        self.config_fields = []
        self.internal_management = self._config_box("quote", "internal_management", quote.get("internal_management", 0), "内部管理费率")
        self.external_management = self._config_box("quote", "external_management", quote.get("external_management", 0), "外部管理费率")
        self.internal_profit = self._config_box("quote", "internal_profit", quote.get("internal_profit", 0), "内部利润率")
        self.external_profit = self._config_box("quote", "external_profit", quote.get("external_profit", 0), "外部利润率")
        self.vat = self._config_box("quote", "vat", quote.get("vat", 0), "增值税率")
        self.internal_labor = self._config_box("quote", "internal_board_labor", quote.get("internal_board_labor", 0), "内部板件人工")
        self.external_labor = self._config_box("quote", "external_board_labor", quote.get("external_board_labor", 0), "外部板件人工")
        self.carton_internal = self._config_box("packaging", "carton_internal_per_m2", packaging.get("carton_internal_per_m2", 0), "内盒彩箱价")
        self.carton_external = self._config_box("packaging", "carton_external_per_m2", packaging.get("carton_external_per_m2", 0), "外盒彩箱价")
        self.carton_weight = self._config_box("packaging", "carton_kg_per_m2", packaging.get("carton_kg_per_m2", 0), "纸箱克重")
        self.foam_internal = self._config_box("packaging", "foam_internal_per_m3", packaging.get("foam_internal_per_m3", 0), "内泡沫价")
        self.foam_external = self._config_box("packaging", "foam_external_per_m3", packaging.get("foam_external_per_m3", 0), "外泡沫价")
        self.foam_density = self._config_box("packaging", "foam_density_kg_m3", packaging.get("foam_density_kg_m3", 0), "泡沫密度")
        self.edge_margin = self._config_box("settings", "edge_margin_mm", settings.get("edge_margin_mm", 10), "原板四边留边")
        self.saw_kerf = self._config_box("settings", "saw_kerf_mm", settings.get("saw_kerf_mm", 5), "锯缝")
        self.edge_extra = self._config_box("settings", "edge_extra_mm", settings.get("edge_extra_mm", 8), "封边加放")
        self.thickness_tolerance = self._config_box("settings", "thickness_tolerance_mm", settings.get("thickness_tolerance_mm", 0.25), "板厚匹配容差")

        tabs = forms.TabControl()
        self.price_tabs = tabs
        material_page = forms.TabPage()
        material_page.Text = "板材价格与密度"
        material_page.Content = self._material_layout()
        rate_page = forms.TabPage()
        rate_page.Text = "工厂 / 包装参数"
        rate_page.Content = self._rate_layout()
        tabs.Pages.Add(material_page)
        tabs.Pages.Add(rate_page)
        layout = forms.DynamicLayout()
        layout.Spacing = drawing.Size(6, 6)
        layout.Add(tabs, True, True)
        if hasattr(self, "message"):
            layout.Add(self.message, True)
        if hasattr(self, "inline_save_button"):
            layout.AddSeparateRow(self.inline_save_button, self.close_button, None)
        else:
            layout.AddSeparateRow(self.close_button, None)
        self.Content = layout
        self._load_selected(None, None)

    def _config_box(self, scope, key, value, label):
        box = _textbox(value, 90)
        self.config_fields.append((scope, key, label, box))
        return box

    def _material_layout(self):
        layout = forms.DynamicLayout()
        layout.Padding = drawing.Padding(10)
        layout.Spacing = drawing.Size(7, 7)
        layout.AddRow(_label("板材名称"), self.material, None)
        layout.AddSeparateRow(self.spec_identity)
        layout.AddRow(_label("原板长 mm"), self.raw_length, _label("原板宽 mm"), self.raw_width, None)
        layout.AddRow(_label("密度 kg/m³"), self.density, None)
        layout.AddRow(_label("内部板材价 元/m²"), self.internal_price, _label("外部板材价 元/m²"), self.external_price)
        layout.AddRow(_label("内部封边价 元/m"), self.internal_edge, _label("外部封边价 元/m"), self.external_edge)
        layout.AddSeparateRow(_label("全部为未税采购/核价参数。每次供应商调价后，只维护这里即可。"))
        layout.AddSeparateRow(self.save_material_button, None)
        layout.AddSeparateRow(_label("缺少厚度时新增规格；材质系列相同才允许自动匹配。新规格价格初始为 0。"))
        layout.AddRow(_label("材质系列"), self.new_family, _label("名义厚度 mm"), self.new_thickness, self.add_spec_button)
        return layout

    def _rate_layout(self):
        layout = forms.DynamicLayout()
        layout.Padding = drawing.Padding(10)
        layout.Spacing = drawing.Size(7, 7)
        layout.AddSeparateRow(_label("比例请按小数填写：15% 填 0.15；价格均为未税。"))
        layout.AddRow(_label("内部管理费率"), self.internal_management, _label("外部管理费率"), self.external_management, _label("增值税率"), self.vat)
        layout.AddRow(_label("内部利润率"), self.internal_profit, _label("外部利润率"), self.external_profit, None)
        layout.AddRow(_label("内部板件人工 元/件"), self.internal_labor, _label("外部板件人工 元/件"), self.external_labor, None)
        layout.AddSeparateRow(_label("包装单价与重量"))
        layout.AddRow(_label("内部纸箱 元/m²"), self.carton_internal, _label("外部纸箱 元/m²"), self.carton_external, _label("纸箱 kg/m²"), self.carton_weight)
        layout.AddRow(_label("内部泡沫 元/m³"), self.foam_internal, _label("外部泡沫 元/m³"), self.foam_external, _label("泡沫 kg/m³"), self.foam_density)
        layout.AddSeparateRow(_label("真实开料参数"))
        layout.AddRow(_label("原板四边留边 mm"), self.edge_margin, _label("锯缝 mm"), self.saw_kerf, _label("封边加放 mm"), self.edge_extra)
        layout.AddRow(_label("板厚匹配容差 ±mm"), self.thickness_tolerance, _label("默认 0.25；只用于实际厚度匹配名义厚度。"), None)
        layout.AddSeparateRow(self.save_rates_button, None)
        return layout

    def _selected_name(self):
        index = int(self.material.SelectedIndex)
        if index < 0 or index >= len(self.material_names):
            raise core.QuoteError("请选择板材。")
        return self.material_names[index]

    def _load_selected(self, sender, event):
        try:
            material = self.library["materials"][self._selected_name()]
            self.spec_identity.Text = "材质系列：%s；名义厚度：%s mm（每个规格独立维护价格）" % (
                material.get("family", self._selected_name()), material.get("thickness_mm", "未定义"))
            self.new_family.Text = str(material.get("family", self._selected_name()))
            self.raw_length.Text = str(material.get("raw_length_mm", 2440))
            self.raw_width.Text = str(material.get("raw_width_mm", 1220))
            self.density.Text = str(material.get("density_kg_m3", 0))
            self.internal_price.Text = str(material.get("internal_price_per_m2", 0))
            self.external_price.Text = str(material.get("external_price_per_m2", 0))
            self.internal_edge.Text = str(material.get("internal_edge_per_m", 0))
            self.external_edge.Text = str(material.get("external_edge_per_m", 0))
        except Exception as error:
            forms.MessageBox.Show(self, str(error), "价格库")

    def _add_spec(self, sender, event):
        try:
            family = str(self.new_family.Text).strip()
            if not family:
                raise core.QuoteError("请输入材质系列，例如刨花板、密度板。不同供应商/饰面请使用独立系列。")
            thickness = _as_float(self.new_thickness.Text, "名义厚度", 0, 0.001)
            name = "%g%s" % (thickness, family)
            if name in self.library["materials"]:
                raise core.QuoteError("规格 %s 已存在，请在上方选择后维护价格。" % name)
            material = {"family": family, "thickness_mm": thickness,
                        "raw_length_mm": _as_float(self.raw_length.Text, "原板长", 2440, 1),
                        "raw_width_mm": _as_float(self.raw_width.Text, "原板宽", 1220, 1),
                        "density_kg_m3": _as_float(self.density.Text, "密度", 0, 0),
                        "internal_price_per_m2": 0.0, "external_price_per_m2": 0.0,
                        "internal_edge_per_m": 0.0, "external_edge_per_m": 0.0}
            self.library["materials"][name] = material
            try:
                _save_library(self.library, self.library_path)
            except Exception:
                del self.library["materials"][name]
                raise
            self.material_names.append(name)
            self.material.Items.Add(name)
            self.material.SelectedIndex = len(self.material_names) - 1
            self._load_selected(None, None)
            forms.MessageBox.Show(self, "已新增 %s。原板规格和密度供参考，请核对；请填写该厚度的独立单价并保存。" % name, "板材规格")
        except Exception as error:
            forms.MessageBox.Show(self, str(error), "新增规格失败")

    def _save_selected(self, sender, event):
        try:
            material = self.library["materials"][self._selected_name()]
            material["raw_length_mm"] = _as_float(self.raw_length.Text, "原板长", 2440, 1)
            material["raw_width_mm"] = _as_float(self.raw_width.Text, "原板宽", 1220, 1)
            material["density_kg_m3"] = _as_float(self.density.Text, "密度", 0, 0)
            material["internal_price_per_m2"] = _as_float(self.internal_price.Text, "内部板材价", 0, 0)
            material["external_price_per_m2"] = _as_float(self.external_price.Text, "外部板材价", 0, 0)
            material["internal_edge_per_m"] = _as_float(self.internal_edge.Text, "内部封边价", 0, 0)
            material["external_edge_per_m"] = _as_float(self.external_edge.Text, "外部封边价", 0, 0)
            _save_library(self.library, self.library_path)
            forms.MessageBox.Show(self, "当前板材已保存。", "核价参数中心")
        except Exception as error:
            forms.MessageBox.Show(self, str(error), "价格库保存失败")

    def _save_rates(self, sender, event):
        try:
            rate_keys = set(["internal_management", "external_management", "internal_profit", "external_profit", "vat"])
            for scope, key, label, box in self.config_fields:
                value = _as_float(box.Text, label, 0, 0)
                if key in rate_keys and value >= 1:
                    raise core.QuoteError("%s 应填写小数，例如 15%% 填 0.15。" % label)
                self.library.setdefault(scope, {})[key] = value
            _save_library(self.library, self.library_path)
            forms.MessageBox.Show(self, "工厂、包装和开料参数已保存。", "核价参数中心")
        except Exception as error:
            forms.MessageBox.Show(self, str(error), "参数保存失败")

    def _close(self, sender, event):
        self.Close()


class QuoteDialog(forms.Dialog):
    def __init__(self, library, library_path):
        super().__init__()
        self.library = library
        self.library_path = library_path
        self.selection_ids = []
        self.Title = "Rhino 家具智能核价器 %s" % PLUGIN_VERSION
        self.ClientSize = drawing.Size(950, 680)
        self.MinimumSize = drawing.Size(780, 560)
        self.Resizable = True
        self.Padding = drawing.Padding(12)
        # Rhino's semi-modal dialog allows selection in the viewport while
        # keeping the workbench open. Eto requires these two button slots.
        self.DefaultButton = _button("")
        self.AbortButton = _button("")

        self.product_code = _textbox("PRODUCT-001", 160)
        self.batch_size = _textbox("1", 70)
        self.default_qty = _textbox("1", 70)
        self.material_names = sorted(library.get("materials", {}).keys())
        self.material = forms.ComboBox()
        for name in self.material_names:
            self.material.Items.Add(name)
        self.material.SelectedIndex = 0 if self.material_names else -1
        self.edge_rule = forms.ComboBox()
        self.edge_rules = list(core.EDGE_RULES.keys())
        for name in self.edge_rules:
            self.edge_rule.Items.Add(name)
        self.edge_rule.SelectedIndex = 0
        self.grain = forms.ComboBox()
        self.grain_options = ["不限", "顺长", "顺宽"]
        for name in self.grain_options:
            self.grain.Items.Add(name)
        self.grain.SelectedIndex = 0
        self.allow_rotate = forms.CheckBox()
        self.allow_rotate.Text = "允许 90° 旋转（顺纹会自动锁定）"
        self.allow_rotate.Checked = True
        self.overwrite_defaults = forms.CheckBox()
        self.overwrite_defaults.Text = "批量更新时覆盖已有板材/封边属性"
        self.overwrite_defaults.Checked = False

        self.selection_label = _label("尚未捕捉产品对象")
        self.status = _label("操作顺序：选产品 → 命名校验 → 预核价或包装后精确核价。")
        self.capture_button = _button("从 Rhino 选择产品")
        self.preview_button = _button("刷新 BOM 预览")
        self.naming_button = _button("命名 / 补齐默认属性")
        self.apply_button = _button("批量更新选中属性")
        self.validate_button = _button("检查全局唯一名称")
        self.price_button = _button("核价参数中心")
        self.quick_quote_button = _button("一键快速预核价（包装粗估）")
        self.pack_button = _button("仅运行包装优化")
        self.exact_quote_button = _button("一键精确核价（命名→包装→报价）")
        self.help_button = _button("字段与使用说明")

        self.bom_output = forms.TextArea()
        self.bom_output.ReadOnly = True
        self.bom_output.Wrap = False
        self.bom_output.Text = "点击“从 Rhino 选择产品”，即可查看板件名称、尺寸、材料、封边和命名状态。"
        self.output = forms.TextArea()
        self.output.ReadOnly = True
        self.output.Wrap = True
        self.output.Text = "报价结果会显示在这里。快速预核价使用产品包围盒包装粗估；精确核价会读取包装优化器结果。"
        self.help_output = forms.TextArea()
        self.help_output.ReadOnly = True
        self.help_output.Wrap = True
        self.help_output.Text = self._help_text()

        self.capture_button.Click += self._on_capture
        self.preview_button.Click += self._on_preview
        self.naming_button.Click += self._on_name
        self.apply_button.Click += self._on_apply
        self.validate_button.Click += self._on_validate
        self.price_button.Click += self._on_prices
        self.quick_quote_button.Click += self._on_quick_quote
        self.pack_button.Click += self._on_pack
        self.exact_quote_button.Click += self._on_exact_quote
        self.help_button.Click += self._on_help

        self.tabs = forms.TabControl()
        self._add_page("开始核价", self._start_layout())
        self._add_page("BOM 与命名", self._bom_layout())
        self._add_page("报价结果", self._result_layout())
        self._add_page("字段说明", self._help_layout())
        layout = forms.DynamicLayout()
        layout.Spacing = drawing.Size(6, 6)
        layout.Add(_label("Rhino 家具智能核价器｜BOM · 分厚度开料利用率 · 包装 · 重量 · 含税出厂价"), True)
        layout.Add(self.selection_label, True)
        layout.Add(self.tabs, True, True)
        layout.Add(self.status, True)
        self.Content = layout
        self._capture_preselection()

    def _add_page(self, title, content):
        page = forms.TabPage()
        page.Text = title
        page.Content = content
        self.tabs.Pages.Add(page)

    def _page_button(self, title, handler):
        button = _button(title)
        button.Click += handler
        return button

    def _start_layout(self):
        layout = forms.DynamicLayout()
        layout.Padding = drawing.Padding(10)
        layout.Spacing = drawing.Size(7, 7)
        layout.AddSeparateRow(_label("1. 选择一个产品的全部独立板件；Block 实例需先在副本中转换为独立板件。"))
        layout.AddRow(self.capture_button, self.preview_button, self.validate_button, self.price_button, self.help_button, None)
        layout.AddSeparateRow(_label("2. 默认属性：命名时只补空值；勾选覆盖后可批量更新已有属性。"))
        layout.AddRow(_label("产品编码"), self.product_code, _label("核价批量"), self.batch_size, _label("默认数量"), self.default_qty, None)
        layout.AddRow(_label("默认板材"), self.material, _label("默认封边"), self.edge_rule, _label("木纹"), self.grain, None)
        layout.AddRow(self.allow_rotate, self.overwrite_defaults, None)
        layout.AddRow(self.naming_button, self.apply_button, None)
        layout.AddSeparateRow(_label("3. 核价：产品开发阶段优先快速预估；包装方案确定后再做精确核价。"))
        layout.AddRow(self.quick_quote_button, self.pack_button, None)
        layout.AddRow(self.exact_quote_button, None)
        return layout

    def _bom_layout(self):
        layout = forms.DynamicLayout()
        layout.Padding = drawing.Padding(10)
        layout.Spacing = drawing.Size(6, 6)
        layout.AddSeparateRow(_label("此页只读，不修改模型。命名异常会标注在最后一列；实际核价前还会检查当前文档的全局重复名。"))
        layout.AddRow(
            self._page_button("刷新 BOM 预览", self._on_preview),
            self._page_button("命名 / 补齐默认属性", self._on_name),
            self._page_button("检查全局唯一名称", self._on_validate),
            None,
        )
        layout.Add(self.bom_output, True, True)
        return layout

    def _result_layout(self):
        layout = forms.DynamicLayout()
        layout.Padding = drawing.Padding(10)
        layout.Spacing = drawing.Size(6, 6)
        layout.AddSeparateRow(_label("结果按每件产品显示，同时把完整 JSON 记录在当前 Rhino 文档中。"))
        layout.AddRow(
            self._page_button("一键快速预核价（包装粗估）", self._on_quick_quote),
            self._page_button("一键精确核价（命名→包装→报价）", self._on_exact_quote),
            self._page_button("核价参数中心", self._on_prices),
            None,
        )
        layout.Add(self.output, True, True)
        return layout

    def _help_layout(self):
        layout = forms.DynamicLayout()
        layout.Padding = drawing.Padding(10)
        layout.Add(self.help_output, True, True)
        return layout

    def _help_text(self):
        return (
            "必填逻辑\n"
            "• FQS_PART_ID 必须唯一，并与 Rhino 对象名称完全一致。\n"
            "• FQS_MATERIAL 必须来自价格库；FQS_EDGE_RULE、FQS_GRAIN、FQS_ALLOW_ROTATE、FQS_QTY 会在命名时补齐。\n"
            "• 材质系列 + 名义厚度 + 花色 + 木纹分别套料、分别计价。模型厚度仅在容差内匹配同系列规格，缺少规格会停止核价。\n"
            "• 参数中心可新增板材厚度规格；每种厚度的原板尺寸、密度、板材价和封边价独立维护。\n"
            "• 命名检查扫描当前文档所有 FQS_PART_TYPE=BOARD 的对象，防止不同产品使用同一个板件编号。\n\n"
            "三个常用按钮\n"
            "• 一键快速预核价：自动命名/检查后，根据产品外包络粗估包装，适合开发前判断售价带。\n"
            "• 仅运行包装优化：沿用 RhinoPackOptimizer，输出独立 RPO 包装图层，不移动源模型。\n"
            "• 一键精确核价：自动命名/检查，调用包装优化器并读取运输尺寸后报价。\n\n"
            "非板件成本\n"
            "五金、玻璃、灯具、钢架等对象设 FQS_PART_TYPE=HARDWARE / STEEL / OTHER，并填 FQS_EXTRA_UNTAXED_INTERNAL、"
            "FQS_EXTRA_UNTAXED_EXTERNAL、FQS_INDEPENDENT_INTERNAL、FQS_INDEPENDENT_EXTERNAL、FQS_EXTRA_WEIGHT_KG。\n\n"
            "重要提醒\n"
            "材料价、封边价、包装价、人工、管理费、利润和税率都在“核价参数中心”维护。默认价格为 0，不应把默认值当成市场价。"
        )

    def _set_status(self, message):
        self.status.Text = str(message)

    def _capture_preselection(self):
        try:
            ids = list(rs.SelectedObjects() or [])
            if ids:
                self.selection_ids = list(packer.expand_group_selection(ids))
                self._refresh_preview()
            else:
                self._set_status("请点击“从 Rhino 选择产品”，或先在 Rhino 中预选产品后启动插件。")
        except Exception as error:
            self._set_status('预选模型读取失败：%s；请重新选择产品。' % error)

    def _live_selection(self):
        current = [item for item in self.selection_ids if sc.doc.Objects.FindId(item) is not None]
        return list(packer.expand_group_selection(current)) if current else []

    def _selected_ids(self, prompt, force_pick=False):
        ids = [] if force_pick else self._live_selection()
        if not ids:
            ids = _selected_product_ids(prompt)
            if not ids:
                raise core.QuoteError("未选择产品对象。")
            self.selection_ids = list(ids)
        return list(ids)

    def _defaults(self):
        material_index = int(self.material.SelectedIndex)
        if material_index < 0 or material_index >= len(self.material_names):
            raise core.QuoteError("价格库中没有可用板材。")
        quantity = _as_float(self.default_qty.Text, "默认数量", 1.0, 1.0)
        if int(quantity) != quantity:
            raise core.QuoteError("默认数量必须是正整数。")
        edge_index = max(0, int(self.edge_rule.SelectedIndex))
        grain_index = max(0, int(self.grain.SelectedIndex))
        return {
            "FQS_MATERIAL": str(self.material_names[material_index]),
            "FQS_EDGE_RULE": self.edge_rules[edge_index] if edge_index < len(self.edge_rules) else "无",
            "FQS_GRAIN": self.grain_options[grain_index] if grain_index < len(self.grain_options) else "不限",
            "FQS_ALLOW_ROTATE": str(bool(self.allow_rotate.Checked)),
            "FQS_QTY": str(int(quantity)),
        }

    def _refresh_preview(self):
        ids = self._live_selection()
        if not ids:
            self.selection_label.Text = "尚未捕捉产品对象"
            self.bom_output.Text = "没有有效选择。点击“从 Rhino 选择产品”后刷新。"
            return
        lines = ["对象名 / FQS_PART_ID                     尺寸 mm（长×宽×厚）        材料            封边    木纹    状态", "-" * 104]
        direct_count = 0
        for object_id in ids:
            obj = sc.doc.Objects.FindId(object_id)
            if obj is None:
                continue
            if isinstance(obj, rd.InstanceObject):
                lines.append("<Block 实例> %-34s %-26s %s" % (str(object_id)[:20], "-", "必须转为独立板件"))
                continue
            direct_count += 1
            part_id = _part_id(obj) or "<待命名>"
            material = _object_user_text(obj, "FQS_MATERIAL", "<待设置>")
            edge = _object_user_text(obj, "FQS_EDGE_RULE", "无")
            grain = _object_user_text(obj, "FQS_GRAIN", "不限")
            role = _object_user_text(obj, "FQS_PART_TYPE", "BOARD").upper() or "BOARD"
            state = "通过" if part_id != "<待命名>" and obj.Attributes.Name == part_id else "待命名/名称不一致"
            try:
                length, width, thickness = _dimensions_mm(obj)
                size = "%.0f × %.0f × %.1f" % (length, width, thickness)
                if role == "BOARD":
                    try:
                        spec = core.resolve_material_spec(self.library, material, thickness)
                        if spec["name"] != material:
                            material = "%s → %s" % (material, spec["name"])
                            state += "；按板厚匹配，需确认"
                    except core.QuoteError as error:
                        state += "；" + str(error)
                else:
                    material = role + "（手动成本/重量）"
            except Exception:
                size = "无法识别"
                state = "尺寸识别失败"
            lines.append("%-42s %-24s %-20s %-7s %-6s %s" % (part_id[:40], size, material, edge[:6], grain[:5], state))
        self.selection_label.Text = "已捕捉 %d 个对象（%d 个独立对象）。" % (len(ids), direct_count)
        self.bom_output.Text = "\n".join(lines)

    def _quote(self, ids, packaging):
        rows, extras = _scan_board_rows(ids)
        result = core.calculate_quote(rows, self.library, self.batch_size.Text, packaging, extras)
        result["product_code"] = str(self.product_code.Text).strip()
        result["package_source"] = packaging.get("source", "")
        result["source_object_ids"] = [str(item) for item in ids]
        sc.doc.Strings.SetString(LAST_QUOTE_KEY, json.dumps(result, ensure_ascii=False, indent=2))
        self.output.Text = _summary_text(result, self.library_path) + "\n\n包装来源：" + result["package_source"]
        self.tabs.SelectedIndex = 2
        if any("真实采购价" in warning for warning in result["warnings"]):
            self._set_status("尺寸与成本已计算，但价格库有 0 元单价；请补齐后再用于正式报价。")
        else:
            self._set_status("核价完成：结果已写入当前 Rhino 文档，可保存模型保留报价记录。")
        return result

    def _name_selected(self, ids, overwrite=False):
        report = _write_unique_names(ids, self.product_code.Text, self._defaults(), overwrite)
        _validate_unique_names(ids)
        self._refresh_preview()
        return report

    def _on_capture(self, sender, event):
        try:
            self._selected_ids("选择一个产品的全部独立板件", force_pick=True)
            self._refresh_preview()
            self.tabs.SelectedIndex = 1
            self._set_status("产品已捕捉。请确认 BOM 预览，再进行命名或核价。")
        except Exception as error:
            self._show_error(error)

    def _on_preview(self, sender, event):
        try:
            self._selected_ids("选择需要预览的产品")
            self._refresh_preview()
            self.tabs.SelectedIndex = 1
            self._set_status("BOM 预览已刷新；此操作不改动模型。")
        except Exception as error:
            self._show_error(error)

    def _on_name(self, sender, event):
        try:
            ids = self._selected_ids("选择需要命名的独立板件（不会移动或删除模型）")
            report = self._name_selected(ids, False)
            self.output.Text = "命名校验通过：共 %d 块板件，写入/校正 %d 个名称。\n命名规则：产品编码-BRD-001。" % (report["count"], report["changed"])
            if report["duplicates"]:
                self.output.Text += "\n已避开或修复原有重复名：" + "、".join(report["duplicates"])
            self.tabs.SelectedIndex = 1
            self._set_status("命名完成，已通过当前文档全局唯一性检查。")
        except Exception as error:
            self._show_error(error)

    def _on_apply(self, sender, event):
        try:
            ids = self._selected_ids("选择需要批量更新属性的独立板件")
            report = self._name_selected(ids, bool(self.overwrite_defaults.Checked))
            mode = "已覆盖已有属性" if bool(self.overwrite_defaults.Checked) else "仅补齐空属性"
            self.output.Text = "批量更新完成：%d 块板件；%s。" % (report["count"], mode)
            self._set_status("板件属性已更新并通过唯一名称检查。")
        except Exception as error:
            self._show_error(error)

    def _on_validate(self, sender, event):
        try:
            ids = self._selected_ids("选择需要检查命名的产品")
            names = _validate_unique_names(ids)
            self._refresh_preview()
            self.output.Text = "命名检查通过：%d 块板件均为非空、名称一致且在当前文档中唯一。" % len(names)
            self._set_status("命名关卡通过，可以运行包装或核价。")
        except Exception as error:
            self._show_error(error)

    def _on_prices(self, sender, event):
        dialog = PriceDialog(self.library, self.library_path)
        dialog.ShowModal(Rhino.UI.RhinoEtoApp.MainWindow)
        previous = self.material_names[int(self.material.SelectedIndex)] if int(self.material.SelectedIndex) >= 0 else None
        self.material_names = sorted(self.library.get("materials", {}).keys())
        self.material.Items.Clear()
        for name in self.material_names:
            self.material.Items.Add(name)
        self.material.SelectedIndex = self.material_names.index(previous) if previous in self.material_names else (0 if self.material_names else -1)
        self._refresh_preview()
        self._set_status("核价参数中心已关闭；已保存的参数会立即用于下一次核价。")

    def _on_quick_quote(self, sender, event):
        try:
            ids = self._selected_ids("选择需要快速预核价的完整产品")
            self._name_selected(ids, False)
            result = self._quote(ids, _rough_packaging(ids))
            if not any("真实采购价" in warning for warning in result["warnings"]):
                self._set_status("快速预核价完成：请在包装方案确定后运行精确核价。")
            return result
        except Exception as error:
            self._show_error(error)

    def _on_pack(self, sender, event):
        try:
            ids = self._selected_ids("选择已命名的产品板件，运行包装优化")
            _validate_unique_names(ids)
            result = _run_packing(ids)
            shipping = result.get("shipping_mm", {})
            self.output.Text = "包装优化已完成并已回填。\n运输尺寸：%.1f × %.1f × %.1f mm\n围长：%.1f cm\n可点击“精确核价”读取此产品对应的包装结果。" % (
                shipping.get("length", 0), shipping.get("width", 0), shipping.get("height", 0), result.get("girth_cm", 0)
            )
            self.tabs.SelectedIndex = 2
            self._set_status("包装已回填，等待精确核价。")
        except Exception as error:
            self._show_error(error)

    def _on_exact_quote(self, sender, event):
        try:
            ids = self._selected_ids("选择需要精确核价的完整产品")
            self._name_selected(ids, False)
            rows, _ = _scan_board_rows(ids)
            core.validate_board_materials(rows, self.library)
            self._set_status("命名检查通过，正在打开包装优化器；完成包装后将自动继续核价。")
            packing_report = _run_packing(ids)
            result = self._quote(ids, _transport_packaging(packing_report))
            if not any("真实采购价" in warning for warning in result["warnings"]):
                self._set_status("精确核价完成：已使用当前产品的包装优化结果。")
            return result
        except Exception as error:
            self._show_error(error)

    def _on_help(self, sender, event):
        self.tabs.SelectedIndex = 3
        self._set_status("请在“字段说明”中查看非板件成本和核价参数的填写规则。")

    def _show_error(self, error):
        details = traceback.format_exc()
        print(details)
        self.output.Text = "未完成：%s" % error
        self.tabs.SelectedIndex = 2
        self._set_status("操作未完成：请先处理结果页提示的问题。")
        forms.MessageBox.Show(self, str(error), "RhinoFurnitureQuote")


# Keep the existing Rhino geometry and packaging integration; replace only the
# workbench presentation and editing workflow with the versioned native UI.
PriceDialog, QuoteDialog = _load_bundled_module("Workbench", "FurnitureQuoteWorkbench.py").install(globals())
QuoteDialog = _load_bundled_module("PriceUI", "FurnitureQuotePriceUI.py").install(globals(), QuoteDialog)
QuoteDialog = _load_bundled_module("SourceUI", "FurnitureQuoteSourceUI.py").install(globals(), QuoteDialog)
QuoteDialog = _load_bundled_module('CatalogUI','FurnitureCatalogUI.py').install(globals(), QuoteDialog)
QuoteDialog = _load_bundled_module('BOMUI','FurnitureBOMUI.py').install(globals(), QuoteDialog)
QuoteDialog = _load_bundled_module('IssueUI','FurnitureIssueUI.py').install(globals(), QuoteDialog)
QuoteDialog = _load_bundled_module('Runtime','FurnitureQuoteRuntime.py').install(globals(), QuoteDialog)


surface110=_load_bundled_module('Surface110','Surface110.py')
kit100=_load_bundled_module('Kit100','BoardKit100.py')
kit100.catalog=catalog;kit100.policy=policy
auto_logic=_load_bundled_module('Cabinet090','Cabinet090.py')
QuoteDialog=_load_bundled_module('SmartUI090','SmartUI090.py').install(globals(),QuoteDialog)

def main():
    try:
        # Rhino's Python scriptcontext can still reference the previous document
        # after opening another .3dm. Capture the active document at entry.
        sc.doc = Rhino.RhinoDoc.ActiveDoc
        if sc.doc is None:
            raise core.QuoteError('请先打开需要核价的Rhino模型。')
        library, library_path = _load_library()
        dialog = QuoteDialog(library, library_path)
        import builtins
        builtins.FQS_CurrentQuoteDialog = dialog
        parent = Rhino.UI.RhinoEtoApp.MainWindowForDocument(sc.doc)
        # Release Rhino's script execution entry before the semi-modal message
        # loop starts. Otherwise subsequent ScriptEditor/MCP scripts queue until
        # the workbench is closed and appear to have hung.
        launch_timer = forms.UITimer()
        launch_timer.Interval = .05
        builtins.FQS_QuoteLaunchTimer = launch_timer
        def show_later(sender,event):
            launch_timer.Stop()
            try:
                with dialog.document_scope():
                    Rhino.UI.EtoExtensions.ShowSemiModal(dialog, dialog.document, parent)
            except Exception as error:
                print('核价窗口未打开：%s' % error)
        launch_timer.Elapsed += show_later
        launch_timer.Start()
    except Exception as error:
        print(traceback.format_exc())
        rs.MessageBox("插件启动失败：%s" % error, 0, "RhinoFurnitureQuote")


if __name__ == "__main__":
    try:
        rs.AddAlias('FQ110','! _-ScriptEditor _Run "' + os.path.join(SCRIPT_DIR,'RhinoFurnitureQuote.py') + '"')
    except Exception:pass
    main()
