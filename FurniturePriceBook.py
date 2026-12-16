#! python 3
# -*- coding: utf-8 -*-
"""Versioned, Rhino-independent price book and explicit process routing.

All money is UNTAXED CNY. A blank rate is missing, never a free operation.
Routing quantity is per physical piece; BOM quantity is multiplied exactly once.
"""
import copy
import datetime
import json
import QuotePolicy080 as policy
import math
import PriceMigration as migration
import FurnitureCatalog as catalog
import FurnitureBOMChoices as bomchoices

VERSION = "1.1.0"
UNITS = ["件", "套", "对", "米", "平方米", "立方米", "千克", "吨", "小时", "孔", "焊点", "次", "个", "块", "根", "边", "包", "厘米", "张", "角部", "秒", "克", "月", "平米", "面积", "道"]
RATE_FIELDS = ("internal_fee", "external_fee", "internal_labor", "external_labor")
RATE_TITLES = ("内部工艺费", "外部工艺费", "内部人工", "外部人工")
SPECIAL_WORDS = ("雕刻", "开槽", "异形", "吸塑", "喷漆", "拼框", "斜切", "焊接", "折弯", "CNC")
SEED_PROCESSES = [
    ("CARVE", "雕刻", "件"), ("GROOVE", "开槽", "米"),
    ("SHAPED_EDGE", "异形封边", "米"), ("HOLE", "挖孔", "孔"),
    ("MITER", "斜切", "次"), ("FRAME", "拼框装配", "件"),
    ("VACUUM", "吸塑", "平方米"), ("PAINT", "喷漆", "平方米"),
    ("WELD", "焊接", "焊点"), ("BEND", "折弯", "次")]


class PriceBookError(ValueError):
    pass


def numeric(value, title, minimum=0, optional=False):
    if value is None or str(value).strip() == "":
        if optional:
            return None
        raise PriceBookError(title + "不能为空")
    try:
        result = float(value)
    except (ValueError, TypeError):
        raise PriceBookError(title + "必须是数字")
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        raise PriceBookError(title + "必须是有效的非负数字")
    return result



def _upgrade_template_fields(result):
    # Use the shared prefix in pre-1.1 price libraries to preserve labor and carton rules.
    quote = result.get('quote', {})
    materials = result.get('materials', {})
    for key in list(quote):
        if not key.endswith('_counted') or key == 'template_counted':
            continue
        prefix = key[:-len('_counted')]
        if not prefix or not isinstance(quote[key], list):
            continue
        rules = [result.get(section, {}) for section in ('settings', 'packaging')]
        if not any(prefix + '090' in section for section in rules):
            continue
        quote.setdefault('template_counted', quote.pop(key))
        for section in rules:
            old = prefix + '090'
            if old in section:
                section.setdefault('template090', section.pop(old))
        for row in materials.values():
            old = prefix + '_known'
            if old in row:
                row.setdefault('template_known', row.pop(old))
        meta = result.get('migration')
        if isinstance(meta, dict):
            meta.update(source_name='核价模板 V3.7F24', source_path='', snapshot_file='PricingSourceSnapshot.json')


def normalize(library):
    result = copy.deepcopy(library)
    _upgrade_template_fields(result)
    result["schema_version"] = "3.0" if result.get('migration') else "2.0"
    result.setdefault("purchases", {})
    processes = result.setdefault("processes", {})
    for code, name, unit in SEED_PROCESSES:
        if code not in processes:
            processes[code] = dict(name=name, unit=unit, confirmed=False,
                                   source="原模板工艺类别；待工厂询价", updated="",
                                   **{field: None for field in RATE_FIELDS})
    result.setdefault("price_reviews", {})
    result.setdefault("settings", {}).setdefault("price_valid_days", 90)
    if 'catalog' in result:catalog.apply(result)
    return result


def routes(row):
    value = row.get("processes", row.get("process_json", ""))
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            raise PriceBookError("特殊工艺记录损坏，请在工艺页重新编辑")
    if not isinstance(value, list) or any(not isinstance(line, dict) for line in value):
        raise PriceBookError("工艺清单必须是工序列表")
    return copy.deepcopy(value)


def _flag(value):
    return str(value).strip().lower() in ("true", "1", "yes", "是")


def process_required(row):
    explicit = _flag(row.get("special_required", False))
    if explicit:
        return True
    if _flag(row.get("process_reviewed", False)):
        return False
    finish = str(row.get("finish", "")).upper()
    return any(word.upper() in finish for word in SPECIAL_WORDS)


def process_line(line, library):
    """Independent overrides may fully price an unregistered process."""
    code = str(line.get("code", "")).strip()
    if not code:
        raise PriceBookError("工艺编号不能为空")
    master = library.get("processes", {}).get(code)
    unit = str(line.get("unit") or (master or {}).get("unit", "件"))
    if unit not in UNITS:
        raise PriceBookError("不支持的工艺计价单位：" + unit)
    if master and unit != master.get("unit"):
        raise PriceBookError("工序单位与底表不一致，请同步修改用量和单位后再保存")
    if master and master.get('pricing_mode')=='bundle' and line.get('pricing_mode')!='split':
        if any(numeric(line.get(k),'单件人工',optional=True) not in (None,0) for k in ('internal_labor','external_labor')):
            raise PriceBookError('整项工序价已含人工；分开报价请勾选本零件分项计价，避免重复计人工')
    if master and master.get('pricing_mode')=='bundle' and line.get('pricing_mode')=='split':
        if any(numeric(line.get(k),'分项覆盖价',optional=True) is None for k in RATE_FIELDS):
            raise PriceBookError('整项工序改为分项报价时，必须明确四项覆盖价（已含/不收费填0并确认）')
    quantity = numeric(line.get("quantity"), "每件工艺工作量", .000000001)
    rates, missing, sources = {}, [], {}
    for key, title in zip(RATE_FIELDS, RATE_TITLES):
        own = numeric(line.get(key), title, optional=True)
        value = own if own is not None else numeric((master or {}).get(key), title, optional=True)
        review = library.get("price_reviews", {}).get(json.dumps(("processes", code, key), ensure_ascii=False), {})
        confirmed = _flag(line.get("confirmed", False)) if own is not None else (_flag((master or {}).get("confirmed", False)) or review.get("zero_confirmed", False))
        if value is None or (value == 0 and not confirmed):
            missing.append(title + ("未填写" if value is None else "为0且未确认"))
        rates[key], sources[key] = value, "单件覆盖" if own is not None else "价格底表"
    if code in {'TPL-'+str(n) for n in range(205,214)} and master and master.get('pricing_mode')=='bundle' and line.get('pricing_mode')!='split':
        for side in ('internal','external'):
            rates[side+'_labor'],rates[side+'_fee']=rates[side+'_fee'],0
            sources[side+'_labor']=sources[side+'_fee']+' · 整项人工'
    return dict(code=code, name=str(line.get("name") or (master or {}).get("name") or code),
                unit=unit, quantity=quantity, rates=rates, rate_sources=sources,
                missing=missing, unregistered=master is None,
                note=str(line.get("note", "")))


def evaluate(rows, library):
    """Return per-product costs and actionable diagnostics, not fake totals."""
    extras = {k: 0.0 for k in ("purchase_internal", "purchase_external", "process_fee_internal",
              "process_fee_external", "process_labor_internal", "process_labor_external",
              "independent_internal", "independent_external", "weight_kg",
              "regular_labor_internal", "regular_labor_external")}
    details, issues = [], []
    q = library.get("quote", {})
    counts = []
    for row in rows:
        quantity = numeric(row.get("quantity", 1), "BOM数量", 1)
        if quantity != int(quantity):
            raise PriceBookError("BOM数量必须是正整数")
        counts.append(int(quantity))
    def eligible(row):
        return row.get('role','BOARD')=='BOARD' and policy.counted(library,row.get('resolved_material') or row.get('material',''))
    board_count = sum(qty for row, qty in zip(rows, counts) if eligible(row))
    rule=policy.labor(q,board_count)
    base_internal=rule['internal']
    labor_lines=[]
    for row, qty in zip(rows, counts):
        part = str(row.get("part_id", ""))
        def issue(kind, message, blocking=False):
            issues.append(dict(kind=kind, message=message, object_id=str(row.get("object_id", "")),
                               part_id=part, blocking=blocking, action="process"))
        if 'geometry_state' in row:
            for item in bomchoices.validate(row,library,None):
                issue(item['kind'],item['message'],item['blocking']);issues[-1]['action']='bom'
        if row.get('price_review')=='FACTORY':
            try:missing=policy.audit_row(row,library,catalog)
            except (TypeError,KeyError,ValueError,AttributeError):missing=[('','','引用信息无效，请检查工序或封边设置')]
            for eid,field,reason in missing:
                issue('工厂价未落实',reason,False)
                issues[-1].update(action='prices',material=eid+'|'+field)
        if row.get('role', 'BOARD') == 'BOARD':
            material = library.get('materials', {}).get(row.get('resolved_material') or row.get('material'), {})
            if material.get('base_only'):
                issue('板材工艺未组合', '当前仅有基材价；请在价格底表“组合成品板价”选择饰面、压贴、封边，再将BOM关联到新规格')
                issues[-1]['action'] = 'prices'
            p=material.get('catalog_plan')
            if material.get('plan_error'):
                issue('材料方案待确认',material['plan_error'],True);issues[-1]['action']='prices'
            if p and row.get('edge_rule','无')!='无' and not p.get('edge') and not row.get('edge_geometry_json'):
                issue('未选封边','BOM要求封边，请在产品材料方案选择封边条，或将本板件明确设为无封边',True)
                issues[-1]['action']='prices'
        try:
            included=any(library.get('processes',{}).get(line.get('code'),{}).get('includes_regular_labor') for line in routes(row))
        except PriceBookError:included=False
        for side, base in (("internal", base_internal), ("external", q.get("external_board_labor", 0))):
            override = numeric(row.get("labor_" + side + "_override"), "单件常规人工", optional=True)
            rate = override if override is not None else (numeric(base, "常规板件人工") if eligible(row) and not included else 0)
            if included and rate>0:issue('人工重复计费','全工序已含常规人工，请将本零件常规人工覆盖为0或修正工序包含范围',True)
            extras["regular_labor_" + side] += rate * qty
            labor_lines.append(dict(part=part,side=side,quantity=qty,rate=rate,amount=rate*qty,source='单件覆盖' if override is not None else '工序已含' if included else '常规计件' if eligible(row) else '原表不计件' if row.get('role','BOARD')=='BOARD' else '非板件'))
        purchase = str(row.get("purchase_item", "")).strip()
        if purchase:
            item = library.get("purchases", {}).get(purchase)
            if row.get("role", "BOARD") == "BOARD":
                issue("物料关联错误", "板件已经按整板核算，不能再关联采购件重复计费", True)
            elif item is None:
                issue("物料缺价", "采购件 %s 未入底表，请新增或改正关联编号" % purchase)
            else:
                if item.get('review_required'):
                    issue('采购单位待复核', '原表高额件价与钢材吨价可能混用；请修改物料定义中的价格、单位和重量并确认', True)
                usage_raw = row.get("purchase_usage")
                usage = numeric(1 if usage_raw is None or str(usage_raw).strip() == "" else usage_raw, "每件采购物料用量", .000000001)
                target = "independent_" if item.get("independent", False) else "purchase_"
                for side in ("internal", "external"):
                    value = numeric(item.get(side), "采购件价格", optional=True)
                    review = library.get("price_reviews", {}).get(json.dumps(("purchases", purchase, side), ensure_ascii=False), {})
                    if value is None or (value == 0 and not (_flag(item.get("confirmed", False)) or review.get("zero_confirmed", False))):
                        issue("物料缺价", "%s %s价格未填写或零价未确认" % (purchase, side))
                    extras[target + side] += (value or 0) * usage * qty
                mass = numeric(item.get("weight_kg"), "采购件单重", optional=True)
                if (mass is None or mass<=0) and numeric(row.get("weight_kg", 0), "单件重量") == 0:
                    issue("物料重量", purchase + " 缺少单件重量")
                # A deliberate per-object manual weight takes precedence.
                if numeric(row.get("weight_kg", 0), "单件重量") == 0:
                    extras["weight_kg"] += (mass or 0) * usage * qty
        try:
            routing = routes(row)
            if process_required(row) and not routing:
                issue("特殊工艺未配置", "【特殊工艺待核价】%s：请添加工序、工作量、工艺费和人工" % part)
            for raw in routing:
                line = process_line(raw, library)
                if line["missing"]:
                    issue("特殊工艺缺价", "【特殊工艺缺价】%s：%s" % (line["name"], "、".join(line["missing"])))
                detail = dict(line, part_id=part, bom_quantity=qty)
                for side in ("internal", "external"):
                    for kind in ("fee", "labor"):
                        amount = (line["rates"][side + "_" + kind] or 0) * line["quantity"] * qty
                        extras["process_" + kind + "_" + side] += amount
                        detail[side + "_" + kind + "_amount"] = amount
                details.append(detail)
        except PriceBookError as error:
            issue("工艺记录错误", str(error), True)
    weight_issues=[i for i in issues if i['kind']=='物料重量']
    return dict(extras=extras, details=details, issues=issues,labor_lines=labor_lines,
                incomplete=any(i not in weight_issues for i in issues),weight_complete=not weight_issues)


def entries(library, rows=()):
    """One editable scalar per bottom-table row: no hidden price cells."""
    used = {}
    for row in rows:
        for scope, key in (("materials", row.get("resolved_material", row.get("material", ""))),
                           ("purchases", row.get("purchase_item", ""))):
            if scope == 'materials' and row.get('role','BOARD') != 'BOARD':
                continue
            used[(scope, key)] = used.get((scope, key), 0) + 1
        try:
            for line in routes(row):
                key = ("processes", line.get("code", ""))
                used[key] = used.get(key, 0) + 1
        except PriceBookError:
            pass
    result = []
    def add(scope, code, field, category, name, title, unit, allow_zero=False):
        path = (scope, code, field) if code else (scope, field)
        parent = library.get(scope, {}).get(code, {}) if code else library.get(scope, {})
        value = parent.get(field)
        invalid = False
        try:
            parsed_value = numeric(value, title, optional=True)
        except PriceBookError:
            invalid, parsed_value = True, None
        review = library.get("price_reviews", {}).get(json.dumps(path, ensure_ascii=False), {})
        confirmed = _flag(parent.get("confirmed", False)) or review.get("zero_confirmed", False) or allow_zero
        missing = invalid or parsed_value is None or (parsed_value == 0 and not confirmed)
        updated = review.get("updated") or parent.get("updated", "")
        review_reason = "未记录更新日期" if not updated else ""
        if updated:
            try:
                age = (datetime.date.today() - datetime.date.fromisoformat(updated[:10])).days
                limit = numeric(library.get("settings", {}).get("price_valid_days", 90), "价格复核天数")
                if age < 0:
                    review_reason = "更新日期在未来"
                elif limit > 0 and age > limit:
                    review_reason = "超过%g天未复核" % limit
            except (ValueError, TypeError):
                review_reason = "更新日期无法识别"
        result.append(dict(path=path, category=category, code=code, name=name, title=title, unit=unit,
                           value=value, missing=missing, needs_update=missing or bool(review_reason), review_reason=review_reason, updated=updated,
                           source=review.get("source") or parent.get("source", ""), used=used.get((scope, code), 0)))
    for code, m in sorted(library.get("materials", {}).items()):
        for field, title, unit in [("internal_price_per_m2", "内部板价", "元/平方米"), ("external_price_per_m2", "外部板价", "元/平方米"),
                                   ("internal_edge_per_m", "内部封边", "元/米"), ("external_edge_per_m", "外部封边", "元/米"),
                                   ("density_kg_m3", "密度", "kg/立方米"), ("raw_length_mm", "原板长", "mm"), ("raw_width_mm", "原板宽", "mm")]:
            add("materials", code, field, "封边" if "edge" in field else "板材", code, title, unit)
    for code, item in sorted(library.get("purchases", {}).items()):
        for field, title, unit in [("internal", "内部采购价", "元/" + item.get("unit", "件")), ("external", "外部采购价", "元/" + item.get("unit", "件")), ("weight_kg", "单件重量", "kg")]:
            add("purchases", code, field, "五金/采购件", item.get("name", code), title, unit)
    for code, item in sorted(library.get("processes", {}).items()):
        for field, title in zip(RATE_FIELDS, RATE_TITLES):
            add("processes", code, field, "特殊工艺人工" if "labor" in field else "特殊工艺费用", item.get("name", code), title, "元/" + item.get("unit", "件"))
    for field, title, unit in [("carton_internal_per_m2", "内部纸箱价", "元/平方米"), ("carton_external_per_m2", "外部纸箱价", "元/平方米"),
                               ("foam_internal_per_m3", "内部泡沫价", "元/立方米"), ("foam_external_per_m3", "外部泡沫价", "元/立方米"),
                               ("corner_internal_each", "内部护角", "元/个"), ("corner_external_each", "外部护角", "元/个"),
                               ("carton_kg_per_m2", "纸板克重换算", "kg/平方米"), ("foam_density_kg_m3", "泡沫密度", "kg/立方米"),
                               ("carton_area_factor", "纸箱面积系数", "系数"), ("foam_fill_ratio", "泡沫填充率", "比例")]:
        add("packaging", "", field, "包材", "包装材料与规则", title, unit)
    for field, title, unit in [("internal_board_labor", "内部常规板件人工", "元/件"), ("internal_board_labor_high", "内部多板件人工", "元/件"),
                               ("external_board_labor", "外部板件人工", "元/件"), ("labor_high_threshold", "多板件阈值", "件"),
                               ("pack_labor_internal", "内部包装人工", "元/套"), ("pack_labor_external", "外部包装人工", "元/套"),
                               ("internal_management", "内部管理费率", "比例"), ("external_management", "外部管理费率", "比例"),
                               ("internal_profit", "内部利润率", "比例"), ("external_profit", "外部利润率", "比例"),
                               ("internal_independent_management", "内部独立部件管理费", "比例"), ("external_independent_management", "外部独立部件管理费", "比例"), ("vat", "销售税率", "比例")]:
        add("quote", "", field, "常规人工" if "labor" in field else "报价参数", "工厂人工与报价规则", title, unit, True)
    add("settings", "", "price_valid_days", "报价参数", "价格复核规则", "价格复核间隔（0关闭过期提醒）", "天", True)
    return result


def validate_library(library):
    for side in ("internal", "external"):
        q = library.get("quote", {})
        if numeric(q.get(side + "_management", 0), "管理费率") + numeric(q.get(side + "_profit", 0), "利润率") >= 1:
            raise PriceBookError("管理费率与利润率之和必须小于100%")
    threshold = numeric(library.get("quote", {}).get("labor_high_threshold", 20), "多板件阈值", 1)
    if threshold != int(threshold):
        raise PriceBookError("多板件阈值必须是正整数")


def batch_update(library, selected, mode, value, source="", zero_confirmed=False):
    """Pure staging: validate ALL changes before disk or in-memory mutation."""
    if not selected:
        raise PriceBookError("请先选择需要修改的底表行")
    amount = numeric(value, "调整数值", None if mode == "percent" else 0)
    if mode not in ("replace", "multiply", "percent"):
        raise PriceBookError("未知调价方式")
    if mode == "replace" and len({entry["unit"] for entry in selected}) > 1:
        raise PriceBookError("不同单位不能统一设成同一个数；请选择相同单位，或使用乘系数/百分比调价")
    candidate = copy.deepcopy(library)
    for entry in selected:
        path = tuple(entry["path"])
        parent = candidate
        for key in path[:-1]:
            parent = parent[key]
        old = numeric(parent.get(path[-1]), "原单价", optional=True) if mode != "replace" else None
        if mode != "replace" and old is None:
            raise PriceBookError("缺价项目不能按比例调价，请先填写具体价格")
        new = amount if mode == "replace" else old * (amount if mode == "multiply" else 1 + amount / 100)
        minimum = .001 if path[-1] in ("raw_length_mm", "raw_width_mm") else 0
        new = numeric(new, entry["title"], minimum)
        if entry["unit"] == "比例" and new >= 1:
            raise PriceBookError("比例必须小于1，例如13%请填0.13")
        parent[path[-1]] = new
        migration.detach(candidate, path)
        if path[0] == 'source_prices':
            parent['updated'] = datetime.date.today().isoformat()
            parent['review_note'] = source
        candidate.setdefault("price_reviews", {})[json.dumps(path, ensure_ascii=False)] = dict(
            updated=datetime.date.today().isoformat(), source=source, zero_confirmed=bool(zero_confirmed))
    validate_library(candidate)
    return migration.sync(candidate)
