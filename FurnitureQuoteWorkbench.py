#! python 3
# -*- coding: utf-8 -*-
"""Native Eto workbench; retains the host's geometry and packing integration."""
import copy
import csv
import datetime
import hashlib
import json
import os

import Rhino
import Eto.Forms as F
import Eto.Drawing as D
import scriptcontext as sc
from System import Array, Object, String, Guid, Enum
from System import IDisposable


def label(text, large=False):
    control = F.Label()
    control.Text = str(text)
    control.Wrap = F.WrapMode.Word
    control.VerticalAlignment = F.VerticalAlignment.Center
    if large:
        control.Font = D.Font("Microsoft YaHei UI", 16, D.FontStyle.Bold)
    return control


def grid(headers):
    control = F.GridView()
    control.AllowMultipleSelection = True
    control.AllowColumnReordering = True
    for index, (title, width) in enumerate(headers):
        column = F.GridColumn()
        column.HeaderText = title
        column.DataCell = F.TextBoxCell(index)
        column.Editable = False
        column.Width = width
        column.Resizable = True
        column.Expand = index == len(headers) - 1
        control.Columns.Add(column)
    return control


def data(control, rows):
    control.DataStore = Array[Object]([Array[String]([str(value) for value in row]) for row in rows])


def panel():
    layout = F.DynamicLayout()
    layout.BackgroundColor = D.Colors.White
    layout.Padding = D.Padding(10)
    layout.Spacing = D.Size(8, 8)
    return layout


def scroll(content):
    if isinstance(content, F.DynamicLayout):
        # Keep the final button/input at natural height; give surplus vertical
        # space its own row instead of stretching the last form control.
        content.AddSpace(True, True)
    control = F.Scrollable()
    control.Content = content
    control.ExpandContentWidth = True
    return control


def field_form(entries):
    layout = F.TableLayout()
    layout.Spacing = D.Size(12, 7)
    for title, control in entries:
        cells = Array[F.TableCell]([F.TableCell(label(title), False), F.TableCell(control, True)])
        layout.Rows.Add(F.TableRow(cells))
    return layout


def combo(values, value):
    control = F.ComboBox()
    for item in values:
        control.Items.Add(item)
    control.SelectedIndex = values.index(value) if value in values else -1
    return control


def install(h):
    core = h["core"]
    base_price, base_quote = h["PriceDialog"], h["QuoteDialog"]
    text = h["_object_user_text"]
    number = h["_as_float"]
    boolean = h["_as_bool"]
    roles = ["BOARD", "ROD", "HARDWARE", "STEEL", "GLASS", "OTHER"]

    def read_row(obj):
        row = {"object_id": str(obj.Id), "part_id": h["_part_id"](obj), "rhino_name": obj.Attributes.Name,
               "role": text(obj, "FQS_PART_TYPE", "BOARD") or "BOARD",
               "material": text(obj, "FQS_MATERIAL"), "quantity": text(obj, "FQS_QTY", "1"),
               "finish": text(obj, "FQS_FINISH"), "edge_rule": text(obj, "FQS_EDGE_RULE", "无") or "无",
               "grain": text(obj, "FQS_GRAIN", "不限") or "不限",
               "allow_rotate": boolean(text(obj, "FQS_ALLOW_ROTATE", "True")),
               "dimension_override": boolean(text(obj, "FQS_DIM_OVERRIDE", "False"), False),
               "weight_override": boolean(text(obj, "FQS_WEIGHT_OVERRIDE", "False"), False),
               "cost_confirmed": boolean(text(obj, "FQS_COST_CONFIRMED", "False"), False),
               "revision": (obj.Geometry.DataCRC(0), h["_attribute_revision"](obj)),
               "round_rod": False, "geometry_error": ""}
        for field, key in [("purchase_item", "FQS_PURCHASE_ITEM"), ("purchase_usage", "FQS_PURCHASE_USAGE"), ("process_json", "FQS_PROCESSES"),
                           ("special_required", "FQS_SPECIAL_REQUIRED"), ("process_reviewed", "FQS_PROCESS_REVIEWED"),
                           ("labor_internal_override", "FQS_LABOR_INTERNAL"), ("labor_external_override", "FQS_LABOR_EXTERNAL")]:
            row[field] = text(obj, key, "")
        try:
            row["length_mm"], row["width_mm"], row["thickness_mm"] = h["_dimensions_mm"](obj)
            brep = h["packer"]._as_brep(obj.Geometry)
            if brep is not None:
                cylinders = sum(bool(face.TryGetCylinder()[0]) for face in brep.Faces)
                planes = sum(bool(face.IsPlanar(sc.doc.ModelAbsoluteTolerance)) for face in brep.Faces)
                # A hole or a partly round small fitting is not proof that the
                # whole object is a round rod. Two flat end caps are expected.
                row["round_rod"] = cylinders > 0 and planes <= 2
            if not obj.Geometry.IsValid:
                row["geometry_error"] = "模型几何无效，请在 Rhino 修复后刷新"
        except Exception as error:
            row.update(length_mm=0, width_mm=0, thickness_mm=0, geometry_error=str(error))
        for key, field in [("FQS_EXTRA_UNTAXED_INTERNAL", "extra_internal"), ("FQS_EXTRA_UNTAXED_EXTERNAL", "extra_external"),
                           ("FQS_INDEPENDENT_INTERNAL", "independent_internal"), ("FQS_INDEPENDENT_EXTERNAL", "independent_external"),
                           ("FQS_EXTRA_WEIGHT_KG", "weight_kg")]:
            row[field] = text(obj, key, "0")
        for field,key in {'geometry_state':'FQS_GEOMETRY_STATE','dimension_basis':'FQS_DIM_BASIS','price_review':'FQS_PRICE_REVIEW',
                          'unit_review':'FQS_UNIT_REVIEW','packing_review':'FQS_PACKING_REVIEW','purchase_unit':'FQS_PURCHASE_UNIT'}.items():
            row[field]=text(obj,key,'' if field=='purchase_unit' else 'PENDING')
        row['edge_override_json']=text(obj,'FQS_EDGE_OVERRIDE','')
        row['edge_geometry_json']=text(obj,'FQS_EDGE_GEOMETRY','')
        return row

    fields = [
        ("part_id", "部件唯一编号", "text"), ("role", "分类（圆棒选 ROD；板件选 BOARD）", "role"),
        ("material", "板材价格规格（非板件用下方手动费用）", "material"),
        ("quantity", "每套数量（正整数；不自动补几何副本）", "integer"),
        ("finish", "花色/饰面/工艺备注（不同值分开套料）", "text"),
        ("edge_rule", "封边规则", "edge"), ("grain", "木纹方向（原板木纹沿原板长）", "grain"),
        ("allow_rotate", "允许90°旋转（仅不限木纹时有效）", "bool"),
        ("dimension_override", "启用手动核价尺寸（不修改模型/包装几何）", "bool"),
        ("length_mm", "核价长 mm", "positive"), ("width_mm", "核价宽 mm", "positive"),
        ("thickness_mm", "核价厚 mm", "positive"),
        ("extra_internal", "内部附加/工艺费 元/件（计管理与利润）", "number"),
        ("extra_external", "外部附加/工艺费 元/件（计管理与利润）", "number"),
        ("independent_internal", "内部独立部件 元/件（仅计独立管理费）", "number"),
        ("independent_external", "外部独立部件 元/件（仅计独立管理费）", "number"),
        ("weight_override", "板件启用手动重量；非板件始终读取下方重量", "bool"),
        ("weight_kg", "单件净重 kg（不含包装）", "number"),
        ("cost_confirmed", "已核对非板件费用与重量（含有意为0的费用）", "bool"),
    ]
    attr_keys = {"part_id": "FQS_PART_ID", "role": "FQS_PART_TYPE", "material": "FQS_MATERIAL", "quantity": "FQS_QTY",
                 "finish": "FQS_FINISH", "edge_rule": "FQS_EDGE_RULE", "grain": "FQS_GRAIN", "allow_rotate": "FQS_ALLOW_ROTATE",
                 "dimension_override": "FQS_DIM_OVERRIDE", "length_mm": "FQS_LENGTH_MM", "width_mm": "FQS_WIDTH_MM",
                 "thickness_mm": "FQS_THICKNESS_MM", "extra_internal": "FQS_EXTRA_UNTAXED_INTERNAL",
                 "extra_external": "FQS_EXTRA_UNTAXED_EXTERNAL", "independent_internal": "FQS_INDEPENDENT_INTERNAL",
                 "independent_external": "FQS_INDEPENDENT_EXTERNAL", "weight_kg": "FQS_EXTRA_WEIGHT_KG",
                 "weight_override": "FQS_WEIGHT_OVERRIDE", "cost_confirmed": "FQS_COST_CONFIRMED"}

    class BOMEditor(F.Panel):
        def __init__(self, owner, rows):
            super().__init__()
            self.owner, self.rows = owner, rows
            self.saved = False
            self.before_issue_keys = owner.issue_keys()
            self.inputs, self.masks = {}, {}
            content = panel()
            edit_fields = F.TableLayout()
            edit_fields.Spacing = D.Size(8, 7)
            content.Add(label("只更新勾选字段；其它字段保留。保存可用Rhino撤销。"), True)
            for field, title, kind in fields:
                mask = F.CheckBox()
                mask.Checked = len(rows) == 1
                mask.ToolTip = "勾选才更新这个字段"
                if kind == "bool":
                    control = F.CheckBox()
                    control.Checked = bool(rows[0].get(field, False))
                elif kind in ("role", "material", "edge", "grain"):
                    options = {"role": roles, "material": sorted(owner.library["materials"]),
                               "edge": list(core.EDGE_RULES), "grain": ["不限", "顺长", "顺宽"]}[kind]
                    control = combo(options, rows[0].get(field, ""))
                    control.Tag = options
                else:
                    value = rows[0].get(field, "")
                    if kind in ("positive", "number"):
                        try:
                            value = format(float(value), ".10g")
                        except (ValueError, TypeError):
                            pass
                    control = h["_textbox"](value)
                if field == "part_id" and len(rows) > 1:
                    mask.Checked = False
                    mask.Enabled = False
                    control.Enabled = False
                self.inputs[field], self.masks[field] = control, mask
                if field == "part_id" and len(rows) > 1:
                    # Batch names cannot be edited; do not spend the small
                    # in-page viewport on a disabled input.
                    continue
                cells = Array[F.TableCell]([F.TableCell(mask, False), F.TableCell(label(title), False), F.TableCell(control, True)])
                edit_fields.Rows.Add(F.TableRow(cells))
            content.Add(edit_fields, True)
            self.message = label("保存只更改属性；不会拆 Group、移动、缩放或删除模型。")
            self.save_button = owner._page_button("保存修改并重新检查", self.on_save)
            self.cancel_button = owner._page_button("取消 / 收起", lambda s, e: owner.close_inline(self))
            layout = panel()
            layout.Add(scroll(content), True, True)
            layout.Add(self.message, True)
            layout.AddSeparateRow(self.save_button, self.cancel_button, None)
            self.Content = layout
            self.initial_inputs = self.input_stamp()

        def input_stamp(self):
            return tuple((field, bool(self.masks[field].Checked),
                          bool(control.Checked) if kind == "bool" else
                          int(control.SelectedIndex) if kind in ("role", "material", "edge", "grain") else str(control.Text))
                         for field, title, kind in fields for control in [self.inputs[field]])

        def dirty(self):
            return self.input_stamp() != self.initial_inputs

        def values(self):
            values = {}
            for field, title, kind in fields:
                if not self.masks[field].Checked:
                    continue
                control = self.inputs[field]
                if kind == "bool":
                    value = bool(control.Checked)
                elif kind in ("role", "material", "edge", "grain"):
                    index = int(control.SelectedIndex)
                    if index < 0:
                        # A non-board has no compulsory material; preserve blank.
                        if field == "material" and values.get("role", self.rows[0]["role"]) != "BOARD":
                            value = self.rows[0]["material"]
                        else:
                            raise core.QuoteError("请选择 %s。" % title)
                    else:
                        value = list(control.Tag)[index]
                else:
                    value = str(control.Text).strip()
                    if kind == "integer":
                        value = core.positive_integer(value, title)
                    elif kind in ("number", "positive"):
                        if not value:
                            raise core.QuoteError("%s 不能为空。" % title)
                        value = number(value, title, 0, .001 if kind == "positive" else 0)
                values[field] = value
            if not values:
                raise core.QuoteError("请先勾选要更新的字段。")
            return values

        def save(self):
            values = self.values()
            snapshots = []
            reserved = h["_reserved_board_ids"]([Guid(row["object_id"]) for row in self.rows])
            for row in self.rows:
                obj = sc.doc.Objects.FindId(Guid(row["object_id"]))
                if obj is None or (obj.Geometry.DataCRC(0), h["_attribute_revision"](obj)) != tuple(row["revision"]):
                    raise core.QuoteError("编辑期间对象已变更，请取消编辑并刷新 BOM 后重试。")
                new = dict(row, **values)
                if not new["part_id"] or new["part_id"] in reserved:
                    raise core.QuoteError("部件编号为空或已被其他对象使用，请换一个唯一编号。")
                reserved.add(new["part_id"])
                core.positive_integer(new["quantity"], "数量")
                if new["dimension_override"]:
                    for field in ("length_mm", "width_mm", "thickness_mm"):
                        number(new[field], "核价尺寸", 0, .001)
                attributes = obj.Attributes.Duplicate()
                for field, value in values.items():
                    attributes.SetUserString(attr_keys[field], str(value))
                # Names are a single identity, not two independently editable fields.
                attributes.SetUserString("FQS_PART_ID", new["part_id"])
                attributes.Name = new["part_id"]
                if bool(values.get("dimension_override")):
                    for field in ("length_mm", "width_mm", "thickness_mm"):
                        attributes.SetUserString(attr_keys[field], str(new[field]))
                snapshots.append((obj, obj.Attributes.Duplicate(), attributes))
            undo = sc.doc.BeginUndoRecord("家具核价：编辑BOM")
            changed = []
            try:
                for obj, old, attributes in snapshots:
                    if not sc.doc.Objects.ModifyAttributes(obj, attributes, True):
                        raise core.QuoteError("部件属性写入失败，已恢复本次修改。")
                    changed.append((obj, old))
            except Exception:
                for obj, old in reversed(changed):
                    sc.doc.Objects.ModifyAttributes(obj, old, True)
                raise
            finally:
                sc.doc.EndUndoRecord(undo)
            self.saved = True
            self.owner.invalidate("BOM 已修改，请重新核算")
            self.owner._refresh_preview()
            sc.doc.Views.Redraw()
            return len(changed)

        def on_save(self, sender, event):
            try:
                self.save()
                self.owner.finish_inline_save(self)
            except Exception as error:
                self.message.Text = "未保存：" + str(error)

    class PriceDialog(base_price):
        def __init__(self, library, library_path, material_name=None, family=None, thickness=None, rates=False):
            self.message = label("价格为未税人民币。保存前自动备份价格库；填写后返回并重新核算。")
            super().__init__(library, library_path)
            self.ClientSize = D.Size(780, 700)
            self.MinimumSize = D.Size(660, 470)
            if material_name in self.material_names:
                self.material.SelectedIndex = self.material_names.index(material_name)
            if family:
                self.new_family.Text = family
            if thickness:
                self.new_thickness.Text = str(thickness)
            if rates:
                self.price_tabs.SelectedIndex = 1

        def _add_spec(self, sender, event):
            old = copy.deepcopy(self.library)
            try:
                family = str(self.new_family.Text).strip()
                thickness = number(self.new_thickness.Text, "名义厚度", 0, .001)
                if not family:
                    raise core.QuoteError("请输入材质系列。")
                name = "%g%s" % (thickness, family)
                if name in self.library["materials"]:
                    raise core.QuoteError("该规格已存在，请选择后改价。")
                material = {"family": family, "thickness_mm": thickness,
                            "raw_length_mm": number(self.raw_length.Text, "原板长", 2440, 1),
                            "raw_width_mm": number(self.raw_width.Text, "原板宽", 1220, 1),
                            "density_kg_m3": number(self.density.Text, "密度", 0, 0),
                            "internal_price_per_m2": 0, "external_price_per_m2": 0,
                            "internal_edge_per_m": 0, "external_edge_per_m": 0}
                self.library["materials"][name] = material
                h["_save_library"](self.library, self.library_path)
                self.material_names.append(name)
                self.material.Items.Add(name)
                self.material.SelectedIndex = len(self.material_names) - 1
                self._load_selected(None, None)
                self.message.Text = "已新增 %s，价格仍为0。填写该厚度真实采购价后保存。" % name
            except Exception as error:
                self.library.clear()
                self.library.update(old)
                self.message.Text = "未新增：" + str(error)
                return False
            self._after_saved(added=True)
            return True

        def _after_saved(self, added=False):
            # Legacy standalone editor has no parent refresh callback.
            pass

        def _material_layout(self):
            layout = panel()
            entries = [("板材规格", self.material)]
            layout.Add(self.spec_identity, True)
            for title, control in [("原板长 mm", self.raw_length), ("原板宽 mm", self.raw_width), ("密度 kg/m³", self.density),
                                   ("内部未税 元/m²", self.internal_price), ("外部未税 元/m²", self.external_price),
                                   ("内部封边 元/m", self.internal_edge), ("外部封边 元/m", self.external_edge)]:
                control.Width = -1
                entries.append((title, control))
            layout.Add(field_form(entries), True)
            layout.AddSeparateRow(self.save_material_button, None)
            layout.Add(label("新增厚度规格：新规格价格为0，密度只是复制参考值，须自行核对。"), True)
            layout.Add(field_form([("材质系列", self.new_family), ("厚度 mm", self.new_thickness)]), True)
            layout.AddSeparateRow(self.add_spec_button, None)
            return scroll(layout)

        def _rate_layout(self):
            # Include parameters previously used by the engine but absent in UI.
            extras = [
                ("quote", "internal_board_labor_high", "内部多板件人工 元/件（超过阈值）"),
                ("quote", "labor_high_threshold", "多板件人工阈值（件数，正整数）"),
                ("quote", "pack_labor_internal", "内部包装人工 元/套"), ("quote", "pack_labor_external", "外部包装人工 元/套"),
                ("quote", "internal_independent_management", "内部独立部件管理费率"),
                ("quote", "external_independent_management", "外部独立部件管理费率"),
                ("packaging", "carton_area_factor", "纸箱展开面积系数"), ("packaging", "foam_fill_ratio", "泡沫体积比例"),
                ("packaging", "corner_internal_each", "内部护角 元/个（固定4个/套）"),
                ("packaging", "corner_external_each", "外部护角 元/个（固定4个/套）")]
            for scope, key, title in extras:
                self._config_box(scope, key, self.library.get(scope, {}).get(key, 0), title)
            layout = panel()
            layout.Add(label("比例按小数填写：15%填0.15。内部/外部是两套参考口径，不代表两次收费。"), True)
            entries = []
            for scope, key, title, control in self.config_fields:
                control.Width = -1
                suffix = "（比例）" if key in ("internal_management", "external_management", "internal_profit", "external_profit", "vat") else ""
                units = {"carton_internal_per_m2": " 元/m²", "carton_external_per_m2": " 元/m²", "carton_kg_per_m2": " kg/m²",
                         "foam_internal_per_m3": " 元/m³", "foam_external_per_m3": " 元/m³", "foam_density_kg_m3": " kg/m³"}
                entries.append((title + suffix + units.get(key, ""), control))
            layout.Add(field_form(entries), True)
            layout.AddSeparateRow(self.save_rates_button, None)
            return scroll(layout)

        def _save_selected(self, sender, event):
            old = copy.deepcopy(self.library)
            try:
                name = self._selected_name()
                material = dict(self.library["materials"][name])
                for key, control, minimum in [("raw_length_mm", self.raw_length, 1), ("raw_width_mm", self.raw_width, 1),
                                              ("density_kg_m3", self.density, 0), ("internal_price_per_m2", self.internal_price, 0),
                                              ("external_price_per_m2", self.external_price, 0), ("internal_edge_per_m", self.internal_edge, 0),
                                              ("external_edge_per_m", self.external_edge, 0)]:
                    if not str(control.Text).strip():
                        raise core.QuoteError("输入不能为空：%s" % key)
                    material[key] = number(control.Text, key, 0, minimum)
                self.library["materials"][name] = material
                h["_save_library"](self.library, self.library_path)
                self.message.Text = "已保存 %s；返回主窗口后重新核算。" % name
            except Exception as error:
                self.library.clear()
                self.library.update(old)
                self.message.Text = "未保存：" + str(error)
                return False
            self._after_saved()
            return True

        def _save_rates(self, sender, event):
            candidate = copy.deepcopy(self.library)
            try:
                for scope, key, title, control in self.config_fields:
                    if not str(control.Text).strip():
                        raise core.QuoteError("%s 不能为空。" % title)
                    value = number(control.Text, title, 0, 0)
                    if key == "labor_high_threshold":
                        value = core.positive_integer(value, title)
                    if ("management" in key or "profit" in key or key in ("vat", "foam_fill_ratio")) and value >= 1:
                        raise core.QuoteError("%s 请填小于1的小数，例如0.15。" % title)
                    candidate[scope][key] = value
                q = candidate["quote"]
                for side in ("internal", "external"):
                    if q[side + "_management"] + q[side + "_profit"] >= 1:
                        raise core.QuoteError("管理费率与利润率合计必须小于100%。")
                h["_save_library"](candidate, self.library_path)
                self.library.clear()
                self.library.update(candidate)
                self.message.Text = "工厂、包装、开料参数已保存。请返回并重新核算。"
            except Exception as error:
                self.message.Text = "未保存：" + str(error)
                return False
            self._after_saved()
            return True

    class InlinePriceEditor(F.Panel):
        """Actual Panel, not a hidden/reparented dialog. All edits stay in the tab."""
        _config_box = base_price._config_box
        _selected_name = base_price._selected_name
        _material_layout = PriceDialog._material_layout
        _rate_layout = PriceDialog._rate_layout

        def __init__(self, owner, row=None, rates=False):
            super().__init__()
            self.owner = owner
            self.before_issue_keys = owner.issue_keys()
            self.message = label("在本页修改并保存；保存自动复查，确认解决的问题会移除。采购价单位为未税人民币。")
            self._ready, self._allow_load, self._reject_load = False, False, False
            self.inline_save_button = owner._page_button("保存并重新检查", self.save_active)
            base_price._initialize_editor(self, owner.library, owner.library_path)
            self.close_button.Text = "取消 / 收起"
            name = row.get("resolved_material", row.get("material", "")) if row else None
            if name in self.material_names:
                self.material.SelectedIndex = self.material_names.index(name)
            if row:
                family = self.library["materials"].get(name, {}).get("family")
                if family:
                    self.new_family.Text = family
                if row.get("thickness_mm"):
                    self.new_thickness.Text = format(float(row["thickness_mm"]), ".10g")
            self.price_tabs.SelectedIndex = 1 if rates else 0
            self._ready = True
            self.initial_inputs = self.input_stamp()

        def input_stamp(self):
            controls = [self.raw_length, self.raw_width, self.density, self.internal_price,
                        self.external_price, self.internal_edge, self.external_edge, self.new_family, self.new_thickness]
            controls += [control for scope, key, title, control in self.config_fields]
            return tuple(str(control.Text) for control in controls)

        def dirty(self):
            return self._ready and self.input_stamp() != self.initial_inputs

        def _load_selected(self, sender, event):
            if self._reject_load:
                return
            if self._ready and not self._allow_load and self.dirty():
                self._reject_load = True
                try:
                    self.material.SelectedIndex = self._loaded_index
                finally:
                    self._reject_load = False
                self.message.Text = "有未保存输入；请先保存，或取消后重新选择规格。输入仍保留。"
                return
            try:
                material = self.library["materials"][self._selected_name()]
                self.spec_identity.Text = "材质系列：%s；名义厚度：%s mm（各厚度独立维护价格）" % (material.get("family", self._selected_name()), material.get("thickness_mm", "未定义"))
                self.new_family.Text = str(material.get("family", self._selected_name()))
                for key, control, default in [("raw_length_mm", self.raw_length, 2440), ("raw_width_mm", self.raw_width, 1220),
                                              ("density_kg_m3", self.density, 0), ("internal_price_per_m2", self.internal_price, 0),
                                              ("external_price_per_m2", self.external_price, 0), ("internal_edge_per_m", self.internal_edge, 0),
                                              ("external_edge_per_m", self.external_edge, 0)]:
                    control.Text = str(material.get(key, default))
                self._loaded_index = int(self.material.SelectedIndex)
                if self._ready:
                    self.initial_inputs = self.input_stamp()
            except Exception as error:
                self.message.Text = "未加载：" + str(error)

        def _add_spec(self, sender, event):
            current = self.input_stamp()
            if current[:7] != self.initial_inputs[:7] or current[9:] != self.initial_inputs[9:]:
                self.message.Text = "当前价格或工厂参数有未保存修改；请先点保存。新增规格输入会保留。"
                return False
            self._allow_load = True
            try:
                return PriceDialog._add_spec(self, sender, event)
            finally:
                self._allow_load = False

        def _after_saved(self, added=False):
            current = self.input_stamp()
            pending_spec = not added and current[7:9] != self.initial_inputs[7:9]
            self.initial_inputs = current if not pending_spec else current[:7] + self.initial_inputs[7:9] + current[9:]
            self.owner.prices_saved(self, close=not added and not pending_spec)
            if pending_spec:
                self.message.Text = "当前价格/参数已保存；新增规格输入仍保留，请点击新增规格。"

        def _save_selected(self, sender, event):
            return self.save_active(sender, event, target=0)

        def _save_rates(self, sender, event):
            return self.save_active(sender, event, target=1)

        def save_active(self, sender, event, target=None):
            # Two tabs share one staged editor. Commit every changed cost group
            # together; closing after saving just one tab would lose the other.
            current = self.input_stamp()
            material_changed = current[:7] != self.initial_inputs[:7]
            rates_changed = current[9:] != self.initial_inputs[9:]
            if not material_changed and not rates_changed and current[7:9] != self.initial_inputs[7:9]:
                return self._add_spec(sender, event)
            active = int(self.price_tabs.SelectedIndex) if target is None else target
            save_material = material_changed or (not rates_changed and active == 0)
            save_rates = rates_changed or (not material_changed and active == 1)
            candidate = copy.deepcopy(self.library)
            try:
                if save_material:
                    name = self._selected_name()
                    material = dict(candidate["materials"][name])
                    for key, control, minimum in [("raw_length_mm", self.raw_length, 1), ("raw_width_mm", self.raw_width, 1),
                                                  ("density_kg_m3", self.density, 0), ("internal_price_per_m2", self.internal_price, 0),
                                                  ("external_price_per_m2", self.external_price, 0), ("internal_edge_per_m", self.internal_edge, 0),
                                                  ("external_edge_per_m", self.external_edge, 0)]:
                        if not str(control.Text).strip():
                            raise core.QuoteError("输入不能为空：%s" % key)
                        parsed = number(control.Text, key, 0, minimum)
                        if parsed != material.get(key):
                            material.setdefault('manual_fields', [])
                            if key not in material['manual_fields']:material['manual_fields'].append(key)
                        material[key] = parsed
                    candidate["materials"][name] = material
                if save_rates:
                    for scope, key, title, control in self.config_fields:
                        if not str(control.Text).strip():
                            raise core.QuoteError("%s 不能为空。" % title)
                        value = number(control.Text, title, 0, 0)
                        if key == "labor_high_threshold":
                            value = core.positive_integer(value, title)
                        if ("management" in key or "profit" in key or key in ("vat", "foam_fill_ratio")) and value >= 1:
                            raise core.QuoteError("%s 请填小于1的小数，例如0.15。" % title)
                        if scope == 'packaging' and value != candidate[scope].get(key):
                            candidate[scope].setdefault('manual_fields', [])
                            if key not in candidate[scope]['manual_fields']:candidate[scope]['manual_fields'].append(key)
                        candidate[scope][key] = value
                    for side in ("internal", "external"):
                        q = candidate["quote"]
                        if q[side + "_management"] + q[side + "_profit"] >= 1:
                            raise core.QuoteError("管理费率与利润率合计必须小于100%。")
                h["_save_library"](candidate, self.library_path)
            except Exception as error:
                self.message.Text = "未保存：" + str(error)
                return False
            self.library.clear()
            self.library.update(candidate)
            self._after_saved()
            return True

        def _close(self, sender, event):
            self.owner.close_inline(self)

    class InlineActionEditor(F.Panel):
        def __init__(self, owner, title, message, callback):
            super().__init__()
            self.owner, self.callback = owner, callback
            self.before_issue_keys = owner.issue_keys()
            self.message = label(message)
            self.save_button = owner._page_button(title, self.on_save)
            self.cancel_button = owner._page_button("取消 / 收起", lambda s, e: owner.close_inline(self))
            content = panel()
            content.Add(self.message, True, True)
            content.AddSeparateRow(self.save_button, self.cancel_button, None)
            self.Content = content

        def dirty(self):
            return False

        def on_save(self, sender, event):
            try:
                self.callback()
                self.owner.finish_inline_save(self)
            except Exception as error:
                self.message.Text = "未完成：" + str(error)

    class InlinePackageEditor(F.Panel):
        def __init__(self, owner):
            super().__init__()
            self.owner = owner
            self.before_issue_keys = owner.issue_keys()
            self.inputs = [h["_textbox"](c.Text) for c in owner.shipping_fields]
            if not owner.manual_package.Checked and owner.selection_ids:
                try:
                    dimensions = h["_last_packing_or_rough"](owner.selection_ids)
                    for key, control in zip(("length_mm", "width_mm", "height_mm"), self.inputs):
                        control.Text = format(float(dimensions[key]), ".10g")
                except Exception:
                    pass
            self.message = label("运输外尺寸仅是本次核算输入；填写尺寸不会修复支撑不足或自动复制实体。相关风险未消除时仍会保留。")
            self.save_button = owner._page_button("保存运输尺寸并重新检查", self.on_save)
            self.cancel_button = owner._page_button("取消 / 收起", lambda s, e: owner.close_inline(self))
            content = panel()
            content.Add(self.message, True)
            content.Add(field_form(list(zip(("运输长 mm", "运输宽 mm", "运输高 mm"), self.inputs))), True)
            content.AddSeparateRow(self.save_button, self.cancel_button, None)
            content.AddSpace(True, True)
            self.Content = content
            self.initial_inputs = tuple(str(c.Text) for c in self.inputs)

        def dirty(self):
            return tuple(str(c.Text) for c in self.inputs) != self.initial_inputs

        def on_save(self, sender, event):
            try:
                values = [number(c.Text, "运输尺寸", 0, .001) for c in self.inputs]
                for value, control in zip(values, self.owner.shipping_fields):
                    control.Text = str(value)
                self.owner.manual_package.Checked = True
                self.owner._refresh_preview()
                self.owner.finish_inline_save(self)
            except Exception as error:
                self.message.Text = "未保存：" + str(error)

    class QuoteDialog(base_quote):
        def __init__(self, library, library_path):
            # Use the existing host initialization/event wiring, with overridden
            # page builders; all source/packing entry points remain unchanged.
            self.rows, self.filtered, self.issues, self.issue_groups = [], [], [], []
            self.last_result, self.result_stamp, self.stale = None, None, True
            self._closing = False
            self.editor_hosts, self.editor_splitters, self.active_editors = {}, {}, {}
            self.closed_inline_editors = []
            self.action_buttons = []
            self.bom_grid = grid([("编号", 170), ("分类", 78), ("尺寸 mm", 150), ("数量", 50), ("材料", 110), ("状态 / 纠错提示", 280)])
            self.issue_grid = grid([("状态", 70), ("问题", 370), ("件数", 55), ("处理方式", 170)])
            self.cost_grid = grid([("费用分项（元/套）", 165), ("内部金额", 110), ("占内部含税总价", 135), ("外部金额", 110), ("占外部含税总价", 135), ("修改入口", 120)])
            self.nest_grid = grid([("材料 / 厚度 / 花色 / 木纹", 310), ("批量张数", 90), ("原板利用率", 110), ("每套内部板费", 130), ("每套外部板费", 130)])
            self.filter = h["_textbox"]("")
            self.filter.PlaceholderText = "搜索编号、材料、分类或错误"
            self.bom_info = label("双击行，在本页下方编辑并保存；Ctrl/Shift多选可批量修改。无需打开新窗口。")
            self.result_banner = label("尚未核算。请先选择完整产品，并在问题页处理错误。")
            self.internal_total = label("内部含税总价 —", True)
            self.external_total = label("外部含税参考 —", True)
            self.result_meta = label("金额按每套显示；内部、外部是独立口径。")
            self.result_detail = label("")
            self.problem_info = label("双击问题，在本页下方修改并保存；自动复查，已解决的问题不再显示。")
            self.manual_package = F.CheckBox()
            self.manual_package.Text = "使用手填运输外尺寸（mm）"
            self.shipping_fields = [h["_textbox"]("0") for _ in range(3)]
            super().__init__(library, library_path)
            self.Title = "家具核价工作台 · " + h["PLUGIN_VERSION"]
            self.ClientSize = D.Size(1100, 780)
            self.MinimumSize = D.Size(760, 560)
            self.BackgroundColor = D.Colors.White
            self.tabs.Pages[0].Text = "开始 / 运输尺寸"
            self.tabs.Pages[1].Text = "BOM 可编辑"
            self.tabs.Pages[2].Text = "总价与成本明细"
            self.tabs.Pages[3].Text = "问题与修复"
            self._add_page("使用说明", self._instructions_layout())
            # Native WPF WrapPanel reflows action buttons using actual width,
            # without remounting controls or depending on screen coordinates.
            self.filter.TextChanged += lambda s, e: self.filter_rows()
            self.bom_grid.CellDoubleClick += self._on_bom_double_click
            self.cost_grid.CellDoubleClick += self.edit_cost
            self.issue_grid.CellDoubleClick += self._on_issue_double_click
            self.batch_size.TextChanged += lambda s, e: self.invalidate("批量已改变，请重新核算")
            self.product_code.TextChanged += lambda s, e: self.invalidate("产品编码已改变，请重新核算")
            self.manual_package.CheckedChanged += lambda s, e: self.invalidate("运输尺寸设置已改变")
            for control in self.shipping_fields:
                control.TextChanged += lambda s, e: self.invalidate("运输尺寸已改变，请重新核算")
            self.resize_timer = F.UITimer()
            self.resize_timer.Interval = 1.5
            self.resize_timer.Elapsed += self.check_stale
            self.Shown += self._start_monitor
            self.Closing += self._stop_monitor
            self.Closed += self._stop_monitor

        def _start_monitor(self, sender, event):
            if not self._closing and not self.IsDisposed:
                self.resize_timer.Start()

        def _on_bom_double_click(self, sender, event):
            if self._closing or self.IsDisposed:
                return
            try:
                self.edit_bom()
            except Exception as error:
                self._show_error(error)

        def _on_issue_double_click(self, sender, event):
            if self._closing or self.IsDisposed:
                return
            try:
                self.resolve_issue(False)
            except Exception as error:
                self._show_error(error)

        def _stop_monitor(self, sender, event):
            # Stop before Eto releases native controls. A queued timer tick may
            # still arrive, so every callback also checks the closing flag.
            self._closing = True
            self.resize_timer.Stop()

        def _page_button(self, title, handler):
            button = h["_button"](title)
            def guarded(sender, event):
                if self._closing or self.IsDisposed:
                    return
                try:
                    handler(sender, event)
                except Exception as error:
                    self._show_error(error)
            button.Click += guarded
            return button

        def actions(self, specs):
            from System.Windows.Controls import WrapPanel
            from System.Windows import Thickness
            native = WrapPanel()
            for title, handler in specs:
                button = self._page_button(title, handler)
                button.Handler.Control.Margin = Thickness(0, 0, 8, 6)
                native.Children.Add(button.Handler.Control)
                self.action_buttons.append(button)
            return F.NativeControlHost(native)

        def _start_layout(self):
            layout = panel()
            layout.Add(label("选完整产品 → 检查/编辑 BOM 与价格 → 核算 → 查看总价与占比。组合保持不变，源模型不会被包装拆开。"), True)
            layout.Add(self.actions([("重新选择产品", self._on_capture), ("纯板自动核算", self.auto_quote), ("识别整柜与配五金", self.smart_open), ("仅补默认 / 命名", self._on_name),
                                     ("检查问题", self.on_check), ("材料价格与参数", self._on_prices)]), True)
            entries = [("产品编码", self.product_code), ("生产批量（套）", self.batch_size),
                                   ("默认每套数量", self.default_qty), ("默认板材", self.material),
                                   ("默认封边", self.edge_rule), ("默认木纹", self.grain)]
            for title, control in entries:
                control.Width = -1
            layout.Add(field_form(entries), True)
            layout.Add(self.allow_rotate, True)
            layout.Add(self.overwrite_defaults, True)
            layout.Add(self.actions([("批量补齐/覆盖默认属性", self._on_apply), ("仅包装模拟", self._on_pack)]), True)
            layout.Add(self.manual_package, True)
            layout.Add(field_form(list(zip(("运输长 mm", "运输宽 mm", "运输高 mm"), self.shipping_fields))), True)
            layout.Add(label("未手填时：优先读取本产品未过期的包装运输尺寸；否则快速核价只用包围盒粗估。精确核价重新运行包装，不采用手填尺寸。"), True)
            layout.Add(self.actions([("快速预核价", self._on_quick_quote), ("包装后精确核价", self._on_exact_quote)]), True)
            return scroll(layout)

        def _bom_layout(self):
            layout = panel()
            layout.Add(self.bom_info, True)
            layout.Add(self.actions([("刷新BOM", self._on_preview), ("编辑选中/批量", lambda s, e: self.edit_bom()),
                                     ("修改该板材价格", self.price_for_bom), ("排除所选行（不删模型）", lambda s, e: self.exclude_rows(self.selected_rows())),
                                     ("修复唯一编号", self._on_name), ("导出BOM CSV", self.export_bom)]), True)
            layout.Add(self.filter, True)
            layout.Add(self.embedded_list(self.bom_grid, 1), True, True)
            return layout

        def _result_layout(self):
            layout = panel()
            layout.Add(self.result_banner, True)
            totals = F.TableLayout()
            totals.Spacing = D.Size(24, 8)
            cells = Array[F.TableCell]([F.TableCell(self.internal_total, True), F.TableCell(self.external_total, True)])
            totals.Rows.Add(F.TableRow(cells))
            layout.Add(totals, True)
            layout.Add(self.result_meta, True)
            layout.Add(self.result_detail, True)
            layout.Add(self.actions([("纯板重新核算", self.auto_quote), ("重新快速核算", self._on_quick_quote), ("包装后重新核算", self._on_exact_quote),
                                     ("修改选中费用", self.edit_cost), ("查看/处理问题", self.on_check), ("导出结果 CSV", self.export_result)]), True)
            self.result_tabs = F.TabControl()
            for title, control in [("费用与占比", self.cost_grid), ("分厚度开料", self.nest_grid), ("完整文字记录", self.output)]:
                page = F.TabPage()
                page.Text, page.Content = title, control
                self.result_tabs.Pages.Add(page)
            layout.Add(self.result_tabs, True, True)
            return layout

        def _help_layout(self):
            layout = panel()
            layout.Add(self.problem_info, True)
            layout.Add(self.actions([("重新检查", self.on_check), ("处理所选问题", lambda s, e: self.resolve_issue(False)),
                                     ("批量处理", lambda s, e: self.resolve_issue(True)),
                                     ("忽略 / 恢复所选",lambda s,e:self.toggle_ignore()),("待办 / 已忽略",lambda s,e:self.toggle_ignore(True)),
                                     ("重新选择产品", self._on_capture), ("重新快速核算", self._on_quick_quote)]), True)
            layout.Add(self.embedded_list(self.issue_grid, 3), True, True)
            return layout

        def embedded_list(self, control, page):
            host = F.Panel()
            host.Visible = False
            splitter = F.Splitter()
            splitter.Orientation = F.Orientation.Vertical
            splitter.FixedPanel = Enum.Parse(F.SplitterFixedPanel, "None")
            splitter.Panel1, splitter.Panel2 = control, None
            splitter.Panel1MinimumSize, splitter.Panel2MinimumSize = 80, 0
            self.editor_hosts[page], self.editor_splitters[page] = host, splitter
            return splitter

        def issue_keys(self):
            return set((i["kind"], i["message"], i["object_id"], i["material"]) for i in self.issues)

        def can_open_inline(self, page):
            editor = self.active_editors.get(page)
            if editor is not None and editor.dirty():
                editor.message.Text = "有未保存输入。请先保存，或点击取消后再编辑其它内容；当前输入仍保留。"
                self.tabs.SelectedIndex = page
                return False
            return True

        def show_inline(self, editor, page, title):
            old = self.active_editors.get(page)
            if old is not None:
                self.close_inline(old, cancelled=False)
            host = self.editor_hosts[page]
            content = panel()
            content.Padding = D.Padding(4)
            content.Add(label(title), True)
            if page==3 and hasattr(self,'issue_shortcuts'):
                content.Add(self.issue_shortcuts(),True)
            content.Add(editor, True, True)
            editor.page = page
            host.Content, host.Visible = content, True
            self.editor_splitters[page].Panel2 = host
            self.editor_splitters[page].Panel2MinimumSize = 150
            self.active_editors[page] = editor
            self.editor_splitters[page].RelativePosition = .43
            self.tabs.SelectedIndex = page
            self._set_status("在当前页下方编辑；保存后自动检查。中间分隔条可拖动。")

        def close_inline(self, editor, cancelled=True):
            page = getattr(editor, "page", None)
            if self.active_editors.get(page) is not editor:
                return
            self.editor_hosts[page].Content = None
            self.editor_hosts[page].Visible = False
            self.editor_splitters[page].Panel2MinimumSize = 0
            self.editor_splitters[page].Panel2 = None
            del self.active_editors[page]
            # Do not dispose controls while WPF Loaded/resize callbacks may be queued.
            self.closed_inline_editors.append(editor)
            if cancelled:
                self._set_status("未保存输入已取消；已保存的更改保留。")

        def finish_inline_save(self, editor, close=True):
            resolved = len(editor.before_issue_keys - self.issue_keys())
            message = "已保存并重新检查：解决%d项，剩余%d项（%d类）；只保留仍未解决的问题。" % (resolved, len(self.issues), len(self.issue_groups))
            if close:
                self.close_inline(editor, cancelled=False)
            else:
                editor.before_issue_keys = self.issue_keys()
                editor.message.Text = message + " 新规格价格仍为0，请填写后再次保存。"
            self._set_status(message)

        def prices_saved(self, editor, close=True):
            self.invalidate("价格参数已修改，请重新核算")
            previous = self.material_names[int(self.material.SelectedIndex)] if self.material.SelectedIndex >= 0 else None
            self.material_names = sorted(self.library["materials"])
            self.material.Items.Clear()
            for item in self.material_names:
                self.material.Items.Add(item)
            self.material.SelectedIndex = self.material_names.index(previous) if previous in self.material_names else 0
            try:
                self._refresh_preview()
                self.finish_inline_save(editor, close)
            except Exception as error:
                editor.message.Text = "已保存，但重新检查失败：" + str(error)

        def _instructions_layout(self):
            layout = panel()
            self.help_output.Text = ("1. 先选完整产品，不要把单个新建板子当成整套。点击命名/补齐默认，再检查问题。\n\n"
                "2. BOM表格支持搜索、Ctrl/Shift多选；双击后在当前页下方编辑，不弹出窗口。批量只改勾选字段。可改编号、分类、材料、数量、花色、封边、木纹、尺寸覆盖、附加工艺费用、独立部件费用和重量。保存不拆组，可用Rhino撤销。\n\n"
                "3. 圆棒不是板材：改为ROD，输入每根费用和重量，再勾选已核对。钢架/五金同理。不按板件人工计费，工艺费填附加费用。\n\n"
                "4. 双击问题，在本页下方改BOM、对应价格或工厂/包材参数。保存自动复查，已解决项消失，未解决项保留。缺厚度时先新增规格，再填独立采购价。单价元/m²、封边元/m；整板成本含余料，不能重复加损耗。\n\n"
                "5. 快速核价可手填运输外尺寸；未手填且无有效包装记录时用包围盒粗估。精确核价重新包装并读取shipping_mm。Group不会拆，Block需由你在副本中处理。数量大于1不会自动复制包装几何，运输结果仍须核对。\n\n"
                "6. 结果费用表：每套金额，占比=该项金额÷同口径每套含税总价。所有未四舍五入明细加总等于含税总价，含管理、利润、独立管理和税；显示占比因舍入可能差0.1%。批量总价另外显示。\n\n"
                "7. 修改BOM/价格/批量/模型后旧结果会标记已过期；导出会检查是否过期。缺价格可展示不完整草稿，但不会显示成正式报价。\n\n"
                "8. 板件重量使用闭合实体体积×密度；手动重量覆盖不改变模型。包材重量按面积/体积估算。非闭合体采用包络体积并明确提醒。\n\n"
                "9. 开料是多候选矩形直切排版，考虑分厚度、花色、木纹、锯缝、留边；不是工厂最优解，也没有曲线套料、生产锯切顺序和余料库存。包装也是模拟；支撑不足须工厂加衬垫或调整方案。\n\n"
                "10. 价格保存会生成同目录.bak备份；保存失败不污染当前参数。软件参数和税率为可配置估算值，不是市场报价或税务建议。")
            layout.Add(self.help_output, True, True)
            return layout

        def _live_selection(self):
            # Do not silently drop deleted model pieces.
            return list(self.selection_ids)

        def _refresh_preview(self):
            self.rows, self.issues = [], []
            reserved = h["_reserved_board_ids"](self.selection_ids)
            seen = set()
            for object_id in self.selection_ids:
                obj = sc.doc.Objects.FindId(object_id)
                if obj is None:
                    self.add_issue("删除/替换", "捕捉的对象已不存在，请重新选择完整产品", "capture", str(object_id), True)
                    continue
                if isinstance(obj, Rhino.DocObjects.InstanceObject):
                    self.add_issue("Block", "Block未参与逐件核价；请在副本中转换或选择真实部件", "capture", str(object_id), True)
                    continue
                row = read_row(obj)
                row["state"] = []
                self.rows.append(row)
                def issue(kind, message, action="bom", block=False, material=""):
                    row["state"].append(message)
                    self.add_issue(kind, message, action, row["object_id"], block, material)
                if isinstance(obj.Geometry, Rhino.Geometry.Curve):
                    issue("参考曲线", "曲线不能作为实体板件核价；确认是参考线后从本次范围排除，不删除模型", "exclude", True)
                    continue
                if not row["part_id"] or row["part_id"] != row["rhino_name"] or row["part_id"] in seen or row["part_id"] in reserved:
                    issue("名称", "编号空白、重复或与Rhino名称不一致", "name", True)
                seen.add(row["part_id"])
                if row["geometry_error"]:
                    issue("几何/尺寸", row["geometry_error"], "bom", True)
                try:
                    qty = core.positive_integer(row["quantity"], "数量")
                    if qty > 1:
                        issue("包装数量", "数量大于1；包装只使用模型中的实体，需核对运输尺寸", "package")
                    for field in ("extra_internal", "extra_external", "independent_internal", "independent_external", "weight_kg"):
                        number(row[field], field, 0, 0)
                except Exception as error:
                    issue("数量/费用", str(error), "bom", True)
                if row["role"] not in roles:
                    issue("分类", "未知部件分类，请明确分类", "bom", True)
                if row["role"] == "BOARD":
                    if row["round_rod"] and row["length_mm"] > row["width_mm"] * 5 and abs(row["width_mm"] - row["thickness_mm"]) < .5:
                        issue("圆棒误分类", "圆柱细杆被作为板材；请改ROD并填费用/重量", "bom", True)
                    try:
                        spec = core.resolve_material_spec(self.library, row["material"], row["thickness_mm"])
                        row["resolved_material"] = spec["name"]
                        if spec["name"] != row["material"]:
                            issue("厚度映射", "按实际厚度匹配 %s，请确认材料" % spec["name"], "bom")
                        for key in ("internal_price_per_m2", "external_price_per_m2"):
                            if number(spec["material"].get(key, 0), key, 0) <= 0 and key not in spec['material'].get('confirmed_zero_prices',[]):
                                issue("采购价", "%s %s为0，报价不完整" % (spec["name"], "内部价" if key.startswith("internal") else "外部价"), "prices", False, spec["name"])
                        edge_geometry=core.edgepricing.geometry(row,spec['material'],self.library)
                        if row['edge_rule']!='无' and edge_geometry.get('width_mm') is not None and edge_geometry['width_mm']+.001<row['thickness_mm']:
                            raise core.QuoteError('实际封边条宽度小于板厚，请在问题页选择兼容规格')
                        core.cut_dimensions(row["length_mm"], row["width_mm"], row["edge_rule"],
                            0.5 if self.library.get('settings',{}).get('template_cut090') else edge_geometry.get('thickness_mm'),row.get('dimension_basis') if row.get('dimension_basis') in ('FINISHED','CORE') else 'LEGACY')
                        if row['edge_rule']!='无':
                            pricing=core.edgepricing.resolve(row,spec['material'],self.library)
                            if pricing['missing']:issue('封边价','%s 封边价未填写/未确认；可在本页下拉借用其它封边价%s'%(spec['name'],'：'+pricing['error'] if pricing['error'] else ''),'prices',False,spec['name'])
                        if number(spec["material"].get("density_kg_m3", 0), "密度", 0) <= 0 and not row["weight_override"]:
                            issue("密度", "%s 密度为0，重量不完整" % spec["name"], "prices", False, spec["name"])
                    except Exception as error:
                        issue("材料规格/尺寸", str(error), "prices", True, row["material"])
                    if not getattr(obj.Geometry, "IsSolid", False) and not row["weight_override"]:
                        issue("重量估算", "非闭合实体：重量按包络估算，可手填净重", "bom")
                    if row["dimension_override"]:
                        issue("尺寸覆盖", "使用手动核价尺寸；包装仍读取实际模型", "bom")
                elif not row["cost_confirmed"]:
                    issue("非板件费用", "请填写每件费用与重量，勾选已核对", "bom", True)
            p = self.library.get("packaging", {})
            for key, title, needed in [('corner_internal_each','内部护角价',p.get('corner_count',4)>0),('corner_external_each','外部护角价',p.get('corner_count',4)>0),("carton_internal_per_m2" , "内部纸箱价", (p.get("carton_area_factor", 1.08) > 0 or p.get('carton_mode080',h['policy'].BOX[0])!=h['policy'].BOX[0])),
                                       ("carton_external_per_m2", "外部纸箱价", (p.get("carton_area_factor", 1.08) > 0 or p.get('carton_mode080',h['policy'].BOX[0])!=h['policy'].BOX[0])),
                                       ("foam_internal_per_m3", "内部泡沫价", p.get("foam_m3_090",p.get("foam_fill_ratio", .03)) > 0),
                                       ("foam_external_per_m3", "外部泡沫价", p.get("foam_m3_090",p.get("foam_fill_ratio", .03)) > 0),
                                       ("carton_kg_per_m2", "纸箱单位重量", (p.get("carton_area_factor", 1.08) > 0 or p.get('carton_mode080',h['policy'].BOX[0])!=h['policy'].BOX[0])),
                                       ("foam_density_kg_m3", "泡沫密度", p.get("foam_m3_090",p.get("foam_fill_ratio", .03)) > 0)]:
                if needed and number(p.get(key, 0), title, 0) <= 0:
                    self.add_issue("包材参数", title + "为0，价格或重量不完整", "rates", "", False)
            if self.rows and self.manual_package.Checked:
                for i,c in enumerate(self.shipping_fields):
                    try:core._number(str(c.Text),'运输外尺寸'+('长宽高'[i]),.001)
                    except (ValueError,core.QuoteError):self.add_issue('运输尺寸','请填写运输外尺寸'+('长宽高'[i])+'，单位 mm，必须大于零','package','',True,str(i))
            # Rechecking must not make unresolved packing risks disappear.
            raw = sc.doc.Strings.GetValue(h["LAST_PACKAGE_KEY"])
            if raw:
                try:
                    stored = json.loads(raw)
                    if set(stored.get("source_object_ids", [])) == set(str(i) for i in self.selection_ids):
                        if stored.get("source_fingerprint") == h["_source_fingerprint"](self.selection_ids):
                            for warning in stored.get("warnings", []):
                                self.add_issue("包装复核", warning, "package", "")
                        else:
                            self.add_issue("包装待更新", "BOM或模型已变化；原包装记录已过期，需要重新包装并复核运输尺寸", "package", "")
                except (ValueError, TypeError):
                    self.add_issue("包装记录", "包装记录无效，需要重新包装并确认运输尺寸", "package", "")
            if self.last_result:
                if not self.stale and self.stamp() == self.result_stamp:
                    for issue in self.last_result.get("issues", []):
                        if issue["kind"] in ("利用率复核", "开料超尺寸"):
                            self.add_issue(issue["kind"], issue["message"], issue["action"], issue["object_id"], issue["blocking"], issue["material"])
                else:
                    self.add_issue("报价待更新", "BOM或价格已变化，请重新核算确认总价与开料结果", "quote", "")
            self.selection_label.Text = "本次产品：%d 个捕捉对象 · %d 个有效独立部件 · %d 项待处理" % (len(self.selection_ids), len(self.rows), len(self.issues))
            self.filter_rows()
            self.display_issues()
            if self.last_result:
                self.check_stale(None, None)

        def add_issue(self, kind, message, action, object_id, block=False, material=""):
            issue = {"kind": kind, "message": message, "action": action, "object_id": object_id,
                     "blocking": block, "material": material}
            if issue not in self.issues:
                self.issues.append(issue)

        def filter_rows(self):
            search = str(self.filter.Text).strip().lower()
            self.filtered = [row for row in self.rows if not search or search in (row["part_id"] + row["material"] + row["role"] + " ".join(row["state"])).lower()]
            data(self.bom_grid, [(row["part_id"] or "待命名", row["role"], "%g × %g × %g" % (row["length_mm"], row["width_mm"], row["thickness_mm"]),
                                  row["quantity"], row.get("resolved_material", row["material"]), "；".join(row["state"]) or "通过") for row in self.filtered])

        def display_issues(self):
            groups = {}
            for issue in self.issues:
                key = (issue["kind"], issue["message"], issue["action"], issue["material"])
                groups.setdefault(key, []).append(issue)
            self.issue_groups = list(groups.values())
            names = {"smart":"整柜识别","bom": "编辑BOM", "prices": "对应材料价格/规格", "rates": "工厂/包材参数", "name": "修复唯一编号", "capture": "重新选择", "package": "编辑运输尺寸", "exclude": "排除本次范围（不删模型）", "quote": "重新核算", "process": "编辑工序 / 人工", "book": "价格底表"}
            data(self.issue_grid, [("阻止核价" if items[0]["blocking"] else "待确认", items[0]["message"],
                                    len(set(i["object_id"] for i in items)) if items[0]["object_id"] else "全局", names[items[0]["action"]]) for items in self.issue_groups])
            self.problem_info.Text = ("尚未捕捉有效产品；请先从当前Rhino模型重新选择产品。" if not self.rows and not self.issues else "没有未解决问题。可以重新核算。" if not self.issues else
                                     "%d 项未解决问题（合并 %d 类）；%d 项阻止核价。双击在本页修改，保存自动移除已解决项。" % (len(self.issues), len(self.issue_groups), sum(i["blocking"] for i in self.issues)))

        def on_check(self, sender, event):
            try:
                self._refresh_preview()
                self.tabs.SelectedIndex = 3
            except Exception as error:
                self._show_error(error)

        def selected_rows(self):
            return [self.filtered[int(i)] for i in self.bom_grid.SelectedRows if 0 <= int(i) < len(self.filtered)]

        def exclude_rows(self, rows, confirm=True):
            if not rows:
                self._set_status("请先在BOM表格选择要排除的参考对象。")
                return 0
            excluded = set(row["object_id"] for row in rows)
            for row in rows:
                obj = sc.doc.Objects.FindId(Guid(row["object_id"]))
                if obj is None:
                    raise core.QuoteError("对象已被删除或替换，请重新选择产品。")
                if obj.Attributes.GetGroupList():
                    raise core.QuoteError("该对象属于组合，不能只排除组合成员。请重新选择正确的完整产品范围；本操作不会拆组。")
            remaining = [item for item in self.selection_ids if str(item) not in excluded]
            if not remaining:
                raise core.QuoteError("不能排除全部对象，请重新选择完整产品。")
            if confirm and F.MessageBox.Show(self, "确认从本次核价范围排除%d个对象？\n不会删除、修改或取消选择Rhino中的原对象。重新选择产品时可再次纳入。" % len(excluded),
                                             "调整核价范围", F.MessageBoxButtons.YesNo, F.MessageBoxType.Question) != F.DialogResult.Yes:
                return 0
            self.selection_ids = remaining
            self.invalidate("核价范围已调整，请重新核算")
            self._refresh_preview()
            self._set_status("已从本次核价范围排除%d个对象；原模型未删除或修改。" % len(excluded))
            return len(excluded)

        def edit_bom(self, rows=None, page=1):
            rows = rows if rows is not None else self.selected_rows()
            if not rows:
                self._set_status("请先在BOM表格选择部件；Ctrl/Shift可多选。")
                return
            if not self.can_open_inline(page):
                return
            editor = BOMEditor(self, rows)
            self.show_inline(editor, page, "BOM修改 · %d个部件（只在当前页编辑）" % len(rows))
            return editor

        def open_prices(self, row=None, rates=False, page=None):
            page = page if page in (1, 3) else (1 if self.tabs.SelectedIndex == 1 else 3)
            if not self.can_open_inline(page):
                return
            editor = InlinePriceEditor(self, row, rates)
            self.show_inline(editor, page, "工厂 / 包材参数（当前页保存）" if rates else "板材规格 / 价格（当前页保存）")
            return editor

        def _on_prices(self, sender, event):
            self.open_prices()

        def price_for_bom(self, sender, event):
            rows = self.selected_rows()
            if rows:
                self.open_prices(rows[0])
            else:
                self._set_status("先在BOM选中需要改价的部件。")

        def resolve_issue(self, all_same):
            index = int(self.issue_grid.SelectedRow)
            if index < 0 or index >= len(self.issue_groups):
                self._set_status("请先选择一条问题。")
                return
            issues = self.issue_groups[index]
            first = issues[0]
            targets = issues
            if all_same:
                targets = [i for i in self.issues if i["kind"] == first["kind"] and i["action"] == first["action"]]
            ids = set(i["object_id"] for i in targets)
            rows = [row for row in self.rows if row["object_id"] in ids]
            action = first["action"]
            if not self.can_open_inline(3):
                return
            if action == "bom":
                self.edit_bom(rows, page=3)
            elif action == "exclude":
                editor = InlineActionEditor(self, "确认排除本次范围（不删模型）", "将从本次核价范围排除%d个对象；不会删除、修改或取消选择源模型。组合成员禁止单独排除。" % len(rows), lambda: self.exclude_rows(rows, confirm=False))
                self.show_inline(editor, 3, "本页确认排除参考对象")
            elif action == "prices":
                row = dict(rows[0]) if rows else None
                if row is None and first["material"]:
                    row = {"material": first["material"], "thickness_mm": self.library["materials"].get(first["material"], {}).get("thickness_mm", 0)}
                if row and first["material"]:
                    row["resolved_material"] = first["material"]
                self.open_prices(row, page=3)
            elif action == "rates":
                self.open_prices(rates=True, page=3)
            elif action == "name":
                editor = InlineActionEditor(self, "确认修复唯一编号", "检查当前产品范围的唯一编号，仅补齐或修复名称及缺失默认属性；已有分类/材料/费用不覆盖，几何和组合保持不变。", lambda: self._name_selected(list(self.selection_ids), False))
                self.show_inline(editor, 3, "本页修复唯一编号")
            elif action == "capture":
                self._on_capture(None, None)
            elif action == "quote":
                self._on_quick_quote(None, None)
            elif action == "package":
                if first["kind"] == "包装数量" and rows:
                    self.edit_bom(rows, page=3)
                else:
                    self.show_inline(InlinePackageEditor(self), 3, "运输尺寸（本页修改；支撑仍需复核）")

        def edit_cost(self, sender, event):
            index = int(self.cost_grid.SelectedRow)
            if self.last_result is None or index < 0:
                self._set_status("请先核算并选择费用行。")
                return
            action = self.last_result["breakdown"][index]["action"]
            if action == "bom":
                self.tabs.SelectedIndex = 1
                self._set_status("在BOM选中部件，点击编辑填写单件附加/独立费用。")
            else:
                self.open_prices(rates=action == "rates")

        def stamp(self):
            with open(self.library_path, "rb") as handle:
                disk_hash = hashlib.sha256(handle.read()).hexdigest()
            library_key = id(self.library)
            if getattr(self, '_library_digest_key', None) != library_key:
                self._library_digest = hashlib.sha256(json.dumps(self.library, sort_keys=True).encode('utf-8')).hexdigest()
                self._library_digest_key = library_key
            return hashlib.sha256((h["_source_fingerprint"](self.selection_ids) + self._library_digest +
                                  disk_hash +
                                  str(self.batch_size.Text) + str(self.product_code.Text) + str(self.manual_package.Checked) +
                                  repr([str(c.Text) for c in self.shipping_fields])).encode("utf-8")).hexdigest()

        def invalidate(self, message):
            self.stale = True
            self.cache080=None
            self._library_digest_key = None
            if self._closing or self.IsDisposed:
                return
            if self.last_result is not None:
                self.result_banner.Text = "已过期 · " + message + "。表中保留上次结果，仅供对照。"
            self._set_status(message)

        def check_stale(self, sender, event):
            if self._closing or self.IsDisposed:
                return
            if self.last_result is not None and not self.stale:
                try:
                    if self.stamp() != self.result_stamp:
                        self.invalidate("模型、BOM或价格已变化，请重新核算")
                except Exception:
                    self.invalidate("产品对象已删除或替换，请重新选择")

        def preflight(self):
            self._check_editor_drafts()
            with open(self.library_path, "rb") as handle:
                raw = handle.read()
            disk_hash = hashlib.sha256(raw).hexdigest()
            if disk_hash != getattr(self, 'library_disk_hash', None):
                updated = core.normalize_library(json.loads(raw.decode('utf-8-sig')))
                core.pricebook.validate_library(updated)
                if updated != self.library:
                    self.library.clear()
                    self.library.update(updated)
                    self.invalidate("外部价格库已变化，已重新读取")
                self.library_disk_hash = disk_hash
            self._refresh_preview()
            if not self.rows:
                raise core.QuoteError("没有有效部件，请重新选择完整产品。")
            blockers = [i for i in self.issues if i["blocking"]]
            if blockers:
                self.show_ignored080=self.is_ignored(blockers[0])
                self.display_issues()
                self.tabs.SelectedIndex = 3
                raise core.QuoteError("%d 项阻止核价，请处理首项：%s" % (len(blockers),blockers[0]['message']))
            core.positive_integer(self.batch_size.Text, "生产批量")

        def _check_editor_drafts(self):
            if any(editor.dirty() for editor in self.active_editors.values()):
                raise core.QuoteError("当前编辑区有未保存输入；请先保存或取消，再重新核算。")

        def _quote(self, ids, packaging):
            source_before = h['_source_fingerprint'](ids)
            self.preflight()
            if h['_source_fingerprint'](ids) != source_before:
                raise core.QuoteError('检查期间模型或BOM发生变化，请重新核算；本次未保存报价。')
            calculation_stamp = self.stamp()
            rows, extras = h["_scan_board_rows"](ids)
            pricing_library = self.effective_library() if hasattr(self,'effective_library') else self.library
            lookup={x['id']:x for x in self.items090}
            for row in rows:
                item=lookup.get(row['object_id'])
                if item and not item['dimension_manual']:row['perimeter110']=h['surface110'].contour(item)
            evaluation = core.pricebook.evaluate(self.rows+self.extra090, pricing_library)
            for key, value in evaluation["extras"].items():
                extras[key] = extras.get(key, 0) + value
            sums,unknown=h['kit100'].totals(self.kitrows)
            extras.update(sums)
            result = core.calculate_quote(rows, pricing_library, self.batch_size.Text, packaging, extras, prepared_library=True)
            if self.stamp() != calculation_stamp:
                raise core.QuoteError('计算期间模型、BOM或价格发生变化，请重新核算；本次未保存报价。')
            result['geometry110']=[dict(id=x['id'],part=x['part'],features=x['geo'],summary=x['detail'],manual=x['manual'],routes=x['lines110']) for x in self.items090]
            result['kit100']=copy.deepcopy(self.kitrows)
            result['kit_weight_missing']=unknown
            result['labor_lines']=evaluation['labor_lines']
            result["process_details"] = evaluation["details"]
            pack090=pricing_library['packaging']
            result['basis090']=('原表成品每边扣0.5mm' if pricing_library['settings'].get('template_cut090') else '成品按实际封边厚度扣减')+'，开料尺寸不扣；'+('泡沫 %g m³'%pack090['foam_m3_090'] if 'foam_m3_090' in pack090 else '泡沫按箱体积 %.2f%% 估算'%(100*pack090.get('foam_fill_ratio',0)))+'，护角 %g 件'%pack090.get('corner_count',0)
            result.update(hardware090=self.hw090,structure090=[dict(id=x['id'],part=x['part'],kind=x['kind'],reason=x['why']) for x in self.items090],orford090=self.source090['sha256'],confirmed090=self.confirmed090)
            result["calculation_rules"] = "主体成本/(1-管理费率-利润率) + 独立部件*(1+独立管理费率)；以上合计再乘(1+销售税率)。工艺费与工艺人工各按每件工作量×单价×BOM数量。"
            self.issues = [issue for issue in self.issues if issue["kind"] != "报价待更新"]
            result.update(product_code=str(self.product_code.Text).strip(), package_source=packaging.get("source", ""),
                          source_object_ids=[str(i) for i in ids], source_fingerprint=h["_source_fingerprint"](ids),
                          timestamp=datetime.datetime.now().isoformat(timespec="seconds"), plugin_version=h["PLUGIN_VERSION"])
            incomplete = any(x["missing"] for x in self.kitrows) or evaluation["incomplete"] or any(i["kind"] in ("结构与五金待核对","补配五金缺价","补配五金待询价") for i in self.issues) or any(i["kind"] in ("采购价", "封边价", "包材参数") for i in self.issues)
            result['weight_complete']=not unknown and evaluation.get('weight_complete',True) and not any(i['kind'] in ('密度','物料重量','重量估算','包材重量') for i in self.issues)
            if hasattr(self,'catalog_snapshot'):result['price_snapshot']=self.catalog_snapshot(pricing_library)
            if 'price_snapshot' in result:result['price_snapshot']['edge_pricing']=copy.deepcopy(result.get('edge_price_details',[]))
            if "包围盒" in result["package_source"]:
                self.add_issue("包装粗估", "当前尺寸是世界包围盒粗估；可手填运输尺寸或重新包装", "package", "")
            for group in result["nesting"]:
                if group["unplaced_count"]:
                    self.add_issue("开料超尺寸", "%s 有%d件无法排入原板，需核对原板尺寸/木纹/部件尺寸" % (group["material"], group["unplaced_count"]), "prices", "", True, group["material"])
                elif group["raw_yield"] < .9:
                    self.add_issue("利用率复核", "%s 原板利用率%.1f%%：矩形直切估算，请与工厂开料单核对" % (group["material"], group["raw_yield"] * 100), "prices", "", False, group["material"])
            self.display_issues()
            result["quote_status"] = "不完整草稿" if incomplete or result["unplaced"] else "预估已计算（非工厂确认价）"
            if self.library.get('migration'):
                result['price_source'] = 'Orford原表历史参考价；缺价/税率待确认不自动补0。'
                if not incomplete and not result['unplaced']:
                    result['quote_status'] = '历史参考价预估（待工厂复核）'
            # Keep packing risks when quick recalculation reuses a valid layout.
            # Only recalculating prices must not clear an unresolved support risk.
            result["packing_warnings"] = list(packaging.get("packing_warnings") or [])
            if result["packing_warnings"]:
                result["quote_status"] += " / 包装待复核"
                for warning in result["packing_warnings"]:
                    self.add_issue("包装复核", warning, "package", "")
                self.display_issues()
            if not result['weight_complete']:result['quote_status']+=' / 重量不完整'
            result['ignored_issues']=[x.copy() for x in self.issues if self.is_ignored(x)]
            result['partial080']=bool(incomplete or result['unplaced'])
            result['price_source']='参考与询价按实际版本列示，详见价格快照。'
            if result.get('price_snapshot'):
                qs=result['price_snapshot']['quotes'].values()
                count=sum(bool(q.get('factory080')) for q in qs)
                if count and not result['partial080']:result['quote_status']=result['quote_status'].replace('历史参考价预估','含工厂询价的预估')
                result['price_source']+=' 引用工厂版本 %d 条，其他版本 %d 条。'%(count,len(qs)-count)
            if result['ignored_issues']:result['quote_status']+=' / 已忽略 %d 项（未解决）'%len(result['ignored_issues'])
            if any(x['manual'] and x['qty'] for x in self.kitrows) or any('单件覆盖' in str(z['rate_sources']) for z in evaluation['details']):result['quote_status']+=' / 含手填价'
            if result['partial080']:result['quote_status']+=' / 仅已知小计，不可报价'
            result["issues"] = copy.deepcopy(self.issues)
            if any(x['state'] in ('已含在其他费用','不需要') for x in self.kitrows):result['quote_status']+=' / 含已处理补项'
            if self.extra090:result['quote_status']+=' / 含补配五金'
            self.last_result, self.stale = result, False
            self.result_stamp = self.stamp()
            sc.doc.Strings.SetString(h["LAST_QUOTE_KEY"], json.dumps(result, ensure_ascii=False, indent=2))
            if 'price_snapshot' in result:
                history_key=h['LAST_QUOTE_KEY']+'.History.'+datetime.datetime.now().strftime('%Y%m%d%H%M%S%f')
                sc.doc.Strings.SetString(history_key,json.dumps(result,ensure_ascii=False))
            self.show_result(result)
            self.tabs.SelectedIndex = 2
            self._set_status(result["quote_status"] + "；所有金额按每套显示，可处理问题后重新核算。")
            return result

        def show_result(self, result):
            c, w = result["cost_per_product"], result["weight_per_product"]
            self.result_banner.Text = result["quote_status"] + " · " + result["timestamp"] + (" · 含待核对项，可能沿用参考价或漏计费用" if result.get("partial080") else "")
            self.internal_total.Text = "内部含税 ¥%.2f /套" % c["taxed_internal"]
            self.external_total.Text = "外部含税 ¥%.2f /套" % c["taxed_external"]
            if result.get('partial080'):
                self.internal_total.Text='内部含税小计 ¥%.2f /套'%c['taxed_internal']
                self.external_total.Text='外部含税小计 ¥%.2f /套'%c['taxed_external']
            self.result_meta.Text = "内部未税 ¥%.2f  |  外部未税 ¥%.2f\n批量 %d 套：内部含税合计 ¥%.2f / 外部含税合计 ¥%.2f\n费用占比以同口径每套含税总价为分母；内部与外部不相加。" % (c["untaxed_internal"], c["untaxed_external"], result["batch_size"], result["batch_total"]["taxed_internal"], result["batch_total"]["taxed_external"])
            p = result["packaging"] or {}
            self.result_detail.Text = "净重 %.2f kg · 包材 %.2f kg · 毛重 %.2f kg\n运输/粗估外尺寸 %g × %g × %g mm · %s" % (w["board_kg"] + w["extra_kg"], w["packaging_kg"], w["gross_kg"], p.get("length_mm", 0), p.get("width_mm", 0), p.get("height_mm", 0), result["package_source"])
            if result.get('partial080'):
                self.result_meta.Text=self.result_meta.Text.replace('合计','小计').replace('总价','已知小计')
            if not result.get('weight_complete',True):
                self.result_detail.Text=self.result_detail.Text.replace('净重','已知净重').replace('毛重','已知毛重')
            names = {"kit":"BOM 生产补项","prices": "材料价格" , "rates": "工厂/人工参数", "bom": "BOM编辑", "book": "价格底表", "process": "特殊工艺 / 人工"}
            data(self.cost_grid, [(r["name"], "%.2f" % r["internal"], "%.1f%%" % (r["internal_share"] * 100), "%.2f" % r["external"], "%.1f%%" % (r["external_share"] * 100), names[r["action"]]) for r in result["breakdown"]])
            data(self.nest_grid, [("%s / %gmm / %s / %s" % (g["material"], g["thickness_mm"], g["finish"] or "未注明", g["grain"]), g["sheet_count"], "%.1f%%" % (g["raw_yield"] * 100), "%.2f" % g["material_internal_per_product"], "%.2f" % g["material_external_per_product"]) for g in result["nesting"]])
            self.output.Text = h["_summary_text"](result, self.library_path) + "\n\n状态：" + result["quote_status"] + "\n包装来源：" + result["package_source"]
            a=result['labor_rule']
            self.output.Text=result['quote_status']+'\n'+result['price_source']+'\n人工 · '+a['mode']+' · '+a['pack_mode']+'　%d 件，内部常规 %.2f，外部常规 %.2f，内外包装 %.2f / %.2f 元。\n'%(a['count'],a['internal_regular_total'],a['external_regular_total'],a['pack_internal'],a['pack_external'])+self.output.Text
            if result.get('edge_price_details'):
                self.output.Text+='\n\n封边计价来源（元/米）：\n'+'\n'.join('%s：%s；内部%s，外部%s；长度%.3fm'%(r['part_id'],r['source'],r['internal'],r['external'],r['length_m']) for r in result['edge_price_details'])

        def _on_quick_quote(self, sender, event):
            try:
                self._check_editor_drafts()
                ids = self._selected_ids("选择完整产品")
                if not self.raw090():
                    self._refresh_preview();self.smart_open()
                    self._set_status('首次请核对整柜识别与补配五金，保存后重新核算。')
                    return
                self.preflight()
                if self.manual_package.Checked:
                    packaging = {key: number(control.Text, "运输尺寸", 0, .001) for key, control in zip(("length_mm", "width_mm", "height_mm"), self.shipping_fields)}
                    packaging["source"] = "手填运输外尺寸（需核对包装可行性）"
                else:
                    packaging = h["_last_packing_or_rough"](ids)
                return self._quote(ids, packaging)
            except Exception as error:
                self._show_error(error)

        def _on_exact_quote(self, sender, event):
            try:
                self._check_editor_drafts()
                ids = self._selected_ids("选择完整产品")
                if not self.raw090():
                    self._refresh_preview();self.smart_open()
                    self._set_status('首次请核对整柜识别与补配五金，保存后重新核算。')
                    return
                self.preflight()
                result = h["_run_packing"](ids)
                return self._quote(ids, h["_transport_packaging"](result))
            except Exception as error:
                self._show_error(error)

        def _on_pack(self, sender, event):
            try:
                ids = self._selected_ids("选择已命名完整产品")
                report = h["_run_packing"](ids)
                self.invalidate("包装已改变，价格需要重新核算")
                dimensions = h["_transport_packaging"](report)
                self.result_banner.Text = "包装模拟完成 · 尚未重新核价。点击重新快速核算可读取本次运输尺寸。"
                self.result_detail.Text = "运输尺寸 %g × %g × %g mm；%s" % (dimensions["length_mm"], dimensions["width_mm"], dimensions["height_mm"], "；".join(report.get("warnings", [])) or "请工厂核对包装可行性")
                self.output.Text = json.dumps(report, ensure_ascii=False, indent=2)
                self.tabs.SelectedIndex = 2
                return report
            except Exception as error:
                self._show_error(error)

        def _on_name(self, sender, event):
            super()._on_name(sender, event)
            self.invalidate("命名/属性已写入，请重新核算")

        def _on_apply(self, sender, event):
            super()._on_apply(sender, event)
            self.invalidate("属性已更新，请重新核算")

        def _on_capture(self, sender, event):
            super()._on_capture(sender, event)
            self.invalidate("产品范围已改变，请重新核算")

        def _on_help(self, sender, event):
            self.tabs.SelectedIndex = 4

        def _show_error(self, error):
            if self._closing or self.IsDisposed:
                return
            self.invalidate("未完成：" + str(error))
            self.result_banner.Text = "未完成 · " + str(error)
            try:
                self._refresh_preview()
            except Exception:
                pass
            self.tabs.SelectedIndex = 3
            if self.issue_groups and self.issue_groups[0][0]['blocking'] and not self.active_editors.get(3):
                self.issue_grid.SelectedRow=0;self.issue_grid.ScrollToRow(0)
                if self.issue_groups[0][0]['action'] not in ('capture','quote'):
                    try:self.resolve_issue(False)
                    except Exception as ex:self._set_status(str(ex));return
            self._set_status(str(error) + " 可用：处理问题 / 编辑BOM / 价格参数 / 重新选择。")

        def write_csv(self, title, rows, filename):
            dialog = F.SaveFileDialog()
            dialog.Title = title
            dialog.FileName = filename
            if dialog.ShowDialog(self) != F.DialogResult.Ok:
                return
            try:
                with open(dialog.FileName, "w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.writer(handle)
                    for row in rows:
                        # Spreadsheet formula injection: user-owned part names
                        # and notes are exported as literal text.
                        writer.writerow([("'" + value) if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value for value in row])
                self._set_status("已导出：" + dialog.FileName)
            except Exception as error:
                self._show_error(error)

        def export_bom(self, sender, event):
            self._refresh_preview()
            columns = [field for field, title, kind in fields]
            headers = [title for field, title, kind in fields]
            self.write_csv("导出当前全部BOM（不受搜索筛选影响）", [headers] + [[row.get(field, "") for field in columns] for row in self.rows], "家具BOM.csv")

        def export_result(self, sender, event):
            self.check_stale(None, None)
            if self.last_result is None or self.stale:
                self._set_status("结果未计算或已过期，请重新核算后导出。")
                return
            r = self.last_result
            rows = [["状态", r["quote_status"]], ["产品", r["product_code"]], ["时间", r["timestamp"]],
                    ["占比分母", r["share_denominator"]], ["批量套数", r["batch_size"]],
                    ["分项（元/套）", "内部金额", "内部含税占比", "外部金额", "外部含税占比"]]
            rows += [[i["name"], i["internal"], i["internal_share"], i["external"], i["external_share"]] for i in r["breakdown"]]
            c = r["cost_per_product"]
            rows += [["每套含税总价", c["taxed_internal"], 1, c["taxed_external"], 1],
                     ["每套未税价", c["untaxed_internal"], "", c["untaxed_external"]],
                     ["批量含税总价", r["batch_total"]["taxed_internal"], "", r["batch_total"]["taxed_external"]],
                     ["净重kg", r["weight_per_product"]["board_kg"] + r["weight_per_product"]["extra_kg"]],
                     ["毛重kg", r["weight_per_product"]["gross_kg"]], ["运输尺寸mm", json.dumps(r["packaging"], ensure_ascii=False)],
                     ["运输尺寸来源", r["package_source"]]]
            rows += [["待确认", i["message"]] for i in r.get("issues", [])]
            rows += [["包装待确认", warning] for warning in r.get("packing_warnings", [])]
            rows += [["封边计价来源（未税元/米）","零件","材料","来源","内部价","外部价","每套米数"]]
            rows += [["封边引用",e['part_id'],e['material'],e['source'],e['internal'],e['external'],e['length_m']] for e in r.get('edge_price_details',[])]
            rows += [['本次忽略（未解决）',i['kind'],i['object_id'],i['message']] for i in r.get('ignored_issues',[])]
            rows += [['核算用量',r.get('basis090')],['Orford 原表 SHA256',r.get('orford090')],['补配五金','推算依据','应配','已有','另补件','原表位置','原未税单价','有效内价','有效外价','规格']]
            rows += [[a['family'],a['rule'],a['need'],a['seen'],a['qty'],a['source'],a['net'],a['internal'],a['external'],a['name']] for a in r.get('hardware090',[])]
            rows += [['零件','几何依据 mm','工序来源','工序明细']]+[[x['part'],x['summary'],'人工' if x['manual'] else '自动',json.dumps(x['routes'],ensure_ascii=False)] for x in r.get('geometry110',[])]
            rows += h['kit100'].export(r.get('kit100',[]))
            rows += [['人工规则',json.dumps(r.get('labor_rule',{}),ensure_ascii=False)],['零件','内外口径','常规人工依据','件数','单价','金额']]
            rows += [[l['part'],l['side'],l['source'],l['quantity'],l['rate'],l['amount']] for l in r.get('labor_lines',[])]
            rows += [['引用报价','版本','物料','价格项','来源类型','原价','单位','税口径','税率','供应商','报价日期']]
            rows += [['引用报价',qid,q['entity'],q['target'],'工厂询价' if q.get('factory080') else '参考',q['amount'],q['unit'],q['basis'],q['tax'],q['supplier'],q['quote_date']] for qid,q in r.get('price_snapshot',{}).get('quotes',{}).items()]
            if r.get('partial080'):
                for row in rows:
                    if isinstance(row[0],str):row[0]=row[0].replace('含税总价','已知含税小计')
            if not r.get('weight_complete',True):
                for entry in rows:
                    if entry[0] in ('净重kg','毛重kg'):entry[0]='已知'+entry[0]+'（未完整）'
            self.write_csv("导出核价结果（不完整时明确标注草稿）", rows, "家具核价结果.csv")

    h["BOMEditor"] = BOMEditor
    h["InlinePriceEditor"] = InlinePriceEditor
    h["WorkbenchResolveIssue"] = QuoteDialog.resolve_issue
    h["_read_bom_row"] = read_row
    return PriceDialog, QuoteDialog
