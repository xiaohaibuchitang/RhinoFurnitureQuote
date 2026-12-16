"""Per-product extra BOM. All costs are per set, CNY net. No Rhino imports."""
import re,math,json
from collections import Counter
import FurnitureCatalog as catalog
import QuotePolicy080 as policy
GROUPS={'fix':'安装紧固件','supply':'装配辅料','route':'附加工艺人工','wrap':'包装辅料'}
STATES=['按规则','另填用量','已含在其他费用','不需要']
SIDES=('internal','external')
def positive(v,name,allow_zero=False):
    n=float(v)
    if not math.isfinite(n) or n<0 or (not allow_zero and n==0) or n>1e7:
        raise ValueError(name+' 应为有效正数')
    return n

def geometry_steps(x):
    label=x.get('label','')
    recognized=[]
    for pat,num in [('雕刻|浮雕',205),('异形封边',206 if max(x['size'])<600 else 207),('挖圆孔|穿线孔|过线孔',208),('斜切|斜边|斜角',209),('打枪钉|枪钉固定',210),('复杂拼框|拼框复杂',212),('拼框小板',213)]:
        if re.search(pat,label):recognized.append(num)
    if '拼框' in label and not set(recognized)&{212,213}:recognized.append(211)
    if x.get('big_holes',0) and x['thickness']<=6 and 208 not in recognized:recognized.append(208)
    return recognized

def rate_info(lib,eid):
    ent=lib['catalog']['entities'].get(eid,{})
    ids=ent.get('selected',{})
    quotes=[lib['catalog']['quotes'].get(ids.get(s),{}) for s in SIDES]
    if ent.get('kind')=='purchases':
        for i,side in enumerate(SIDES):
            if not ids.get(side):
                candidates=[lib['catalog']['quotes'][qid] for qid in ent['quotes']]
                raw=[q for q in candidates if q['target']==side and q.get('legacy_code','').startswith('202405#') and q.get('source_ref','').startswith('S18!K') and q.get('confirmed')]
                if len(raw)==1:quotes[i]=raw[0]
    vals=[]
    for q in quotes:
        try:vals.append(catalog.quote_net(q,ent) if q else None)
        except ValueError:vals.append(None)
    refs=[q.get('source_ref') or q.get('supplier') or q.get('id','') for q in quotes]
    mass=ent.get('weight_kg')
    if ent.get('kind')=='packaging':
        mul={'kg/个':1,'g/个':.001,'g/㎡':.001,'g/m':.001,'g/米':.001}.get(ent.get('density_unit',''))
        mass=(ent.get('density') or 0)*mul if mul else None
    return ent,vals,refs,mass,quotes
def idmap(lib):
    return {int(k.rsplit('@R',1)[1]):v['catalog_entity'] for k,v in lib['purchases'].items() if '@R' in k and k.rsplit('@R',1)[1].isdigit() and v.get('catalog_entity')}
def build(items,primary,cfg,lib):
    opts=cfg.get('kit100',{});mode=cfg.get('review','HISTORICAL')
    codes=idmap(lib);records=[]
    actual=Counter()
    for x in items:
        if x.get('buy'):
            item=lib['purchases'].get(x['buy'],{})
            if item.get('catalog_entity'):actual[item['catalog_entity']]+=x['qty']*float(x.get('usage') or 1)
    quantities={p['family']:p['seen']+p['qty'] for p in primary}
    def resolve(v):
        if isinstance(v,int):return codes.get(v,'')
        return v or ''
    def add(key,group,title,n,unit,ids,rule,subtract=True):
        opt=opts.get(key,{})
        allowed=[resolve(i) for i in ids if resolve(i)]
        eid=opt.get('eid') or (allowed[0] if allowed else '')
        e,prices,refs,mass,quotes=rate_info(lib,eid)
        state=opt.get('state',0)
        seen=min(n,actual[eid]) if eid and subtract else 0
        if seen:actual[eid]-=seen
        auto=max(n-seen,0)
        qty=float(opt['qty']) if state==1 else (0 if state in (2,3) else auto)
        missing=[];reason=opt.get('note','')
        label=e.get('name','未指定原表单价')
        if e.get('kind')=='purchases':
            label=e['name']
        manual=bool(opt.get('rates'))
        if manual:prices=list(opt['rates']);refs=['本产品手填未税价 '+reason]*2
        if opt.get('mass') is not None:mass=opt['mass']
        if qty>0:
            if eid and (eid not in allowed or not e or e.get('unit')!=unit):missing.append('单位或规格已变')
            if any(v is None or not math.isfinite(v) or v<=0 for v in prices):missing.append('缺内外未税价')
            if unit in ('件','块','套','边','次','个','张','包','孔') and not float(qty).is_integer():missing.append('用量需为整数')
            if mode=='FACTORY' and (manual or any(policy.proof(q,lib.get('settings',{}).get('price_valid_days',90)) for q in quotes)):missing.append('缺有效询价版本')
        line=dict(key=key,group=group,title=title,unit=unit,qty=qty,auto=auto,seen=seen,need=n,rule=rule,options=allowed,eid=eid,sku=label,
                  source=refs,prices=prices,mass=mass,missing=missing,state=STATES[state],note=reason,manual=manual,
                  amounts=[0 if v is None or ('单位或规格已变' in missing) else qty*v for v in prices])
        records.append(line)
        return qty+seen
    count=Counter()
    boards=[];steps=Counter();unsupported=[];has_back=0;backs=0;drawer=0
    for x in items:
        k=x['kind'];n=x['qty'];count[k]+=n
        if x.get('buy') or k in ('圆棒','玻璃','钢架','其他采购件','其他五金'):continue
        boards.append(x)
        manual=x.get('routes',[])
        if k=='背板':
            has_back+=n
            if 210 not in geometry_steps(x) and not any('枪钉' in v or 'TPL-210' in v for v in manual):backs+=max(4,math.ceil(2*sum(sorted(x['size'])[1:])/300))*n
        if k in ('抽面','无拉手抽面'):drawer+=n
        for num in ([] if x.get('recognized') else geometry_steps(x)):
            name=lib['processes']['TPL-'+str(num)]['name']
            if any('TPL-'+str(num)==v or name==v or (v and v in name) for v in manual):continue
            steps[num]+=n*(max(1,x.get('big_holes',0)) if num==208 else 1)
        if re.search('喷漆|吸塑|开槽|拉槽|烤漆|CNC|镂空',x.get('label',''),re.I) and not manual and not x.get('manual'):unsupported.append(x)
    add('hinge','fix','铰链螺钉',quantities['铰链']*4,'件',[292,293,289,311],'每个铰链 4 颗，随铰链附送时改已含')
    add('rail','fix','滑轨螺钉',quantities['滑轨']*6,'件',[314,311,295,292],'每件滑轨 6 颗，按件非按副')
    add('pull','fix','拉手螺栓',quantities['拉手']*(1 if any(('球形' in z['name'] or '圆形' in z['name']) for z in primary if z['family']=='拉手') else 2),'件',[401,393,404],'单孔 1 颗，双孔 2 颗，按所选规格核实')
    clips=add('clip','fix','背板扣',backs,'件',[587],'背板周长每 300 mm 一个，最少 4 个；枪钉固定不配扣')
    add('clipbolt','fix','背板扣螺钉',clips,'件',[311,314,292],'每个背板扣 1 颗')
    add('drawer','fix','抽盒组装螺钉',drawer*8,'件',[315,325,299],'每抽四角各 2 颗，仅适用螺钉组装')
    add('spare','fix','备用螺钉',2 if sum(quantities.values()) else 0,'件',[292,311,314],'每套备 2 颗')
    add('stick','supply','偏心孔贴',quantities['偏心轮'],'件',[563,570],'每个偏心轮 1 贴，按外露情况修改')
    add('foot','supply','脚垫',4 if count['底板'] else 0,'件',[262,269,273,265],'每个落地柜 4 个，悬挂式或自带脚垫请改')
    cabinet=bool(count['顶板'] and count['侧板']>=2)
    add('secure','supply','防倾倒五金包',int(cabinet),'件',[651],'柜类预留 1 包，具体安装方案另核')
    add('tool','supply','安装工具',int(bool(sum(quantities.values()))),'件',[458,459,448,451],'每套一件，螺丝刀或扳手')
    add('manual','supply','安装说明书',1,'件',[469,468,471],'每套 1 份')
    add('warn','supply','警示标签',int(cabinet),'件',[466,465,467],'柜类 1 张，按实际用途核对')
    add('bag','wrap','五金袋',int(bool(sum(quantities.values()) or clips)),'个',['packaging:PKG-47'],'五金集中装袋，每套 1 个')
    area=sum(math.prod(sorted(x['size'])[1:])*x['qty'] for x in boards)/1e6
    add('epe','wrap','珍珠棉隔层',round(area,6),'平方米',['packaging:PKG-'+str(i) for i in [42,43,44,45,46,34,35,36]],'板件单面净面积合计，按实际层间保护调整')
    border=max([2*sum(sorted(x['size'])[1:]) for x in boards]+[0])/1000
    add('guard','wrap','纸护边',round(border,5),'米',['packaging:PKG-33'],'最大周长板件一圈，不含塑料护角')
    add('tape','wrap','封箱胶带',1,'套',[],'原表无对应单价，填每套费用或注明已含')
    add('label','wrap','外箱标签',1,'套',[],'原表无对应单价，填每套费用或注明已含')
    add('strap','wrap','打包带',0,'套',[],'可选，使用时填每套数量与单价')
    add('bumper','supply','防撞胶粒',0,'件',[],'可选，原表未列，按柜门实际填写')
    for num in range(205,214):
        if any(x.get('recognized') for x in items) and 'P'+str(num) not in opts:continue
        record=lib['processes']['TPL-'+str(num)]
        add('P'+str(num),'route',record['name'],steps[num],record['unit'],['processes:TPL-'+str(num)],'按部件名称、图层或薄板大圆孔推算，扣除已配置工序',False)
    if unsupported or 'special' in opts:
        add('special','route','待定特殊工艺',sum(x['qty'] for x in unsupported),'件',[],'未指定单价的加工标记，请在零件工序中配置或按件补价')
    if drawer and (count['抽底']<drawer or count['抽侧板']<drawer*2 or count['抽后板']<drawer):
        add('box','supply','抽盒缺件复核',drawer,'套',[],'抽面对应的侧、底、后板不足。核对用途，或填每抽缺件成本，外购整抽防止重计')
    if count['移门']:
        add('sliding','supply','移门配套件',count['移门'],'套',[],'移门轨道及轮组按门核对')
    for k,v in opts.items():
        if k.startswith('user_'):add(k,v['group'],v['name'],1,v['unit'],[],'自定义补项')
    return records

def totals(records):
    fees={};weights={'net':0.,'pack':0.};unknown=[]
    for r in records:
        for n,side in enumerate(SIDES):
            key='kit_'+r['group']+'_'+side
            fees[key]=fees.get(key,0)+r['amounts'][n]
        if r['qty'] and r['group']!='route':
            if not r['mass']:unknown.append(r['title'])
            else:weights['pack' if r['group']=='wrap' else 'net']+=r['mass']*r['qty']
    fees.update(kit_pack_weight=weights['pack'],kit_net_weight=weights['net'])
    return fees,unknown

def export(rows):
    header=['补算类别','名称','规格','应配','模型已有','计费用量','单位','内部未税单价','外部未税单价','内部金额','外部金额','内外来源','规则','处理','备注','检查','单重kg']
    return [header]+[[GROUPS[r['group']],r['title'],r['sku'],r['need'],r['seen'],r['qty'],r['unit'],*r['prices'],*r['amounts'],' / '.join(r['source']),r['rule'],r['state'],r['note'],'、'.join(r['missing']),r['mass']] for r in rows]
