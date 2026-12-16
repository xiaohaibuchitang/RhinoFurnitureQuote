#! python 3
"""One-window assisted BOM and supplementary hardware, per Rhino product."""
import Rhino,scriptcontext as sc
import Eto.Forms as F,Eto.Drawing as D
from System import Guid
import os,copy,hashlib,json,math

def install(h,base):
    geo=h['surface110'];kit=h['kit100']
    api=h['auto_logic'];core=h['core'];book=core.pricebook;tools=h['PriceUITools']
    panel,label,grid,data=[tools[k] for k in ('panel','label','grid','data')]
    box=h['_textbox'];text=h['_object_user_text']
    with open(os.path.join(h['SCRIPT_DIR'],'Orford090.json'),encoding='utf8') as f:source=json.load(f)
    ref=source['hardware']
    def choice(values,idx=0):
        a=F.DropDown()
        for v in values:a.Items.Add(str(v))
        a.SelectedIndex=idx
        return a
    def check(t,v):
        a=F.CheckBox();a.Text=t;a.Checked=v;return a
    def obj_of(r):
        return sc.doc.Objects.FindId(Guid(r['object_id']))
    def scan(rows,lib):
        out=[];scale=Rhino.RhinoMath.UnitScale(sc.doc.ModelUnitSystem,Rhino.UnitSystem.Millimeters)
        for r in rows:
            obj=obj_of(r)
            if not obj:continue
            shape090=obj.Geometry;b=shape090.GetBoundingBox(True)
            mn=[getattr(b.Min,c)*scale for c in 'XYZ'];mx=[getattr(b.Max,c)*scale for c in 'XYZ']
            size=[round(max(0,m-n),4) for m,n in zip(mx,mn)]
            try:solid=bool(shape090.IsSolid)
            except:solid=False
            simple=False;holes=set();br=None
            if solid:
                try:
                    br=h['packer']._as_brep(shape090)
                    if br and min(size)<=6:
                        for face in br.Faces:
                            ok,cy=face.TryGetCylinder()
                            if ok and cy.Radius*scale>=8:
                                holes.add((round(cy.Center.X*scale,2),round(cy.Center.Y*scale,2),round(cy.Center.Z*scale,2),round(cy.Radius*scale,2)))
                    simple=bool(br and br.Faces.Count==6 and all(f.IsPlanar(sc.doc.ModelAbsoluteTolerance) for f in br.Faces) and abs(abs(br.GetVolume())*scale**3-math.prod(size))<max(1,math.prod(size)*.0001))
                except:pass
            name=text(obj,'FQS090_ORIGINAL') or obj.Attributes.Name or ''
            layer=sc.doc.Layers[obj.Attributes.LayerIndex].FullPath
            tag=name+' '+layer
            saved=text(obj,'FQS090_KIND')
            buy=r['purchase_item'];role=r['role']
            hint=api.identify(name) or api.identify(layer.split('::')[-1])
            if role!='BOARD':
                hint=ref.get(buy,{}).get('family') or api.family(lib['purchases'].get(buy,{}).get('name','')) or (hint if hint and api.ROLES.get(hint)==role else next((k for k,v in api.ROLES.items() if v==role),'其他采购件'))
                if saved and api.ROLES.get(saved)!=role:saved=''
            elif saved in api.ROLES:saved='';hint='普通板'
            if saved and text(obj,'FQS090_CRC')!=str(r['revision'][0]):saved=''
            t=r['thickness_mm']
            try:qty=core.positive_integer(r['quantity'],'数量')
            except Exception:qty=1
            try:usage=float(r.get('purchase_usage') or 1)
            except:usage=1
            if not math.isfinite(usage) or usage<=0:usage=1
            try:codes=[str(v.get(a) or '') for v in book.routes(r) for a in ('code','name') if v.get(a)]
            except Exception:codes=[]
            g=geo.inspect(br,scale,sc.doc.ModelAbsoluteTolerance,(str(obj.Id),r['revision'][0])) if br and solid else {}
            out.append(dict(geo=g,default_edges=not text(obj,'FQS_EDGE_RULE') and t>=9,manual=text(obj,'FQS110_MANUAL')=='1',old_stamp=text(obj,'FQS110_STAMP'),rect_edge=text(obj,'FQS110_RECT')=='1',dimension_manual=r.get('dimension_override',False),routes=codes,big_holes=len(holes),id=r['object_id'],part=r['part_id'],label=tag,original=r['material'],qty=qty,usage=usage,buy=buy,saved=saved,hint=hint,
                min=mn,max=mx,size=size,solid=solid,simple=simple,aligned=abs(min(size)-t)<.3,rod=r.get('round_rod') and r['length_mm']>r['width_mm']*4,
                crc=str(r['revision'][0]),thickness=t))
        api.classify(out)
        geo.prepare(out,rows,book,lib,kit)
        for x in out:
            x['mat']=api.material(x,lib)
            if x['kind'] in api.FAMILIES and not x['buy']:x['buy']=api.code_for(ref,x['kind'],x['depth'])
        return out

    class SmartEditor(F.Panel):
        def __init__(self,owner,hardware=False,focus=''):
            super().__init__();self.owner=owner;self.rows=owner.rows[:];self.lib=owner.effective_library()
            self.items=copy.deepcopy(owner.items090);self.cfg=copy.deepcopy(owner.cfg090)
            self.loaded=owner.raw090();self.start=owner.stamp();self.modified=False;self.changing=False
            self.message=label('');self.before_issue_keys=owner.issue_keys()
            self.basis=choice(['成品外尺寸','基材 / 开料尺寸'],int(self.cfg.get('basis','FINISHED')=='CORE'))
            self.price=choice(['原表参考 / 当前选价','核查工厂询价'],int(self.cfg.get('review')=='FACTORY'))
            self.regular=check('简单方板按常规工艺',True);self.edge=choice(['未设边沿用无封边','新板四边（薄背板除外）'],int(self.cfg.get('edge',1)))
            self.cut=choice(['原表成品扣边 0.5 mm','按实际封边条厚度扣边'],int(self.cfg.get('physical',False)))
            self.foam=box(str(self.cfg.get('foam','')));self.foam.Width=90
            self.corner=box(str(self.cfg.get('corner','')));self.corner.Width=60
            self.structure=grid([('编号 / 原名',130),('用途',78),('尺寸 mm',128),('件',36),('选材 / 已关联件',205),('依据 · 请核实',145)])
            self.structure.Height=144
            self.typepick=choice(api.TYPES);self.mat=choice(['先选结构行'])
            self.tabs=F.TabControl()
            def page(name):
                p=F.TabPage();p.Text=name;body=panel();body.Padding=D.Padding(3)
                scroll=F.Scrollable();scroll.ExpandContentWidth=True;scroll.Content=body;p.Content=scroll;self.tabs.Pages.Add(p);return body
            a=page('① 结构与选材')
            a.Add(label('按名称、图层、相对位置推算。选行后下拉修正，可多选。未设口径的零件用下方默认值，保留已填项。'),True)
            a.Add(self.structure,True)
            a.AddSeparateRow(label('改用途'),self.typepick,label('选材 / 五金'),self.mat,None)
            a.AddSeparateRow(label('未确认项'),self.basis,self.price,self.regular,None)
            a.AddSeparateRow(self.edge,self.cut,label('开料尺寸不重复扣减。'),None)
            a.AddSeparateRow(label('每套泡沫 m³'),self.foam,label('护角个数'),self.corner,label('空白用底表估算，填 0 不计。'),None)
            self.foam.TextChanged+=self.touch;self.corner.TextChanged+=self.touch;self.cut.SelectedIndexChanged+=self.touch
            a.Add(owner.actions([('下一步 · 检查五金',lambda s,e:setattr(self.tabs,'SelectedIndex',1))]),True)
            b=page('② 五金与补配数')
            self.summary=label('');b.Add(self.summary,True)
            self.hinges=choice(['每门 2 铰链','每门 3 铰链','每门 4 铰链'],self.cfg.get('hinges',2)-2)
            self.slides=choice(['每抽 1 件滑轨','每抽 2 件滑轨'],self.cfg.get('slides',2)-1)
            self.connector=choice(['不配连接件','每接面各 1 件','每接面各 2 件'],self.cfg.get('connector',2))
            b.AddSeparateRow(self.hinges,self.slides,self.connector,None)
            self.hg=grid([('类别',65),('应配',47),('已有',47),('另补',50),('元/件 内',75),('原表',66),('规格与用量依据',240)])
            self.hg.AllowMultipleSelection=False;self.hg.Height=176;b.Add(self.hg,True)
            self.sku=choice(['请选择']);self.amount=box('');self.amount.Width=70
            self.note=label('');b.Add(self.note,True)
            b.Add(self.sku,True)
            b.AddSeparateRow(label('另补件数'),self.amount,owner._page_button('恢复自动',self.reset),label('填 0 可不补。滑轨按件，非按副。'),None)
            b.Add(label('连接件按顶、底、固定层板与竖板的接面推算偏心轮、吊杆和木梢。用量为可改假设。已画五金从同类扣除。'),True)
            self.kit_init(page);self.geometry_init(page)
            self.structure.SelectionChanged+=self.select_part;self.typepick.SelectedIndexChanged+=self.set_kind;self.mat.SelectedIndexChanged+=self.set_mat
            self.hg.SelectionChanged+=self.pick_hw;self.sku.SelectedIndexChanged+=self.set_sku;self.amount.TextChanged+=self.change_qty
            for field in (self.hinges,self.slides,self.connector):field.SelectedIndexChanged+=self.settings
            for field in (self.basis,self.price,self.edge):field.SelectedIndexChanged+=self.touch
            self.regular.CheckedChanged+=self.touch
            self.tabs.SelectedIndexChanged+=self.tab_changed
            self.render_parts([0]);self.render_hw(api.FAMILIES.index(focus) if focus in api.FAMILIES else 0)
            self.tabs.SelectedIndex=int(hardware and bool(self.loaded))
            layout=panel();layout.Padding=D.Padding(2);layout.Add(self.tabs,True,True);layout.Add(self.message,True)
            layout.AddSeparateRow(owner._page_button('保存并自动核算',self.save_quote),owner._page_button('仅保存 BOM',self.save),owner._page_button('取消 / 收起',lambda s,e:owner.close_inline(self)),None)
            self.Content=layout
        def geometry_init(self,page):
            c=page('④ 几何工艺与人工')
            self.gbusy=True;self.gdirty=False;self.gloc=None;self.glist=[]
            self.gfilter=choice(['全部板件','仅检出特征 / 工序','仅待补价'])
            self.gsum=label('');c.AddSeparateRow(self.gfilter,self.gsum,None)
            self.gg=grid([('零件 / 序号',142),('几何依据 · mm',260),('计费工序',152),('工作量',80),('内 / 外小计',138),('来源',125)])
            self.gg.Height=151;self.gg.AllowMultipleSelection=False;c.Add(self.gg,True)
            self.gwhy=label('');c.Add(self.gwhy,True)
            self.gpick=choice(['选底表工艺']);self.gpick.Width=286
            self.gq=box('');self.gq.Width=72;self.gu=choice(book.UNITS);self.gu.Width=85
            self.gcode=box('');self.gname=box('');self.gcode.Width=145;self.gname.Width=175
            self.gedge=check('按矩形估封边',False)
            c.AddSeparateRow(self.gpick,label('单件工作量'),self.gq,self.gu,self.gedge,None)
            c.AddSeparateRow(label('编号'),self.gcode,label('名称'),self.gname,label('改编号可新建工序'),None)
            self.grates={k:box('') for k in book.RATE_FIELDS}
            for z in self.grates.values():z.Width=72
            self.gzero=check('确认零值',False)
            c.AddSeparateRow(label('未税　内工艺'),self.grates['internal_fee'],label('外工艺'),self.grates['external_fee'],label('内人工'),self.grates['internal_labor'],label('外人工'),self.grates['external_labor'],self.gzero,None)
            c.Add(label('留空跟随底表。原表整项已含工艺人工，拆分时填齐四项。新增到底表会立即保存四项价格。'),True)
            c.Add(self.owner.actions([('替换本行',lambda s,e:self.gapply('replace')),('加一道',lambda s,e:self.gapply('add')),('新增到底表并套用',lambda s,e:self.gapply('global')),('删除此工序',lambda s,e:self.gapply('delete')),('恢复几何建议',lambda s,e:self.gapply('reset')),('撤销输入',lambda s,e:self.gload())]),True)
            for z in [self.gcode,self.gname,self.gq,*self.grates.values()]:z.TextChanged+=self.gtouch
            self.gg.SelectionChanged+=self.gselect;self.gfilter.SelectedIndexChanged+=self.gfilterchange
            self.gpick.SelectedIndexChanged+=self.gpickchange
            self.gedge.CheckedChanged+=self.gtouch;self.gu.SelectedIndexChanged+=self.gtouch;self.gzero.CheckedChanged+=self.gtouch
            self.gbusy=False
        def gtouch(self,*a):
            if not self.gbusy:self.gdirty=True;self.modified=True
        def gfilterchange(self,*a):
            if self.gbusy:return
            if self.gdirty:
                self.gbusy=True;self.gfilter.SelectedIndex=self.glast;self.gbusy=False
                self.message.Text='请先替换本行、加一道或撤销输入。';return
            self.grefresh()
        def edge_sync(self):
            for x in self.items:
                if not x.get('default_edges') or x.get('manual'):continue
                x['lines110']=[z for z in x['lines110'] if not z.get('edge110')]
                if self.edge.SelectedIndex and x['thickness']>=9:
                    x['lines110']+=[z for z in x['auto_lines'] if z.get('edge110')]
        def grefresh(self,target=None):
            if self.gdirty:return
            self.edge_sync()
            self.gbusy=True;self.glast=self.gfilter.SelectedIndex;self.glist=[]
            rows=[];missing=0;total=0
            for i,x in enumerate(self.items):
                if x['kind'] in api.ROLES:continue
                for j,z in enumerate(x['lines110'] or [None]):
                    name=qty=cost=src='';bad=False
                    if z:
                        total+=1
                        try:
                            v=book.process_line(z,self.lib);name=v['name'];qty='%g %s'%(v['quantity'],v['unit'])
                            bad=bool(v['missing'])
                            cost='缺价 · 点此补' if bad else '%.3f / %.3f'%tuple((v['rates'][s+'_fee']+v['rates'][s+'_labor'])*v['quantity']*x['qty'] for s in ('internal','external'))
                            src='手填' if '单件覆盖' in v['rate_sources'].values() else z['code']
                        except Exception as err:bad=True;cost='待修改';name=z.get('code','')
                        missing+=int(bad)
                    if self.glast==2 and not bad:continue
                    if self.glast==1 and not z and x['detail']=='常规板':continue
                    self.glist.append((i,j))
                    rows.append((x['part'] or '板件 %03d'%(i+1),x['detail'],name or ('已手动移除' if x['manual'] else '无附加工序'),qty,cost,src))
            self.gsum.Text='共 %d 道，%d 道待完善。点击行高亮模型。小计含部件数量。'%(total,missing)
            data(self.gg,rows);self.gloc=None
            if rows:
                at=self.glist.index(target) if target in self.glist else 0
                self.gg.SelectedRow=at;self.gg.ScrollToRow(at)
            self.gbusy=False;self.gselect()
        def gselect(self,*a):
            if self.gbusy:return
            r=self.gg.SelectedRow
            if r<0 or r>=len(self.glist):
                if not self.gdirty:self.gloc=None;self.gwhy.Text='没有匹配的行'
                return
            if self.gdirty:
                self.gbusy=True;self.gg.SelectedRow=self.glist.index(self.gloc);self.gbusy=False
                self.message.Text='当前行有编辑，请先替换、添加或撤销输入。';return
            self.gloc=self.glist[r];self.gload()
        def gload(self):
            if self.gloc is None:return
            self.gbusy=True;i,j=self.gloc;x=self.items[i]
            self.gg.ScrollToRow(self.glist.index(self.gloc))
            z=(x['lines110'] or [{}])[j];k=z.get('code','');m=self.lib['processes'].get(k,{})
            self.gkeys=['']+sorted(self.lib['processes'],key=lambda s:(not s.startswith('TPL-2'),s))
            self.gpick.Items.Clear();self.gpick.Items.Add('自定义 / 待定工艺')
            for key in self.gkeys[1:]:self.gpick.Items.Add(key+' · '+self.lib['processes'][key]['name'])
            self.gpick.SelectedIndex=self.gkeys.index(k) if k in self.gkeys else 0
            self.gq.Text=str(z.get('quantity',1));self.gcode.Text=k;self.gname.Text=m.get('name') or z.get('name','')
            unit=z.get('unit') or m.get('unit','件');self.gu.SelectedIndex=book.UNITS.index(unit) if unit in book.UNITS else 0
            for f,c in self.grates.items():c.Text='' if z.get(f)==None else str(z[f])
            self.gedge.Enabled=bool(x['geo'].get('profile') and not x['geo'].get('bar'));self.gedge.Checked=x.get('rect_edge',False)
            self.gzero.Checked=bool(z.get('confirmed'));self.gbusy=False;self.gdirty=False
            note=z.get('note','');self.gwhy.Text=(x['detail']+(' · '+note if note and note not in x['detail'] else ''))[:152]
            self.owner.light110(x['id']);self.gprice(k)
        def gprice(self,k):
            m=self.lib['processes'].get(k,{})
            vals=['—' if m.get(f)==None else '%.5g'%m[f] for f in book.RATE_FIELDS]
            self.message.Text=('底表未税工艺 %s / %s · 人工 %s / %s　'%tuple(vals))+('整项含人工' if m.get('pricing_mode')=='bundle' else '分项计费')+'　修改后点替换本行。'
        def gpickchange(self,*a):
            if self.gbusy or self.gpick.SelectedIndex<0:return
            k=self.gkeys[self.gpick.SelectedIndex];m=self.lib['processes'].get(k,{})
            self.gcode.Text=k;self.gname.Text=m.get('name','')
            if m and m['unit'] in book.UNITS:
                if book.UNITS[self.gu.SelectedIndex]!=m['unit']:self.gq.Text='1'
                self.gu.SelectedIndex=book.UNITS.index(m['unit'])
            for c in self.grates.values():c.Text=''
            self.gzero.Checked=False;self.gtouch();self.gprice(k)
        def gapply(self,mode):
            try:
                if self.gloc is None:raise ValueError('请选择一个零件')
                i,j=self.gloc;x=self.items[i];lines=copy.deepcopy(x['lines110']);o=self.owner
                if mode=='reset':
                    lines=copy.deepcopy(x['auto_lines']);j=0
                elif mode=='delete':
                    if lines:lines.pop(j)
                    j=max(j-1,0)
                else:
                    key=str(self.gcode.Text).strip();name=str(self.gname.Text).strip()
                    if not name or not key:raise ValueError('请填写工序编号和名称')
                    qty=book.numeric(self.gq.Text,'工作量',1e-9);unit=book.UNITS[self.gu.SelectedIndex]
                    if unit in ('件','块','孔','道','个','次','边','套') and int(qty)!=qty:raise ValueError('计件工作量必须为整数')
                    line=dict(code=key,name=name,quantity=qty,unit=unit,confirmed=bool(self.gzero.Checked),note='人工核实 · '+x['detail'])
                    own={f:book.numeric(c.Text,'工序单价') for f,c in self.grates.items() if str(c.Text).strip()}
                    if 0 in own.values() and not line['confirmed']:raise ValueError('有免费或已含项目，请勾选确认零值')
                    if mode=='global':
                        if len(own)!=4:raise ValueError('新增底表请填全四项价格')
                        if self.start!=o.stamp():raise ValueError('产品或底表已变化，请重新打开')
                        candidate=geo.register(h['catalog'],o.library,key,name,unit,own)
                        book.process_line(line,candidate)
                        o.commit_book(candidate)
                        self.lib=o.effective_library();self.start=o.stamp()
                    else:
                        line.update(own)
                        if len(own)==4:line['pricing_mode']='split'
                        book.process_line(line,self.lib)
                    if mode=='add' or not lines:
                        if line in lines:raise ValueError('相同工序已经存在')
                        lines.append(line);j=len(lines)-1
                    else:lines[j]=line
                x.update(broken110=False,lines110=lines,routes=[z['code'] for z in lines],manual=mode!='reset',rect_edge=bool(self.gedge.Checked) and mode!='reset',changed110=False)
                self.modified=True;self.gdirty=False;self.grefresh((i,j))
                self.message.Text=('底表已保存。' if mode=='global' else '')+'本行已更新，请保存整套 BOM 后重算。'
                return True
            except Exception as ex:self.message.Text='未应用：'+str(ex);return False

        def kit_init(self,page):
            self.kbusy=True;self.kcurrent=None;self.kdirty=False
            c=page('③ 紧固件 · 辅料 · 工艺 · 包装')
            self.ksum=label('');c.Add(self.ksum,True)
            self.kfilter=choice(['全部项目','只看待处理','安装紧固件','装配辅料','附加工艺人工','包装辅料'])
            self.kadd=choice(list(kit.GROUPS.values()),1)
            self.kname=box('');self.kname.Width=110;self.kunit=box('件');self.kunit.Width=46
            c.AddSeparateRow(self.kfilter,label('新增'),self.kadd,self.kname,self.kunit,self.owner._page_button('加一项',self.addkit),None)
            self.kgrid=grid([('补算项目',130),('用量',65),('单位',60),('内部小计',82),('外部小计',82),('状态 / 规格',215)])
            self.kgrid.AllowMultipleSelection=False;self.kgrid.Height=124;c.Add(self.kgrid,True)
            self.kwhy=label('');c.Add(self.kwhy,True)
            self.ksku=choice(['待选']);c.Add(self.ksku,True)
            self.kstate=choice(kit.STATES);self.kqty=box('');self.kmass=box('')
            self.ki=box('');self.ke=box('');self.knote=box('');self.knote.Width=210
            for e in (self.kqty,self.kmass,self.ki,self.ke):e.Width=82
            c.AddSeparateRow(self.kstate,label('另补用量'),self.kqty,label('单重 kg'),self.kmass,None)
            c.AddSeparateRow(label('内部未税'),self.ki,label('外部未税'),self.ke,label('留空跟随底表，手填只改本套'),None)
            c.AddSeparateRow(label('依据'),self.knote,self.owner._page_button('应用本行',self.kapply),self.owner._page_button('恢复规则 / 删除自增项',self.kreset),None)
            self.kgrid.SelectionChanged+=self.kselect
            self.kfilter.SelectedIndexChanged+=self.filterkit
            for e in (self.kqty,self.kmass,self.ki,self.ke,self.knote):e.TextChanged+=self.ktouch
            self.ksku.SelectedIndexChanged+=self.ktouch;self.kstate.SelectedIndexChanged+=self.ktouch
            self.kbusy=False
        def ktouch(self,s,e):
            if self.kbusy:return
            self.modified=True;self.kdirty=True
            if s==self.kqty and self.kstate.SelectedIndex!=1:self.kstate.SelectedIndex=1
            if s==self.ksku and self.ksku.SelectedIndex>=0:
                self.kbusy=True;self.ki.Text='';self.ke.Text='';self.kmass.Text='';self.kbusy=False
        def ksave(self):
            if not self.kdirty or not self.kcurrent:return True
            try:
                r=self.kcurrent;key=r['key'];opts=self.cfg.setdefault('kit100',{})
                old=opts.get(key,{})
                v={k:old[k] for k in ('unit','group','name') if k in old}
                state=int(self.kstate.SelectedIndex)
                v.update(state=state,note=str(self.knote.Text).strip())
                if state==1:
                    v['qty']=kit.positive(self.kqty.Text,'数量')
                    if r['unit'] in ('件','块','套','次','个','张','包','边','孔') and v['qty']%1:raise ValueError('件数需为正整数。取消请选“不需要”')
                if r['options'] and self.ksku.SelectedIndex>=0:v['eid']=r['options'][self.ksku.SelectedIndex]
                if state<2:
                    if self.ki.Text.strip() or self.ke.Text.strip():
                        v['rates']=[kit.positive(a.Text,'单价') for a in (self.ki,self.ke)]
                        if not v['note']:v['note']='本产品手填'
                    if self.kmass.Text.strip():v['mass']=kit.positive(self.kmass.Text,'单重')
                if state==2 and not v['note']:raise ValueError('请写明含在哪项费用中')
                opts[key]=v;self.kdirty=False;self.message.Text='本行已应用，请保存整套 BOM。'
                return True
            except Exception as ex:
                self.message.Text='本行未应用：'+str(ex)+'。价格需同时填内外两栏。';return False
        def kapply(self,*a):
            if self.ksave():self.krefresh(self.kcurrent['key'] if self.kcurrent else '')
        def kreset(self,*a):
            if self.kcurrent:
                key=self.kcurrent['key'];self.cfg.setdefault('kit100',{}).pop(key,None)
                self.kdirty=False;self.modified=True;self.krefresh(key)
        def addkit(self,*a):
            if not self.ksave():return
            name=str(self.kname.Text).strip();u=str(self.kunit.Text).strip()
            if not name or not u:self.message.Text='请填写新增项目名称和单位。';return
            key='user_'+str(Guid.NewGuid())
            self.cfg.setdefault('kit100',{})[key]=dict(group=list(kit.GROUPS)[self.kadd.SelectedIndex],name=name,unit=u)
            self.modified=True;self.kbusy=True;self.kfilter.SelectedIndex=0;self.kbusy=False;self.kname.Text='';self.krefresh(key)
        def filterkit(self,*a):
            if not self.kbusy and self.ksave():self.krefresh()
        def krefresh(self,key=''):
            if self.kdirty and not self.ksave():return
            self.kbusy=True
            self.cfg['review']='FACTORY' if self.price.SelectedIndex==1 else 'HISTORICAL'
            allrows=kit.build(self.items,self.lines,self.cfg,self.lib)
            n=sum(bool(r['missing']) for r in allrows)
            self.ksum.Text='本页每套未税小计　内部 ¥%.2f　外部 ¥%.2f　待处理 %d 项。用量为建议，可选已含或不需要。'%(sum(r['amounts'][0] for r in allrows),sum(r['amounts'][1] for r in allrows),n)
            i=self.kfilter.SelectedIndex
            self.krows=[r for r in allrows if not i or (i==1 and r['missing']) or (i>=2 and r['group']==list(kit.GROUPS)[i-2])]
            self.krows.sort(key=lambda x:(not bool(x['missing']),x['qty']==0))
            data(self.kgrid,[(r['title'],'%g'%r['qty'],r['unit'],*['—' if r['qty'] and p is None else '%.4f'%v for p,v in zip(r['prices'],r['amounts'])],('【'+'、'.join(r['missing'])+'】' if r['missing'] else r['state']+' · ')+('手填' if r['manual'] else r['sku'])) for r in self.krows])
            self.kcurrent=None
            if self.krows:
                idx=next((j for j,r in enumerate(self.krows) if r['key']==key),0)
                self.kgrid.SelectedRow=idx;self.kgrid.ScrollToRow(idx)
            self.kbusy=False;self.kselect()
        def kselect(self,*a):
            if self.kbusy:return
            i=self.kgrid.SelectedRow
            if not self.krows or i<0:
                self.kwhy.Text='没有符合筛选条件的项目。';self.kcurrent=None;return
            if self.kdirty:
                key=self.krows[i]['key']
                if self.ksave():self.krefresh(key)
                else:
                    self.kbusy=True;self.kgrid.SelectedRow=self.krows.index(self.kcurrent);self.kbusy=False
                return
            self.kbusy=True;r=self.krows[i];self.kcurrent=r;v=self.cfg.get('kit100',{}).get(r['key'],{})
            self.kwhy.Text='%s · %s。应配 %g，已画 %g。%s'%(r['title'],r['rule'],r['need'],r['seen'],' / '.join(r['source']))
            self.ksku.Items.Clear()
            for eid in r['options']:
                e,vs,src,_,_=kit.rate_info(self.lib,eid)
                self.ksku.Items.Add('%s · %s · 内外 %s / %s 元/%s'%(e.get('name','缺失'),src[0],*[('%.6g'%v if v is not None else '待填') for v in vs],r['unit']))
            if not r['options']:self.ksku.Items.Add('原表无对应单价，请填每单位未税金额或确认已含 / 不需要')
            self.ksku.SelectedIndex=r['options'].index(r['eid']) if r['eid'] in r['options'] else 0
            self.ksku.Enabled=len(r['options'])>1
            self.kstate.SelectedIndex=v.get('state',0);self.kqty.Text=str(r['qty']);self.knote.Text=v.get('note','')
            self.kmass.Text=str(v.get('mass',''));self.ki.Text,self.ke.Text=map(str,v.get('rates',['','']))
            self.kbusy=False

        def dirty(self):return self.modified
        def touch(self,*a):self.modified=True
        def tab_changed(self,*a):
            if self.tabs.SelectedIndex in (1,2):self.render_hw(max(0,self.hg.SelectedRow))
            if self.tabs.SelectedIndex==2:self.krefresh()
            if self.tabs.SelectedIndex==3:self.grefresh(self.gloc)
        def render_parts(self,ids):
            self.changing=True
            data(self.structure,[(x['part'] or '待编号 %03d'%(j+1),x['kind'],'×'.join('%g'%n for n in x['size']),x['qty'],ref.get(x['buy'],{}).get('name') or x['buy'] or x['mat'] or '待选',x['why']) for j,x in enumerate(self.items)])
            for i in ids:self.structure.SelectRow(i)
            self.changing=False;self.select_part()
        def ids(self):return [int(i) for i in self.structure.SelectedRows if 0<=int(i)<len(self.items)]
        def select_part(self,*a):
            ids=self.ids()
            if self.changing or not ids:return
            self.changing=True
            group=[self.items[i] for i in ids];x=group[0];k=x['kind']
            self.owner.light110(x['id'])
            self.typepick.SelectedIndex=api.TYPES.index(k) if len(set(z['kind'] for z in group))==1 and k in api.TYPES else -1
            self.mat.Items.Clear();self.keys=[]
            if k in api.FAMILIES and all(z['kind']==k for z in group):
                self.keys=[i for i,v in ref.items() if v['family']==k]
            elif all(z['kind'] not in api.ROLES for z in group):
                self.keys=[i for i,v in self.lib['materials'].items() if all(abs(v['thickness_mm']-z['thickness'])<=self.lib['settings']['thickness_tolerance_mm']+1e-7 for z in group)]
            for key in self.keys:self.mat.Items.Add(ref[key]['name']+' K'+str(ref[key]['row']) if key in ref else key)
            val=x['buy'] or x['mat']
            self.mat.SelectedIndex=self.keys.index(val) if val in self.keys and all((z['buy'] or z['mat'])==val for z in group) else -1
            self.mat.Enabled=bool(self.keys);self.changing=False
        def set_kind(self,*a):
            if self.changing or self.typepick.SelectedIndex<0:return
            ids=self.ids()
            for i in ids:
                x=self.items[i];k=api.TYPES[self.typepick.SelectedIndex]
                if k==x['kind']:continue
                x.update(kind=k,why='手动修改',buy=api.code_for(ref,k,x['depth']) if k in api.FAMILIES else '',usage=1)
                x['mat']=api.material(x,self.lib)
            self.modified=True;self.render_parts(ids);self.render_hw(0)
        def set_mat(self,*a):
            if self.changing or self.mat.SelectedIndex<0:return
            ids=self.ids()
            for i in ids:
                x=self.items[i];x['buy' if x['kind'] in api.FAMILIES else 'mat']=self.keys[self.mat.SelectedIndex]
            self.modified=True;self.render_parts(ids);self.render_hw(0)
        def settings(self,*a):
            self.cfg.update(hinges=2+self.hinges.SelectedIndex,slides=1+self.slides.SelectedIndex,connector=self.connector.SelectedIndex)
            self.modified=True;self.render_hw(max(self.hg.SelectedRow,0))
        def render_hw(self,idx):
            self.changing=True
            self.lines=api.hardware(self.items,ref,self.cfg,self.lib)
            self.update_hw()
            self.hg.SelectedRow=idx;self.changing=False;self.pick_hw()
        def update_hw(self):
            rows=[];amt=0
            for l in self.lines:
                rate=l['internal'];amt+=(rate or 0)*l['qty']
                rows.append((l['family'],'%g'%l['need'],'%g'%l['seen'],('%g'%l['qty'])+('*' if l['manual'] else ''),'%g'%rate if rate!=None else '缺价',l['source'].split('!')[-1],l['rule']+' · '+l['name']))
            data(self.hg,rows)
            self.summary.Text='每套另补 %g 件，内部未税小计 ¥%.4f。* 手改，未计已建模件。规格和数量请核对。'%(sum(l['qty'] for l in self.lines),amt)
        def pick_hw(self,*a):
            i=self.hg.SelectedRow
            if self.changing or i<0:return
            self.changing=True;l=self.lines[i];self.sku.Items.Clear()
            self.codes=[k for k,v in ref.items() if v['family']==l['family']]
            for k in self.codes:
                v=ref[k];p=self.lib['purchases'].get(k,{})
                self.sku.Items.Add('%s · K%d · 现选内/外 %s / %s 元/件'%(v['name'],v['row'],p.get('internal'),p.get('external')))
            self.sku.SelectedIndex=self.codes.index(l['key']) if l['key'] in self.codes else -1
            self.amount.Text=str(self.cfg.get('raw',{}).get(l['family'],'%g'%l['qty']))
            self.note.Text=l['family']+' · '+l['rule']+'，扣已画 %g 件。'%l['seen']+(' '.join(l['problems']) or (l['source']+' 原未税 %s 元/件'%l['net']))
            self.changing=False
        def option(self,**kw):
            i=self.hg.SelectedRow
            if self.changing or i<0:return
            f=self.lines[i]['family'];self.cfg.setdefault('options',{}).setdefault(f,{}).update(kw)
            self.modified=True
        def set_sku(self,*a):
            if self.changing or self.sku.SelectedIndex<0:return
            self.option(key=self.codes[self.sku.SelectedIndex]);self.render_hw(self.hg.SelectedRow)
        def reset(self,*a):
            i=self.hg.SelectedRow
            if i<0:return
            f=self.lines[i]['family'];self.cfg.setdefault('options',{}).pop(f,None);self.cfg.setdefault('raw',{}).pop(f,None)
            self.modified=True;self.render_hw(i);self.message.Text=''
        def change_qty(self,*a):
            i=self.hg.SelectedRow
            if self.changing or i<0:return
            f=self.lines[i]['family'];v=str(self.amount.Text).strip();self.modified=True
            if not v.isascii() or not v.isdecimal() or len(v)>6:
                self.cfg.setdefault('raw',{})[f]=v;self.message.Text=f+' 请填非负整数，按每套另补件数。';return
            self.cfg.setdefault('raw',{}).pop(f,None);self.message.Text=''
            self.option(qty=int(v));self.changing=True;self.lines=api.hardware(self.items,ref,self.cfg,self.lib);self.update_hw();self.hg.SelectedRow=i;self.changing=False
        def save_quote(self,*a):
            if self.save(True):return self.owner.simulate100(list(self.owner.selection_ids))
        def save(self,*a):
            try:
                o=self.owner
                if self.start!=o.stamp() or self.loaded!=o.raw090():raise ValueError('批量、产品参数、价格或模型发生变化，请取消当前编辑，刷新后重试')
                self.edge_sync()
                if self.gdirty:
                    self.tabs.SelectedIndex=3;raise ValueError('工序有尚未应用的输入，请替换本行、添加或撤销输入')
                if not self.ksave():self.tabs.SelectedIndex=2;return
                if self.cfg.get('raw'):raise ValueError('另补数量需为非负整数：'+'、'.join(self.cfg['raw']))
                if len(self.items)!=len(self.rows) or len(self.items)!=len(o.selection_ids):raise ValueError('有缺失对象或 Block，请先选择独立零件')
                if self.tabs.SelectedIndex==0 and not (a and a[0] is True):
                    self.tabs.SelectedIndex=1;self.message.Text='请看本次补配件数和单位。确认后再次点击保存。';return
                for i,l in enumerate(self.lines):
                    if l['problems']:
                        self.hg.SelectedRow=i;raise ValueError(l['family']+'：'+'；'.join(l['problems']))
                basis=['FINISHED','CORE'][self.basis.SelectedIndex];review=['HISTORICAL','FACTORY'][self.price.SelectedIndex]
                self.cfg.update(review=review,basis=basis,edge=self.edge.SelectedIndex,physical=self.cut.SelectedIndex==1)
                for control,k,title in [(self.foam,'foam','泡沫体积'),(self.corner,'corner','护角个数')]:
                    v=str(control.Text).strip()
                    if v:
                        v=book.numeric(v,title)
                        if k=='corner' and int(v)!=v:raise ValueError('护角个数必须为整数')
                    self.cfg[k]=v
                reserved=h['_reserved_board_ids']([r['object_id'] for r in self.rows])
                existing=set(x['part'] for x in self.items if x['part']);seq=1;changes=[]
                prefix=core._slug(str(o.product_code.Text) or 'PRODUCT')
                for x,r in zip(self.items,self.rows):
                    obj=obj_of(r);k=x['kind'];part=x['part']
                    if not x['solid'] and not x['saved'] and r['geometry_state']!='ONE':
                        raise ValueError((part or x['label'])+' 不是已核实的单实体。请先从 BOM 排除辅助线或确认对象对应关系')
                    if not part.strip() or part in reserved:
                        while True:
                            part='%s-BRD-%03d'%(prefix,seq);seq+=1
                            if part not in existing and part not in reserved:break
                    reserved.add(part)
                    role=api.ROLES.get(k,'BOARD') if k!='待判断' else r['role']
                    attrs={'FQS_PART_ID':part,'FQS090_KIND':k,'FQS090_CRC':x['crc'],'FQS_PART_TYPE':role}
                    if x['solid'] and (x['simple'] or kit.geometry_steps(x) or k in api.FAMILIES or k=='圆棒') and r['geometry_state']=='PENDING':attrs['FQS_GEOMETRY_STATE']='ONE'
                    if role=='BOARD':
                        if x['mat']:attrs['FQS_MATERIAL']=x['mat']
                        if r['dimension_basis']=='PENDING':attrs['FQS_DIM_BASIS']=basis
                        if not text(obj,'FQS_EDGE_RULE'):attrs['FQS_EDGE_RULE']='4边' if self.edge.SelectedIndex and x['thickness']>=9 else '无'
                    if x['buy']!=r['purchase_item']:
                        if x['buy'] and any(float(r.get(key,0) or 0) for key in ['extra_internal','extra_external','independent_internal','independent_external']):
                            raise ValueError(part+' 已有手填费用，请在原 BOM 核实并清除重复费用再关联')
                        attrs.update(FQS_PURCHASE_ITEM=x['buy'],FQS_PURCHASE_USAGE='1',FQS_PURCHASE_UNIT='件' if x['buy'] else '',FQS_UNIT_REVIEW='CONFIRMED' if x['buy'] else 'PENDING')
                    if k in api.FAMILIES and not x['buy']:raise ValueError(part+' 五金请先选择原表规格')
                    if r['price_review']=='PENDING' or x['buy']!=r['purchase_item'] or (x['mat'] and r['material']!=x['mat']):
                        attrs['FQS_PRICE_REVIEW']='FACTORY' if r['price_review']=='FACTORY' else review
                    if self.regular.Checked and (x['simple'] or k in api.FAMILIES) and not book._flag(r.get('special_required')) and not book.routes(r) and not book._flag(r.get('process_reviewed')) and not any(word in x['label'] for word in ['斜切','圆孔','开槽','雕刻','异形','工艺','拼框','CNC']):
                        attrs['FQS_PROCESS_REVIEWED']='True'

                    if self.regular.Checked and kit.geometry_steps(x) and not x['routes'] and not book._flag(r.get('special_required')):
                        attrs['FQS_PROCESS_REVIEWED']='True'
                    if role=='BOARD' and x['recognized']:
                        if x.get('broken110'):raise ValueError(part+' 原工序数据异常，请在几何工艺页恢复建议或修改')
                        if x.get('changed110'):raise ValueError(part+' 有手改工艺且模型已变，请在几何工艺页重新确认或恢复建议')
                        for z in x['lines110']:book.process_line(z,self.lib)
                        attrs.update(FQS110_MANUAL='1' if x['manual'] else '0',FQS110_STAMP=x['geom_sig'],FQS110_RECT='1' if x.get('rect_edge') else '0',FQS_PROCESSES=json.dumps(x['lines110'],ensure_ascii=False),FQS_SPECIAL_REQUIRED=str(bool(x['lines110']) or (book._flag(r.get('special_required')) and not x['manual'] and not x.get('old_stamp'))))
                        if x['lines110'] or x['manual'] or (self.regular.Checked and (x['geo'].get('frame') or x['geo'].get('holes'))):attrs['FQS_PROCESS_REVIEWED']='True'
                        if r['geometry_state']=='PENDING' and x['geo'].get('axis')!=None:attrs['FQS_GEOMETRY_STATE']='ONE'
                    changes.append(attrs)
                self.cfg['version100']=True
                self.cfg['signature']=api.signature(self.items)
                raw=json.dumps(self.cfg,ensure_ascii=False,sort_keys=True)
                def store():
                    sc.doc.Strings.SetString(o.key090(),raw)
                    if o.raw090()!=raw:raise ValueError('五金配置未写入，检查模型可写性')
                h['BOMWriteRows'](o,self.rows,changes,store)
                self.modified=False;o.close_inline(self,False)
                o._set_status('已保存整套识别和五金，待处理 %d 项。修改后请重算。'%len(o.issues))
                return True
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class Dialog(base):
        def __init__(self,lib,path):
            self.kitrows=[];self.extra090=[];self.items090=[];self.hw090=[];self.cfg090={};self.confirmed090=False
            self.mark110=None;self.lit110=''
            self.ref090=ref;self.source090=source
            super().__init__(lib,path)
            self.bom_grid.SelectionChanged+=lambda s,e:self.mark_grid110(s,self.filtered)
            self.bom_grid.CellClick+=lambda s,e:self.mark_grid110(s,self.filtered)
            self.process_grid.SelectionChanged+=lambda s,e:self.mark_grid110(s,self.process_rows)
            self.Closed+=self.clear110
            self.help_output.Text='纯板自动核算会按 2 个连接点/接面、常规工艺和新厚板四面封边预估。第三页检查补价。\n1.1.0　先选完整家具 → 识别整柜 → 在结构表修正 → 核对另补五金 → 保存。配置保存在当前对象组合，保存 3dm 后可复用。\n价格取 Orford 底表，五金数量为结构推算。配件单重需核实。\n'+self.help_output.Text
            self.bom_info.Text='点行高亮模型。几何工艺可改工序、用量、内外单价与人工。拼框按一扇计，竖槽另按米计。'
            self.old_info='先点“识别整柜”批量确认，再用“五金”改数量。双击原 BOM 改尺寸、采购和实际用量。'
        def key090(self):
            return 'FQ110.'+hashlib.sha256('|'.join(sorted(map(str,self.selection_ids))).encode()).hexdigest()
        def raw090(self):
            return (self.document.Strings.GetValue(self.key090()) or '') if self.selection_ids else ''
        def effective_library(self):
            lib=super().effective_library()
            if not getattr(self,'selection_ids',None):return lib
            cfg=json.loads(self.raw090() or '{}')
            package=dict(lib['packaging'])
            if cfg.get('foam','')!='':package['foam_m3_090']=cfg['foam']
            if cfg.get('corner','')!='':package['corner_count']=cfg['corner']
            return dict(lib,packaging=package,settings=dict(lib['settings'],template_cut090=not cfg.get('physical',False)))
        def stamp(self):
            return hashlib.sha256((super().stamp()+self.raw090()).encode()).hexdigest()
        def _refresh_preview(self):
            self.kitrows=[];self.extra090=[];self.items090=[];self.hw090=[];self.cfg090={};self.confirmed090=False
            super()._refresh_preview()
            if not self.rows:return
            with self.document_scope():
                lib=self.effective_library()
                self.items090=scan(self.rows,lib)
                raw=self.raw090();self.cfg090=json.loads(raw or '{}')
                self.confirmed090=self.cfg090.get('signature')==api.signature(self.items090)
                if any(x.get('stale110') for x in self.items090):self.confirmed090=False
                self.hw090=api.hardware(self.items090,ref,self.cfg090,lib)
                self.kitrows=kit.build(self.items090,self.hw090,self.cfg090,lib)
                for r,x in zip(self.rows,self.items090):
                    r.update(function090=x['kind'],reason090=x['why'],source090=ref.get(r.get('purchase_item'),{}).get('source',''))
                def issue(k,m,block=False,f=''):self.add_issue(k,m,'smart','',block,f)
                if not self.confirmed090:
                    issue('结构与五金待核对','结构、数量或已画五金变动，请核实补配数量' if raw else '一次确认整套用途、材料与五金；未保存前不计补配件',bool(raw))
                else:
                    for r in self.kitrows:
                        if r['missing']:issue('生产补项',r['title']+' · '+'、'.join(r['missing'])+'，请填单价或核对是否已含',False,'kit:'+r['key'])
                    missing_mass=kit.totals(self.kitrows)[1]
                    if missing_mass:
                        first=next(r for r in self.kitrows if r['title']==missing_mass[0])
                        issue('辅料缺重','补单重后复核毛重：'+'、'.join(missing_mass),False,'kit:'+first['key'])
                    for l in self.hw090:
                        if l['problems']:issue('补配五金缺价',l['family']+' · '+'；'.join(l['problems']),True,l['family'])
                    self.extra090=api.virtual(self.hw090,self.cfg090.get('review','HISTORICAL'))
                    for i in book.evaluate(self.extra090,lib)['issues']:
                        if i['kind']=='物料重量' and any(a['kind']=='物料重量' and a['message']==i['message'] for a in self.issues):continue
                        f=i['object_id'].split(':')[-1]
                        issue('补配五金单重' if i['kind']=='物料重量' else '补配五金待询价' if i['kind']=='工厂价未落实' else '补配五金缺价',f+' · '+('补单重以完善毛重' if i['kind']=='物料重量' else i['message']),i['blocking'],f)
                    for x in self.items090:
                        if x['kind']=='待判断':issue('结构与五金待核对','有未判断结构，请在 BOM 指定用途')
                self.filter_rows();self.display_issues()
                if self.catalog_ready and self.extra090:self.refresh_book()
                self.selection_label.Text='选中 %d · BOM %d 件 · %s %g 件 · 待处理 %d 项'%(len(self.selection_ids),len(self.rows),'另补五金' if self.confirmed090 else '五金建议',sum(l['qty'] for l in self.hw090),len(self.issues))
        def smart_open(self,s=None,e=None,hardware=False,focus=''):
            if not self.can_open_inline(1):return
            if any(e.dirty() for page,e in self.active_editors.items() if page!=1):
                self._set_status('请先保存或取消其他页的编辑');return
            if not self.rows:self._set_status('请先选择完整产品');return
            with self.document_scope():
                editor=SmartEditor(self,hardware,focus)
                self.show_inline(editor,1,'整柜识别 · 先核对用途和规格，再保存。五金数量为推算，原表提供单价。')
                return editor
        def resolve_issue(self,all_same):
            i=self.issue_grid.SelectedRow
            if 0<=i<len(self.issue_groups):
                a=self.issue_groups[i][0]
                if a['kind'] in ('特殊工艺缺价','特殊工艺未配置','工艺记录错误'):
                    return self.geometry_open(key=a.get('object_id',''),missing=True)
                if a['action']=='smart':
                    if not self.can_open_inline(3):return
                    f=a['material']
                    if f.startswith('kit:'):return self.open_kit(focus=f[4:])
                    if a['kind'] in ('补配五金单重','补配五金待询价'):
                        line=next(l for l in self.hw090 if l['family']==f)
                        eid=self.library['purchases'][line['key']]['catalog_entity']
                        if a['kind']=='补配五金单重':
                            if not self.can_open_inline(1):return
                            editor=h['BOMPurchaseSpecEditor'](self,eid)
                            self.show_inline(editor,1,'补配件单重 · '+line['name']);return editor
                        self.tabs.SelectedIndex=5;return self.open_quote(eid)
                    return self.smart_open(hardware=bool(f),focus=f)
            return super().resolve_issue(all_same)
        def clear110(self,*a):
            try:
                if self.mark110:
                    self.mark110.Enabled=False;self.mark110.Dispose()
                if self.lit110:self.document.Views.Redraw()
            except Exception:pass
            self.mark110=None;self.lit110=''
        def light110(self,key):
            if not key or self._closing:return
            self.clear110()
            try:
                from System.Drawing import Color
                obj=self.document.Objects.FindId(Guid(str(key)))
                br=h['packer']._as_brep(obj.Geometry)
                if br is None:return
                curves=br.DuplicateEdgeCurves()
                self.mark110=Rhino.Display.CustomDisplay(True)
                for c in curves:self.mark110.AddCurve(c,Color.FromArgb(255,55,12),5)
                self.lit110=str(key);self.document.Views.Redraw()
            except Exception as err:self._set_status('高亮失败：'+str(err))
        def mark_grid110(self,grid,rows):
            i=grid.SelectedRow
            if 0<=i<len(rows):
                key=rows[i]['object_id'];self.light110(key)
                ed=self.active_editors.get(1)
                if grid==self.bom_grid and ed and hasattr(ed,'gloc') and ed.tabs.SelectedIndex==3 and not ed.gdirty:
                    idx=next((j for j,x in enumerate(ed.items) if x['id']==key),-1)
                    hit=next((j for j,loc in enumerate(ed.glist) if loc[0]==idx),-1)
                    if hit>=0:ed.gg.SelectedRow=hit;ed.gg.ScrollToRow(hit)
        def geometry_open(self,s=None,e=None,key='',missing=False):
            if not key and self.selected_rows():key=self.selected_rows()[0]['object_id']
            ed=self.smart_open()
            if ed:
                ed.tabs.SelectedIndex=3
                i=next((j for j,x in enumerate(ed.items) if x['id']==key),None)
                if i!=None:
                    lines=ed.items[i]['lines110']
                    col=0
                    if missing:
                        for k,row in enumerate(lines):
                            try:
                                if book.process_line(row,ed.lib)['missing']:col=k;break
                            except Exception:col=k;break
                    ed.grefresh((i,col))
                    if missing:
                        try:ed.grates['internal_fee'].Focus();ed.grates['internal_fee'].Handler.Control.BringIntoView()
                        except Exception:pass
                return ed

        def open_kit(self,s=None,e=None,focus=''):
            ed=self.smart_open()
            if ed:
                ed.tabs.SelectedIndex=2;ed.krefresh(focus)
                if ed.kcurrent:
                    try:
                        ctl=ed.ki if ed.kcurrent['missing'] else ed.kqty
                        ctl.Focus();ctl.Handler.Control.BringIntoView()
                    except Exception:pass
            return ed
        def edit_cost(self,s,e):
            idx=self.cost_grid.SelectedRow
            if self.last_result and 0<=idx<len(self.last_result['breakdown']):
                row=self.last_result['breakdown'][idx]
                if row['action']=='kit':
                    match=next((x['key'] for x in self.kitrows if kit.GROUPS[x['group']]==row['name'] and x['qty']),'')
                    return self.open_kit(focus=match)
            return super().edit_cost(s,e)
        def auto_quote(self,s=None,e=None):
            self._check_editor_drafts()
            ids=self._selected_ids('选择完整板材模型')
            self._refresh_preview()
            if not self.confirmed090:
                ed=self.smart_open()
                if ed:
                    ed.tabs.SelectedIndex=3 if any(x.get('lines110') for x in ed.items) else 2;ed.message.Text='核对本次建议，点击“保存并自动核算”。将写入名称和 BOM，不移动模型。'
                return ed
            return self.simulate100(ids)
        def simulate100(self,ids):
            with self.document_scope():return self.calculate_pack100(ids)
        def calculate_pack100(self,ids):
            self.preflight()
            if self.manual_package.Checked:return self._on_quick_quote(None,None)
            if any(float(x['quantity'])!=1 for x in self.rows):
                raise ValueError('数量和实体不一致，请填运输外尺寸或补齐实物后重算')
            pk=h['packer'];settings=pk.Settings()
            if set(map(str,pk.expand_group_selection(ids)))!=set(map(str,ids)):
                raise ValueError('选择中缺少组合成员，请重新选择完整组合或手填运输外尺寸')
            parts=pk.collect_parts(ids,True)
            if not parts or not all(pk.standardize_part(p) for p in parts):raise ValueError('包装几何无效，请检查组合或手填运输尺寸')
            layout=pk.build_pack(parts,settings)
            from collections import Counter
            actual=Counter(str(g) for entry in layout.placements for g in entry.part.source_ids)
            if actual!=Counter(map(str,ids)) or any(sum(entry.part is p for entry in layout.placements)!=1 for p in parts):
                raise ValueError('装箱有重复或缺件，请复核包装')
            dims=pk._result_dimensions(layout,settings)
            size={long+'_mm':round(pk._model_to_mm(dims['final_'+short]),3) for long,short in zip(('length','width','height'),'lwh')}
            size.update(source='板材组合自动排布 · 运输外尺寸',packing_warnings=list(layout.warnings))
            return self._quote(ids,size)

        def show_result(self,result):
            super().show_result(result)
            self.output.Text+='\n生产补项 · 每套未税 内部 / 外部'
            for r in result.get('kit100',[]):
                if r['qty'] or r['state']!='按规则':
                    self.output.Text+='\n%s %g %s · %.4f / %.4f · %s %s %s'%(r['title'],r['qty'],r['unit'],*r['amounts'],r['state'],r['note'],'、'.join(r['missing']))
            self.output.Text+='\n用量依据：'+result['basis090']
            self.output.Text+='\n\nOrford V3.7F24 · 核价总表 M18 / M23 · 计件板 %d\n'%result['labor_rule']['count']
            for l in result.get('hardware090',[]):
                if l['qty'] or l['seen']:self.output.Text+='%s · %s · 已有 %g · 另补 %g 件 · %s · %s\n'%(l['family'],l['rule'],l['seen'],l['qty'],l['name'],l['source'])
    return Dialog
