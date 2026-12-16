"""0.8 policies. No Rhino import or disk writes."""
import datetime
import json
import math

LABOR = ['整套换档（沿用原表）','超出部分降价','固定单价','分包按低档单价']
PACK = ['每套固定人工','1～2 件板加打包费','包装人工已含']
BOX = ['表面积估算','顶部中封箱','天地盖']
FIELDS = dict(internal='内部',external='外部',internal_fee='内部工艺费',external_fee='外部工艺费',internal_labor='内部人工',external_labor='外部人工')

def amount(q,k,default=0):
    n=float(q.get(k,default))
    if not math.isfinite(n) or n<0:raise ValueError('人工参数必须是非负有限值 '+k)
    return n

def counted(lib,name):
    allowed=lib.get('quote',{}).get('template_counted')
    if not allowed:return True
    m=lib.get('materials',{}).get(name,{})
    base=m.get('catalog_plan',{}).get('base') or ''
    code=base.split(':',1)[-1] if base else name
    # New board codes outside the original table must be checked separately.
    return code in allowed or (not m.get('template_known') and not lib.get('materials',{}).get(code,{}).get('template_known'))

def labor(q,count):
    threshold=amount(q,'labor_high_threshold',20)
    if threshold<1 or not threshold.is_integer():raise ValueError('多板件阈值必须是正整数')
    mode=q.get('labor_mode080',LABOR[0])
    pack=q.get('pack_mode080',PACK[0])
    if mode not in LABOR or pack not in PACK:raise ValueError('请重新选择人工规则')
    regular=amount(q,'internal_board_labor')
    discount=amount(q,'internal_board_labor_high')
    low=(count if count>threshold else 0,max(0,count-threshold),0,count)[LABOR.index(mode)]
    avg=((count-low)*regular+low*discount)/count if count else 0
    res=dict(mode=mode,pack_mode=pack,count=count,threshold=int(threshold),low_count=int(low),
             internal=avg,external=amount(q,'external_board_labor'))
    for side in ('internal','external'):
        base=amount(q,'pack_labor_'+side)
        small=amount(q,'small_pack_'+side) if pack==PACK[1] and 0<count<3 else 0
        res['pack_'+side]=0 if pack==PACK[2] else base+small
    return res

def carton(p,l,w,h):
    mode=p.get('carton_mode080',BOX[0])
    if mode not in BOX:raise ValueError('请选择有效箱型')
    if mode==BOX[0]:return 2*(l*w+l*h+w*h)*amount(p,'carton_area_factor',1.08)/1e6
    if mode==BOX[2] and p.get('template090'):
        def area(a,b,c):return (a+2*c)*(2*b+2*c)-a*b
        if min(l-10,w-10,h-5)<=0:raise ValueError('天地盖外尺寸过小，请核对长宽高')
        return (area(l,w,h)+area(l-10,w-10,h-5))/1e6
    return ((l+2*h)*(2*w+2*h)-(l*w if mode==BOX[2] else 0))/1e6

def date_reason(q,days):
    text=str(q.get('quote_date') or '').strip()
    try:
        day=datetime.date.fromisoformat(text)
        if day.isoformat()!=text:raise ValueError()
    except ValueError:return '缺报价日期 YYYY-MM-DD'
    age=(datetime.date.today()-day).days
    if age<0:return '报价日期晚于今天'
    if days and age>days:return '报价已超过 %g 天'%days
    return ''

def proof(q,days):
    if not q.get('factory080'):return '未关联工厂询价版本'
    if not str(q.get('supplier') or '').strip():return '缺工厂或供应商'
    return date_reason(q,days)

def entity_fields(e):
    return list(FIELDS)[2:] if e.get('pricing_mode')=='split' else ['internal','external']

def audit_row(row,lib,cat):
    """Follow only components charged to the row, including indirect prices."""
    if row.get('price_review')!='FACTORY' or not lib.get('catalog'):return []
    c=lib['catalog'];es=c['entities'];targets={};errors=[]
    def add(eid,keys=None):
        if not eid:return
        e=es.get(eid)
        if not e:errors.append(('', '', '物料未入底表 '+str(eid)));return
        for f in (entity_fields(e) if keys is None else keys):targets[eid,f]=e
    def material(code,only_edge=False):
        m=lib.get('materials',{}).get(code,{})
        plan=m.get('catalog_plan',{})
        if only_edge:
            if plan.get('edge'):add(plan['edge'])
            else:errors.append(('','','封边未关联报价，请选封边条或改用参考价'))
            return
        if plan.get('fixed_rates'):errors.append(('','','方案为固定价，请在方案库改为联动计价'))
        add(plan.get('base') or 'boards:'+code)
        if plan.get('mode')=='加工基材':
            for k in ('front','back','press'):add(plan.get(k))
    if row.get('role','BOARD')=='BOARD':
        code=row.get('resolved_material') or row.get('material','')
        material(code)
        if row.get('edge_rule','无')!='无':
            def decode(key):
                v=row.get(key) or {}
                return json.loads(v) if isinstance(v,str) else v
            o=decode('edge_override_json');g=decode('edge_geometry_json')
            mode=o.get('mode','DEFAULT')
            if o.get('fixed') or mode=='MANUAL':errors.append(('','','封边为手填或固定价，请切换联动报价'))
            elif mode=='MATERIAL':material(o['source'],True)
            elif mode=='CATALOG':add(o['source'])
            elif g.get('mode')=='CATALOG':add(g['source'])
            else:material(code,True)
    elif row.get('purchase_item'):
        key=row['purchase_item']
        add(c['aliases'].get(key) or lib.get('purchases',{}).get(key,{}).get('catalog_entity') or
            next((i for i,e in es.items() if e['kind']=='purchases' and e['code']==key),key))
    else:errors.append(('','','手填部件未关联采购报价，请关联采购件或选参考价'))
    for field in ('extra_internal','extra_external','independent_internal','independent_external'):
        if float(row.get(field) or 0)>0:
            errors.append(('','','存在手填附加费，请核对后改为参考价或关联到底表'));break
    raw=row.get('process_json') or row.get('processes') or []
    for line in json.loads(raw) if isinstance(raw,str) else raw:
        if any(line.get(f) not in (None,'') for f in list(FIELDS)[2:]):
            errors.append(('','','工序含手填覆盖，请改为底表工序价或参考价'))
        else:add('processes:'+line.get('code',''))
    for (eid,f),e in targets.items():
        q=c['quotes'].get(e.get('selected',{}).get(f),{})
        try:
            if not q:raise ValueError('尚未选用报价')
            if q.get('entity')!=eid or q.get('target')!=f:raise ValueError('报价与物料或内外口径不符')
            cat.quote_net(q,e)
            reason=proof(q,lib.get('settings',{}).get('price_valid_days',90))
        except (ValueError,TypeError) as exc:reason=str(exc)
        if reason:errors.append((eid,f,e['code']+' · '+FIELDS[f]+' · '+reason))
    return errors

def ignored_key(i):
    return (i['kind'],i.get('object_id',''),i.get('material',''),i['message'])

def compatible(rows,material,settings):
    if not rows:raise ValueError('请先选择板件')
    if material.get('plan_error'):raise ValueError(material['plan_error'])
    wrong=[r['part_id'] for r in rows if r.get('role')!='BOARD' or abs(float(r['thickness_mm'])-float(material['thickness_mm']))>settings.get('thickness_tolerance_mm',.25)+1e-7]
    if wrong:raise ValueError('请按同厚度选板件。以下部件不匹配，未关联：'+'、'.join(wrong[:5]))
    return True

def preset_data():
    # Explicit examples built only from existing priced components.
    for t,role in [(12,'层板'),(15,'柜体'),(18,'柜体')]:
        for color,finish in [('素色','暖白WH（小浮雕） · 素色'),('木纹','浅橡木QX（无光微麻） · 木纹')]:
            yield '参考·%s %dmm 刨花板 双贴%s'%(role,t,color),('%d刨花板'%t,finish,finish,'双贴三胺纸厚板热压','0.6*%d%s'%({12:15,15:19,18:22}[t],color))
    yield '参考·背板 2.5mm 密度板 单贴PU',('2.5密度板','30gPU纸 · 素色',None,'单贴PU纸薄板冷压',None)
    yield '参考·门板 18mm 密度板 双贴素色',('18密度板','暖白WH（小浮雕） · 素色','暖白WH（小浮雕） · 素色','双贴三胺纸厚板热压','0.6*22素色')

def seed(lib,cat):
    es=lib['catalog']['entities']
    if lib.get('presets080'):return lib
    for code,parts in preset_data():
        if code in lib['materials']:continue
        refs=[kind+':'+part if part else None for kind,part in zip(('boards','finishes','finishes','presses','edges'),parts)]
        if any(x and x not in es for x in refs):continue
        lib=cat.plan(lib,code,*refs)
    lib['presets080']=True
    return lib

