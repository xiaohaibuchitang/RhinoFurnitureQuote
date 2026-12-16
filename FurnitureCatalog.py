#! python 3
# -*- coding: utf-8 -*-
"""Specification/quote/plan layer over the existing calculation adapters."""
import copy
import datetime
import hashlib
import json
import QuotePolicy080 as policy
import math
import re
import uuid
import csv
import io

VERSION = '0.6.0'
CATEGORIES = ['板材规格','饰面材料','封边材料','五金/外购件','包材','工艺/人工','产品材料方案','计算规则']
RULES = {
 'labor':[('quote','internal_board_labor','内部常规板件人工','元/件'),('quote','internal_board_labor_high','内部多板件人工','元/件'),('quote','external_board_labor','外部板件人工','元/件'),('quote','labor_high_threshold','多板件阈值','件'),('quote','pack_labor_internal','内部包装人工','元/套'),('quote','pack_labor_external','外部包装人工','元/套')],
 'factory':[('quote',k,t,'比例') for k,t in [('internal_management','内部管理费率'),('external_management','外部管理费率'),('internal_profit','内部利润率'),('external_profit','外部利润率'),('internal_independent_management','内部独立部件管理费率'),('external_independent_management','外部独立部件管理费率'),('vat','销售税率')]],
 'nesting':[('settings',k,t,u) for k,t,u in [('saw_kerf_mm','锯缝','mm'),('edge_margin_mm','原板修边','mm'),('edge_extra_mm','每边封边余量','mm'),('thickness_tolerance_mm','板厚匹配容差','mm'),('price_valid_days','报价复核提醒间隔（0关闭）','天')]],
 'package':[('packaging',k,t,u) for k,t,u in [('carton_area_factor','纸箱展开面积系数','系数'),('foam_fill_ratio','泡沫填充比例','比例'),('corner_count','每套护角数量','个')]]}


def num(value, optional=False, positive=False):
    if value is None or str(value).strip()=='':
        if optional:return None
        raise ValueError('数值不能为空')
    try:v=float(value)
    except (ValueError,TypeError):raise ValueError('请输入有效数字')
    if not math.isfinite(v) or v<0 or (positive and v<=0):raise ValueError('数值范围不正确')
    return v


def uid(prefix):return prefix+'-'+uuid.uuid4().hex[:16]
def today():return datetime.date.today().isoformat()
def fingerprint(entity):
    keys=('unit','family','thickness_mm','raw_length_mm','raw_width_mm','brand','supply_mode')
    data={k:entity.get(k) for k in keys}
    for key in ('thickness_mm','raw_length_mm','raw_width_mm'):
        if data[key] is not None:data[key]=float(data[key])
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()


def _quote(lib,entity,side,amount,unit='件',basis='net',tax=None,source='',date='',ref='',confirmed=False):
    qid=uid('Q')
    q=dict(id=qid,entity=entity['id'],target=side,amount=amount,unit=unit,basis=basis,tax=tax,
           supplier=source,quote_date=date,reviewed='',source_ref=ref,confirmed=confirmed,
           specification=fingerprint(entity),parent='',created='',coverage='原表报价',note='')
    lib['catalog']['quotes'][qid]=q
    entity.setdefault('quotes',[]).append(qid)
    if ref:
        r=lib.get('source_prices',{}).get(ref,{})
        q['source_stamp']=[r.get('value'),r.get('tax'),r.get('unit'),r.get('updated')]
        lib['catalog']['source_heads'][qid]=qid
    return qid


def _import_rate(lib,e,side,item,field,unit,legacy_code=None):
    scope={'boards':'materials','purchases':'purchases','processes':'processes'}.get(e['kind'],'')
    review=lib.get('price_reviews',{}).get(json.dumps((scope,legacy_code or e['code'],field),ensure_ascii=False),{})
    confirmed=bool(item.get('confirmed',False) or review.get('zero_confirmed',False))
    links=item.get('source_links',{})
    link=links.get(field)
    if link and field not in item.get('manual_fields',[]):
        ref=link['id'];r=lib.get('source_prices',{}).get(ref,{})
        # The source scalar is in its original unit. The adapter handles area.
        basis=('unknown' if r.get('tax') is None else 'net' if r.get('tax')==0 else 'gross') if link.get('untaxed',True) else 'net'
        qid=_quote(lib,e,side,r.get('value'),r.get('unit') or unit,
                      basis,r.get('tax'),
                      r.get('source',item.get('source','')),r.get('updated',''),ref,
                      confirmed)
    else:
        value=item.get(field)
        if e['kind']=='boards' and value is not None:value*=e['raw_length_mm']*e['raw_width_mm']/1e6
        qid=_quote(lib,e,side,value,unit,'net',None,item.get('source',''),item.get('updated',''),confirmed=confirmed)
    q=lib['catalog']['quotes'][qid]
    if review.get('updated'):q['reviewed']=review['updated']
    if review.get('source'):q['supplier']=review['source']
    return qid


def ensure(lib, identities=None):
    """Idempotent import, retaining legacy keys and original source evidence."""
    initial='catalog' not in lib
    c=lib.setdefault('catalog',dict(version=1,entities={},quotes={},source_heads={},aliases={}))
    lib.setdefault('packaging',{}).setdefault('corner_count',4)
    entities=c['entities']; aliases=c['aliases']
    def add(e):
        e.setdefault('quotes',[]);e.setdefault('selected',{});e.setdefault('coverage',[])
        entities[e['id']]=e
        return e
    for code,m in lib.get('materials',{}).items():
        kind='plans' if m.get('catalog_plan') or m.get('composition') else 'boards'
        eid=kind+':'+code
        if eid in entities:continue
        e=add(dict(id=eid,kind=kind,category=CATEGORIES[6] if kind=='plans' else CATEGORIES[0],code=code,
                   name=code if kind=='plans' else m.get('family',code),family=m.get('family',code),
                   thickness_mm=m.get('thickness_mm'),raw_length_mm=m.get('raw_length_mm',2440),
                   raw_width_mm=m.get('raw_width_mm',1220),density_kg_m3=m.get('density_kg_m3'),unit='张',
                   supply_mode=m.get('supply_mode','裸基材' if m.get('base_only') else '外购已饰面整板')))
        if kind=='boards':
            for side in ('internal','external'):
                q=_import_rate(lib,e,side,m,side+'_price_per_m2','张');e['selected'][side]=q
    for kind,category in [('finishes',CATEGORIES[1]),('edges',CATEGORIES[2]),('presses',CATEGORIES[5])]:
        for code,item in lib.get('board_components',{}).get(kind,{}).items():
            eid=kind+':'+code
            if eid in entities:continue
            e=add(dict(id=eid,kind=kind,category=category,code=code,name=item.get('name',code),unit='米' if kind=='edges' else '张'))
            for side,ref in item.get('refs',{}).items():
                r=lib['source_prices'][ref]
                q=_quote(lib,e,side,r.get('value'),e['unit'],'gross',r.get('tax'),r.get('source',''),r.get('updated',''),ref)
                e['selected'][side]=q
    for code,item in list(lib.get('purchases',{}).items()):
        if code.startswith('CATBUY-') or code in aliases:continue
        identity=(identities or {}).get(code)
        if identity is None:
            name=re.sub(r'\s*\[[^\]]*\]\s*$','',item.get('name',code)).strip()
            identity=dict(code=item.get('original_code') or ('HIST-'+code.split('-')[1] if code.startswith('HIST-') else code),name=name,unit=item.get('unit','件'))
        identity_key={k:v for k,v in identity.items() if k!='source_brand'}
        token=hashlib.sha256(json.dumps(identity_key,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()[:14]
        eid='purchases:'+token
        if eid not in entities:
            e=add(dict(id=eid,kind='purchases',category=CATEGORIES[3],code='CATBUY-'+token,
                       name=re.sub(r'\s*\[[^\]]*\]\s*$','',item.get('name',code)).strip(),
                       unit=item.get('unit','件'),weight_kg=item.get('weight_kg'),brand=identity.get('brand',''),source_brand=identity.get('source_brand',''),
                       independent=bool(item.get('independent',False)),weight_overridden=False,
                       aliases=[],review_required=bool(item.get('review_required'))))
        e=entities[eid];e['aliases'].append(code);aliases[code]=eid
        if item.get('review_required'):e['review_required']=True
        if e.get('weight_kg')!=item.get('weight_kg'):e['weight_kg']=None
        # Keep each dated/vendor legacy rate, including manual per-channel values.
        for side in ('internal','external'):
            q=_import_rate(lib,e,side,item,side,e['unit'],code);c['quotes'][q]['legacy_code']=code
        if len(e['aliases'])>1:
            if initial:e['selected']={}
        else:
            for side in ('internal','external'):e['selected'][side]=next(q for q in reversed(e['quotes']) if c['quotes'][q]['target']==side)
    for code,item in lib.get('packaging_catalog',{}).items():
        eid='packaging:'+code
        if eid in entities:continue
        e=add(dict(id=eid,kind='packaging',category=CATEGORIES[4],code=code,name=item.get('name',code),unit=item.get('unit',''),
                   density=item.get('density'),density_unit=item.get('density_unit',''),packaging_kind=item.get('kind','other')))
        for side,ref in item.get('refs',{}).items():
            r=lib['source_prices'][ref]
            q=_quote(lib,e,side,r.get('value'),e['unit'],'gross',r.get('tax'),r.get('source',''),r.get('updated',''),ref)
            e['selected'][side]=q
    for code,item in lib.get('processes',{}).items():
        eid='processes:'+code
        if eid in entities:continue
        imported=bool(code.startswith(('TPL-','PROC22-','PROC24-')))
        mode=item.get('pricing_mode','bundle' if imported else 'split')
        e=add(dict(id=eid,kind='processes',category=CATEGORIES[5],code=code,name=item.get('name',code),unit=item.get('unit','件'),
                   pricing_mode=mode,includes_regular_labor=item.get('includes_regular_labor','全工序' in item.get('name',''))))
        if mode=='bundle':
            for side in ('internal','external'):
                q=_import_rate(lib,e,side,item,side+'_labor',e['unit']);e['selected'][side]=q
        else:
            for field in ('internal_fee','external_fee','internal_labor','external_labor'):
                q=_import_rate(lib,e,field,item,field,e['unit']);e['selected'][field]=q
    for section,title in [('labor','常规人工'),('factory','管理费/利润/销售税'),('nesting','开料规则'),('package','包装用量规则')]:
        eid='rules:'+section
        if eid not in entities:add(dict(id=eid,kind='rules',category=CATEGORIES[7],code=section,name=title,unit=''))
    if initial:
        p=lib.get('packaging',{});c['legacy_selected_packaging']=copy.deepcopy(p)
        for kind,field,unit in [('carton','carton_kg_per_m2','kg/㎡'),('foam','foam_density_kg_m3','kg/m³'),('corner','corner_kg_each','kg/个')]:
            e=entities.get('packaging:'+str(p.get('selected',{}).get(kind)))
            if e and field in p.get('manual_fields',[]):e['density']=p.get(field);e['density_unit']=unit
    # Adopt pre-0.6 composition links without changing the saved material name.
    def find_ref(kind,refs):
        ref=refs.get('internal') if isinstance(refs,dict) else None
        return next((e['id'] for e in entities.values() if e['kind']==kind and any(c['quotes'][q].get('source_ref')==ref for q in e['quotes'])),None) if ref else None
    for code,m in lib.get('materials',{}).items():
        legacy=m.get('composition')
        if not legacy or m.get('catalog_plan'):continue
        b=find_ref('boards',legacy.get('base'));f=find_ref('finishes',legacy.get('finish'));p=find_ref('presses',legacy.get('press'));edge=find_ref('edges',legacy.get('edge'))
        if not b or not f or not p:continue
        back=f if legacy.get('sides')=='双贴' else find_ref('finishes',legacy.get('balance')) if legacy.get('sides')=='双贴（背平衡纸）' else None
        m['legacy_composition']=copy.deepcopy(legacy)
        m['catalog_plan']=dict(base=b,front=f,back=back,press=p,edge=edge,mode='加工基材',base_signature=fingerprint(entities[b]),
             density_override=m.get('density_kg_m3')!=entities[b].get('density_kg_m3'),
             fixed_rates={s:m.get(s+'_price_per_m2') for s in ('internal','external') if s+'_price_per_m2' in m.get('manual_fields',[])})
        m.pop('composition',None)
    lib['schema_version']='4.0'
    return lib


def quote_net(q,e):
    if q.get('specification')!=fingerprint(e):raise ValueError('报价规格已变化，请按新规格录入报价')
    if q.get('unit')!=e.get('unit'):raise ValueError('报价单位与规格不一致')
    v=num(q.get('amount'))
    if v==0 and not q.get('confirmed'):raise ValueError('零价未确认')
    if q.get('basis')=='gross':
        tax=num(q.get('tax'))
        if tax>=1:raise ValueError('税率应小于1')
        v/=1+tax
    elif q.get('basis')!='net':raise ValueError('税口径待确认')
    return v


def selected_net(lib,e,field):
    qid=e.get('selected',{}).get(field)
    if not qid:return None
    try:return quote_net(lib['catalog']['quotes'][qid],e)
    except ValueError:return None


def packaging_mass(e):
    value=num(e.get('density'),optional=True)
    if value is None:return None
    unit=str(e.get('density_unit','')).strip().lower().replace(' ','').replace('平方米','㎡').replace('立方米','m³')
    factors={'carton':{'g/㎡':.001,'g/m²':.001,'g/m2':.001,'kg/㎡':1,'kg/m²':1},
             'foam':{'g/dm³':1,'g/dm3':1,'kg/m³':1,'kg/m3':1,'g/m³':.001},
             'corner':{'g/个':.001,'kg/个':1}}
    factor=factors.get(e.get('packaging_kind'),{}).get(unit)
    return None if factor is None else value*factor


def refresh_sources(lib):
    c=lib['catalog']
    for root,head in list(c['source_heads'].items()):
        old=c['quotes'][head];ref=old.get('source_ref');r=lib.get('source_prices',{}).get(ref)
        if not r:continue
        stamp=[r.get('value'),r.get('tax'),r.get('unit'),r.get('updated')]
        if stamp==old.get('source_stamp'):continue
        e=c['entities'][old['entity']];new=copy.deepcopy(old);new.update(id=uid('Q'),parent=head,amount=r.get('value'),tax=r.get('tax'),
                     unit=r.get('unit') or old['unit'],source_stamp=stamp,reviewed=r.get('updated',''),note='原表工作值修订')
        new['basis']='unknown' if r.get('tax') is None else 'net' if r.get('tax')==0 else 'gross'
        c['quotes'][new['id']]=new;e['quotes'].append(new['id']);c['source_heads'][root]=new['id']
        alias=old.get('legacy_code');field=old.get('target')
        if alias and field in ('internal','external') and field not in e['selected']:
            item=lib['purchases'][alias]
            if field not in item.get('manual_fields',[]):
                try:item[field]=quote_net(new,e)
                except ValueError:item[field]=None
        for field,qid in list(e['selected'].items()):
            if qid==head:e['selected'][field]=new['id']


def apply(lib):
    if 'catalog' not in lib:return lib
    ensure(lib);refresh_sources(lib)
    c=lib['catalog']
    for e in c['entities'].values():
        kind,code=e['kind'],e['code']
        if kind=='boards':
            m=lib['materials'][code]
            for field in ('family','thickness_mm','raw_length_mm','raw_width_mm','density_kg_m3','supply_mode'):m[field]=e.get(field)
            m['base_only']=e.get('supply_mode')!='外购已饰面整板'
            area=e['raw_length_mm']*e['raw_width_mm']/1e6
            m['confirmed_zero_prices']=[]
            for side in ('internal','external'):m[side+'_price_per_m2']=selected_net(lib,e,side)/area if selected_net(lib,e,side) is not None else None
            for side in ('internal','external'):
                if m[side+'_price_per_m2']==0:m['confirmed_zero_prices'].append(side+'_price_per_m2')
            # Edge belongs to a product plan, not a base specification.
            for side in ('internal','external'):m[side+'_edge_per_m']=None
        elif kind in ('finishes','edges','presses','packaging'):
            item=lib['packaging_catalog'][code] if kind=='packaging' else lib['board_components'][kind][code]
            if kind=='packaging':item.update(density=e.get('density'),density_unit=e.get('density_unit',''))
            for side in ('internal','external'):
                v=selected_net(lib,e,side)
                # Runtime working references; immutable original/cached fields stay intact.
                key='CAT:'+e['id']+':'+side
                lib['source_prices'][key]=dict(value=v,tax=0,unit=e['unit'],source='选用报价：'+e['name'],role='核价选用',
                       original=None,cached=None,formula='',updated='',sheet='核价选用',address=key,name=e['name'],note='原始报价记录见catalog.quotes')
                item['refs'][side]=key
        elif kind=='purchases':
            active=dict(name=e['name'],unit=e['unit'],weight_kg=e.get('weight_kg'),confirmed=True,review_required=e.get('review_required',False),
                        independent=e.get('independent',False),source='规格选用报价',catalog_entity=e['id'])
            for side in ('internal','external'):active[side]=selected_net(lib,e,side)
            lib['purchases'][code]=active
            valid=all(active[s] is not None for s in ('internal','external'))
            if valid:e['requires_quote']=False
            for alias in e.get('aliases',[]):
                item=lib['purchases'][alias]
                item['catalog_entity']=e['id']
                if e.get('weight_overridden'):item['weight_kg']=e.get('weight_kg')
                if e.get('independent_overridden'):item['independent']=e.get('independent',False)
                if e.get('requires_quote'):
                    item.update(internal=None,external=None,unit=e['unit'],review_required=True)
                elif valid:item['review_required']=e.get('review_required',False)
                for side in ('internal','external'):
                    if side in e['selected']:
                        item[side]=active[side];item['unit']=e['unit']
        elif kind=='processes':
            item=lib['processes'][code]
            item.update(name=e['name'],unit=e['unit'],pricing_mode=e['pricing_mode'],includes_regular_labor=e.get('includes_regular_labor',False),confirmed=True)
            if e['pricing_mode']=='bundle':
                for side in ('internal','external'):
                    item[side+'_fee']=selected_net(lib,e,side);item[side+'_labor']=0
            else:
                for field in ('internal_fee','external_fee','internal_labor','external_labor'):item[field]=selected_net(lib,e,field)
    # Existing packaging algorithm reads its explicitly selected material refs.
    p=lib.get('packaging',{})
    for kind,pattern in [('carton','carton_{}_per_m2'),('foam','foam_{}_per_m3'),('corner','corner_{}_each')]:
        key=p.get('selected',{}).get(kind)
        e=c['entities'].get('packaging:'+str(key))
        if e:
            for side in ('internal','external'):
                field=pattern.format(side)
                if field not in p.get('manual_fields',[]):p[field]=selected_net(lib,e,side)
            if kind=='carton':p['carton_kg_per_m2']=packaging_mass(e) or 0
            if kind=='foam':p['foam_density_kg_m3']=packaging_mass(e) or 0
            if kind=='corner':p['corner_kg_each']=packaging_mass(e) or 0
    apply_plans(lib)
    return lib


def _append_quote(result,eid,field,values,select=True):
    e=result['catalog']['entities'][eid]
    amount=num(values.get('amount'));tax=num(values.get('tax'),optional=True)
    if tax is not None and tax>=1:raise ValueError('税率填0.13等小数')
    date=str(values.get('quote_date','')).strip()
    if date:datetime.date.fromisoformat(date+'-01' if len(date)==7 else date)
    q=dict(id=uid('Q'),entity=eid,target=field,amount=amount,unit=values.get('unit',e['unit']),basis=values.get('basis','net'),tax=tax,
           supplier=str(values.get('supplier','')),quote_date=date,reviewed=today(),
           specification=fingerprint(e),confirmed=bool(values.get('confirmed')),coverage=str(values.get('coverage','')),
           note=str(values.get('note','')),created=datetime.datetime.now().isoformat(timespec='seconds'),parent=e.get('selected',{}).get(field,''))
    quote_net(q,e)
    if values.get('factory080'):
        q['factory080']=True
        reason=policy.proof(q,result.get('settings',{}).get('price_valid_days',90))
        if reason:raise ValueError(reason)
    result['catalog']['quotes'][q['id']]=q;e['quotes'].append(q['id'])
    if select:e['selected'][field]=q['id']
    return q['id']


def revise_quote(lib,eid,field,values,select=True):
    result=copy.deepcopy(lib);qid=_append_quote(result,eid,field,values,select)
    return apply(result),qid


def price_csv_rows(lib,eids):
    targets=['internal','external','internal_fee','external_fee','internal_labor','external_labor']
    headers=['entity_id','code','unit','zero_confirmed']+[f+'_'+s for f in targets for s in ('amount','basis','tax','supplier','date','factory')]
    rows=[headers]
    for eid in eids:
        e=lib['catalog']['entities'][eid]
        if e['kind'] in ('plans','rules'):continue
        r={'entity_id':eid,'code':e['code'],'unit':e['unit'],'zero_confirmed':'false'}
        for field,qid in e['selected'].items():
            q=lib['catalog']['quotes'][qid]
            r[field+'_factory']='是' if q.get('factory080') else '否'
            for suffix,key in [('amount','amount'),('basis','basis'),('tax','tax'),('supplier','supplier'),('date','quote_date')]:r[field+'_'+suffix]=q.get(key,'')
        rows.append([r.get(k,'') for k in headers])
    return rows


def import_price_csv(lib,text):
    result=copy.deepcopy(lib);reader=csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
    if not reader.fieldnames or 'entity_id' not in reader.fieldnames or 'unit' not in reader.fieldnames:raise ValueError('请使用“导出调价模板”生成的CSV，保留entity_id和unit列')
    targets=['internal','external','internal_fee','external_fee','internal_labor','external_labor'];count=0
    errors=[];seen=set()
    for i,row in enumerate(reader,2):
        if i>5001:raise ValueError('一次最多导入5000行，请拆分文件')
        try:
            eid=row.get('entity_id','');e=result['catalog']['entities'].get(eid)
            if not e:raise ValueError('未知规格编码')
            if row.get('unit')!=e.get('unit'):raise ValueError('单位与规格不一致，先修改规格再重新导出模板')
            allowed=targets[2:] if e['kind']=='processes' and e.get('pricing_mode')=='split' else targets[:2]
            for field in targets:
                amount=row.get(field+'_amount','')
                if amount is None or str(amount).strip()=='':continue
                if field not in allowed:raise ValueError('报价口径不适用于该计价方式：'+field)
                if (eid,field) in seen:raise ValueError('同一规格/口径在文件中重复')
                basis=row.get(field+'_basis','')
                basis={'未税':'net','含税':'gross'}.get(basis,basis)
                values=dict(amount=amount,unit=e['unit'],basis=basis,tax=row.get(field+'_tax'),supplier=row.get(field+'_supplier',''),quote_date=row.get(field+'_date',''),
                            confirmed=str(row.get('zero_confirmed','')).lower() in ('true','1','是'),note='CSV批量导入')
                flag=str(row.get(field+'_factory') or '').lower().strip()
                if flag not in ('','true','false','1','0','是','否'):raise ValueError('工厂标记请填是或否')
                values['factory080']=flag in ('是','true','1')
                previous=result['catalog']['quotes'].get(e.get('selected',{}).get(field),{})
                unchanged=(num(amount)==previous.get('amount') and basis==previous.get('basis') and
                    num(values['tax'],optional=True)==previous.get('tax') and values['supplier']==previous.get('supplier','') and values['quote_date']==previous.get('quote_date',''))
                if unchanged and values['factory080']==bool(previous.get('factory080')) and not (num(amount)==0 and values['confirmed'] and not previous.get('confirmed')):continue
                _append_quote(result,eid,field,values);count+=1;seen.add((eid,field))
        except (ValueError,TypeError) as ex:errors.append('第%d行：%s'%(i,ex))
    if errors:raise ValueError('导入未生效，全部保留原值：\n'+'\n'.join(errors[:50]))
    if not count:raise ValueError('没有可导入的价格，空白表示保留原值')
    return apply(result),count


def select_quote(lib,eid,field,qid):
    result=copy.deepcopy(lib);e=result['catalog']['entities'][eid]
    if qid not in e['quotes']:raise ValueError('报价不属于该规格')
    quote_net(result['catalog']['quotes'][qid],e)
    e['selected'][field]=qid
    return apply(result)


def edit_spec(lib,eid,values):
    result=copy.deepcopy(lib);e=result['catalog']['entities'][eid];old=fingerprint(e)
    if 'weight_kg' in values and num(values['weight_kg'],optional=True)!=e.get('weight_kg'):e['weight_overridden']=True
    if 'independent' in values and bool(values['independent'])!=e.get('independent',False):e['independent_overridden']=True
    for key,value in values.items():
        if key in ('raw_length_mm','raw_width_mm','thickness_mm'):value=num(value,positive=True)
        if key in ('density_kg_m3','weight_kg','density'):
            value=num(value,optional=True)
            if value is not None and value<=0:raise ValueError('密度和单重请填写正数，未知请留空')
        e[key]=value
    if not str(e.get('name','')).strip():raise ValueError('名称不能为空')
    if old!=fingerprint(e):
        e['selected']={};e['requires_quote']=True
    if e['kind']=='boards' and not str(e.get('family','')).strip():raise ValueError('材料系列不能为空')
    if e['kind']=='purchases' and values.get('unit_review_confirmed') is True:
        e['review_required']=False
    if e['kind']=='boards':
        for other in result['catalog']['entities'].values():
            if other['id']!=eid and other['kind']=='boards' and fingerprint(other)==fingerprint(e):
                raise ValueError('相同物理规格已经存在，请在已有规格下维护报价')
    return apply(result)


def add_entity(lib,kind,code,values):
    result=copy.deepcopy(lib);code=str(code).strip()
    if not code:raise ValueError('唯一编码不能为空')
    if code.startswith('CATBUY-'):raise ValueError('CATBUY-是系统保留编码前缀，请使用自己的物料编号')
    if any(e['kind']==kind and e['code']==code for e in result['catalog']['entities'].values()):raise ValueError('编码已存在')
    item=dict(name=values.get('name',code),unit=values.get('unit','件'),source='用户维护',updated='',confirmed=False)
    if kind=='boards':
        item.update(family=values.get('family') or item['name'],thickness_mm=num(values.get('thickness_mm'),positive=True),
            raw_length_mm=num(values.get('raw_length_mm'),positive=True),raw_width_mm=num(values.get('raw_width_mm'),positive=True),
            density_kg_m3=num(values.get('density_kg_m3'),optional=True),base_only=True)
        if code in result['materials']:raise ValueError('材料编码已存在')
        result['materials'][code]=item
    elif kind=='purchases':
        if code in result['purchases']:raise ValueError('采购编码已存在')
        item.update(weight_kg=num(values.get('weight_kg'),optional=True),internal=None,external=None)
        result['purchases'][code]=item
    elif kind=='processes':
        if code in result['processes']:raise ValueError('工艺编码已存在')
        item.update(pricing_mode=values.get('pricing_mode','bundle'),includes_regular_labor=values.get('includes_regular_labor',False))
        item.update({k:None for k in ('internal_fee','external_fee','internal_labor','external_labor')})
        result['processes'][code]=item
    elif kind=='packaging':
        item.update(kind=values.get('packaging_kind','other'),density=num(values.get('density'),optional=True),density_unit=values.get('density_unit',''),refs={})
        result['packaging_catalog'][code]=item
    elif kind in ('finishes','edges','presses'):
        result['board_components'].setdefault(kind,{})[code]=dict(item,refs={})
        eid=kind+':'+code
        result['catalog']['entities'][eid]=dict(id=eid,kind=kind,category={'finishes':CATEGORIES[1],'edges':CATEGORIES[2],'presses':CATEGORIES[5]}[kind],code=code,name=item['name'],unit=values.get('unit','米' if kind=='edges' else '张'),quotes=[],selected={},coverage=[])
    else:raise ValueError('该分类不能直接新增')
    ensure(result)
    eid=next(e['id'] for e in result['catalog']['entities'].values() if e['kind']==kind and (e['code']==code or code in e.get('aliases',[])))
    return edit_spec(result,eid,values),eid


def batch_prices(lib,eids,field,mode,value,confirmed=False,note=''):
    v=num(value) if mode!='percent' else float(value)
    if not math.isfinite(v):raise ValueError('调整值必须是有限数字')
    if mode not in ('replace','multiply','percent'):raise ValueError('调价方式不正确')
    staged=[]
    for eid in eids:
        e=lib['catalog']['entities'][eid];qid=e['selected'].get(field)
        if not qid:raise ValueError(e['name']+' 尚未选报价，请先选择或录入报价')
        q=lib['catalog']['quotes'][qid];quote_net(q,e)
        new=v if mode=='replace' else q['amount']*(v if mode=='multiply' else 1+v/100)
        staged.append((e,q,num(new)))
    if mode=='replace' and len({(q['unit'],q['basis'],q.get('tax') if q['basis']=='gross' else None) for e,q,n in staged})>1:
        raise ValueError('统一设值必须使用相同单位和税口径；不同口径可按比例调价')
    result=copy.deepcopy(lib);changed={}
    for e,q,n in staged:
        nq=copy.deepcopy(q);nq.update(factory080=False,id=uid('Q'),amount=n,parent=q['id'],reviewed=today(),source_ref='',note=note,
            confirmed=bool(confirmed) if n==0 else q.get('confirmed',False),created=datetime.datetime.now().isoformat(timespec='seconds'))
        quote_net(nq,e);result['catalog']['quotes'][nq['id']]=nq
        re=result['catalog']['entities'][e['id']];re['quotes'].append(nq['id']);re['selected'][field]=nq['id'];changed[e['id']]=nq['id']
    return apply(result),changed


def plan(lib,code,base,front=None,back=None,press=None,edge=None,mode='加工基材',density=None,edit=False):
    if not str(code).strip():raise ValueError('方案名称不能为空')
    if code in lib['materials'] and not (edit and (lib['materials'][code].get('catalog_plan') or lib['materials'][code].get('composition'))):raise ValueError('名称已存在，请使用唯一名称')
    result=copy.deepcopy(lib)
    b=result['catalog']['entities'][base]
    if mode=='外购饰面整板' and b.get('supply_mode')!='外购已饰面整板':raise ValueError('请先将基材规格及报价明确为外购已饰面整板')
    if mode=='加工基材' and b.get('supply_mode')=='外购已饰面整板':raise ValueError('该采购价已含饰面/压贴，请使用外购饰面整板模式')
    if mode=='加工基材' and (not front or not press):raise ValueError('请选择正面饰面及压贴工艺')
    if mode not in ('加工基材','外购饰面整板','裸板直接用'):raise ValueError('请选择供料方式')
    if mode!='加工基材':front=back=press=None
    if mode=='裸板直接用' and b.get('supply_mode')=='外购已饰面整板':raise ValueError('已饰面板请使用外购饰面整板模式')
    for eid,k,u in [(base,'boards','张'),(front,'finishes','张'),(back,'finishes','张'),(press,'presses','张'),(edge,'edges','米')]:
        if eid:
            e=result['catalog']['entities'][eid]
            if e['kind']!=k or e['unit']!=u:raise ValueError('请核对方案单位，'+e['code']+' 应按'+u+'计价')
    config=dict(base=base,front=front,back=back,press=press,edge=edge,mode=mode,base_signature=fingerprint(b),density_override=density is not None)
    old=result['materials'].get(code,{})
    old.pop('composition',None)
    old.update(family=b.get('family',b['name']),thickness_mm=b['thickness_mm'],raw_length_mm=b['raw_length_mm'],raw_width_mm=b['raw_width_mm'],
               density_kg_m3=num(density,optional=True) if density is not None else b.get('density_kg_m3'),base_only=False,catalog_plan=config,
               source='产品材料方案；费用按选用报价组成',composition_description=mode+' / '+b['name'])
    result['materials'][code]=old
    result['catalog']['entities'].pop('plans:'+code,None)
    return apply(ensure(result))


def apply_plans(lib):
    es=lib['catalog']['entities']
    for code,m in lib.get('materials',{}).items():
        p=m.get('catalog_plan')
        if not p:continue
        b=es[p['base']];area=m['raw_length_mm']*m['raw_width_mm']/1e6
        m.pop('plan_error',None)
        if p.get('edge'):
            m.pop('edge_width_mm',None);m.pop('edge_thickness_mm',None)
            match=re.match(r'^\s*([\d.]+)\s*[*×xX]\s*([\d.]+)',es[p['edge']]['code'])
            if not match:m['plan_error']='封边编码需注明厚度和宽度，例如 0.6*19木纹'
            if match:
                m['edge_thickness_mm']=float(match.group(1));m['edge_width_mm']=float(match.group(2))
                if m['edge_width_mm']<m['thickness_mm']:
                    m['plan_error']='封边条宽度小于板厚，请在BOM材料方案选择兼容规格'
        else:
            m.pop('edge_thickness_mm',None);m.pop('edge_width_mm',None)
        if p.get('base_signature')!=fingerprint(b):
            m['plan_error']='基材物理规格已变化，请编辑方案确认后再核价'
            for side in ('internal','external'):m[side+'_price_per_m2']=None
            continue
        if not p.get('density_override'):m['density_kg_m3']=b.get('density_kg_m3')
        m['confirmed_zero_prices']=[]
        for side in ('internal','external'):
            total=selected_net(lib,b,side)
            if p['mode']=='加工基材':
                for key in ('front','back','press'):
                    if p.get(key):
                        v=selected_net(lib,es[p[key]],side)
                        total=None if total is None or v is None else total+v
            m[side+'_price_per_m2']=p.get('fixed_rates',{}).get(side) if side in p.get('fixed_rates',{}) else None if total is None else total/area
            m[side+'_edge_per_m']=selected_net(lib,es[p['edge']],side) if p.get('edge') else 0
            if m[side+'_price_per_m2']==0:m['confirmed_zero_prices'].append(side+'_price_per_m2')
            if m[side+'_edge_per_m']==0:m['confirmed_zero_prices'].append(side+'_edge_per_m')
        e=es.get('plans:'+code)
        if e:e.update(density_kg_m3=m.get('density_kg_m3'),thickness_mm=m['thickness_mm'])


def overlay(lib,overrides):
    if not overrides:return lib
    result=copy.deepcopy(lib)
    for eid,fields in overrides.items():
        e=result['catalog']['entities'].get(eid)
        if not e:continue
        for field,q in fields.items():
            result['catalog']['quotes'][q['id']]=copy.deepcopy(q);e['selected'][field]=q['id']
    return apply(result)


def references(lib,rows):
    result={}
    def safe_count(row):
        try:return int(float(row.get('quantity',1)))
        except (ValueError,OverflowError,TypeError):return 0
    def use(eid,row):
        value=result.setdefault(eid,dict(ids=set(),quantity=0,parts=[]))
        oid=str(row.get('object_id') or row.get('part_id'))
        if oid not in value['ids']:
            value['ids'].add(oid);value['quantity']+=safe_count(row);value['parts'].append(str(row.get('part_id','')))
    def material(code,row):
        eid=('plans:' if lib['materials'].get(code,{}).get('catalog_plan') or lib['materials'].get(code,{}).get('composition') else 'boards:')+code
        use(eid,row)
        p=lib['materials'].get(code,{}).get('catalog_plan',{})
        for key in ('base','front','back','press','edge'):
            if p.get(key):use(p[key],row)
    for row in rows:
        if row.get('role','BOARD')=='BOARD':
            material(row.get('resolved_material') or row.get('material',''),row)
            for attr in ('edge_geometry_json','edge_override_json'):
                z=row.get(attr) or {}
                try:z=json.loads(z) if isinstance(z,str) else z
                except ValueError:continue
                if isinstance(z,dict) and z.get('source'):
                    if z.get('mode')=='CATALOG':use(z['source'],row)
                    elif z.get('mode')=='MATERIAL':material(z['source'],row)
        key=row.get('purchase_item')
        if key:
            eid=lib['catalog']['aliases'].get(key)
            if not eid:eid=next((e['id'] for e in lib['catalog']['entities'].values() if e['kind']=='purchases' and e['code']==key),None)
            if eid:use(eid,row)
        try:lines=json.loads(row.get('process_json') or '[]') if isinstance(row.get('process_json',''),str) else row.get('processes',[])
        except (ValueError,TypeError):lines=[]
        if isinstance(lines,list):
            for line in lines:
                if isinstance(line,dict):use('processes:'+str(line.get('code','')),row)
    if rows:
        for code in lib.get('packaging',{}).get('selected',{}).values():use('packaging:'+code,dict(object_id='包装',part_id='包装',quantity=1))
    return result


def statuses(lib,e):
    result=[];kind=e['kind']
    if kind=='boards' and not e.get('density_kg_m3'):result.append('缺密度')
    if kind=='purchases' and e.get('weight_kg') is None:result.append('缺单重')
    if kind=='packaging' and e.get('packaging_kind') in ('carton','foam','corner') and not packaging_mass(e):result.append('包材重量/单位待补')
    if e.get('review_required'):result.append('采购单位待复核')
    if kind not in ('plans','rules'):
        fields=['internal','external'] if kind!='processes' or e['pricing_mode']=='bundle' else ['internal_fee','external_fee','internal_labor','external_labor']
        for field in fields:
            qid=e['selected'].get(field)
            if not qid:result.append('未选报价');continue
            q=lib['catalog']['quotes'][qid]
            try:quote_net(q,e)
            except ValueError as exc:result.append(str(exc));continue
            date=q.get('quote_date','')
            if date and str(date)>today():result.append('日期晚于今天')
            if q.get('factory080') and policy.proof(q,lib.get('settings',{}).get('price_valid_days',90)):result.append('工厂价待更新')
            try:
                d=datetime.date.fromisoformat((date+'-01')[:10] if len(date)==7 else date[:10])
                limit=lib.get('settings',{}).get('price_valid_days',90)
                if limit and (datetime.date.today()-d).days>limit:result.append('历史价待复核')
            except (ValueError,TypeError):result.append('报价日期未注明')
    return list(dict.fromkeys(result))


def snapshot(lib,rows):
    used=references(lib,rows);c=lib['catalog'];es={k:copy.deepcopy(c['entities'][k]) for k in used if k in c['entities']}
    qids={v for e in es.values() for v in e.get('selected',{}).values()}
    return dict(version=VERSION,entities=es,quotes={q:copy.deepcopy(c['quotes'][q]) for q in qids},
                rules=copy.deepcopy(lib.get('quote',{})),nesting=copy.deepcopy(lib.get('settings',{})),packaging=copy.deepcopy(lib.get('packaging',{})),
                legacy_purchase_rates={r['purchase_item']:copy.deepcopy(lib['purchases'].get(r['purchase_item'],{})) for r in rows if r.get('purchase_item')},
                material_rates={r.get('resolved_material') or r.get('material'):copy.deepcopy(lib['materials'].get(r.get('resolved_material') or r.get('material'),{})) for r in rows if r.get('role','BOARD')=='BOARD'},
                bom_snapshot=[{k:copy.deepcopy(r.get(k)) for k in ('object_id','part_id','role','material','resolved_material','quantity','length_mm','width_mm','thickness_mm','finish','edge_rule','grain','allow_rotate','purchase_item','purchase_usage','process_json','labor_internal_override','labor_external_override','weight_kg','weight_override','dimension_basis','price_review','geometry_state','packing_review','unit_review','edge_override_json','edge_geometry_json','extra_internal','extra_external','independent_internal','independent_external','process_reviewed','special_required')} for r in rows])
