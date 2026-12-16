"""RhinoCommon solid analysis in mm. No object name or layer inputs."""
import math,copy,json,hashlib
from collections import Counter
import Rhino
_cache={}

def box(g,s):
    b=g.GetBoundingBox(True)
    lo=[b.Min[i]*s for i in range(3)]
    hi=[b.Max[i]*s for i in range(3)]
    return lo,hi,[round(hi[i]-lo[i],5) for i in range(3)]

def segments(c):
    if not c:return []
    out=[]
    for piece in c.DuplicateSegments() or [c]:
        if piece.SpanCount>1 and piece.SpanCount<500 and not piece.IsLinear() and not piece.TryGetArc()[0]:
            spans=[piece.Trim(piece.SpanDomain(i)) for i in range(piece.SpanCount)]
            if all(spans) and all(a.IsLinear() or a.TryGetArc()[0] for a in spans):
                out.extend(spans);continue
        out.append(piece)
    return out

def measure(br,s,tol):
    low,high,sz=box(br,s)
    n=sz.index(min(sz));u,v=[i for i in range(3) if i!=n]
    t=sz[n];eps=max(.035,tol*s*1.5)
    info=dict(axis=n,uv=[u,v],holes=[],slots=[],bevel=[],radii=[],diags=[],outline=0,free=[],inner=[],review=[])
    if t<.2 or t>65 or not br.IsSolid:
        info['review'].append('非标准板厚或非闭合实体')
        return info
    ends=[];floors=[];bores={};walls=[];ang=set();curves=[]
    for f in br.Faces:
        lo,hi,w=box(f.DuplicateFace(False),s)
        if f.IsPlanar(tol):
            normal=f.NormalAt(f.Domain(0).Mid,f.Domain(1).Mid)
            dot=abs(normal[n])
            if dot>.99999:
                if abs(lo[n]-low[n])<eps or abs(hi[n]-high[n])<eps:
                    ends.append((w[u]*w[v],f,lo[n]))
                else:
                    gap=high[n]-hi[n] if normal[n]>0 else lo[n]-low[n]
                    floors.append((w,round(gap,3),lo,hi,f))
            elif dot>.001 and max(w[u],w[v])>3:
                degrees=round(math.degrees(math.acos(min(1.,dot))),2)
                if w[n]>=t*.96 and max(w[u],w[v])>t:
                    info['bevel'].append(degrees)
                elif w[n]>eps:ang.add(degrees)
            continue
        ok,cyl=f.TryGetCylinder()
        if ok:
            a=max(range(3),key=lambda j:abs(cyl.Axis[j]))
            if abs(cyl.Axis[a])>.9999:
                r=cyl.Radius*s
                others=[j for j in range(3) if j!=a]
                key=(a,)+tuple(round(cyl.Center[j]*s,3) for j in others)+(round(r,3),round(lo[a],3),round(hi[a],3))
                # Inner walls are concave. A fillet with the same radius is not a hole.
                uv=[f.Domain(j).Mid for j in (0,1)]
                norm=f.NormalAt(*uv)
                pt=f.PointAt(*uv)
                inward=sum((pt[j]-cyl.Center[j])*norm[j] for j in others)<0
                if inward:
                    bores.setdefault(key,[]).append((lo,hi))
                elif a==n and w[n]>=t-eps:info['radii'].append(round(r,3))
                continue
        if w[n]>eps and w[n]<t-eps:curves.append(w)
    if not ends:
        info['review'].append('未找到主板面，检查斜放或曲面')
        return info
    for key,patches in bores.items():
        a,b,c,r,start,end=key
        others=[j for j in range(3) if j!=a]
        if min(max(z[1][j] for z in patches)-min(z[0][j] for z in patches) for j in others)<2*r-eps:continue
        dep=round(end-start,3)
        info['holes'].append(dict(axis=a,d=round(2*r,3),depth=dep,through=dep>=sz[a]-eps,center=[b,c]))
    for w,gap,lo,hi,f in floors:
        L=max(w[u],w[v]);B=min(w[u],w[v])
        if B<eps or not eps<gap<t-eps:continue
        if any(h['axis']==n and abs(L-h['d'])<eps and abs(B-h['d'])<eps and all(abs((lo[j]+hi[j])*.5-h['center'][i])<eps for i,j in enumerate((u,v))) for h in info['holes']):continue
        if L>=max(10,2.8*B) and B<=100:
            info['slots'].append(dict(length=L,width=B,depth=gap,direction='竖' if v==2 and w[v]>w[u] else '横' if v==2 else ('纵' if w[v]>w[u] else '横')))
        else:info['free'].append([L,B,gap])
    face=max(ends,key=lambda e:e[0])[1]
    boundary=face.OuterLoop.To3dCurve()
    perimeter=boundary.GetLength()*s
    info['outline']=round(perimeter,4)
    lines=segments(boundary);straight=0
    for edge in lines:
        if edge.IsLinear(tol):
            straight+=1
            delta=edge.PointAtEnd-edge.PointAtStart
            if min(abs(delta[u]),abs(delta[v]))*s>2:
                info['diags'].append([1 if delta[u]*delta[v]>0 else -1,round(edge.GetLength()*s,3),round(math.degrees(math.atan2(abs(delta[v]),abs(delta[u]))),2)])
        elif not info['radii'] or 'arc_count' in info:
            try:
                ok,arc=edge.TryGetArc()
                if ok:
                    info['arc_count']=True
                    info['radii'].append(round(arc.Radius*s,3))
            except Exception:pass
    if not info['radii']:
        for trim in face.OuterLoop.Trims:
            edge=trim.Edge
            if edge and not edge.IsLinear(tol):
                try:
                    ok,arc=edge.DuplicateCurve().TryGetArc()
                    if ok:info['radii'].append(round(arc.Radius*s,3))
                except Exception:pass
    # The end with fewer interior openings avoids charging blind slots as cutouts.
    for _,f,z in ends:
        if not f.OuterLoop:continue
        shapes=[]
        for loop in f.Loops:
            if loop.LoopType!=Rhino.Geometry.BrepLoopType.Inner:continue
            cr=loop.To3dCurve();lo,hi,w=box(cr,s)
            if any(h['axis']==n and abs(w[u]-h['d'])<eps and abs(w[v]-h['d'])<eps and all(abs((lo[j]+hi[j])*.5-h['center'][i])<eps for i,j in enumerate((u,v))) for h in info['holes']):continue
            shapes.append(round(cr.GetLength()*s,4))
        walls.append(shapes)
    if walls:info['inner']=min(walls,key=len)
    info['odd_edges']=[round(e.GetLength()*s,3) for e in lines if not e.IsLinear(tol) or min(abs((e.PointAtEnd-e.PointAtStart)[k]) for k in (u,v))*s>2]
    info['profile']=bool((len(lines)!=4 or straight!=4 or info['diags']) and not info['bevel'])
    if info['diags'] and len(lines)==4 and len(info['diags'])==4:
        lengths=sorted(a[1] for a in info['diags'])
        if lengths[-1]>2.5*lengths[0] and abs(lengths[2]-lengths[3])<eps:
            info['strip']=[lengths[-1],lengths[0]]
    if (ang or curves) and not info['slots']:info['review'].append('局部斜面或曲面，核对倒角、造型或 V 槽')
    return info

def inspect(br,scale,tol,stamp):
    key=(stamp,scale,tol)
    if key not in _cache:
        if len(_cache)>2048:_cache.clear()
        try:_cache[key]=measure(br,scale,tol)
        except Exception as e:_cache[key]=dict(review=['无法完整测量，请人工校对 '+str(e)[:85]])
    return copy.deepcopy(_cache[key])

def frames(items):
    # Match two stiles, two cross rails and an inset; do not use Group or labels.
    used=set()
    for n in (1,0):
        u=1-n;v=2
        candidates=[x for x in items if x['geo'].get('axis')==n and not x.get('buy') and x['solid']]
        verts=[x for x in candidates if x['size'][v]>=2*x['size'][u] and x['size'][v]>=180]
        rails=[x for x in candidates if x['size'][u]>=1.5*x['size'][v] and x['size'][v]>=18]
        for l in sorted(verts,key=lambda x:x['min'][u]):
            if l['id'] in used:continue
            for r in sorted(verts,key=lambda x:x['min'][u]):
                if r['id'] in used:continue
                a,b=l['max'][u],r['min'][u]
                if not 90<b-a<2400 or any(abs(l[j][v]-r[j][v])>4 for j in ('min','max')):continue
                def near(x):return abs(x['min'][n]-l['min'][n])<=4 and abs(x['max'][n]-l['max'][n])<=4
                if not near(r):continue
                cross=[x for x in rails if x['id'] not in used and near(x) and abs(x['min'][u]-a)<=5 and abs(x['max'][u]-b)<=5]
                # Also support rails above/below shorter stiles.
                outer=[x for x in rails if x['id'] not in used and near(x) and abs(x['min'][u]-l['min'][u])<=5 and abs(x['max'][u]-r['max'][u])<=5]
                bot=next((x for x in cross if abs(x['min'][v]-l['min'][v])<=5),None) or next((x for x in outer if abs(x['max'][v]-l['min'][v])<=5),None)
                top=next((x for x in cross if abs(x['max'][v]-l['max'][v])<=5),None) or next((x for x in outer if abs(x['min'][v]-l['max'][v])<=5),None)
                if not top or not bot:continue
                c,d=bot['max'][v],top['min'][v]
                if d-c<90:continue
                inside=[x for x in candidates if x['id'] not in used and x['min'][u]>=a-16 and x['max'][u]<=b+16 and x['min'][v]>=c-16 and x['max'][v]<=d+16 and x['min'][n]>=l['min'][n]-25 and x['max'][n]<=l['max'][n]+25]
                center=[x for x in inside if x['size'][u]>=b-a-14 and x['size'][v]>=d-c-14 and not x['geo'].get('strip')]
                signs=set();bars=[]
                for x in inside:
                    sl=[diag for diag in x['geo'].get('diags',[]) if diag[1]>=.30*math.hypot(d-c,b-a)]
                    if sl:
                        signs.update(k[0] for k in sl);bars.append(x)
                has_x=len(signs)==2
                if not center and not has_x:continue
                parts=[l,r,bot,top]+inside
                tag=('X形拼框' if has_x else '常规拼框')
                if any(g['direction']=='竖' for x in inside for g in x['geo'].get('slots',[])):tag+='＋竖槽'
                for j,x in enumerate(parts):
                    used.add(x['id']);g=x['geo']
                    g.update(frame=tag,leader=j==0,frame_id=l['id'],members=sorted(y['id'] for y in parts),bar=x in bars)
                    if not x.get('saved') and not x.get('hint'):x['kind']='平开门' if j==0 else '拼框构件'
                    x['why']=tag+(' · 整门计一次' if j==0 else ' · 组成件')
                break

def suggest(x):
    g=x['geo'];out=[];tags=[]
    def add(code,qty,note,unit='',title=''):
        tags.append(note)
        row=dict(code=code,quantity=float(qty),note=note,auto110=True)
        if unit:row.update(unit=unit,name=title)
        out.append(row)
    if g.get('frame'):
        tags.append(g['frame'])
        if g['leader']:add('TPL-212' if 'X形' in g['frame'] else 'TPL-211',1,'整门装拼一次，含 %d 件'%len(g['members']))
    if g.get('bevel'):
        add('TPL-209',1,'斜切 '+','.join('%g°'%a for a in sorted(set(g['bevel'])))+'，每板一次')
    holes=Counter()
    for h in g.get('holes',[]):
        kind='通孔' if h['through'] else '盲孔'
        tags.append('%s Φ%g 深%g'%(kind,h['d'],h['depth']))
        if h['d']>=16 and x['thickness']<=6.01 and h['through'] and h['axis']==g['axis']:holes[h['d']]+=1
        elif h['d']>=16:add('G110-BORE',1,'大孔 Φ%g 深%g，核实铰杯孔或特殊钻孔'%(h['d'],h['depth']),'孔','大孔加工待定')
        else:tags.append('小孔暂含常规人工')
    if g.get('outline') and g.get('profile') and not g.get('bar'):
        tags.append('全周净长 %.2f mm'%g['outline'])
    if holes:add('TPL-208',sum((count+1)//2 for count in holes.values()),'薄板同径圆孔每两孔一次，单孔计一次')
    for (direction,l,w,depth),count in Counter((z['direction'],z['length'],z['width'],z['depth']) for z in g.get('slots',[])).items():
        add('GROOVE',round(l*count/1000,6),'%s槽 %d 条 × %g，宽 %g 深 %g mm'%(direction,count,l,w,depth))
    if g.get('radii'):tags.append('圆角 '+','.join('R%g×%d'%(r,c) for r,c in Counter(g['radii']).items()))
    if g.get('profile') and not g.get('bar') and not g.get('strip'):
        add('G110-PROFILE',1,'异形外轮廓 %.2f mm，核对铣切费'%g['outline'],'块','轮廓加工待定')
        short=sum(1 for v in g.get('odd_edges',[]) if v<600)
        long=len(g.get('odd_edges',[]))-short
        for num,count in [(206,short),(207,long)]:
            if count:
                add('TPL-'+str(num),count,'整周封边，按非直角轮廓段估算 %d 边'%count)
                out[-1]['edge110']=True
    if g.get('inner'):add('G110-OPEN',len(g['inner']),'镂空 %d 处，内轮廓 %g mm'%(len(g['inner']),sum(g['inner'])),'次','镂空加工待定')
    if g.get('free'):add('G110-RELIEF',1,'凹腔或雕刻候选 %d 处，核实雕刻或铣槽'%len(g['free']),'块','凹腔加工待定')
    if g.get('review'):add('G110-CHECK',1,'、'.join(g['review']),'块','待判定造型')
    return out,' · '.join(dict.fromkeys(tags)) or '常规板'

def stamp(x):
    return hashlib.sha256(json.dumps([x['crc'],x['geo']],sort_keys=True,ensure_ascii=True).encode()).hexdigest()

def prepare(items,rows,book,lib,kits):
    frames(items)
    for x in items:
        if x.get('depth',0)<70 and not (x.get('saved') or x.get('hint') or x['geo'].get('frame')) and x['kind'] in ('平开门','抽面','背板'):
            x['kind']='普通板';x['why']='无柜身深度，独立板件'
    for x,r in zip(items,rows):
        g=x['geo'];active=(r['role']=='BOARD' and x['solid'] and not x.get('rod'))
        auto,info=suggest(x) if active else ([], '非板件')
        try:previous=book.routes(r)
        except Exception:
            previous=[];x['broken110']=True
        if not x.get('default_edges') and r.get('edge_rule')!='4边':auto=[z for z in auto if not z.get('edge110')]
        if active:
            # Keep name-only hints for legacy models; a geometric hit takes precedence.
            for num in kits.geometry_steps(dict(x,big_holes=0)):
                code='TPL-'+str(num)
                if num in (211,212) and g.get('frame'):continue
                if any(z['code']==code for z in auto):continue
                if num==205:auto=[z for z in auto if z['code']!='G110-RELIEF']
                auto.append(dict(code=code,quantity=1,note='原名称或图层提示',auto110=True))
            if g.get('frame') and not x.get('hint') and x.get('saved') and not x.get('old_stamp'):
                x['why']+=' · 核实旧用途'
        sig=stamp(x)
        manual=x.get('manual') or (previous and not x.get('old_stamp'))
        same=x.get('old_stamp')==sig
        routes=previous if (manual or same) else auto
        if not active:routes=previous
        x.update(geom_sig=sig,auto_lines=auto,lines110=routes,detail=info,manual=bool(manual),
                 changed110=bool(manual and x.get('old_stamp') and not same),recognized=active)
        if not x.get('default_edges') and r.get('edge_rule')!='4边':
            x['lines110']=routes=[z for z in routes if not z.get('edge110')]
        x['routes']=[line.get('code','') for line in routes]
        r['geometry110']=info
        r['work110']='、'.join(dict.fromkeys((lib['processes'].get(z.get('code'),{}).get('name') or z.get('name') or z.get('code','记录异常')) for z in routes))
        if not same and x.get('old_stamp'):x['stale110']=True

def contour(x):
    g=x['geo']
    return g.get('outline',0) if g.get('profile') and not g.get('bar') and not x.get('rect_edge') else 0

def register(cat,lib,code,title,unit,rates):
    key='processes:'+code
    current=lib['processes'].get(code)
    if current:
        if current['unit']!=unit or current.get('pricing_mode')!='split':raise ValueError('已有工序单位或计价方式不同，请换新编号')
        if any(current.get(k)!=None for k in rates):raise ValueError('已有价格，请到价格底表新增报价版本，或换新编号')
        candidate=copy.deepcopy(lib)
    else:
        candidate,key=cat.add_entity(lib,'processes',code,dict(name=title,unit=unit,pricing_mode='split'))
    for field,rate in rates.items():
        cat._append_quote(candidate,key,field,dict(amount=rate,unit=unit,basis='net',confirmed=True,supplier='用户录入 · 几何工艺',note='本机新增，非 Orford 原价'))
    return cat.apply(candidate)

