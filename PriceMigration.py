#! python 3
# -*- coding: utf-8 -*-
"""Source-linked historic prices. No Excel or Rhino dependency at runtime."""
import copy
import datetime
import math

VERSION = '0.5.0'
UNIT_ALIASES = {'Pcs': '件', 'pcs': '件', 'm³': '立方米', 'm3': '立方米', '平方': '平方米', '㎡': '平方米', 'kg': '千克', '公斤': '千克', 'm': '米'}


def unit(text):
    text = str(text or '').strip().replace('元/', '')
    return UNIT_ALIASES.get(text, text)


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError):
        return None


def source_value(library, key, untaxed=False):
    record = library['source_prices'][key]
    result = number(record.get('value'))
    if result is None:
        raise ValueError(record['source'] + ' 缺少有效价格，请在原表价格全集修正')
    if untaxed:
        tax = record.get('tax')
        if tax is None:
            raise ValueError(record['source'] + ' 税口径未确认；请先在原表价格全集确认税率')
        result /= 1 + float(tax)
    return result


def sync(library):
    """Only bound fields follow source edits; direct overrides are detached."""
    for scope in ('materials', 'purchases', 'processes', 'packaging'):
        items = [library.get(scope, {})] if scope == 'packaging' else library.get(scope, {}).values()
        for item in items:
            for field, link in item.get('source_links', {}).items():
                if field in item.get('manual_fields', []):
                    continue
                try:
                    item[field] = source_value(library, link['id'], link.get('untaxed', True)) * link.get('factor', 1)
                except ValueError:
                    item[field] = None
    for material in library.get('materials', {}).values():
        config = material.get('composition')
        if not config:
            continue
        for side in ('internal', 'external'):
            field = side + '_price_per_m2'
            edgefield = side + '_edge_per_m'
            try:
                total = source_value(library, config['base'][side], True)
                total += source_value(library, config['press'][side], True)
                front = source_value(library, config['finish'][side], True)
                total += front
                if config['sides'] == '双贴':
                    total += front
                elif config['sides'] == '双贴（背平衡纸）':
                    total += source_value(library, config['balance'][side], True)
                if field not in material.get('manual_fields', []):
                    material[field] = total / (material['raw_length_mm'] * material['raw_width_mm'] / 1e6)
                if edgefield not in material.get('manual_fields', []):
                    material[edgefield] = source_value(library, config['edge'][side], True)
            except ValueError:
                if field not in material.get('manual_fields', []):
                    material[field] = None
    return library


def detach(library, path):
    if path[0] in ('materials', 'purchases', 'processes') and len(path) == 3:
        item = library[path[0]][path[1]]
    elif path[0] == 'packaging' and len(path) == 2:
        item = library['packaging']
    else:
        return
    item.setdefault('manual_fields', [])
    if path[-1] not in item['manual_fields']:
        item['manual_fields'].append(path[-1])


def compose(library, code, base, finish, press, edge, sides, density=None):
    """Use explicit press choice: do not infer manufacturing from a colour name."""
    if not str(code).strip() or sides not in ('单贴', '双贴', '双贴（背平衡纸）'):
        raise ValueError('请输入唯一板材规格名称并选择单双面')
    candidate = copy.deepcopy(library)
    catalog = candidate['board_components']
    b, f, p, e = (catalog[kind][key] for kind, key in (('bases', base), ('finishes', finish), ('presses', press), ('edges', edge)))
    old = candidate['materials'].get(code, {})
    mass = number(density) if density is not None else b.get('density_kg_m3')
    if mass is None or mass <= 0:
        raise ValueError('原表未提供该基材密度；请填写工厂确认密度后保存')
    item = dict(old, family=b['family'], thickness_mm=b['thickness_mm'], raw_length_mm=2440,
                raw_width_mm=1220, density_kg_m3=mass, base_only=False, manual_fields=[],
                source='原表组合：基材+压贴+正面+背面；封边另按米。历史参考价', updated='',
                composition=dict(base=b['refs'], finish=f['refs'], press=p['refs'], edge=e['refs'],
                                 balance=catalog['balance'], sides=sides),
                composition_description='%s / %s / %s / %s / %s' % (base, finish, sides, press, edge))
    candidate['materials'][code] = item
    sync(candidate)
    for side in ('internal', 'external'):
        if item.get(side + '_price_per_m2') is None:
            raise ValueError('组合引用缺价或税率未确认；请先修正原表价格')
    return candidate


def select_packaging(library, carton, foam, corner):
    candidate = copy.deepcopy(library)
    selected = candidate['packaging'].setdefault('selected', {})
    for kind, key, expected, field in [('carton', carton, '平方米', 'carton_{}_per_m2'),
                                     ('foam', foam, '立方米', 'foam_{}_per_m3'),
                                     ('corner', corner, '个', 'corner_{}_each')]:
        item = candidate['packaging_catalog'][key]
        if unit(item['unit']) != expected or item.get('kind') != kind:
            raise ValueError('包材单位不匹配：' + key)
        for side in ('internal', 'external'):
            target = field.format(side)
            candidate['packaging'].setdefault('source_links', {})[target] = dict(id=item['refs'][side], untaxed=True)
            candidate['packaging']['manual_fields'] = [f for f in candidate['packaging'].get('manual_fields', []) if f != target]
        selected[kind] = key
    c = candidate['packaging_catalog'][carton]
    f = candidate['packaging_catalog'][foam]
    candidate['packaging']['carton_kg_per_m2'] = c.get('density', 0) / 1000
    candidate['packaging']['foam_density_kg_m3'] = f.get('density', 0)
    candidate['packaging']['source'] = '原表包材历史价；纸箱/泡沫/护角由用户选择规格'
    return sync(candidate)


def confirm_source(library, key, value, tax, note):
    candidate = copy.deepcopy(library)
    if number(value) is None or number(tax) is None or float(tax) >= 1:
        raise ValueError('价格须为非负数字，税率填0或0.13等小数')
    record = candidate['source_prices'][key]
    record.update(value=float(value), tax=float(tax), updated=datetime.date.today().isoformat(), review_note=note)
    return sync(candidate)
