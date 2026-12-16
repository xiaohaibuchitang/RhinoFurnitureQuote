#! python 3
# -*- coding: utf-8 -*-
"""Issue-page repair forms and explicit per-part edging references."""
import copy
import hashlib
import json
import Eto.Forms as F
import Eto.Drawing as D


def install(h,base):
    policy=h['policy'];core=h['core'];edge=core.edgepricing;cat=h['catalog'];t=h['PriceUITools']
    label,panel,form=(t[k] for k in ('label','panel','field_form'))
    box=h['_textbox'];Parent=h['PriceInlineEditor'];write=h['BOMWriteRows']

    def choose(options,value=None):
        c=F.DropDown();c.Tag=options
        for k,title in options:c.Items.Add(title)
        keys=[k for k,title in options];c.SelectedIndex=keys.index(value) if value in keys else 0
        return c
    def value(c):return list(c.Tag)[int(c.SelectedIndex)][0]
    def setvalue(c,key):c.SelectedIndex=[k for k,title in list(c.Tag)].index(key)
    def digest(lib):return hashlib.sha256(json.dumps(lib,sort_keys=True).encode('utf-8')).hexdigest()
    def fmt(v):return '缺价' if v is None else '%g'%float(v)

    class Editor(Parent):
        def __init__(self,owner):super().__init__(owner)
        def input_stamp(self):
            return repr([bool(c.Checked) if isinstance(c,F.CheckBox) else int(c.SelectedIndex) if isinstance(c,(F.DropDown,F.ComboBox)) else str(c.Text) for c in self.controls])

    class PlanPicker(Editor):
        def __init__(self,owner,rows):
            super().__init__(owner)
            self.rows=rows;self.lib=owner.effective_library();self.stamp=owner.stamp()
            content=panel();choices=[('','请选择同厚度成品板方案')]
            for code,m in sorted(self.lib['materials'].items()):
                if m.get('catalog_plan'):
                    try:policy.compatible(rows,m,self.lib['settings'])
                    except ValueError:continue
                    choices.append((code,'%s · 内 %s / 外 %s 元/㎡'%(code,fmt(m.get('internal_price_per_m2')),fmt(m.get('external_price_per_m2')))))
            self.pick=choose(choices,'');self.controls=[self.pick];self.primary_control=self.pick
            content.Add(label('只关联本次选中的 %d 件。保留原封边方式、单件借价和纹向。参考方案使用历史底表，请核实用料。'%len(rows)),True)
            content.Add(form([('成品板方案',self.pick)]),True)
            self.preview=label('没有可选方案时请按厚度分别选择，或新建方案。')
            content.Add(self.preview,True)
            content.Add(owner.actions([('自行组合 / 复制',lambda s,e:self.custom())]),True)
            self.pick.SelectedIndexChanged+=self.explain
            self.finish(content,self.save,'确认并关联所选板件')
        def custom(self):
            if self.owner.can_open_inline(self.page):
                self.owner.show_inline(h['BOMMaterialEditor'](self.owner,self.rows),self.page,'组合成品板方案')
        def explain(self,s,e):
            code=value(self.pick)
            if not code:self.preview.Text='请选择方案';return
            m=self.lib['materials'][code];p=m['catalog_plan']
            self.preview.Text='  /  '.join(title+' '+(self.lib['catalog']['entities'][p[k]]['code'] if p.get(k) else '无') for k,title in [('base','基材'),('front','正面'),('back','背面'),('press','压贴'),('edge','封边')])+'。内外封边 %s / %s 元/米，密度 %s kg/m³。'%(fmt(m.get('internal_edge_per_m')),fmt(m.get('external_edge_per_m')),fmt(m.get('density_kg_m3')))
        def save(self,s=None,e=None):
            try:
                code=value(self.pick)
                if not code:raise ValueError('请先选择成品板方案')
                if self.owner.stamp()!=self.stamp:raise ValueError('数据已变化，请取消后重新打开')
                policy.compatible(self.rows,self.lib['materials'][code],self.lib['settings'])
                write(self.owner,self.rows,[{'FQS_MATERIAL':code,'FQS_PRICE_REVIEW':'PENDING'} for r in self.rows]);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class FieldEditor(Editor):
        """A repair edits only the relevant fields, leaving the full BOM editor intact."""
        def __init__(self,owner,rows,fields):
            super().__init__(owner);self.rows=rows;self.inputs={};self.fields=fields
            self.lib=owner.effective_library();self.book_stamp=digest(self.lib)
            self.disk_stamp=hashlib.sha256(open(owner.library_path,'rb').read()).hexdigest()
            state=h['BOMChoices'].state(rows[0],core.pricebook);content=panel();self.title=label(owner.issue_context['message'].replace('请在BOM','请在本页'))
            content.Add(self.title,True);content.Add(label('本次处理 %d 个部件。这里只保存下列确认项，保存后立即重新校验。'%len(rows)),True)
            names={'geometry_state':'零件对应关系','dimension_basis':'模型尺寸口径','price_review':'价格采用依据','process_state':'工艺确认','labor_mode':'常规人工方式','labor_internal_override':'内部常规人工 元/件','labor_external_override':'外部常规人工 元/件','unit_review':'采购单位及用量核对','purchase_usage':'每件采购用量','quantity':'每套数量','packing_review':'包装实物核对','role':'部件分类','material':'板材规格 / 材料方案'}
            entries=[]
            for key in fields:
                options=h['BOMChoices'].CHOICES.get(key)
                if key=='role':options=[(x,x) for x in ['BOARD','ROD','HARDWARE','STEEL','GLASS','OTHER']]
                if key=='material':options=[('', '请选择与实际厚度对应的材料')]+[(n,n+' · %gmm'%m['thickness_mm']) for n,m in sorted(self.lib['materials'].items())]
                v=state.get(key,'')
                if key=='material':
                    limit=self.lib.get('settings',{}).get('thickness_tolerance_mm',.25)
                    options=options[:1]+[(k,title) for k,title in options[1:] if all(abs(self.lib['materials'][k]['thickness_mm']-r['thickness_mm'])<=limit+1e-7 for r in rows)]
                if options:
                    if len({str(h['BOMChoices'].state(r,core.pricebook).get(key,'')) for r in rows})>1:
                        options=[('__CHOOSE__','多个原值，请明确选择本次统一应用的选项')]+list(options);v='__CHOOSE__'
                    c=choose(list(options),v)
                else:c=box(v if v is not None else '')
                self.inputs[key]=c;self.controls.append(c);entries.append((names.get(key,key),c))
            content.Add(form(entries),True)
            if 'price_review' in fields:content.Add(label('工厂询价会逐条检查所引用的内外部报价。缺少有效版本时，保存后请点“工厂价未落实”补录。手填或混用价格请选择参考价。'),True)
            if 'dimension_basis' in fields:content.Add(label('成品尺寸按整柜识别中的扣边规则减尺；基材/开料尺寸不再扣减。请按建模口径选择。'),True)
            if 'process_state' in fields:
                content.Add(label('无额外特殊工艺时选择“已核对”。选择特殊工艺后，仍需配置工作量、工艺费与人工。'),True)
                content.Add(owner.actions([('配置特殊工序 / 单独人工',lambda s,e:owner.open_issue_tool('process'))]),True)
            if 'material' in fields:content.Add(owner.actions([('新增此厚度规格',lambda s,e:owner.open_issue_tool('new')),('调整部件分类',lambda s,e:owner.open_issue_tool('role'))]),True)
            self.primary_control=self.inputs[fields[0]];self.finish(content,self.save,'保存此项并校验')
        def save(self,s=None,e=None):
            try:
                if digest(self.owner.effective_library())!=self.book_stamp or hashlib.sha256(open(self.owner.library_path,'rb').read()).hexdigest()!=self.disk_stamp:raise ValueError('底表在编辑期间改变，请重新打开本问题')
                values={}
                for key,c in self.inputs.items():
                    v=value(c) if isinstance(c,F.DropDown) else str(c.Text).strip()
                    if v=='__CHOOSE__':raise ValueError('请选择明确的修改选项')
                    values[key]=v
                changes=[h['BOMChoices'].stage(r,values,self.lib,core.pricebook,core) for r in self.rows]
                write(self.owner,self.rows,changes);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class DensityEditor(Editor):
        def __init__(self,owner,ent):
            super().__init__(owner);self.eid=ent['id'];self.density=box('' if ent.get('density_kg_m3') is None else fmt(ent['density_kg_m3']))
            self.inputs={'density_kg_m3':self.density};self.controls=[self.density];content=panel()
            content.Add(label('需要补充密度：'+ent['name']+' · %g mm'%ent['thickness_mm']),True)
            content.Add(form([('密度 kg/m³（须大于0）',self.density)]),True)
            content.Add(label('请按材料供应商数据或工厂实测填写。此项保存到公共底表，重量会按新密度重新校验。'),True)
            self.primary_control=self.density;self.finish(content,self.save,'保存密度并校验')
        def save(self,s=None,e=None):
            try:
                density=core.pricebook.numeric(self.density.Text,'密度',.000001)
                self.owner.commit_book(cat.edit_spec(self.owner.library,self.eid,dict(density_kg_m3=density)))
                self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class EdgeEditor(Editor):
        def __init__(self,owner,rows):
            super().__init__(owner);self.rows=rows;self.lib=owner.effective_library();self.book_stamp=digest(self.lib)
            self.disk_stamp=hashlib.sha256(open(owner.library_path,'rb').read()).hexdigest()
            self.sources=edge.candidates(self.lib)
            self.mode=choose([('FOLLOW','引用所选来源最新价格'),('FIXED','采用所选来源当前价格，固定本件报价'),('MANUAL','本件单独手填价格'),('DEFAULT','清除本件借价，恢复材料方案')],'FOLLOW')
            opts=[('', '请选择其他板材封边价 / 封边条报价')]+[(x['key'],x['name']+' | 内 '+fmt(x['internal'])+' / 外 '+fmt(x['external'])+' 元/米（未税）') for x in self.sources]
            self.source=choose(opts,'');self.internal=box('');self.external=box('');self.note=box('')
            self.zero=F.CheckBox();self.zero.Text='已核对手填零价，确实无需收费';self.preview=label('选择来源后显示内部/外部未税单价。')
            self.geometry_mode=choose([('KEEP','保留各零件原封边规格'),('CATALOG','指定实际使用的封边条规格'),('MANUAL','手填本件实际封边规格'),('DEFAULT','恢复材料方案封边规格')],'KEEP')
            specs=[('', '请选择实际使用的封边条')]+[(eid,e['name']) for eid,e in sorted(self.lib['catalog']['entities'].items()) if e['kind']=='edges' and e['unit']=='米']
            self.spec=choose(specs,'');self.thickness=box('');self.width=box('')
            self.controls=[self.mode,self.source,self.internal,self.external,self.note,self.zero,self.geometry_mode,self.spec,self.thickness,self.width]
            if len(rows)==1:
                try:
                    rec=edge.decode(rows[0].get('edge_override_json'))
                    if rec:
                        setvalue(self.mode,'MANUAL' if rec.get('mode')=='MANUAL' else 'FIXED' if rec.get('fixed') else 'FOLLOW')
                        key=rec.get('mode','')+'|'+str(rec.get('source',''))
                        if key in dict(opts):setvalue(self.source,key)
                        self.internal.Text=fmt(rec.get('internal')) if rec.get('internal') is not None else ''
                        self.external.Text=fmt(rec.get('external')) if rec.get('external') is not None else ''
                        self.note.Text=rec.get('note','');self.zero.Checked=bool(rec.get('confirmed'))
                except (ValueError,TypeError):pass
            content=panel();content.Add(label('处理 %d 个板件；仅保存到这些零件。内部/外部价格均为未税人民币/米。'%len(rows)),True)
            content.Add(label('借价只替换封边单价。板材、板厚、花色和开料分组保持各自原值；实际封边厚度/宽度请在下方单独核对。'),True)
            content.Add(form([('计价方式',self.mode),('借用价格来源（可下拉）',self.source)]),True)
            content.Add(self.preview,True)
            self.manual_fields=panel();self.manual_fields.Add(form([('内部封边价 元/米',self.internal),('外部封边价 元/米',self.external)]),True);self.manual_fields.Add(self.zero,True);content.Add(self.manual_fields,True)
            content.Add(form([('实际封边规格处理',self.geometry_mode)]),True)
            self.spec_fields=form([('实际封边条规格',self.spec)]);content.Add(self.spec_fields,True)
            self.geometry_fields=form([('实际封边厚 mm（手填时）',self.thickness),('实际封边宽 mm（手填时）',self.width)]);content.Add(self.geometry_fields,True)
            content.Add(form([('借价依据 / 备注',self.note)]),True)
            content.Add(label('未填写的板材价、密度、成品/开料尺寸口径和工艺确认仍会保留为问题。引用源被删除或缺价时，会重新提醒。'),True)
            self.source.SelectedIndexChanged+=self.update_preview;self.mode.SelectedIndexChanged+=self.update_preview
            self.geometry_mode.SelectedIndexChanged+=self.update_preview;self.update_preview()
            self.finish(content,self.save,'保存选中部件封边设置并复查')
        def update_preview(self,s=None,e=None):
            manual=value(self.mode)=='MANUAL';self.internal.Enabled=manual;self.external.Enabled=manual;self.zero.Enabled=manual
            self.manual_fields.Visible=manual;self.spec_fields.Visible=value(self.geometry_mode)=='CATALOG';self.geometry_fields.Visible=value(self.geometry_mode)=='MANUAL'
            self.source.Enabled=value(self.mode) in ('FOLLOW','FIXED')
            self.spec.Enabled=value(self.geometry_mode)=='CATALOG'
            self.thickness.Enabled=self.width.Enabled=value(self.geometry_mode)=='MANUAL'
            item=next((x for x in self.sources if x['key']==value(self.source)),None)
            if item:
                self.preview.Text='来源：%s；内部 %s / 外部 %s 元/米（已换算未税）；%s。'%(item['name'],fmt(item['internal']),fmt(item['external']),'随底表更新' if value(self.mode)=='FOLLOW' else '保存时固定此单价')
            else:self.preview.Text='手填价格需同时填写内部和外部单价；空白表示缺价。' if manual else '请选择有报价的来源，或切换为本件手填。'
        def save(self,s=None,e=None):
            try:
                lib=self.owner.effective_library()
                if digest(lib)!=self.book_stamp or hashlib.sha256(open(self.owner.library_path,'rb').read()).hexdigest()!=self.disk_stamp:raise ValueError('底表或本产品价格已改变，请取消后重新打开本问题')
                mode=value(self.mode)
                record=None if mode=='DEFAULT' else edge.build(lib,key=value(self.source),manual=dict(internal=self.internal.Text,external=self.external.Text) if mode=='MANUAL' else None,fixed=mode=='FIXED',confirmed=bool(self.zero.Checked),note=self.note.Text)
                gm=value(self.geometry_mode);geo=None
                if gm=='CATALOG':
                    edge.edge_entity(lib,value(self.spec));geo=dict(mode=gm,source=value(self.spec))
                elif gm=='MANUAL':
                    thick=edge.number(self.thickness.Text);width=edge.number(self.width.Text)
                    if thick is None or width is None or width<=0:raise ValueError('请填写实际封边厚度与宽度，宽度须大于0')
                    geo=dict(mode=gm,thickness_mm=thick,width_mm=width)
                changes=[]
                for row in self.rows:
                    attrs={'FQS_EDGE_OVERRIDE':json.dumps(record,ensure_ascii=False) if record else ''}
                    if gm!='KEEP':attrs['FQS_EDGE_GEOMETRY']=json.dumps(geo,ensure_ascii=False) if geo else ''
                    # Price-only repair can be saved while unrelated board/dimension issues remain.
                    if gm in ('CATALOG','MANUAL'):
                        g=edge.geometry(dict(edge_geometry_json=geo),{},lib)
                        if g['thickness_mm'] is None or g['width_mm'] is None:raise ValueError('实际封边规格缺少厚度/宽度，请改为手填')
                        if g['width_mm']+.001<row['thickness_mm']:raise ValueError('%s：封边宽度须覆盖板厚 %gmm'%(row['part_id'],row['thickness_mm']))
                        core.cut_dimensions(row['length_mm'],row['width_mm'],row['edge_rule'],0.5 if lib.get('settings',{}).get('template_cut090') else g['thickness_mm'],row.get('dimension_basis') if row.get('dimension_basis') in ('FINISHED','CORE') else 'LEGACY')
                    changes.append(attrs)
                write(self.owner,self.rows,changes);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class MatchEditor(Editor):
        def __init__(self,owner,rows):
            super().__init__(owner);self.rows=rows;self.mapping=[];content=panel()
            lib=owner.effective_library();self.book_stamp=digest(lib)
            for r in rows:
                name=core.resolve_material_spec(lib,r['material'],r['thickness_mm'])['name'];self.mapping.append(name)
                content.Add(label('%s：%s → %s（%g mm）'%(r['part_id'],r['material'],name,r['thickness_mm'])),True)
            self.approve=F.CheckBox();self.approve.Text='已逐件核对以上实际厚度与材料对应关系';self.controls=[self.approve];content.Add(self.approve,True)
            self.finish(content,self.save,'保存逐件材料对应并复查')
        def save(self,s=None,e=None):
            try:
                if not self.approve.Checked:raise ValueError('请先核对并勾选材料对应关系')
                if digest(self.owner.effective_library())!=self.book_stamp:raise ValueError('材料库已改变，请重新打开确认')
                write(self.owner,self.rows,[dict(FQS_MATERIAL=name,FQS_PRICE_REVIEW='PENDING') for name in self.mapping]);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class QuoteDialog(base):
        def __init__(self,library,library_path):
            self.ignored080=set();self.show_ignored080=False;self.scope080=None;self.issue_context_ids=[];self.issue_context=None;self.issue_ready=False;self.repair_targets=[];self.issue_focus_timers=[];self._issue_click_busy=False
            super().__init__(library,library_path);self.issue_ready=True
            self.help_output.Text+='\n\n1.0.0 问题页：单击一条问题，自动定位到对应的确认项或输入框。尺寸口径、价格依据、零件对应和工艺确认仅显示本项字段；密度直接填写。保存立即校验，通过后移除；未通过保留表单并显示原因。未保存输入保留，先保存或取消再切换。封边可下拉借用其他板材封边价、封边条报价或本件手填，单价统一为未税元/米。保存Rhino模型可保留本件设置。'
            self.help_output.Text='1.0.0　先按同厚度套用成品板，再确认尺寸、工艺、选价。工厂模式检查每项选用版本。问题页可以忽略与恢复，但未计费用仍标为草稿。人工与箱型在价格底表的计算规则修改。\n\n'+self.help_output.Text
            self.SizeChanged+=lambda s,e:self.fit_issues()
            self.issue_grid.CellClick+=self._on_issue_single_click
        def _on_issue_single_click(self,sender,event):
            if self._closing or self.IsDisposed or self._issue_click_busy or getattr(self,'action_running',False):return
            index=int(getattr(event,'Row',self.issue_grid.SelectedRow))
            if not 0<=index<len(self.issue_groups):return
            self._issue_click_busy=True
            try:
                with self.document_scope():
                    editor=self.active_editors.get(3)
                    if editor is not None and editor.dirty():
                        self.can_open_inline(3);self.select_repair_target();return
                    target=self.issue_groups[index][0]
                    if editor is not None and self.issue_context and target==self.issue_context:
                        self.focus_issue_field(editor);return
                    self.issue_grid.SelectedRow=index;self.issue_grid.ScrollToRow(index);self.resolve_issue(False)
            except Exception as ex:self._show_error(ex)
            finally:self._issue_click_busy=False
        def _on_issue_double_click(self,sender,event):return self._on_issue_single_click(sender,event)
        def select_repair_target(self):
            if not self.repair_targets:return
            keys={(i['kind'],i['object_id']) for i in self.repair_targets}
            for index,g in enumerate(self.issue_groups):
                if any((i['kind'],i['object_id']) in keys for i in g):self.issue_grid.SelectedRow=index;self.issue_grid.ScrollToRow(index);return
        def focus_issue_field(self,editor):
            control=getattr(editor,'primary_control',None)
            if control is None:return
            def apply():
                if self.IsDisposed or self._closing or self.active_editors.get(3) is not editor:return
                try:
                    control.Focus();control.Handler.Control.BringIntoView()
                    if isinstance(control,F.TextBox):control.SelectAll()
                except Exception:pass
            apply();timer=F.UITimer();timer.Interval=.08;self.issue_focus_timers.append(timer)
            def later(s,e):
                timer.Stop();apply()
                if timer in self.issue_focus_timers:self.issue_focus_timers.remove(timer)
            timer.Elapsed+=later;timer.Start()
        def context_rows(self):return [r for r in self.rows if r['object_id'] in self.issue_context_ids]
        def choose_plan(self,rows,page):
            if not rows or any(r['role']!='BOARD' for r in rows):self._set_status('请先选择同一厚度的板件');return
            if not self.can_open_inline(page):return
            editor=PlanPicker(self,rows);self.show_inline(editor,page,'成品板方案库');return editor
        def is_ignored(self,i):return policy.ignored_key(i) in self.ignored080
        def toggle_ignore(self,view=False):
            if not self.can_open_inline(3):return
            if not view:
                index=int(self.issue_grid.SelectedRow)
                if not 0<=index<len(self.issue_groups):self._set_status('请先单击要忽略或恢复的行');return
                group=self.issue_groups[index]
                keys={policy.ignored_key(x) for x in group}
                if self.show_ignored080:self.ignored080.difference_update(keys)
                else:self.ignored080.update(keys)
                self.invalidate('本次忽略状态已更新，请重新核算')
            else:self.show_ignored080=not self.show_ignored080
            if 3 in self.active_editors:self.close_inline(self.active_editors[3],False)
            self.issue_context=None;self.repair_targets=[];self.issue_context_ids=[]
            self.display_issues()
            self._set_status('忽略仅在本窗口本次选择内有效。未解决项保留在结果和导出中。点击“待办 / 已忽略”切换清单。')
        def display_issues(self):
            super().display_issues()
            scope=tuple(sorted(str(x) for x in self.selection_ids))
            if scope!=self.scope080:self.ignored080.clear();self.show_ignored080=False;self.scope080=scope
            groups={}
            for i in self.issues:
                if self.is_ignored(i)!=self.show_ignored080:continue
                key=(i['kind'],i['message'],i['material'],i['action'])
                groups.setdefault(key,[]).append(i)
            self.issue_groups=sorted(groups.values(),key=lambda g:(not g[0]['blocking'],g[0]['kind'] in ('重量估算','密度','物料重量')))
            names={'smart':'BOM 识别 / 五金','bom':'本页下拉确认','process':'本页修改工序 / 人工','prices':'本页改价 / 规格','rates':'本页工厂 / 包材参数','name':'本页修复编号','exclude':'本页确认排除','capture':'重新选择产品','quote':'重新核算','package':'本页运输设置','book':'本页价格修复'}
            t['data'](self.issue_grid,[('已忽略' if self.show_ignored080 else '阻止核价' if g[0]['blocking'] else '待确认',g[0]['kind']+' · '+g[0]['message'].replace('请在BOM','请在本页').replace('在价格底表“组合成品板价”','在本页“材料方案”'),len({i['object_id'] for i in g}) if g[0]['object_id'] else '全局','本页选择封边价' if g[0]['kind']=='封边价' else names.get(g[0]['action'],'本页修改')) for g in self.issue_groups])
            if self.issue_ready:
                count=sum(self.is_ignored(i) for i in self.issues)
                self.problem_info.Text=('已忽略' if self.show_ignored080 else '待处理')+' · %d 类　待办 %d 项　已忽略 %d 项　仍阻止核价 %d 项。单击定位，保存重验。'%(len(self.issue_groups),len(self.issues)-count,count,sum(i['blocking'] for i in self.issues)) if self.issues else ('当前检查通过，请核算。' if self.rows else '请先选择产品。')
        def issue_shortcuts(self):
            return self.actions([(title,lambda s,e,key=key:self.open_issue_tool(key)) for key,title in [('bom','部件选项'),('edge','封边借价 / 规格'),('plans','套用方案'),('material','新建方案'),('spec','规格 / 密度'),('new','新增对应厚度'),('price','选价 / 改价'),('packing','包材 / 运输'),('rates','工厂费用')]])
        def fit_issues(self):
            if not self.issue_ready or 3 not in self.active_editors:return
            wide=self.ClientSize.Width>=1400;split=self.editor_splitters[3]
            split.Orientation=F.Orientation.Horizontal if wide else F.Orientation.Vertical
            split.Panel1MinimumSize=260 if wide else 70;split.Panel2MinimumSize=420 if wide else 250
            compact=isinstance(self.active_editors[3],(FieldEditor,DensityEditor))
            available_height=max(250,int(self.ClientSize.Height)-190)
            split.RelativePosition=.40 if wide else max(.18,min(.55,(available_height-350)/available_height)) if compact else .23
            available=max(300,int((self.ClientSize.Width-65)*(.4 if wide else 1)))
            for i,w in enumerate([.11,.65,.07,.17]):self.issue_grid.Columns[i].Width=max(30,int(available*w)-4)
        def show_inline(self,editor,page,title):
            if page==3 and self.repair_targets:
                ids=[r['part_id'] or '未编号' for r in self.context_rows()]
                title=self.repair_targets[0]['kind']+' · '+title+'  '+'、'.join(ids[:2])+(' 等 %d 件'%len(ids) if len(ids)>2 else '')
            super().show_inline(editor,page,title)
            if page==3:
                if not hasattr(editor,'primary_control'):
                    if isinstance(editor,EdgeEditor):editor.primary_control=editor.source
                    elif isinstance(editor,MatchEditor):editor.primary_control=editor.approve
                    elif isinstance(editor,h['BOMMaterialEditor']):editor.primary_control=editor.code if not editor.existing else editor.choices['front']
                    elif isinstance(editor,h['CatalogSpecEditor']):editor.primary_control=editor.code if not editor.eid else next(iter(editor.inputs.values()))
                    elif isinstance(editor,h['BOMPriceEditor']):editor.primary_control=editor.mode
                self.fit_issues();self.focus_issue_field(editor)
        def finish_inline_save(self,editor,close=True):
            page=getattr(editor,'page',None)
            if page!=3:return super().finish_inline_save(editor,close)
            self._refresh_preview();self.tabs.SelectedIndex=3
            self.ignored080.intersection_update(policy.ignored_key(x) for x in self.issues)
            remaining=[]
            for issue in self.issues:
                if any(issue['kind']==target['kind'] and (issue['kind']!='工厂价未落实' or issue['material']==target['material']) and (issue['object_id']==target['object_id'] if target['object_id'] else not issue['object_id'] and issue['message']==target['message'] and issue['material']==target['material']) for target in self.repair_targets):remaining.append(issue)
            if remaining:
                if hasattr(editor,'rows'):editor.rows=[r for r in self.rows if r['object_id'] in {x['object_id'] for x in editor.rows}]
                lib=self.effective_library();stamp=digest(lib)
                if hasattr(editor,'lib'):editor.lib=lib
                if hasattr(editor,'library'):editor.library=lib
                if hasattr(editor,'book_stamp'):editor.book_stamp=stamp
                if hasattr(editor,'library_stamp'):editor.library_stamp=stamp
                if hasattr(editor,'disk_stamp'):editor.disk_stamp=hashlib.sha256(open(self.library_path,'rb').read()).hexdigest()
                if isinstance(editor,h['BOMPriceEditor']):
                    self.close_inline(editor,False);self.select_repair_target();self.resolve_issue(False)
                    current=self.active_editors.get(3)
                    if current:current.message.Text='已保存，仍需处理 '+remaining[0]['message']
                    return
                if hasattr(editor,'initial'):editor.initial=editor.input_stamp()
                reasons=list(dict.fromkeys(i['message'].replace('请在BOM','请在本页') for i in remaining))
                editor.message.Text='已保存，但此问题尚未通过校验：'+'；'.join(reasons[:3])
                self._set_status('已保存；本项仍有 %d 件/项待处理，原因见当前编辑区。'%len(remaining));self.select_repair_target();self.focus_issue_field(editor);return
            super().finish_inline_save(editor,close);self.tabs.SelectedIndex=3
            self._set_status('本问题已通过校验，已从清单移除。剩余 %d 项问题（%d 类）。'%(len(self.issues),len(self.issue_groups)))
        def issue_entity(self,rows):
            if not rows:return None
            r=rows[0];code=r.get('resolved_material') or r.get('material')
            e=next((x for x in self.library['catalog']['entities'].values() if x['kind'] in ('boards','plans') and x['code']==code),None)
            if e and e['kind']=='plans':e=self.library['catalog']['entities'].get(self.library['materials'][code]['catalog_plan']['base'])
            return e
        def open_issue_tool(self,key):
            if not self.can_open_inline(3):return
            rows=self.context_rows();boards=[r for r in rows if r['role']=='BOARD'];editor=None
            if key in ('edge','material','spec','new') and not boards:
                self._set_status('该问题没有对应板件；请先选择一个板件问题。');return
            if key=='plans':return self.choose_plan(boards,3)
            if key=='edge':editor=EdgeEditor(self,boards)
            elif key=='role':editor=FieldEditor(self,rows,['role'])
            elif key=='process':
                editor=self.edit_bom(rows,3)
                if editor:
                    for k,c in editor.masks.items():c.Checked=k in ('process_state','labor_mode','labor_internal_override','labor_external_override')
                    editor.tabs.SelectedIndex=3;editor.primary_control=editor.inputs['labor_mode'] if self.repair_targets and self.repair_targets[0]['kind']=='人工重复计费' else editor.process;editor.initial=editor.input_stamp();self.focus_issue_field(editor)
                return editor
            elif key=='bom':
                if not rows:self._set_status('请先选择对应零件问题');return
                return self.edit_bom(rows,3)
            elif key=='material':editor=h['BOMMaterialEditor'](self,[dict(r,material=r.get('resolved_material') or r['material']) for r in boards])
            elif key=='price':
                if not rows:self._set_status('请先选择对应物料问题');return
                editor=h['BOMPriceEditor'](self,rows)
            elif key=='packing':editor=h['BOMPackingEditor'](self)
            elif key=='rates':return self.open_prices(rates=True,page=3)
            elif key in ('spec','new'):
                ent=self.issue_entity(boards)
                if key=='spec':
                    if not ent:self._set_status('当前材料没有底表规格，请用“新增对应厚度”补充。');return
                    editor=h['CatalogSpecEditor'](self,ent['id'])
                else:
                    editor=h['CatalogSpecEditor'](self,kind='boards');r=boards[0];family=ent.get('family',ent['name']) if ent else '板材'
                    suggested='%g%s'%(r['thickness_mm'],family);code=suggested;n=1
                    while code in self.library['materials']:n+=1;code=suggested+'-'+str(n)
                    editor.code.Text=code;editor.inputs['name'].Text='%gmm %s'%(r['thickness_mm'],family)
                    for k,v in dict(family=family,thickness_mm=r['thickness_mm'],raw_length_mm=ent.get('raw_length_mm',2440) if ent else 2440,raw_width_mm=ent.get('raw_width_mm',1220) if ent else 1220).items():editor.inputs[k].Text=str(v)
                    editor.initial=editor.input_stamp()
            if editor:self.show_inline(editor,3,'本问题直接修改 · '+str(len(rows))+'件');return editor
        def open_quote(self,eid=None):
            if self.tabs.SelectedIndex==3 and eid:
                if self.can_open_inline(3):
                    editor=h['CatalogQuoteEditor'](self,eid);self.show_inline(editor,3,'本问题 · 底表报价与来源');return editor
                return
            return super().open_quote(eid)
        def open_history(self,eid=None):
            if self.tabs.SelectedIndex==3 and eid:
                self._set_status('此物料在本产品的关联部件：'+ '、'.join(r['part_id'] for r in self.context_rows()));return
            return super().open_history(eid)
        def resolve_issue(self,all_same):
            index=int(self.issue_grid.SelectedRow)
            if not 0<=index<len(self.issue_groups):self._set_status('请先选择一条问题');return
            if not self.can_open_inline(3):return
            first=self.issue_groups[index][0]
            targets=self.issue_groups[index]
            if all_same and first['kind'] in ('零件对应待核对','尺寸口径待确认','价格待核对','工艺待核对','封边价'):
                targets=[i for g in self.issue_groups for i in g if i['kind']==first['kind'] and i['action']==first['action']]
            self.issue_context=copy.deepcopy(first);self.issue_context_ids=list({i['object_id'] for i in targets if i['object_id']})
            self.repair_targets=copy.deepcopy(targets)
            rows=self.context_rows();kind=first['kind'];action=first['action']
            if kind=='运输尺寸':
                editor=h['BOMPackingEditor'](self);editor.primary_control=editor.shipping[int(first['material'])]
                self.show_inline(editor,3,'核对运输外尺寸');return editor
            if kind in ('物料缺价','采购价','包材参数','包材重量') and self.rows:
                lib=self.effective_library();es=lib['catalog']['entities']
                related=rows or self.rows[:1]
                refs=cat.references(lib,related)
                typ='carton' if '纸箱' in first['message'] else 'foam' if '泡沫' in first['message'] else 'corner'
                if kind=='包材重量':
                    eid='packaging:'+str(lib['packaging'].get('selected',{}).get(typ))
                    if eid in es:
                        editor=h['CatalogSpecEditor'](self,eid);editor.primary_control=editor.inputs['density']
                        self.show_inline(editor,3,'填写克重 / 密度及单位');return editor
                side='external' if '外部' in first['message'] or 'external' in first['message'] else 'internal'
                for eid in refs:
                    ent=es.get(eid,{})
                    if kind=='包材参数' and eid!='packaging:'+str(lib['packaging'].get('selected',{}).get(typ)):continue
                    if kind=='物料缺价' and ent.get('kind')!='purchases':continue
                    if kind=='采购价' and ent.get('kind') not in ('boards','presses','finishes'):continue
                    if ent and (cat.selected_net(lib,ent,side) is None or kind=='包材参数'):
                        editor=h['BOMPriceEditor'](self,related)
                        setvalue(editor.entity,eid);setvalue(editor.target,side);setvalue(editor.mode,'NEW')
                        editor.loaded_form=editor.form_stamp();editor.initial=editor.input_stamp();editor.primary_control=editor.amount
                        self.show_inline(editor,3,'补录 '+policy.FIELDS[side]+' · '+ent['code']);return editor
            if kind=='工厂价未落实':
                eid,field=first['material'].rsplit('|',1)
                if not eid:
                    editor=FieldEditor(self,rows,['price_review']);self.show_inline(editor,3,first['message']);return editor
                editor=h['BOMPriceEditor'](self,rows)
                setvalue(editor.entity,eid);setvalue(editor.target,field);setvalue(editor.mode,'NEW')
                editor.loaded_form=editor.form_stamp();editor.initial=editor.input_stamp()
                editor.primary_control=editor.amount
                self.show_inline(editor,3,'补录 '+policy.FIELDS[field]+' · '+eid.split(':',1)[-1]);return editor
            if kind=='板材工艺未组合':return self.choose_plan(rows,3)
            if kind in ('开料超尺寸','利用率复核'):
                current=[r for r in self.rows if (r.get('resolved_material') or r['material'])==first['material']]
                self.issue_context_ids=[r['object_id'] for r in current]
                if current:return self.open_issue_tool('spec')
            if kind=='圆棒误分类':return self.open_issue_tool('role')
            if kind in ('特殊工艺缺价','特殊工艺未配置','人工重复计费','工艺记录错误') and rows:return self.open_issue_tool('process')
            if kind=='封边价' or kind=='未选封边' or '封边' in first['message'] and kind=='材料规格/尺寸':return self.open_issue_tool('edge')
            if kind=='厚度映射':
                editor=MatchEditor(self,rows);self.show_inline(editor,3,'逐件确认材料与实际厚度');return editor
            if kind=='密度':
                ent=self.issue_entity(rows)
                if ent:
                    editor=DensityEditor(self,ent);self.show_inline(editor,3,'补充材料密度');return editor
                return self.open_issue_tool('spec')
            if kind=='材料规格/尺寸':
                if '缺少同材质对应厚度' in first['message'] and rows:
                    th=rows[0]['thickness_mm']
                    if not any(abs(m['thickness_mm']-th)<=self.library['settings'].get('thickness_tolerance_mm',.25) for m in self.library['materials'].values()):return self.open_issue_tool('new')
                editor=FieldEditor(self,rows,['material']);self.show_inline(editor,3,'选择与实际尺寸对应的材料');return editor
            if kind in ('板材工艺未组合','材料方案待确认'):return self.open_issue_tool('material')
            if kind in ('采购单位待复核','物料重量') and rows:
                code=rows[0].get('purchase_item');ent=self.library['catalog']['entities'].get(self.library['catalog']['aliases'].get(code)) or next((e for e in self.library['catalog']['entities'].values() if e['kind']=='purchases' and e['code']==code),None)
                if ent:
                    editor=h['BOMPurchaseSpecEditor'](self,ent['id']);editor.primary_control=editor.weight if kind=='物料重量' else editor.review;self.show_inline(editor,3,'本问题 · 采购单位与重量');return editor
            if kind=='物料缺价' and rows and rows[0].get('purchase_item') in self.library.get('purchases',{}):return self.open_issue_tool('price')
            focused={'零件对应待核对':['geometry_state'],'尺寸口径待确认':['dimension_basis'],'价格待核对':['price_review'],'工艺待核对':['process_state'],'采购用量待核对':['purchase_usage','unit_review'],'包装数量不一致':['quantity','packing_review'],'采购单位已变化':['purchase_usage','unit_review']}.get(kind)
            if focused:
                editor=FieldEditor(self,rows,focused);self.show_inline(editor,3,'确认 / 修改此问题 · %d件'%len(rows));return editor
            if kind in ('非板件费用','数量/费用','分类','重量估算','物料关联错误') and rows:
                ed=self.edit_bom(rows,3)
                if ed:
                    key={'非板件费用':'cost_mode','数量/费用':'quantity','分类':'role','重量估算':'weight_mode','物料关联错误':'purchase_item'}[kind]
                    ed.tabs.SelectedIndex=1 if key in ('cost_mode','purchase_item') else 0
                    ed.primary_control=ed.inputs[key];self.focus_issue_field(ed)
                return ed
            if action in ('bom','process'):
                editor=self.edit_bom(rows,3)
                if editor:
                    masks={'零件对应待核对':['geometry_state'],'尺寸口径待确认':['dimension_basis'],'价格待核对':['price_review'],'工艺待核对':['process_state','labor_mode'],'采购用量待核对':['purchase_usage','unit_review'],'包装数量不一致':['quantity','packing_review']}.get(kind)
                    if masks:
                        for k,c in editor.masks.items():c.Checked=k in masks
                    editor.tabs.SelectedIndex=3 if action=='process' or kind=='工艺待核对' else 1 if kind=='价格待核对' else 0
                    editor.initial=editor.input_stamp()
                return editor
            if action in ('prices','book') and rows:return self.open_issue_tool('price')
            if action=='rates':return self.open_issue_tool('rates')
            return h['WorkbenchResolveIssue'](self,all_same)

    h.update(IssueEdgeEditor=EdgeEditor,IssueMatchEditor=MatchEditor,IssueFieldEditor=FieldEditor,IssueDensityEditor=DensityEditor)
    return QuoteDialog
