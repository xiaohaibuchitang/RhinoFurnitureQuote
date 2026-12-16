"""Per-part edging references; never change board identity or nesting groups."""
import copy
import datetime
import json
import math
import re
import FurnitureCatalog as catalog

def number(value):
    if value is None or str(value).strip()=='':return None
    value=float(value)
    if not math.isfinite(value) or value<0:raise ValueError('封边价格/尺寸必须为有效的非负数字')
    return value

def decode(value):
    if not value:return {}
    result=json.loads(value) if isinstance(value,str) else copy.deepcopy(value)
    if not isinstance(result,dict):raise ValueError('封边引用记录损坏，请在问题页重新选择')
    return result

def edge_entity(lib,eid):
    e=lib.get('catalog',{}).get('entities',{}).get(eid)
    if not e or e.get('kind')!='edges' or e.get('unit')!='米':raise ValueError('封边来源不存在或单位不是元/米，请重新选择')
    return e

def entity_values(lib,e):
    return {s:catalog.selected_net(lib,e,s) for s in ('internal','external')}

def geometry(row,material,lib):
    g=decode(row.get('edge_geometry_json'))
    if g.get('mode')=='CATALOG':
        e=edge_entity(lib,g['source']);match=re.match(r'^\s*([\d.]+)\s*[*×xX]\s*([\d.]+)',e['code'])
        thick=e.get('thickness_mm');width=e.get('width_mm')
        if thick is None and match:thick=match.group(1)
        if width is None and match:width=match.group(2)
        return dict(thickness_mm=number(thick),width_mm=number(width),source=e['name'])
    if g.get('mode')=='MANUAL':return dict(thickness_mm=number(g.get('thickness_mm')),width_mm=number(g.get('width_mm')),source='本件手填封边规格')
    return dict(thickness_mm=material.get('edge_thickness_mm'),width_mm=material.get('edge_width_mm'),source='材料方案')

def resolve(row,material,lib):
    override=decode(row.get('edge_override_json'));g=decode(row.get('edge_geometry_json'))
    mode=override.get('mode','DEFAULT');confirmed=False;error='';source='材料方案封边价';source_id=''
    try:
        if mode=='MANUAL' or override.get('fixed'):
            values={s:number(override.get(s)) for s in ('internal','external')}
            confirmed=bool(override.get('confirmed'));source=override.get('source_name') or '本件手填封边价';source_id=override.get('source','')
        elif mode=='MATERIAL':
            source_id=override.get('source');m=lib.get('materials',{}).get(source_id)
            if m is None:raise ValueError('借价板材已不存在，请重新选择')
            values={s:number(m.get(s+'_edge_per_m')) for s in ('internal','external')}
            confirmed=all(v!=0 or s+'_edge_per_m' in m.get('confirmed_zero_prices',[]) for s,v in values.items())
            source='借用板材封边价：'+source_id
        elif mode=='CATALOG' or mode=='DEFAULT' and g.get('mode')=='CATALOG':
            source_id=override.get('source') if mode=='CATALOG' else g.get('source');e=edge_entity(lib,source_id)
            values=entity_values(lib,e);confirmed=True;source='封边条报价：'+e['name']
        else:
            values={s:number(material.get(s+'_edge_per_m')) for s in ('internal','external')}
            confirmed=all(v!=0 or s+'_edge_per_m' in material.get('confirmed_zero_prices',[]) for s,v in values.items())
            if g and material.get('catalog_plan') and not material['catalog_plan'].get('edge'):
                values=dict(internal=None,external=None)
    except (ValueError,KeyError) as ex:
        values=dict(internal=None,external=None);error=str(ex)
    missing=[s for s,v in values.items() if v is None or v==0 and not confirmed]
    return dict(values,source=source,source_id=source_id,unit='元/米',mode=mode,confirmed=confirmed,missing=missing,error=error,
                recorded=override.get('updated',''),fixed=bool(override.get('fixed')))

def candidates(lib):
    result=[]
    for name,m in sorted(lib.get('materials',{}).items()):
        item=resolve(dict(edge_override_json=dict(mode='MATERIAL',source=name)),m,lib)
        if item['internal'] is not None or item['external'] is not None:
            result.append(dict(key='MATERIAL|'+name,mode='MATERIAL',source=name,name='板材 '+name,**{s:item[s] for s in ('internal','external')}))
    for eid,e in sorted(lib.get('catalog',{}).get('entities',{}).items()):
        if e.get('kind')=='edges' and e.get('unit')=='米':
            values=entity_values(lib,e)
            if any(v is not None for v in values.values()):result.append(dict(key='CATALOG|'+eid,mode='CATALOG',source=eid,name='封边条 '+e['name'],**values))
    return result

def build(lib,key=None,manual=None,fixed=False,confirmed=False,note=''):
    if manual is not None:
        record=dict(mode='MANUAL',source='',source_name='本件手填封边价',confirmed=bool(confirmed),fixed=True,**manual)
    else:
        candidate=next((x for x in candidates(lib) if x['key']==key),None)
        if candidate is None:raise ValueError('请选择有报价的封边来源')
        current=resolve(dict(edge_override_json=dict(mode=candidate['mode'],source=candidate['source'])),{},lib)
        if current['missing']:raise ValueError('该来源缺少有效内部/外部报价，请选择其他来源或手填并确认零价')
        record={k:candidate[k] for k in ('mode','source','internal','external')}
        record.update(source_name=candidate['name'],fixed=bool(fixed),confirmed=True)
    record.update(unit='元/米',updated=datetime.datetime.now().isoformat(timespec='seconds'),note=note)
    resolved=resolve(dict(edge_override_json=record),{},lib)
    if resolved['missing']:raise ValueError('内部/外部封边价需填写；确实为0请明确确认')
    for side in ('internal','external'):record[side]=resolved[side]
    return record
