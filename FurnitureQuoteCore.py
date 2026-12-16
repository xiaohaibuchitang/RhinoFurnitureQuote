#! python 3
# -*- coding: utf-8 -*-
"""Pure calculation core for RhinoFurnitureQuote.

This module deliberately has no Rhino dependency.  It is shared by the Rhino
toolbar script and the local regression test.  All monetary inputs are
untaxed RMB values unless a field explicitly says otherwise.
"""

from __future__ import division

import QuotePolicy080 as policy
import math
import copy
import re
from collections import defaultdict


import FurniturePriceBook as pricebook
import FurnitureEdgePricing as edgepricing

VERSION = "1.1.0"
EPS = 1e-7


class QuoteError(Exception):
    pass


EDGE_RULES = {
    "4边": (1.0, 1.0, ("L", "L", "W", "W")),
    "2长": (0.0, 1.0, ("L", "L")),
    "2长1宽": (0.5, 1.0, ("L", "L", "W")),
    "2宽": (1.0, 0.0, ("W", "W")),
    "2宽1长": (1.0, 0.5, ("W", "W", "L")),
    "1宽": (0.5, 0.0, ("W",)),
    "1长": (0.0, 0.5, ("L",)),
    "1长1宽": (0.5, 0.5, ("L", "W")),
    "无": (0.0, 0.0, ()),
}


def _text(value, fallback=""):
    return str(value if value is not None else fallback).strip()


def _number(value, label, minimum=None):
    try:
        value = float(value)
    except Exception:
        raise QuoteError("%s 必须是数字。" % label)
    if not math.isfinite(value):
        raise QuoteError("%s 必须是有限数字。" % label)
    if minimum is not None and value < minimum:
        raise QuoteError("%s 不能小于 %s。" % (label, minimum))
    return value


def positive_integer(value, label):
    number = _number(value, label, 1)
    if number != int(number):
        raise QuoteError("%s 必须为正整数，不能自动舍去小数。" % label)
    return int(number)


def _slug(value, fallback="PRODUCT"):
    raw = _text(value, fallback).upper()
    safe = []
    for char in raw:
        safe.append(char if (char.isalnum() or char in "-_") else "-")
    result = "".join(safe).strip("-")
    while "--" in result:
        result = result.replace("--", "-")
    return result or fallback


def plan_unique_names(rows, product_code):
    """Return deterministic names for all selected physical board rows.

    Existing valid `part_id` is kept.  Blank IDs and duplicated IDs are
    regenerated from a single sequence so a partial fix cannot leave a
    duplicate behind.
    """
    prefix = _slug(product_code)
    existing = [_text(row.get("part_id")) for row in rows]
    duplicate_ids = set()
    seen = set()
    for value in existing:
        if value and value in seen:
            duplicate_ids.add(value)
        seen.add(value)

    needs_rebuild = bool(duplicate_ids or any(not value for value in existing))
    plan = []
    for index, row in enumerate(rows, 1):
        current = _text(row.get("part_id"))
        if needs_rebuild:
            current = "%s-BRD-%03d" % (prefix, index)
        plan.append({"object_id": row.get("object_id"), "part_id": current})
    return {
        "needs_rebuild": needs_rebuild,
        "duplicate_ids": sorted(duplicate_ids),
        "assignments": plan,
    }


def cut_dimensions(finished_length_mm, finished_width_mm, edge_rule, edge_thickness_mm=None, dimension_basis='LEGACY'):
    length = _number(finished_length_mm, "板件长度", 0.001)
    width = _number(finished_width_mm, "板件宽度", 0.001)
    rule = _text(edge_rule, "无") or "无"
    if rule not in EDGE_RULES:
        raise QuoteError("不支持的封边规则：%s" % rule)
    length_loss, width_loss, _ = EDGE_RULES[rule]
    if dimension_basis == 'CORE':
        return length, width
    if dimension_basis == 'FINISHED' and rule != '无':
        thick = _number(edge_thickness_mm, '材料方案封边厚度', .001)
        length_loss, width_loss = length_loss * 2 * thick, width_loss * 2 * thick
    cut_length = length - length_loss
    cut_width = width - width_loss
    if cut_length <= 0 or cut_width <= 0:
        raise QuoteError("封边换算后锯切尺寸无效。")
    return cut_length, cut_width


def edge_length_m(finished_length_mm, finished_width_mm, edge_rule, per_edge_extra_mm=8.0):
    length = _number(finished_length_mm, "板件长度", 0.001)
    width = _number(finished_width_mm, "板件宽度", 0.001)
    rule = _text(edge_rule, "无") or "无"
    if rule not in EDGE_RULES:
        raise QuoteError("不支持的封边规则：%s" % rule)
    edges = EDGE_RULES[rule][2]
    total = 0.0
    for edge in edges:
        total += length if edge == "L" else width
        total += float(per_edge_extra_mm)
    return total / 1000.0


class FreeRect(object):
    def __init__(self, x, y, length, width):
        self.x = float(x)
        self.y = float(y)
        self.length = float(length)
        self.width = float(width)

    @property
    def area(self):
        return max(0.0, self.length) * max(0.0, self.width)


class SheetPlan(object):
    def __init__(self, raw_length, raw_width, margin):
        self.raw_length = float(raw_length)
        self.raw_width = float(raw_width)
        self.margin = float(margin)
        usable_length = self.raw_length - self.margin * 2.0
        usable_width = self.raw_width - self.margin * 2.0
        if usable_length <= EPS or usable_width <= EPS:
            raise QuoteError("原板尺寸小于四边留边。")
        self.free = [FreeRect(self.margin, self.margin, usable_length, usable_width)]
        self.placements = []


def _can_rotate(item):
    grain = _text(item.get("grain"), "不限") or "不限"
    return bool(item.get("allow_rotate", True)) and grain in ("不限", "ANY", "Any", "any")


def _fit_score(rect, length, width, kind="short"):
    if length > rect.length + EPS or width > rect.width + EPS:
        return None
    short = min(rect.length - length, rect.width - width)
    long_side = max(rect.length - length, rect.width - width)
    waste = rect.area - length * width
    return (waste, short, long_side) if kind == "area" else (short, long_side, waste)


def _best_fit(sheet, item, score_kind="short"):
    # Raw-sheet grain is assumed parallel to length (X). 顺宽 puts the part's
    # width on X; this is a required orientation, not an optional rotation.
    if _text(item.get("grain")) == "顺宽":
        options = [(item["cut_width_mm"], item["cut_length_mm"], True)]
    else:
        options = [(item["cut_length_mm"], item["cut_width_mm"], False)]
    if _can_rotate(item) and abs(item["cut_length_mm"] - item["cut_width_mm"]) > EPS:
        options.append((item["cut_width_mm"], item["cut_length_mm"], True))
    best = None
    for rect_index, rect in enumerate(sheet.free):
        for length, width, rotated in options:
            score = _fit_score(rect, length, width, score_kind)
            if score is None:
                continue
            candidate = (score, rect_index, length, width, rotated)
            if best is None or candidate[0] < best[0]:
                best = candidate
    return best


def _split_free_rect(sheet, rect_index, length, width, kerf, horizontal=False):
    rect = sheet.free.pop(rect_index)
    right_length = rect.length - length - kerf
    top_width = rect.width - width - kerf
    # Vertical-first and horizontal-first create different waste shapes.  Use
    # the larger child first so later scans consistently prefer useful space.
    children = []
    if right_length > EPS:
        children.append(FreeRect(rect.x + length + kerf, rect.y, right_length, width if horizontal else rect.width))
    if top_width > EPS:
        children.append(FreeRect(rect.x, rect.y + width + kerf, rect.length if horizontal else length, top_width))
    children.sort(key=lambda child: child.area, reverse=True)
    sheet.free.extend(children)


def _nest_trial(items, raw_length_mm, raw_width_mm, margin_mm=10.0, kerf_mm=5.0,
                order=None, horizontal=False, score_kind="short"):
    """Create a feasible guillotine-cut layout for one material group."""
    raw_length = _number(raw_length_mm, "原板长", 0.001)
    raw_width = _number(raw_width_mm, "原板宽", 0.001)
    margin = _number(margin_mm, "四边留边", 0.0)
    kerf = _number(kerf_mm, "锯缝", 0.0)
    ordered = sorted(
        items,
        key=order or (lambda item: (
            item["cut_length_mm"] * item["cut_width_mm"],
            max(item["cut_length_mm"], item["cut_width_mm"]),
        )),
        reverse=True,
    )
    sheets = []
    unplaced = []
    for item in ordered:
        choice = None
        sheet_index = -1
        for index, sheet in enumerate(sheets):
            fit = _best_fit(sheet, item, score_kind)
            if fit is None:
                continue
            candidate = (fit[0], index, fit)
            if choice is None or candidate[0] < choice[0]:
                choice = candidate
                sheet_index = index
        if choice is None:
            candidate_sheet = SheetPlan(raw_length, raw_width, margin)
            fit = _best_fit(candidate_sheet, item, score_kind)
            if fit is None:
                unplaced.append(item)
                continue
            sheets.append(candidate_sheet)
            sheet_index = len(sheets) - 1
            choice = (fit[0], sheet_index, fit)
        _, _, fit = choice
        _, rect_index, length, width, rotated = fit
        sheet = sheets[sheet_index]
        rect = sheet.free[rect_index]
        sheet.placements.append({
            "part_id": item["part_id"],
            "length_mm": length,
            "width_mm": width,
            "x_mm": rect.x,
            "y_mm": rect.y,
            "rotated": rotated,
        })
        _split_free_rect(sheet, rect_index, length, width, kerf, horizontal)

    part_area = sum(
        item["cut_length_mm"] * item["cut_width_mm"] for item in items if item not in unplaced
    )
    raw_area = raw_length * raw_width * len(sheets)
    usable_area = max(0.0, raw_length - 2 * margin) * max(0.0, raw_width - 2 * margin) * len(sheets)
    return {
        "sheets": sheets,
        "sheet_count": len(sheets),
        "part_area_m2": part_area / 1000000.0,
        "raw_area_m2": raw_area / 1000000.0,
        "usable_area_m2": usable_area / 1000000.0,
        "raw_yield": (part_area / raw_area) if raw_area > EPS else 0.0,
        "usable_yield": (part_area / usable_area) if usable_area > EPS else 0.0,
        "unplaced": unplaced,
    }


def nest_group(items, raw_length_mm, raw_width_mm, margin_mm=10.0, kerf_mm=5.0):
    """Compare feasible guillotine layouts; never claim factory optimality."""
    orders = [
        lambda p: (p["cut_length_mm"] * p["cut_width_mm"], max(p["cut_length_mm"], p["cut_width_mm"])),
        lambda p: (max(p["cut_length_mm"], p["cut_width_mm"]), min(p["cut_length_mm"], p["cut_width_mm"])),
        lambda p: (min(p["cut_length_mm"], p["cut_width_mm"]), max(p["cut_length_mm"], p["cut_width_mm"])),
        lambda p: (p["cut_length_mm"], p["cut_width_mm"]),
        lambda p: (p["cut_width_mm"], p["cut_length_mm"]),
        lambda p: p["cut_length_mm"] + p["cut_width_mm"],
    ]
    if len(items) > 1000:
        orders = orders[:1]
    best, trials = None, 0
    for order_index, order in enumerate(orders):
        for horizontal in (False, True):
            for score in ("short", "area"):
                result = _nest_trial(items, raw_length_mm, raw_width_mm, margin_mm, kerf_mm,
                                     order, horizontal, score)
                trials += 1
                rank = (len(result["unplaced"]), result["sheet_count"])
                if best is None or rank < best[0]:
                    result["strategy"] = {"order_index": order_index, "horizontal_first": horizontal, "score": score}
                    best = (rank, result)
    best[1]["candidate_count"] = trials
    return best[1]


def _material_or_error(library, material_name):
    materials = library.get("materials", {})
    if material_name not in materials:
        raise QuoteError("价格库中找不到板材：%s" % material_name)
    return materials[material_name]


def normalize_library(library):
    """Upgrade legacy thickness-prefixed names in memory, preserving prices."""
    # pricebook.normalize already returns a deep copy; do not copy the entire
    # source archive twice on the UI thread.
    result = pricebook.normalize(library)
    result.setdefault("settings", {}).setdefault("thickness_tolerance_mm", 0.25)
    for name, material in result.get("materials", {}).items():
        match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?\s*(.+)$", name, re.IGNORECASE)
        if match:
            material.setdefault("thickness_mm", float(match.group(1)))
            material.setdefault("family", match.group(2).strip())
        else:
            material.setdefault("family", name)
    return result


def _material_identity(name, material):
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?\s*(.+)$", name, re.IGNORECASE)
    thickness = material.get("thickness_mm", float(match.group(1)) if match else None)
    family = _text(material.get("family"), match.group(2).strip() if match else name)
    if thickness is None:
        raise QuoteError("价格规格 %s 未定义厚度；请在参数中心新增对应厚度的板材规格。" % name)
    return family, _number(thickness, "%s 价格规格厚度" % name, 0.001)


def resolve_material_spec(library, material_name, thickness_mm):
    """Match nominal thickness only within the selected material family."""
    measured = _number(thickness_mm, "模型板厚", 0.001)
    selected = _material_or_error(library, material_name)
    family, nominal = _material_identity(material_name, selected)
    tolerance = _number(library.get("settings", {}).get("thickness_tolerance_mm", 0.25), "板厚识别容差", 0.0)
    if abs(measured - nominal) <= tolerance + EPS:
        return {"name": material_name, "family": family, "thickness_mm": nominal,
                "measured_thickness_mm": measured, "material": selected}
    if selected.get('catalog_plan'):
        raise QuoteError('材料方案厚度与模型不一致，请选择对应厚度的产品材料方案')
    candidates = []
    for name, material in library.get("materials", {}).items():
        try:
            other_family, other_thickness = _material_identity(name, material)
        except QuoteError:
            continue
        difference = abs(other_thickness - measured)
        if material.get('catalog_plan'):continue
        if other_family == family and difference <= tolerance + EPS:
            candidates.append((difference, name, other_thickness, material))
    candidates.sort(key=lambda item: (item[0], item[1]))
    if not candidates:
        raise QuoteError("%s：模型板厚 %.3g mm，价格库缺少同材质对应厚度的规格；请新增 %s 的 %.3g mm 规格，或核对部件分类与材料。" % (material_name, measured, family, measured))
    if len(candidates) > 1 and abs(candidates[0][0] - candidates[1][0]) <= EPS:
        raise QuoteError("%s：%.3g mm 匹配多个价格规格（%s）；请为板件明确选择对应规格。" % (family, measured, "、".join(item[1] for item in candidates)))
    _, name, nominal, material = candidates[0]
    return {"name": name, "family": family, "thickness_mm": nominal,
            "measured_thickness_mm": measured, "material": material}


def validate_board_materials(board_rows, library):
    resolutions = []
    failures = defaultdict(list)
    for row in board_rows:
        try:
            resolutions.append(resolve_material_spec(library, _text(row.get("material")), row.get("thickness_mm")))
        except QuoteError as error:
            failures[str(error)].append(_text(row.get("part_id"), "未命名"))
    if failures:
        messages = ["%s（%d 件，例如 %s）" % (message, len(names), names[0]) for message, names in sorted(failures.items())]
        raise QuoteError("板厚与价格规格检查未通过，已停止核价：\n" + "\n".join(messages[:10]))
    return resolutions


def _expand_board_items(board_rows, batch_size, library):
    grouped = defaultdict(list)
    warnings = []
    total_weight = 0.0
    total_edge_m = defaultdict(float)
    per_product_parts = 0
    resolutions = validate_board_materials(board_rows, library)
    remapped = defaultdict(int)
    resolved_bom = []
    for row, spec in zip(board_rows, resolutions):
        part_id = _text(row.get("part_id"))
        if not part_id:
            raise QuoteError("发现空板件名称；请先执行“命名并写入属性”。")
        source_material = _text(row.get("material"))
        material_name = spec["name"]
        material = spec["material"]
        finished_length = _number(row.get("length_mm"), "%s 长度" % part_id, 0.001)
        finished_width = _number(row.get("width_mm"), "%s 宽度" % part_id, 0.001)
        thickness = _number(row.get("thickness_mm"), "%s 厚度" % part_id, 0.001)
        quantity = positive_integer(row.get("quantity", 1), "%s 数量" % part_id)
        edge_rule = _text(row.get("edge_rule"), "无") or "无"
        edge_geometry = edgepricing.geometry(row, material, library)
        if edge_rule != '无' and edge_geometry.get('width_mm') is not None and edge_geometry['width_mm'] + .001 < thickness:
            raise QuoteError('实际封边条宽度小于板厚，请在问题页修改实际封边规格')
        cut_length, cut_width = cut_dimensions(finished_length, finished_width, edge_rule,
            0.5 if library.get('settings',{}).get('template_cut090') else edge_geometry.get('thickness_mm'), row.get('dimension_basis','LEGACY'))
        density = _number(material.get("density_kg_m3") or 0, "%s 密度" % material_name, 0.0)
        edge_m = edge_length_m(
            finished_length,
            finished_width,
            edge_rule,
            library.get("settings", {}).get("edge_extra_mm", 8.0),
        )
        if edge_rule=='4边' and row.get('perimeter110'):
            edge_m=(row['perimeter110']+4*library.get("settings",{}).get("edge_extra_mm",8.0))/1000
        volume = _number(row.get("solid_volume_m3", finished_length * finished_width * thickness / 1000000000.0), "%s 体积" % part_id, 0)
        total_weight += (_number(row["weight_override_kg"], "%s 手动重量" % part_id, 0)
                         if row.get("weight_override_kg") is not None else volume * density) * quantity
        group_key = (material_name, spec["thickness_mm"], _text(row.get("finish")), _text(row.get("grain"), "不限"))
        allowance=len(EDGE_RULES[edge_rule][2])*library.get('settings',{}).get('edge_extra_mm',8.0)/1000.0
        total_edge_m[group_key] += edge_m * quantity-(allowance*(quantity-1) if library.get('settings',{}).get('template090') else 0)
        per_product_parts += quantity
        if source_material != material_name:
            remapped[(source_material, material_name)] += 1
        resolved_bom.append({"part_id": part_id, "source_material": source_material,
                             "material": material_name, "material_family": spec["family"],
                             "thickness_mm": spec["thickness_mm"], "measured_thickness_mm": thickness})
        copies = quantity * int(batch_size)
        if copies > 5000:
            raise QuoteError("%s 的排版数量超过 5000 件；请拆分批量计算。" % material_name)
        for copy_index in range(copies):
            grouped[group_key].append({
                "part_id": "%s#%d" % (part_id, copy_index + 1),
                "cut_length_mm": cut_length,
                "cut_width_mm": cut_width,
                "measured_thickness_mm": thickness,
                "grain": _text(row.get("grain"), "不限") or "不限",
                "allow_rotate": bool(row.get("allow_rotate", True)),
            })
        if density <= EPS:
            warnings.append("%s 未设置密度，重量可能为 0。" % material_name)
    warnings.extend("%d 件板件原属性为 %s，按模型厚度匹配 %s 的独立价格规格；请在 BOM 中确认。" % (count, source, target) for (source, target), count in sorted(remapped.items()))
    return grouped, total_weight, total_edge_m, per_product_parts, warnings, resolved_bom


def _rate(material, key, warnings):
    value = material.get(key, None)
    if value is None:
        warnings.append("%s 缺少 %s。" % (material.get("name", "板材"), key))
        return 0.0
    value = _number(value, key, 0.0)
    if value <= EPS and key not in material.get('confirmed_zero_prices',[]):
        warnings.append("%s 的 %s 为 0，请维护真实采购价。" % (material.get("name", "板材"), key))
    return value


def _packaging_cost(packaging, library):
    if not packaging:
        return {"internal": 0.0, "external": 0.0, "weight_kg": 0.0, "detail": None}
    settings = library.get("packaging", {})
    length = _number(packaging.get("length_mm"), "包装长", 0.001)
    width = _number(packaging.get("width_mm"), "包装宽", 0.001)
    height = _number(packaging.get("height_mm"), "包装高", 0.001)
    area_m2 = 2.0 * (length * width + length * height + width * height) / 1000000.0
    volume_m3 = length * width * height / 1000000000.0
    carton_factor = _number(settings.get("carton_area_factor", 1.08), "纸箱展开系数", 0.0)
    foam_ratio = _number(settings.get("foam_fill_ratio", 0.03), "泡沫体积比例", 0.0)
    carton_area = policy.carton(settings,length,width,height)
    foam_volume = _number(settings.get('foam_m3_090',volume_m3 * foam_ratio),'泡沫体积',0)
    internal = (
        carton_area * _number((settings.get("carton_internal_per_m2") or 0), "内部纸箱单价", 0.0)
        + foam_volume * _number((settings.get("foam_internal_per_m3") or 0), "内部泡沫单价", 0.0)
        + _number((settings.get("corner_internal_each") or 0), "内部护角单价", 0.0) * _number(settings.get('corner_count',4),'护角数量',0)
    )
    external = (
        carton_area * _number((settings.get("carton_external_per_m2") or 0), "外部纸箱单价", 0.0)
        + foam_volume * _number((settings.get("foam_external_per_m3") or 0), "外部泡沫单价", 0.0)
        + _number((settings.get("corner_external_each") or 0), "外部护角单价", 0.0) * _number(settings.get('corner_count',4),'护角数量',0)
    )
    carton_weight = carton_area * _number(settings.get("carton_kg_per_m2", 0), "纸箱单位重量", 0.0)
    foam_weight = foam_volume * _number(settings.get("foam_density_kg_m3", 0), "泡沫密度", 0.0)
    return {
        "internal": internal,
        "external": external,
        "weight_kg": carton_weight + foam_weight + _number(settings.get('corner_kg_each',0),'护角单重',0)*_number(settings.get('corner_count',4),'护角数量',0),
        "detail": {
            "length_mm": length,
            "width_mm": width,
            "height_mm": height,
            "carton_area_m2": carton_area, "carton_mode":settings.get("carton_mode080",policy.BOX[0]),
            "foam_volume_m3": foam_volume,
        },
    }


def calculate_quote(board_rows, library, batch_size=1, packaging=None, extras=None, prepared_library=False):
    """Calculate per-product cost, material weight and nesting results.

    `board_rows` contains one physical model board per row.  Prices are held in
    the JSON library so changing a product model never silently changes prices.
    """
    library = library if prepared_library else normalize_library(library)
    batch_size = positive_integer(batch_size, "生产批量")
    if sum(positive_integer(row.get("quantity", 1), "BOM数量") for row in board_rows) * batch_size > 20000:
        raise QuoteError("本次排版超过 20000 件，请拆分批量；避免界面长时间无响应。")
    duplicates = []
    seen_ids = set()
    for row in board_rows:
        part_id = _text(row.get("part_id"))
        if part_id in seen_ids:
            duplicates.append(part_id)
        seen_ids.add(part_id)
    if duplicates:
        raise QuoteError("存在重复板件名称，已禁止核价：%s" % "、".join(sorted(set(duplicates))[:10]))

    grouped, board_weight, edge_lengths, part_count, warnings, resolved_bom = _expand_board_items(
        board_rows, batch_size, library
    )
    settings = library.get("settings", {})
    nesting = []
    material_internal = 0.0
    material_external = 0.0
    edge_internal = 0.0
    edge_external = 0.0
    unplaced = []
    edge_costs = defaultdict(lambda: {'internal': 0.0, 'external': 0.0})
    edge_price_details = []
    for row, resolution in zip(board_rows, resolved_bom):
        material = _material_or_error(library,resolution['material'])
        length = edge_length_m(row['length_mm'],row['width_mm'],row.get('edge_rule','无'),settings.get('edge_extra_mm',8.0))*positive_integer(row.get('quantity',1),'BOM数量')
        if row.get('edge_rule')=='4边' and row.get('perimeter110'):
            length=(row['perimeter110']+4*settings.get('edge_extra_mm',8.0))/1000*positive_integer(row.get('quantity',1),'BOM数量')
        if settings.get('template090'):
            length-=(positive_integer(row.get('quantity',1),'数量')-1)*len(EDGE_RULES[row.get('edge_rule') or '无'][2])*settings.get('edge_extra_mm',8.0)/1000
        if length <= EPS:continue
        pricing = edgepricing.resolve(row,material,library)
        group_key = (resolution['material'],resolution['thickness_mm'],_text(row.get('finish')),_text(row.get('grain'),'不限'))
        amounts = {}
        for side in ('internal','external'):
            rate = pricing[side] if side not in pricing['missing'] else 0.0
            if side in pricing['missing']:warnings.append('%s 封边来源缺少%s有效报价：%s'%(row['part_id'],side,pricing['error'] or pricing['source']))
            amounts[side] = length * rate
            edge_costs[group_key][side] += amounts[side]
        edge_price_details.append(dict(part_id=row['part_id'],material=resolution['material'],length_m=length,internal_amount=amounts['internal'],external_amount=amounts['external'],**pricing))

    for group_key in sorted(grouped.keys()):
        material_name, thickness_mm, finish, grain = group_key
        material = _material_or_error(library, material_name)
        material = dict(material)
        material["name"] = material_name
        raw_length = _number(material.get("raw_length_mm", 2440), "%s 原板长" % material_name, 1)
        raw_width = _number(material.get("raw_width_mm", 1220), "%s 原板宽" % material_name, 1)
        result = nest_group(
            grouped[group_key],
            raw_length,
            raw_width,
            settings.get("edge_margin_mm", 10.0),
            settings.get("saw_kerf_mm", 5.0),
        )
        unplaced.extend(result["unplaced"])
        raw_area_per_sheet = raw_length * raw_width / 1000000.0
        internal_price = _rate(material, "internal_price_per_m2", warnings)
        external_price = _rate(material, "external_price_per_m2", warnings)
        group_material_internal = result["sheet_count"] * raw_area_per_sheet * internal_price
        group_material_external = result["sheet_count"] * raw_area_per_sheet * external_price
        material_internal += group_material_internal
        material_external += group_material_external
        edge_m = edge_lengths[group_key]
        group_edge_internal = edge_costs[group_key]['internal'] * batch_size
        group_edge_external = edge_costs[group_key]['external'] * batch_size
        edge_internal += group_edge_internal
        edge_external += group_edge_external
        measured = [item["measured_thickness_mm"] for item in grouped[group_key]]
        nesting.append({
            "material": material_name,
            "material_family": _material_identity(material_name, material)[0],
            "thickness_mm": thickness_mm,
            "measured_thickness_range_mm": [min(measured), max(measured)],
            "finish": finish,
            "grain": grain,
            "sheet_count": result["sheet_count"],
            "raw_yield": result["raw_yield"],
            "usable_yield": result["usable_yield"],
            "part_area_m2": result["part_area_m2"],
            "raw_area_m2": result["raw_area_m2"],
            "raw_length_mm": raw_length,
            "raw_width_mm": raw_width,
            "usable_area_m2": result["usable_area_m2"],
            "unplaced_count": len(result["unplaced"]),
            "internal_price_per_m2": internal_price,
            "external_price_per_m2": external_price,
            "material_internal_per_product": group_material_internal / float(batch_size),
            "material_external_per_product": group_material_external / float(batch_size),
            "edge_m_per_product": edge_m,
            "edge_internal_per_product": group_edge_internal / float(batch_size),
            "edge_external_per_product": group_edge_external / float(batch_size),
            "layouts": [sheet.placements for sheet in result["sheets"]],
            "candidate_count": result["candidate_count"],
            "strategy": result["strategy"],
        })

    packaging_cost = _packaging_cost(packaging, library)
    extra = extras or {}
    package_add=_number(extra.get('kit_pack_weight',0),'包装辅料重量',0)
    packaging_cost['weight_kg']+=package_add
    kit_names={'fix':'安装紧固件','supply':'装配辅料','route':'附加工艺人工','wrap':'包装辅料'}
    kit_cost={k:[_number(extra.get('kit_'+k+'_'+side,0),'补算费用',0)*batch_size for side in ('internal','external')] for k in kit_names if 'kit_'+k+'_internal' in extra}

    extra_internal = _number(extra.get("internal", 0), "额外内部成本", 0.0) * batch_size
    extra_external = _number(extra.get("external", 0), "额外外部成本", 0.0) * batch_size
    independent_internal = _number(extra.get("independent_internal", 0), "内部独立部件成本", 0.0) * batch_size
    independent_external = _number(extra.get("independent_external", 0), "外部独立部件成本", 0.0) * batch_size
    extra_weight = _number(extra.get("weight_kg", 0), "额外重量", 0.0)

    extra_weight+=_number(extra.get('kit_net_weight',0),'辅料重量',0)
    quote = library.get("quote", {})
    counted=sum(positive_integer(r.get('quantity',1),'数量') for r,res in zip(board_rows,resolved_bom) if policy.counted(library,res['material']))
    rule=policy.labor(quote,counted)
    regular={s:_number(extra.get('regular_labor_'+s,counted*rule[s]),'板件常规人工',0)*batch_size for s in ('internal','external')}
    labor_internal = regular['internal'] + rule['pack_internal']*batch_size
    labor_external = regular['external'] + rule['pack_external']*batch_size
    rule.update({s+'_regular_total':regular[s]/batch_size for s in regular})
    additions = {key: _number(extra.get(key, 0), key, 0) * batch_size for key in
                 ("purchase_internal", "purchase_external", "process_fee_internal", "process_fee_external", "process_labor_internal", "process_labor_external")}

    core_internal = material_internal + edge_internal + packaging_cost["internal"] * batch_size + extra_internal + labor_internal
    core_external = material_external + edge_external + packaging_cost["external"] * batch_size + extra_external + labor_external
    core_internal+=sum(v[0] for v in kit_cost.values())
    core_external+=sum(v[1] for v in kit_cost.values())
    core_internal += sum(additions[key] for key in additions if key.endswith("_internal"))
    core_external += sum(additions[key] for key in additions if key.endswith("_external"))
    mgmt_internal = _number(quote.get("internal_management", 0), "内部管理费率", 0.0)
    mgmt_external = _number(quote.get("external_management", 0), "外部管理费率", 0.0)
    profit_internal = _number(quote.get("internal_profit", 0), "内部利润率", 0.0)
    profit_external = _number(quote.get("external_profit", 0), "外部利润率", 0.0)
    vat = _number(quote.get("vat", 0.13), "增值税率", 0.0)
    if mgmt_internal + profit_internal >= 1 or mgmt_external + profit_external >= 1:
        raise QuoteError("管理费率与利润率之和必须小于 100%。")
    untaxed_internal = core_internal / (1.0 - mgmt_internal - profit_internal)
    untaxed_external = core_external / (1.0 - mgmt_external - profit_external)
    independent_total_internal = independent_internal * (1.0 + _number(quote.get("internal_independent_management", 0), "内部独立部件管理费", 0.0))
    independent_total_external = independent_external * (1.0 + _number(quote.get("external_independent_management", 0), "外部独立部件管理费", 0.0))
    pre_tax_internal = untaxed_internal + independent_total_internal
    pre_tax_external = untaxed_external + independent_total_external

    if unplaced:
        warnings.append("有 %d 件板件无法排入原板，报价不应直接对外使用。" % len(unplaced))
    for group in nesting:
        if group["raw_yield"] > EPS and group["raw_yield"] < 0.90:
            warnings.append("%s（%.3g mm）原板利用率 %.1f%%，低于 90%%，请复核木纹、板材组和工厂排版。" % (group["material"], group["thickness_mm"], group["raw_yield"] * 100.0))

    def per_product(value):
        return value / float(batch_size)

    # Share denominator is the final tax-inclusive price, not manufacturing cost.
    breakdown = []
    values = [
        ("板材（含整板余料）", material_internal, material_external, "prices"),
        ("封边", edge_internal, edge_external, "prices"),
        ("包装材料", packaging_cost["internal"] * batch_size, packaging_cost["external"] * batch_size, "rates"),
        ("板件常规人工", regular['internal'],regular['external'], "rates"),
        ("包装人工", rule['pack_internal']*batch_size,rule['pack_external']*batch_size,"rates"),
        ("五金 / 采购件（底表）", additions["purchase_internal"], additions["purchase_external"], "book"),
        ("特殊工艺费用", additions["process_fee_internal"], additions["process_fee_external"], "process"),
        ("特殊工艺人工", additions["process_labor_internal"], additions["process_labor_external"], "process"),
        ("单件附加费用（原属性）", extra_internal, extra_external, "bom"),
        ("管理费", untaxed_internal * mgmt_internal, untaxed_external * mgmt_external, "rates"),
        ("利润", untaxed_internal * profit_internal, untaxed_external * profit_external, "rates"),
        ("独立部件", independent_internal, independent_external, "bom"),
        ("独立部件管理费", independent_total_internal - independent_internal, independent_total_external - independent_external, "rates"),
        ("增值税", pre_tax_internal * vat, pre_tax_external * vat, "rates"),
    ]
    values[6:6]=[(kit_names[k],v[0],v[1],'kit') for k,v in kit_cost.items()]
    for name, internal, external, action in values:
        breakdown.append({"name": name, "internal": per_product(internal), "external": per_product(external),
                          "internal_share": internal / (pre_tax_internal * (1 + vat)) if pre_tax_internal > EPS else 0,
                          "external_share": external / (pre_tax_external * (1 + vat)) if pre_tax_external > EPS else 0,
                          "action": action})

    return {
        "version": VERSION,
        "batch_size": batch_size,
        "part_count_per_product": part_count,
        "nesting": nesting,
        "material_resolution": resolved_bom,
        "edge_price_details": edge_price_details,
        "warnings": warnings,
        "unplaced": [item["part_id"] for item in unplaced],
        "cost_per_product": {
            **{"kit_"+k+"_"+s:per_product(v[i]) for k,v in kit_cost.items() for i,s in enumerate(("internal","external"))},
            "board_material_internal": per_product(material_internal),
            "board_material_external": per_product(material_external),
            "edge_internal": per_product(edge_internal),
            "edge_external": per_product(edge_external),
            "packaging_internal": packaging_cost["internal"],
            "packaging_external": packaging_cost["external"],
            "labor_internal": per_product(labor_internal),
            "labor_external": per_product(labor_external),
            "extra_internal": per_product(extra_internal),
            "extra_external": per_product(extra_external),
            "purchase_internal": per_product(additions["purchase_internal"]),
            "purchase_external": per_product(additions["purchase_external"]),
            "process_fee_internal": per_product(additions["process_fee_internal"]),
            "process_fee_external": per_product(additions["process_fee_external"]),
            "process_labor_internal": per_product(additions["process_labor_internal"]),
            "process_labor_external": per_product(additions["process_labor_external"]),
            "untaxed_internal": per_product(pre_tax_internal),
            "untaxed_external": per_product(pre_tax_external),
            "taxed_internal": per_product(pre_tax_internal * (1.0 + vat)),
            "taxed_external": per_product(pre_tax_external * (1.0 + vat)),
        },
        "breakdown": breakdown, "labor_rule":rule,
        "share_denominator": "同口径每套含税总价",
        "batch_total": {"taxed_internal": pre_tax_internal * (1 + vat), "taxed_external": pre_tax_external * (1 + vat)},
        "weight_per_product": {
            "board_kg": board_weight,
            "extra_kg": extra_weight,
            "packaging_kg": packaging_cost["weight_kg"],
            "gross_kg": board_weight + extra_weight + packaging_cost["weight_kg"],
        },
        "packaging": packaging_cost["detail"],
    }
