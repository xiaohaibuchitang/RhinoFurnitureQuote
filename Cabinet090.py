"""Rhino independent cabinet inference. Coordinates in mm, world Z up."""
import re,math,json,hashlib
FAMILIES=['铰链','滑轨','拉手','层板托','偏心轮','吊杆','木梢']
REF=[592,480,488,573,437,429,440]
TYPES=['待判断','顶板','底板','侧板','中竖板','平开门','无拉手门','移门','抽面','无拉手抽面','抽侧板','抽底','抽后板','背板','活动层板','固定层板','普通板','拼框构件','圆棒','钢架','玻璃','其他采购件','其他五金']+FAMILIES
ROLES={'圆棒':'ROD','钢架':'STEEL','玻璃':'GLASS','其他采购件':'OTHER','其他五金':'HARDWARE',**dict.fromkeys(FAMILIES,'HARDWARE')}
PATTERNS=[
 ('移门','推拉门|移门|趟门|sliding.?door'),('抽侧板','抽屉?侧|抽帮|drawer.?side'),('抽底','抽屉?底|drawer.?bottom'),('抽后板','抽屉?[后背]|drawer.?back'),('无拉手抽面','无拉手抽|免拉手抽'),('无拉手门','无拉手门|免拉手门|按弹门'),
 ('抽面','抽屉?面|抽屉?前|屉面|抽头|drawer.?front'),('平开门','平开门|柜门|门板|门扇|door'),('背板','背板|后板|back.?panel'),('固定层板','固定层|固定隔|固层|fixed.?shelf'),('活动层板','层板|活动隔|shel(?:f|ves)'),('顶板','顶板|台面|面板顶|top.?panel'),('底板','底板|底座板|bottom.?panel'),('中竖板','中竖|竖隔|中隔|divider'),('侧板','侧板|旁板|山板|side.?panel'),('钢架','钢架|铁架|steel.?frame'),('玻璃','玻璃|glass'),('圆棒','圆棒|圆杆|圆管|dowel.?rod')]
HP=['铰链|合页|hinge','滑轨|导轨|drawer.?slide|runner','拉手|把手|handle|knob','层板托|隔板托|层板钉|shelf.?pin','偏心|cam.?lock','吊杆|连接杆|cam.?bolt','木梢|木榫|木销|dowel']
def family(s):
    return next((f for f,pat in zip(FAMILIES,HP) if re.search(pat,s,re.I)),'')
def identify(s):
    s=re.sub('无拉手|免拉手','免握',s)
    f=family(s)
    if f:return f
    return next((a for a,b in PATTERNS if re.search(b,s.replace('免握','无拉手'),re.I)),None)

def classify(items):
    # Infer horizontal depth axis using vertical rear / front panel normals.
    boards=[i for i in items if i['solid'] and min(i['size'])>=1.5 and sorted(i['size'])[1]>=55 and min(i['size'])<=48 and not i.get('rod')]
    def span(j):
        return (min((i['min'][j] for i in boards),default=0),max((i['max'][j] for i in boards),default=0))
    ext=[span(j) for j in range(3)]
    depth=0 if ext[0][1]-ext[0][0]<ext[1][1]-ext[1][0] else 1
    hints=[]
    for x in boards:
        axis=x['size'].index(min(x['size']))
        if axis==2:continue
        sig=x.get('hint')
        if sig in ['平开门','抽面','背板','无拉手门','移门','无拉手抽面'] or min(x['size'])<=6:
            hints.append((x['size'][2]*x['size'][1-axis],axis,x,sig=='背板' or min(x['size'])<=6))
    if hints:depth=max(hints,key=lambda t:t[0])[1]
    width=1-depth
    lo,hi=ext[depth]
    height=ext[2][1]-ext[2][0]
    # Front is opposite the back. Without a back, use the side with more fronts.
    votes=[0,0]
    for area,j,x,back in hints:
        if j==depth:votes[int(x['min'][j]+x['max'][j]>lo+hi)^int(back)]+=area*4
    for x in boards:
        if x['size'][depth]==min(x['size']) and min(x['size'])>=9:
            votes[int(x['min'][depth]+x['max'][depth]>lo+hi)]+=x['size'][width]*x['size'][2]
    front=int(votes[1]>votes[0])
    def outer(x,j,side,tol=7):
        return abs(x['max' if side else 'min'][j]-ext[j][side])<=tol
    def infer(x):
        if x.get('saved'):return x['saved'],'已保存 / 可改'
        if x.get('hint'):return x['hint'],'名称或图层'
        if x.get('rod'):return '圆棒','圆柱实体'
        if x not in boards or not x.get('aligned',True):return '待判断','非标准板或斜放，需确认'
        a=x['size'];t=min(a);axis=a.index(t)
        if axis==2:
            if t<=6:return '抽底','薄水平板，需核实'
            if outer(x,2,1):return '顶板','水平最高'
            if outer(x,2,0):return '底板','水平最低'
            if a[depth]>.45*(hi-lo) and a[width]>100:return '活动层板','柜内水平板，核实固定方式'
        elif axis==width:
            if a[2]<min(height*.4,260) and a[depth]>150:return '抽侧板','矮纵板，需核实'
            return ('侧板' if any(outer(x,width,j) for j in (0,1)) else '中竖板'),'纵向位置'
        elif axis==depth:
            if t<=6 and outer(x,depth,1-front,40):return '背板','后侧薄板'
            if outer(x,depth,front,28) and a[width]>=105 and a[2]>=65 and t>=9:
                if a[2]<min(310,height*.53) and a[width]>1.25*a[2]:return '抽面','前侧宽矮板，核实抽屉'
                if a[2]>=height*.4:return '平开门','前侧立板，核实开启方式'
            if outer(x,depth,1-front,25) and a[2]>height*.55:return '背板','后侧立板'
        return '普通板','仅确认板形'
    for x in items:
        x['kind'],x['why']=infer(x)
        x['depth']=hi-lo
        x['width_axis']=width
        x['depth_axis']=depth
    for x in items:
        if x['kind']!='普通板' or x.get('saved') or x.get('hint') or x['size'][depth]!=min(x['size']):continue
        for b in items:
            if b['kind']!='抽底' or abs(b['max'][2]-x['min'][2])>24:continue
            if abs(b['size'][width]-x['size'][width])>35 or abs(b['min'][width]-x['min'][width])>25:continue
            if abs((b['min'][depth]-x['max'][depth]) if front else (b['max'][depth]-x['min'][depth]))>25:continue
            if any(y['kind'] in ('抽面','无拉手抽面') and y['min'][2]-5<=x['min'][2]<x['max'][2]<=y['max'][2]+5 and y['min'][width]-5<=x['min'][width] and y['max'][width]+5>=x['max'][width] for y in items):
                x['kind'],x['why']='抽后板','与抽底后沿及抽面匹配'
                break
    return items

def material(x,lib):
    if x['kind'] in ROLES:return ''
    t=x['thickness'];old=x.get('original','')
    opts=[k for k,v in lib['materials'].items() if abs(t-v['thickness_mm'])<=lib['settings'].get('thickness_tolerance_mm',.25)+1.e-7]
    if old in opts:return old
    if old:return ''
    opts=[k for k in opts if lib['materials'][k].get('catalog_plan')]
    tag=x['label']
    family='密度板' if re.search('密度|MDF',tag,re.I) else '刨花板' if re.search('刨花|颗粒',tag) else '马六甲' if '马六甲' in tag else ''
    if not family:family='密度板' if t<6 else '刨花板'
    opts=[k for k in opts if family in k and k.startswith('参考·')]
    if not opts:return ''
    style='木纹' if re.search('木纹|橡木|胡桃|walnut|oak',tag,re.I) else '素色'
    if x['kind']=='待判断':return ''
    return next((k for k in opts if style in k),opts[0])

def code_for(ref,f,depth=0):
    num=REF[FAMILIES.index(f)]
    if f=='滑轨' and depth>0:
        if depth<305:return ''
        num=485 if depth>=430 else 480 if depth>=370 else 472
    return next((k for k,v in ref.items() if v['row']==num),'')
def joints(items):
    # Count end contacts once per horizontal board and upright.
    uprights=[x for x in items if x['kind'] in ('侧板','中竖板')]
    count=0
    for x in items:
        if x['kind'] not in ('顶板','底板','固定层板'):continue
        w=x['width_axis'];d=1-w
        for y in uprights:
            overlap=lambda a:min(x['max'][a],y['max'][a])-max(x['min'][a],y['min'][a])
            touch=lambda a:min(abs(x['min'][a]-y['max'][a]),abs(y['min'][a]-x['max'][a]))<=2
            if overlap(d)>=80 and ((touch(w) and overlap(2)>1) or (touch(2) and overlap(w)>1)):count+=1
    return count
def hardware(items,ref,cfg,lib):
    seen=dict.fromkeys(FAMILIES,0);need=seen.copy();rules={};doors=drawers=handles=shelves=0
    for x in items:
        k=x['kind'];qty=int(x['qty'])
        if k in ('平开门','无拉手门'):doors+=qty
        if k in ('抽面','无拉手抽面'):drawers+=qty
        if k in ('平开门','抽面'):handles+=qty
        if k=='活动层板':shelves+=qty
        key=x.get('buy','')
        f=ref.get(key,{}).get('family') or family(lib['purchases'].get(key,{}).get('name','')) or (k if k in FAMILIES else '')
        if f:seen[f]+=qty*float(x.get('usage') or 1)
    contacts=joints(items)
    side_depths=[x['size'][x['depth_axis']] for x in items if x['kind']=='抽侧板' and x.get('depth_axis') in (0,1)]
    rail_depth=min(side_depths) if side_depths else (items[0]['depth'] if items else 0)
    h=int(cfg.get('hinges',2));r=int(cfg.get('slides',2));c=int(cfg.get('connector',2))
    amounts=[doors*h,drawers*r,handles,shelves*4,contacts*c,contacts*c,contacts*c]
    desc=['%d 门 × %d'%(doors,h),'%d 抽 × %d 件'%(drawers,r),'%d 个有拉手面 × 1'%handles,'%d 层 × 4'%shelves]+['%d 个接面 × %d'%(contacts,c)]*3
    if drawers:
        desc[1]+=(' · 抽侧最短' if side_depths else ' · 柜深估算')+' %g mm'%rail_depth
        if len(set(side_depths))>1:desc[1]+=' · 多深度请复核'
    out=[]
    for i,f in enumerate(FAMILIES):
        auto=max(0,amounts[i]-seen[f])
        opt=cfg.get('options',{}).get(f,{})
        qty=opt.get('qty',auto)
        key=opt.get('key') or code_for(ref,f,rail_depth)
        info=ref.get(key,{})
        m=lib['purchases'].get(key,{})
        problems=[]
        if qty>0:
            if not info or info.get('family')!=f or not m:problems.append('须选原表规格')
            elif m.get('unit')!='件' or m.get('review_required') or m.get('independent'):problems.append('请核实采购单位或独立核算设置')
            elif not all(isinstance(m.get(s),(float,int)) and math.isfinite(m[s]) and m[s]>0 for s in ['internal','external']):problems.append('价格未填')
            if qty!=int(qty):problems.append('用量非整件，请手动指定补入数')
        out.append(dict(family=f,qty=qty,need=amounts[i],seen=seen[f],key=key,auto=auto,manual='qty' in opt,rule=desc[i],source=info.get('source',''),net=info.get('net'),name=m.get('name','请选择规格'),internal=m.get('internal'),external=m.get('external'),weight=m.get('weight_kg'),problems=problems))
    return out

def signature(items):
    return hashlib.sha256(json.dumps(sorted((x['id'],x['crc'],x['kind'],str(x['qty']),x.get('buy',''),float(x.get('usage') or 1)) for x in items)).encode()).hexdigest()
def virtual(lines,mode):
    return [dict(object_id='AUTO:'+l['family'],part_id='补配-'+l['family'],purchase_item=l['key'],purchase_usage=l['qty'],quantity=1,role='HARDWARE',price_review=mode,weight_kg=0,process_reviewed=True,unit_review='CONFIRMED',purchase_unit='件') for l in lines if l['qty']>0 and not l['problems']]
