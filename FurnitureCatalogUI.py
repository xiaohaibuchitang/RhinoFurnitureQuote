#! python 3
# -*- coding: utf-8 -*-
"""One specification per row; native in-window editors and versioned quotes."""
import copy
import datetime
import hashlib
import json
import Eto.Forms as F
import Eto.Drawing as D
import scriptcontext as sc


def install(h,base):
    cat=h['catalog'];book=h['core'].pricebook;policy=h['policy']
    t=h['PriceUITools'];label,grid,data,panel,form,combo,check,display=(t[k] for k in ('label','grid','data','panel','field_form','combo','checkbox','display_value'))
    box=h['_textbox'];Editor=h['PriceInlineEditor']
    KINDS=['boards','finishes','edges','purchases','packaging','processes','plans','rules']
    TITLES={'internal':'内部','external':'外部','internal_fee':'内部工艺费','external_fee':'外部工艺费','internal_labor':'内部人工','external_labor':'外部人工'}
    def tax_label(q):return '含税' if q['basis']=='gross' else '未税' if q['basis']=='net' else '税待确认'

    def fields(e):
        return ['internal_fee','external_fee','internal_labor','external_labor'] if e['kind']=='processes' and e.get('pricing_mode')=='split' else ['internal','external']

    def qtext(lib,e,side):
        if e['kind']=='rules':return '—'
        if e['kind']=='plans':
            v=lib['materials'][e['code']].get(side+'_price_per_m2')
            return display(v)+' 未税'
        if e['kind']=='processes' and e.get('pricing_mode')=='split':
            values=[cat.selected_net(lib,e,side+'_'+k) for k in ('fee','labor')]
            return (display(sum(values))+' 未税') if all(v is not None for v in values) else '分项缺价'
        qid=e['selected'].get(side)
        if not qid:return '待选用'
        q=lib['catalog']['quotes'][qid]
        return display(q.get('amount'))+' '+tax_label(q)

    class SpecEditor(Editor):
        def __init__(self,owner,eid=None,kind=None):
            super().__init__(owner);self.eid=eid
            e=copy.deepcopy(owner.library['catalog']['entities'][eid]) if eid else dict(kind=kind,code='',name='',unit='张' if kind in ('boards','finishes') else '米' if kind=='edges' else '件')
            self.kind=e['kind'];self.inputs={};content=panel()
            if eid:content.Add(label(e['name']+' · 编码 '+e['code']+'（BOM编码保持固定）'),True)
            self.code=box(e.get('code',''));self.code.Enabled=not bool(eid)
            definitions=[('name','名称','text'),('unit','计价/采购单位','unit')]
            if self.kind=='boards':definitions=[('name','显示名称','text'),('family','材料系列','text'),('thickness_mm','厚度 mm','number'),('raw_length_mm','原板长 mm','number'),('raw_width_mm','原板宽 mm','number'),('density_kg_m3','密度 kg/m³（空白待补）','number'),('supply_mode','供料方式','supply')]
            if self.kind=='purchases':
                content.Add(label('原表品牌：'+(e.get('source_brand') or '未注明')),True)
                definitions+=[('brand','品牌修正（空白沿用原表；改变后需重新确认报价）','text'),('weight_kg','每采购单位重量 kg（空白待补）','number'),('independent','独立核算采购部件（仅加独立管理费）','bool')]
            if self.kind=='packaging':definitions+=[('packaging_kind','包材用途','packkind'),('density','克重/密度/单重数值','number'),('density_unit','上项单位（纸板g/㎡，泡沫kg/m³或g/dm³，护角g/个）','text')]
            if self.kind=='processes':definitions+=[('pricing_mode','计价方式','mode'),('includes_regular_labor','本工序已包含常规板件人工','bool')]
            self.definitions=definitions
            entries=[] if eid else [('唯一编码',self.code)]
            for key,title,typ in definitions:
                value=e.get(key)
                if typ=='unit':c=combo(book.UNITS,value or '件')
                elif typ=='supply':c=combo(['裸基材','外购已饰面整板'],value or '裸基材')
                elif typ=='packkind':c=combo(['other','carton','foam','corner'],value or 'other')
                elif typ=='mode':c=combo(['整项工序价（已含本工序人工）','分项工艺费与人工'],'分项工艺费与人工' if value=='split' else '整项工序价（已含本工序人工）')
                elif typ=='bool':c=check(title);c.Checked=bool(value)
                else:c=box('' if value is None else value)
                self.inputs[key]=c;entries.append((title,c))
            self.press=check('新增为压贴费用（仅工艺分类；计价单位应为张）')
            if not eid and self.kind=='processes':entries.append(('压贴条目',self.press))
            self.controls=[self.code,self.press]+list(self.inputs.values())
            content.Add(form(entries),True)
            if self.kind=='boards':content.Add(label('尺寸、厚度或系列变化后，旧报价按原规格保留，需要按新规格重新录入报价。密度仅影响重量，不按价格日期报警。'),True)
            if self.kind=='processes':content.Add(label('整项工序价保留完整费用，不虚构材料/人工比例。分项模式分别维护工艺费与人工。全工序已含常规人工时，默认不再叠加常规板件人工。'),True)
            if eid:
                content.Add(owner.actions([('报价与历史',lambda s,v:owner.open_quote(eid)),('本产品引用',lambda s,v:owner.open_history(eid))]),True)
            self.finish(content,self.save,'保存规格并重新检查')

        def values(self):
            values={}
            for key,title,typ in self.definitions:
                c=self.inputs[key]
                if typ=='bool':v=bool(c.Checked)
                elif typ=='mode':v='split' if c.SelectedIndex==1 else 'bundle'
                elif typ in ('unit','supply','packkind'):v=str(c.Text)
                else:v=str(c.Text).strip()
                values[key]=v
            if values.get('pricing_mode') and self.eid:
                old=self.owner.library['catalog']['entities'][self.eid]
                if values['pricing_mode']!=old.get('pricing_mode'):
                    values['selected']={}
            return values

        def save(self,sender=None,event=None):
            try:
                values=self.values()
                if self.eid:candidate=cat.edit_spec(self.owner.library,self.eid,values)
                else:
                    kind='presses' if self.kind=='processes' and self.press.Checked else self.kind
                    if kind=='presses':values['unit']='张'
                    candidate,self.eid=cat.add_entity(self.owner.library,kind,self.code.Text,values)
                self.owner.commit_book(candidate);self.owner.finish_inline_save(self)
                self.owner.focus_entity(self.eid)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class QuoteEditor(Editor):
        def __init__(self,owner,eid):
            super().__init__(owner);self.eid=eid;e=owner.library['catalog']['entities'][eid]
            self.targets=fields(e);self.target=combo([TITLES[k] for k in self.targets],TITLES[self.targets[0]])
            self.amount=box('');self.unit=box(e['unit']);self.unit.ReadOnly=True
            self.basis=combo(['未税','含税','待确认'],'未税');self.tax=box('')
            self.supplier=box('');self.date=box('');self.coverage=box('');self.note=box('')
            self.factory=check('工厂询价版本（需供应商、有效日期及明确税口径）')
            self.confirm=check('已确认本次零价（只有确实无需收费时勾选）')
            self.history=grid([('口径',90),('原价',85),('税口径',80),('报价日期',95),('来源/供应商',220),('状态',130)])
            self.history.Height=150;self.quote_ids=list(e.get('quotes',[]));self.quote_ids.reverse()
            self.preview=label('')
            self.controls=[self.target,self.amount,self.basis,self.tax,self.supplier,self.date,self.coverage,self.note,self.confirm,self.factory]
            self._loading=False;self.loaded_target=0
            content=panel();content.Add(label(e['name']+' · '+e['unit']+'。历史报价保留，保存生成新版本。内部/外部沿用原表口径，分别选用。'),True)
            content.Add(self.history,True)
            self.refresh_history()
            content.Add(owner.actions([('载入历史报价到输入区',self.load_history),('直接选用表中历史报价',self.select_history)]),True)
            content.Add(form([('应用口径',self.target),('原始单价',self.amount),('报价单位（随规格固定）',self.unit),('含税/未税',self.basis),('税率（含13%填0.13；未税输入可留空）',self.tax),('供应商/询价来源',self.supplier),('报价日期（YYYY-MM或YYYY-MM-DD，可空）',self.date),('费用已包含范围',self.coverage),('修改说明',self.note)]),True)
            content.Add(self.factory,True);content.Add(self.confirm,True);content.Add(owner.actions([('预览未税换算',self.calculate)]),True);content.Add(self.preview,True)
            self.finish(content,self.save_global,'保存新报价并选用（全局）')
            self.Content.AddSeparateRow(owner._page_button('仅本产品使用此报价',self.save_product),None)
            self.target.SelectedIndexChanged+=self.target_changed
            self.load_current();self.initial=self.input_stamp()

        def refresh_history(self):
            lib=self.owner.library;e=lib['catalog']['entities'][self.eid]
            values=[]
            for key in self.quote_ids:
                q=lib['catalog']['quotes'][key]
                try:cat.quote_net(q,e);state='可选用'
                except ValueError as ex:state=str(ex)
                selected=[TITLES[k] for k,v in e['selected'].items() if v==key]
                if selected:state='选用：'+ '/'.join(selected)
                date=q.get('quote_date','')
                if str(q.get('legacy_code','')).startswith(('202','201')):date=date[:7]
                values.append((TITLES.get(q['target'],q['target']),display(q.get('amount')),tax_label(q),date or '未注明',q.get('supplier',''),('工厂 · ' if q.get('factory080') else '参考 · ')+state))
            data(self.history,values)

        def set_values(self,q):
            self._loading=True
            try:
                self.amount.Text='' if q.get('amount') is None else str(q['amount'])
                self.basis.SelectedIndex=1 if q.get('basis')=='gross' else 2 if q.get('basis')=='unknown' else 0
                self.tax.Text='' if q.get('tax') is None else str(q['tax'])
                self.supplier.Text=q.get('supplier','');self.date.Text=q.get('quote_date','');self.coverage.Text=q.get('coverage','');self.note.Text=''
                self.confirm.Checked=bool(q.get('confirmed',False));self.factory.Checked=False
            finally:self._loading=False

        def load_current(self):
            e=self.owner.library['catalog']['entities'][self.eid];field=self.targets[int(self.target.SelectedIndex)]
            qid=e['selected'].get(field)
            self.set_values(self.owner.library['catalog']['quotes'][qid] if qid else dict())
            self.loaded_target=int(self.target.SelectedIndex)

        def target_changed(self,sender,event):
            if self._loading:return
            # Compare other inputs before switching so draft changes are retained.
            new=int(self.target.SelectedIndex);self._loading=True
            try:self.target.SelectedIndex=self.loaded_target
            finally:self._loading=False
            if self.dirty():self.message.Text='有未保存输入；先保存或取消后再切换报价口径。';return
            self._loading=True
            try:self.target.SelectedIndex=new
            finally:self._loading=False
            self.load_current();self.initial=self.input_stamp()

        def values(self):
            date=str(self.date.Text).strip()
            if date:
                datetime.date.fromisoformat(date+'-01' if len(date)==7 else date)
            return dict(factory080=bool(self.factory.Checked),amount=self.amount.Text,unit=self.unit.Text,basis=['net','gross','unknown'][int(self.basis.SelectedIndex)],tax=self.tax.Text,
                        supplier=self.supplier.Text,quote_date=date,coverage=self.coverage.Text,note=self.note.Text,confirmed=bool(self.confirm.Checked))

        def calculate(self,sender=None,event=None):
            try:
                candidate,qid=cat.revise_quote(self.owner.library,self.eid,self.targets[int(self.target.SelectedIndex)],self.values())
                e=candidate['catalog']['entities'][self.eid];value=cat.quote_net(candidate['catalog']['quotes'][qid],e)
                self.preview.Text='未税：%s 元/%s'%(display(value),e['unit'])
                if e['kind']=='boards':self.preview.Text+='；%s 元/㎡'%display(value/(e['raw_length_mm']*e['raw_width_mm']/1e6))
            except Exception as ex:self.preview.Text='请修正：'+str(ex)

        def save(self,product=False):
            try:
                field=self.targets[int(self.target.SelectedIndex)]
                candidate,qid=cat.revise_quote(self.owner.library,self.eid,field,self.values())
                if product:self.owner.save_product_override(self.eid,field,candidate['catalog']['quotes'][qid])
                else:self.owner.commit_book(candidate)
                self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)
        def save_global(self,sender=None,event=None):self.save(False)
        def save_product(self,sender=None,event=None):self.save(True)

        def load_history(self,sender=None,event=None):
            if self.dirty():self.message.Text='已有未保存输入，请先保存或取消。';return
            i=int(self.history.SelectedRow)
            if 0<=i<len(self.quote_ids):
                q=self.owner.library['catalog']['quotes'][self.quote_ids[i]]
                try:cat.quote_net(q,self.owner.library['catalog']['entities'][self.eid])
                except ValueError as ex:self.message.Text='无法复用：'+str(ex);return
                self.set_values(q)
                # Loaded values remain a draft; direct selection requires cancelling edits.
                self.message.Text='已载入原报价；保存将生成新版本。'

        def select_history(self,sender=None,event=None):
            try:
                if self.dirty():raise ValueError('输入区有修改；先保存新版本，或取消后再选用历史价')
                i=int(self.history.SelectedRow)
                if not 0<=i<len(self.quote_ids):raise ValueError('先选择历史报价行')
                candidate=cat.select_quote(self.owner.library,self.eid,self.targets[int(self.target.SelectedIndex)],self.quote_ids[i])
                self.owner.commit_book(candidate);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未选用：'+str(ex)

    class BatchEditor(Editor):
        def __init__(self,owner,eids):
            super().__init__(owner);self.eids=eids
            common=set(fields(owner.library['catalog']['entities'][eids[0]]))
            for eid in eids:common &= set(fields(owner.library['catalog']['entities'][eid]))
            self.targets=[x for x in TITLES if x in common]
            self.target=combo([TITLES[k] for k in self.targets],TITLES[self.targets[0]] if self.targets else '')
            self.mode=combo(['设为指定值','乘系数','增减百分比'],'增减百分比');self.value=box('');self.note=box('')
            self.zero=check('已核对本次零价')
            self.controls=[self.target,self.mode,self.value,self.note,self.zero]
            content=panel();content.Add(label('修改%d种规格。修改选用报价并生成历史版本；各行先校验，再整体保存。'%len(eids)),True)
            content.Add(form([('价格口径',self.target),('方式',self.mode),('调整值（上涨5%填5）',self.value),('来源/说明',self.note)]),True);content.Add(self.zero,True)
            self.finish(content,self.save,'批量保存并重新检查')
        def save(self,sender=None,event=None):
            try:
                if not self.targets:raise ValueError('请选同类计价方式的规格')
                candidate,changed=cat.batch_prices(self.owner.library,self.eids,self.targets[int(self.target.SelectedIndex)],['replace','multiply','percent'][int(self.mode.SelectedIndex)],self.value.Text,bool(self.zero.Checked),self.note.Text)
                self.owner.commit_book(candidate);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class RuleEditor(Editor):
        def __init__(self,owner,eid):
            super().__init__(owner);self.eid=eid;e=owner.library['catalog']['entities'][eid]
            self.rows=list(cat.RULES[e['code']]);self.inputs={};self.modes={}
            if e['code']=='labor':
                self.rows.extend([('quote','small_pack_internal','小件另加内部打包费','未税元/套'),('quote','small_pack_external','小件另加外部打包费','未税元/套')])
            content=panel();entries=[]
            choices={'labor':[('quote','labor_mode080','内部计件方法',policy.LABOR),('quote','pack_mode080','打包计费方法',policy.PACK)],'package':[('packaging','carton_mode080','纸箱展开计算',policy.BOX)]}
            for scope,key,title,options in choices.get(e['code'],[]):
                control=F.DropDown()
                for text in options:control.Items.Add(text)
                control.SelectedIndex=options.index(owner.library[scope].get(key,options[0]))
                self.modes[scope,key]=(control,options);entries.append((title,control))
            if e['code']=='labor':
                content.Add(label('整套换档会对全部板件改价。超出部分降价按加权均价分摊。单件覆盖替代原人工，工序已含则不重收。小件费用仅在选择加收且有 1～2 件板时叠加。'),True)
            if e['code']=='package':content.Add(label('顶部中封箱和天地盖按运输外尺寸计算展开，不乘估算系数。'),True)
            for scope,key,title,unit in self.rows:
                c=box(owner.library.get(scope,{}).get(key,0));self.inputs[(scope,key)]=c;entries.append((title+' '+unit,c))
            if e['code']=='factory':
                self.preset=F.DropDown()
                for title in ('沿用当前手填费率','板式 / 板式 FBA','非板式'):self.preset.Items.Add(title)
                self.preset.SelectedIndex=0
                def preset(sender,event):
                    idx=int(self.preset.SelectedIndex)
                    if idx<=0:return
                    values=(.15,.18,.05,.03) if idx==1 else (.10,.15,0,.03)
                    for key,v in zip(('internal_management','external_management','internal_independent_management','external_independent_management'),values):
                        self.inputs['quote',key].Text=str(v)
                self.preset.SelectedIndexChanged+=preset
                entries.insert(0,('管理费预设（保存为全局）',self.preset))
                content.Add(label('仅回填管理费和独立管理费。利润、税率请自行核实。保存后对所有新核算生效。'),True)
            self.controls=list(self.inputs.values())+[v[0] for v in self.modes.values()]
            def mode_stamp():
                return repr([int(c.SelectedIndex) if isinstance(c,F.DropDown) else str(c.Text) for c in self.controls])
            self.input_stamp=mode_stamp
            if e['code']=='labor':
                self.trial=box(str(sum(int(float(r['quantity'])) for r in owner.rows if r['role']=='BOARD' and policy.counted(owner.library,r.get('resolved_material') or r.get('material',''))) or (0 if owner.rows else 21)))
                self.explain=label('');content.Add(form([('原表计件板数（薄背板等不计）',self.trial)]),True)
                content.Add(owner.actions([('试算人工',self.preview_rule)]),True);content.Add(self.explain,True)
                self.preview_rule()
                self.trial.TextChanged+=self.preview_rule
                for c in self.controls:
                    if isinstance(c,F.DropDown):c.SelectedIndexChanged+=self.preview_rule
                    else:c.TextChanged+=self.preview_rule
            content.Add(form(entries),True)
            content.Add(label('比例用小数：13%填0.13。开料、人工、费率分别维护，修改后旧核价保留并标为待重算。'),True)
            self.finish(content,self.save)
        def preview_rule(self,s=None,e=None):
            try:
                count=0 if self.trial.Text=='0' else h['core'].positive_integer(self.trial.Text,'试算板件数')
                q={key:cat.num(c.Text) for (scope,key),c in self.inputs.items()}
                for (_,k),(c,opts) in self.modes.items():q[k]=opts[c.SelectedIndex]
                v=policy.labor(q,count)
                self.explain.Text='不含单件覆盖及特殊工序。内部 %.2f + 打包 %.2f，外部 %.2f + 打包 %.2f 元/套。'%(count*v['internal'],v['pack_internal'],count*v['external'],v['pack_external'])
            except Exception as ex:self.explain.Text=str(ex)
        def save(self,sender=None,event=None):
            try:
                candidate=copy.deepcopy(self.owner.library)
                for (scope,k),(c,opts) in self.modes.items():candidate[scope][k]=opts[c.SelectedIndex]
                for scope,key,title,unit in self.rows:
                    v=cat.num(self.inputs[(scope,key)].Text)
                    if unit=='比例' and v>=1:raise ValueError(title+'须小于1')
                    if key in ('corner_count','labor_high_threshold') and (v!=int(v) or key=='labor_high_threshold' and v<1):raise ValueError(title+'须为合法整数')
                    candidate[scope][key]=v
                book.validate_library(candidate);self.owner.commit_book(candidate);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class PlanEditor(Editor):
        def __init__(self,owner,code=None):
            super().__init__(owner);self.code_existing=code;es=owner.library['catalog']['entities']
            old=owner.library['materials'].get(code or '',{}).get('catalog_plan',{})
            self.code=box(code or '');self.code.Enabled=not bool(code)
            self.keys={k:[e['id'] for e in es.values() if e['kind']==kind] for k,kind in [('base','boards'),('front','finishes'),('back','finishes'),('press','presses'),('edge','edges')]}
            self.choices={}
            for key,ids in self.keys.items():
                labels=['无/不适用']+[es[i]['name']+(' %gmm'%es[i]['thickness_mm'] if key=='base' else '') for i in ids]
                c=combo(labels,labels[ids.index(old[key])+1] if old.get(key) in ids else labels[0]);self.choices[key]=c
            self.mode=combo(['加工基材','外购饰面整板','裸板直接用'],old.get('mode','加工基材'))
            self.inherit=check('密度沿用基材（推荐）');self.inherit.Checked=not bool(old.get('density_override'))
            self.density=box(owner.library['materials'].get(code or '',{}).get('density_kg_m3') or '')
            self.ack=check('已核对供料方式与费用范围，已含饰面/压贴不重复收费')
            self.preview=label('');self.controls=[self.code,self.mode,self.inherit,self.density,self.ack]+list(self.choices.values())
            content=panel();content.Add(label('产品方案直接供BOM选择。加工基材按基材+正面+背面+压贴计板价；外购饰面板不再加上述工序；封边按实际长度另计。'),True)
            if old.get('fixed_rates'):content.Add(label('旧方案包含固定板价覆盖；保存本页将按组合重新计算，请先核对价格预览。'),True)
            content.Add(form([('唯一方案名称',self.code),('供料方式',self.mode)]+[(title,self.choices[k]) for k,title in [('base','基材/采购整板'),('front','正面饰面'),('back','背面饰面（双面相同请选择同一饰面）'),('press','压贴费用'),('edge','封边材料（无封边可选无）')]]+[('密度设置',self.inherit),('独立密度 kg/m³',self.density)]),True)
            content.Add(self.ack,True);content.Add(owner.actions([('预览价格组成',self.calculate)]),True);content.Add(self.preview,True)
            self.finish(content,self.save,'保存材料方案')
        def candidate(self):
            values={}
            for k,ids in self.keys.items():
                i=int(self.choices[k].SelectedIndex)-1;values[k]=ids[i] if 0<=i<len(ids) else None
            if not values['base']:raise ValueError('请选择基材')
            return cat.plan(self.owner.library,str(self.code.Text).strip(),**values,mode=str(self.mode.Text),density=None if self.inherit.Checked else self.density.Text,edit=bool(self.code_existing))
        def calculate(self,sender=None,event=None):
            try:
                candidate=self.candidate();m=candidate['materials'][str(self.code.Text).strip()]
                self.preview.Text='内部未税 %s 元/㎡；外部未税 %s 元/㎡\n封边内部 %s 元/米、外部 %s 元/米；密度 %s kg/m³'%(display(m.get('internal_price_per_m2')),display(m.get('external_price_per_m2')),display(m.get('internal_edge_per_m')),display(m.get('external_edge_per_m')),display(m.get('density_kg_m3')))
            except Exception as ex:self.preview.Text='请修正：'+str(ex)
        def save(self,sender=None,event=None):
            try:
                if not self.ack.Checked:raise ValueError('请确认费用包含范围')
                candidate=self.candidate()
                m=candidate['materials'][str(self.code.Text).strip()]
                if m.get('plan_error'):raise ValueError(m['plan_error'])
                self.owner.commit_book(candidate);self.owner.finish_inline_save(self)
                self.owner.focus_entity('plans:'+str(self.code.Text).strip())
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class HistoryEditor(Editor):
        def __init__(self,owner,eid):
            super().__init__(owner);e=owner.library['catalog']['entities'][eid]
            text=F.TextArea();text.ReadOnly=True
            refs=cat.references(owner.effective_library(),owner.rows).get(eid,{})
            lines=[e['name'],'稳定编码：'+e['code'],'BOM引用行数：%d；数量合计：%g'%(len(refs.get('ids',[])),refs.get('quantity',0)),
                   '部件：'+', '.join(refs.get('parts',[])),'','报价/来源记录：']
            for key in reversed(e.get('quotes',[])):
                q=owner.library['catalog']['quotes'][key]
                lines.append('%s | %s 元/%s | %s | %s | %s\n包含：%s\n版本：%s ← %s'%(TITLES.get(q['target'],q['target']),display(q.get('amount')),q['unit'],tax_label(q),q.get('quote_date') or '日期未注明',q.get('supplier',''),q.get('coverage',''),q['id'],q.get('parent','')))
            text.Text='\n'.join(lines);content=panel();content.Add(text,True,True)
            self.finish(content,lambda s,v:owner.close_inline(self),'收起详情')

    class ImportEditor(Editor):
        def __init__(self,owner,path):
            super().__init__(owner);self.path=path
            with open(path,encoding='utf-8-sig',newline='') as handle:self.text=handle.read()
            self.disk080=owner.library_disk_hash
            self.candidate,self.count=cat.import_price_csv(owner.library,self.text)
            self.confirm=check('已检查导入范围；保存生成新报价版本并选用，历史报价保留')
            self.controls=[self.confirm]
            content=panel();content.Add(label('文件：'+path+'\n全部校验通过；将导入%d项价格。空白不修改，单位与税口径已检查。'%self.count),True)
            preview=F.TextArea();preview.ReadOnly=True;preview.Text='\n'.join(self.text.splitlines()[:12]);preview.Height=150
            content.Add(preview,True);content.Add(self.confirm,True)
            self.finish(content,self.save,'保存导入结果并重新检查')
        def save(self,sender=None,event=None):
            try:
                if not self.confirm.Checked:raise ValueError('请先勾选已检查导入范围')
                if self.disk080!=self.owner.library_disk_hash:raise ValueError('预览后底表已变，请重新导入')
                self.owner.commit_book(self.candidate);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未导入：'+str(ex)

    class QuoteDialog(base):
        def __init__(self,library,path):
            self.catalog_ready=False;self.project_overrides={};self.catalog_rows=[];self.catalog_page=0
            self.catalog_grid=grid([('物料/工艺',185),('规格/原板',155),('密度/单重',105),('内部选用价',125),('外部选用价',125),('单位',80),('状态',210)])
            self.catalog_nav=F.ListBox();self.catalog_nav.Width=125
            for title in cat.CATEGORIES:self.catalog_nav.Items.Add(title)
            self.catalog_nav.SelectedIndex=0
            self.catalog_search=box('');self.catalog_search.PlaceholderText='搜索名称、编码、供应商或状态'
            self.gap_filter=F.DropDown()
            for title in ['全部状态','缺价或税口径','过期或无日期','缺密度或单重','单位待复核','已有工厂询价']:self.gap_filter.Items.Add(title)
            self.gap_filter.SelectedIndex=0
            self.catalog_used=check('仅本产品（含方案间接引用）');self.catalog_pending=check('只看待处理')
            self.catalog_info=label('');self.catalog_hint=label('选择一行查看规格、报价或引用；双击在本页修改。')
            self.catalog_issues=combo(['尚未捕捉产品'],'尚未捕捉产品');self.catalog_issues.Width=350
            super().__init__(cat.apply(cat.ensure(library)),path)
            self.tabs.Pages[5].Text='价格底表与方案';self.tabs.Pages[7].Text='来源档案'
            self.catalog_grid.CellDoubleClick+=self.catalog_double_click
            self.catalog_grid.SelectionChanged+=lambda s,e:self.inspect_selection()
            self.catalog_nav.SelectedIndexChanged+=self.category_changed
            self.catalog_search.TextChanged+=self.refresh_book;self.gap_filter.SelectedIndexChanged+=self.refresh_book
            self.catalog_used.CheckedChanged+=self.refresh_book;self.catalog_pending.CheckedChanged+=self.refresh_book
            self.SizeChanged+=lambda s,e:self.fit_catalog()
            self.catalog_ready=True;self.refresh_book()
            self.help_output.Text+='\n\n0.6.0：基础底表一行一种规格；报价与历史在同页详情，原表归来源档案。报价新增版本，规格与报价日期分别检查。产品方案支持无封边、裸板和外购饰面板；已含费用不重复计入。仅本产品覆盖保存在当前模型，公共底表不变。'

        def book_layout(self):
            toolbar=panel();toolbar.Add(label('规格 → 选用报价 → 产品方案。显示公共价。双击改价，改规格请点修改规格。工厂价需来源和日期。'),True)
            toolbar.Add(self.catalog_search,True)
            toolbar.Add(self.actions([('成品板方案库',self.plan_library),('人工规则',lambda s,e:self.open_spec('rules:labor')),('新增',self.new_spec),('修改规格',self.edit_spec),('报价/历史',self.edit_quote),('批量调价',self.batch_quotes),('更多操作',self.toggle_more)]),True)
            self.catalog_more_actions=self.actions([('产品引用',self.view_history),('关联到BOM',self.bind_selection),('选择包材',lambda s,e:self.open_pack_selector()),('原表档案',lambda s,e:self.open_sources()),('导出当前分类',self.export_catalog),('导出调价模板',self.export_price_template),('导入报价CSV',self.import_prices),('重新读取',self.reload_book)])
            self.catalog_more_actions.Visible=False;toolbar.Add(self.catalog_more_actions,True)
            toolbar.AddSeparateRow(self.gap_filter,self.catalog_used,self.catalog_pending,None);toolbar.Add(self.catalog_info,True)
            toolbar.Add(self.actions([('上一页',lambda s,e:self.turn_catalog(-1)),('下一页',lambda s,e:self.turn_catalog(1)),('清除所选材料的本产品覆盖',self.clear_product_override)]),True)
            self.book_toolbar=toolbar
            main=panel();main.Add(toolbar,True);main.Add(self.embedded_list(self.catalog_grid,5),True,True);main.Add(self.catalog_hint,True)
            main.Add(self.catalog_issues,True)
            main.Add(self.actions([('修复所选问题',self.fix_catalog_issue),('全部产品问题',self.on_check),('重新核算',self._on_quick_quote)]),True)
            split=F.Splitter();split.Orientation=F.Orientation.Horizontal;split.Panel1=self.catalog_nav;split.Panel2=main
            split.Position=135;split.Panel1MinimumSize=105;split.Panel2MinimumSize=380
            self.catalog_nav_split=split
            return split

        def category_changed(self,sender=None,event=None):
            if not self.catalog_ready:return
            if getattr(self,'_reverting_nav',False):return
            if 5 in self.active_editors and self.active_editors[5].dirty():
                self.catalog_hint.Text='当前编辑区有未保存输入，请先保存或取消。'
                self._reverting_nav=True
                try:self.catalog_nav.SelectedIndex=self._last_nav
                finally:self._reverting_nav=False
                return
            if 5 in self.active_editors:self.close_inline(self.active_editors[5])
            self.catalog_page=0;self.refresh_book()

        def refresh_book(self,sender=None,event=None):
            if not self.catalog_ready or self._closing:return
            if sender is not None:self.catalog_page=0
            effective=self.effective_library()
            lib=self.library;es=lib['catalog']['entities'];refs=cat.references(effective,self.rows+self.extra090)
            overrides=self.load_project_overrides()
            category=cat.CATEGORIES[max(0,int(self.catalog_nav.SelectedIndex))];self._last_nav=int(self.catalog_nav.SelectedIndex)
            query=str(self.catalog_search.Text).strip().lower()
            allrows=[]
            for e in es.values():
                if e['category']!=category:continue
                states=cat.statuses(lib,e)
                if e['kind']=='plans':
                    m=lib['materials'][e['code']]
                    if m.get('plan_error'):states.append(m['plan_error'])
                    if not m.get('density_kg_m3'):states.append('缺密度')
                    if any(m.get(s+'_price_per_m2') is None for s in ('internal','external')):states.append('方案缺报价')
                    for comp in set(m.get('catalog_plan',{}).get(k) for k in ('base','front','back','press','edge')):
                        if comp and comp in es:states.extend(cat.statuses(lib,es[comp]))
                if e['id'] in overrides:states.insert(0,'本产品有覆盖 · 表中为公共价')
                if self.catalog_used.Checked and e['id'] not in refs and e['kind']!='rules':continue
                if self.catalog_pending.Checked and not states:continue
                search=e['name']+' '+e['code']+' '+str(e.get('thickness_mm',''))+' '+repr(e.get('aliases',[]))
                qs=[lib['catalog']['quotes'][qid] for qid in e.get('selected',{}).values()]
                combined=' '.join(states)
                tags=[True,any(k in combined for k in ('未选','零价','税口径','不能为空','缺报价','报价规格','报价单位')),any(k in combined for k in ('日期','历史价','待更新')),any(k in combined for k in ('密度','单重','包材重量')), '单位待复核' in combined,any(q.get('factory080') for q in qs)]
                if not tags[self.gap_filter.SelectedIndex]:continue
                search+=' '+combined+' '+' '.join(str(q.get('supplier','')) for q in qs)
                if query and query not in search.lower():continue
                allrows.append((e,states))
            allrows.sort(key=lambda pair:(pair[0]['name'],pair[0].get('thickness_mm') or 0,pair[0]['code']))
            self.catalog_page=max(0,min(self.catalog_page,max(0,(len(allrows)-1)//100)))
            self.catalog_all=allrows;self.catalog_rows=allrows[self.catalog_page*100:(self.catalog_page+1)*100]
            values=[]
            for e,states in self.catalog_rows:
                kind=e['kind'];spec='';weight='—';unit=e.get('unit','')
                if kind in ('boards','plans'):
                    spec='%gmm · %g×%g'%(e.get('thickness_mm') or 0,e.get('raw_length_mm') or 0,e.get('raw_width_mm') or 0)
                    weight=display(e.get('density_kg_m3'))+' kg/m³';unit='元/㎡' if kind=='plans' else '元/张'
                elif kind=='purchases':spec=e.get('brand') or e.get('source_brand') or '采购规格';weight=display(e.get('weight_kg'))+' kg/'+e['unit'];unit='元/'+e['unit']
                elif kind=='packaging':spec=e.get('packaging_kind','other');weight=display(e.get('density'))+' '+e.get('density_unit','');unit='元/'+e['unit']
                elif kind=='processes':spec='整项工序价' if e.get('pricing_mode')=='bundle' else '工艺费+人工';unit='元/'+e['unit']
                elif kind=='rules':spec='独立规则';unit='参数'
                else:spec=e['code'];unit='元/'+e['unit']
                suffix=' /'+('㎡' if kind=='plans' else e.get('unit','')) if kind!='rules' else ''
                values.append((e['name'],spec,weight,qtext(lib,e,'internal')+suffix,qtext(lib,e,'external')+suffix,unit,'；'.join(dict.fromkeys(states)) or ('基材规格' if kind=='boards' else '已配置')))
            self.catalog_hint.Text='选择一行查看报价或完整名称，双击在本页修改。'
            data(self.catalog_grid,values)
            self.catalog_info.Text='%s：%d种规格；第%d/%d页。历史报价放在详情，尺寸/密度不按报价日期报警。'%(category,len(allrows),self.catalog_page+1,max(1,(len(allrows)+99)//100))
            self.catalog_issue_groups=list(self.issue_groups)
            self.catalog_issues.Items.Clear()
            for group in self.catalog_issue_groups:self.catalog_issues.Items.Add(group[0]['kind']+'：'+group[0]['message'])
            if not self.catalog_issue_groups:self.catalog_issues.Items.Add('本产品无待处理问题' if self.rows else '尚未捕捉产品；开始页选择家具后显示实际问题')
            self.catalog_issues.SelectedIndex=0
            self.fit_catalog()
            if hasattr(self,'source_ready') and self.source_ready:self.refresh_sources()

        def selected_entities(self):return [self.catalog_rows[int(i)][0] for i in self.catalog_grid.SelectedRows if 0<=int(i)<len(self.catalog_rows)]
        def turn_catalog(self,step):self.catalog_page+=step;self.refresh_book()
        def toggle_more(self,sender=None,event=None):
            self.catalog_more_actions.Visible=not self.catalog_more_actions.Visible
            if sender is not None:sender.Text='收起更多' if self.catalog_more_actions.Visible else '更多操作'
        def focus_entity(self,eid):
            e=self.library['catalog']['entities'][eid];self.catalog_nav.SelectedIndex=cat.CATEGORIES.index(e['category']);self.catalog_search.Text=e['name'];self.refresh_book()

        def inspect_selection(self):
            es=self.selected_entities()
            if es:
                e=es[0];lib=self.effective_library();picked=lib['catalog']['entities'][e['id']]['selected']
                qs=[lib['catalog']['quotes'][k] for k in picked.values()]
                self.catalog_hint.Text=e['code']+' · '+' / '.join(TITLES.get(q.get('target'),'')+('工厂' if q.get('factory080') else '参考')+' '+(q.get('quote_date') or '无日期')+' '+(q.get('supplier') or '无来源') for q in qs) if qs else e['code']+' · 双击修改规格或方案'

        def catalog_double_click(self,sender,event):
            es=self.selected_entities()
            if not es:return
            if es[0]['kind'] not in ('plans','rules'):self.open_quote(es[0]['id'])
            else:self.open_spec(es[0]['id'])

        def plan_library(self,s=None,e=None):
            if not self.can_open_inline(5):return
            self.catalog_nav.SelectedIndex=6;self.gap_filter.SelectedIndex=0;self.catalog_used.Checked=False;self.catalog_pending.Checked=False
            self.catalog_search.Text='';self.catalog_page=0;self.refresh_book()
            self._set_status('参考方案须核对饰面、压贴、封边与价格。双击修改，或在 BOM 选择同厚度板件后套用。')
        def open_spec(self,eid):
            if not self.can_open_inline(5):return
            e=self.library['catalog']['entities'][eid]
            self.reveal_entity(eid)
            editor=RuleEditor(self,eid) if e['kind']=='rules' else PlanEditor(self,e['code']) if e['kind']=='plans' else SpecEditor(self,eid)
            self.show_inline(editor,5,'基础底表 · '+e['name']);self.tabs.SelectedIndex=5
        def open_quote(self,eid):
            e=self.library['catalog']['entities'][eid]
            if e['kind'] in ('rules','plans'):self.open_spec(eid);return
            if self.can_open_inline(5):
                self.reveal_entity(eid);self.show_inline(QuoteEditor(self,eid),5,'选用报价与历史 · '+e['name']);self.tabs.SelectedIndex=5
        def reveal_entity(self,eid):
            e=self.library['catalog']['entities'][eid];i=cat.CATEGORIES.index(e['category'])
            if int(self.catalog_nav.SelectedIndex)!=i:
                self.catalog_search.Text='';self.catalog_nav.SelectedIndex=i
            self.catalog_hint.Text='编码：'+e['code']+'；当前编辑 '+e['name']
        def open_history(self,eid):
            if self.can_open_inline(5):self.show_inline(HistoryEditor(self,eid),5,'来源与本产品引用');self.tabs.SelectedIndex=5
        def edit_spec(self,sender=None,event=None):
            es=self.selected_entities()
            if len(es)!=1:self._set_status('请选择一种规格；批量价格用“批量调价”。');return
            self.open_spec(es[0]['id'])
        def edit_quote(self,sender=None,event=None):
            es=self.selected_entities()
            if len(es)!=1:self._set_status('请选择一种规格查看报价。');return
            self.open_quote(es[0]['id'])
        def view_history(self,sender=None,event=None):
            es=self.selected_entities()
            if len(es)==1:self.open_history(es[0]['id'])
        def new_spec(self,sender=None,event=None):
            kind=KINDS[max(0,int(self.catalog_nav.SelectedIndex))]
            if kind=='rules':self._set_status('计算规则按已有类别维护，请选择规则行后修改。');return
            if kind=='plans':self.open_board_builder();return
            if self.can_open_inline(5):self.show_inline(SpecEditor(self,kind=kind),5,'新增唯一规格')
        def batch_quotes(self,sender=None,event=None):
            es=self.selected_entities()
            if not es or any(e['kind'] in ('rules','plans') for e in es):self._set_status('请选择有独立报价的物料/工艺规格。');return
            if self.can_open_inline(5):self.show_inline(BatchEditor(self,[e['id'] for e in es]),5,'批量修改选用报价')

        def go_book(self,category='全部'):
            if not self.can_open_inline(5):return
            self.gap_filter.SelectedIndex=0;self.catalog_used.Checked=False;self.catalog_pending.Checked=False
            self.catalog_search.Text='';self.catalog_page=0
            mapping={'全部':0,'板材':0,'封边':2,'五金/采购件':3,'包材':4,'常规人工':7,'特殊工艺费用':5,'特殊工艺人工':5,'报价参数':7}
            self.catalog_nav.SelectedIndex=mapping.get(category,cat.CATEGORIES.index(category) if category in cat.CATEGORIES else 0)
            self.tabs.SelectedIndex=5;self.refresh_book()
        def edit_book(self,sender=None,event=None):self.edit_quote(sender,event)
        def edit_catalog(self,sender=None,event=None):self.edit_spec(sender,event)
        def add_catalog(self,scope):
            self.catalog_nav.SelectedIndex=3 if scope=='purchases' else 5;self.new_spec()
        def legacy_material(self):self.catalog_nav.SelectedIndex=0;self.new_spec()
        def open_board_builder(self):
            if self.can_open_inline(5):self.show_inline(PlanEditor(self),5,'产品材料方案');self.tabs.SelectedIndex=5

        def show_inline(self,editor,page,title):
            super().show_inline(editor,page,title)
            if page==5:self.fit_catalog()
        def fit_catalog(self):
            if not self.catalog_ready:return
            editing=5 in self.active_editors
            wide_edit=editing and self.ClientSize.Width>=1150
            available=max(450,self.ClientSize.Width-190)
            if wide_edit:available=max(330,int(available*.48)-20)
            narrow=self.ClientSize.Width<1000
            self.catalog_grid.Columns[2].Visible=not narrow and not wide_edit
            self.catalog_grid.Columns[5].Visible=False
            self.catalog_grid.Columns[3].Visible=not wide_edit;self.catalog_grid.Columns[4].Visible=not wide_edit
            weights=[.30,.42,0,0,0,0,.28] if wide_edit else [.23,.24,0,.18,.18,0,.17] if narrow else [.18,.18,.12,.16,.16,0,.20]
            if self.catalog_nav.SelectedIndex==6:
                weights=[.52,.25,0,0,0,0,.23] if wide_edit else [.32,.17,0,.18,.18,0,.15] if narrow else [.27,.15,.10,.16,.16,0,.16]
            for i,w in enumerate(weights):
                if w:self.catalog_grid.Columns[i].Width=max(55,int(available*w)-4)
            s=self.editor_splitters[5]
            if editing:
                wide=self.ClientSize.Width>=1150
                s.Orientation=F.Orientation.Horizontal if wide else F.Orientation.Vertical
                s.Panel1MinimumSize=260 if wide else 70;s.Panel2MinimumSize=330 if wide else 210
                s.RelativePosition=.48 if wide else .22

        def fix_catalog_issue(self,sender=None,event=None):
            i=int(self.catalog_issues.SelectedIndex)
            if 0<=i<len(getattr(self,'catalog_issue_groups',[])):
                target=self.catalog_issue_groups[i]
                idx=next((j for j,g in enumerate(self.issue_groups) if g[0]==target[0]),None)
                if idx is not None:self.issue_grid.SelectedRow=idx;self.resolve_issue(False)
            else:self._set_status('先从开始页捕捉产品；这里仅显示本产品的实际问题。')

        def project_key(self):
            if not self.selection_ids:return ''
            return 'FQS.CatalogOverrides.'+hashlib.sha256('|'.join(sorted(str(i) for i in self.selection_ids)).encode('utf-8')).hexdigest()[:24]
        def load_project_overrides(self):
            key=self.project_key()
            if not key:return {}
            raw=sc.doc.Strings.GetValue(key)
            if not raw:return {}
            try:return json.loads(raw)
            except (ValueError,TypeError):return {}
        def effective_library(self):
            if getattr(self,'_preview_overlay',False):return self.library
            overrides=self.load_project_overrides()
            if not overrides:return self.library
            key=(self.project_key(),id(self.library),getattr(self,'library_disk_hash',None),json.dumps(overrides,sort_keys=True))
            if key!=getattr(self,'cache080',None):
                self.effective080=cat.overlay(self.library,overrides);self.cache080=key
            return self.effective080
        def stamp(self):
            return hashlib.sha256((super().stamp()+json.dumps(self.load_project_overrides(),sort_keys=True,ensure_ascii=False)).encode('utf-8')).hexdigest()
        def save_product_override(self,eid,field,q):
            key=self.project_key()
            if not key:raise ValueError('先在开始页捕捉完整产品，才能保存仅本产品覆盖')
            overrides=self.load_project_overrides();overrides.setdefault(eid,{})[field]=q
            # Validation precedes the model write. A model-level history key keeps previous overrides.
            cat.overlay(self.library,overrides)
            old=sc.doc.Strings.GetValue(key)
            if old:sc.doc.Strings.SetString(key+'.History.'+datetime.datetime.now().strftime('%Y%m%d%H%M%S%f'),old)
            sc.doc.Strings.SetString(key,json.dumps(overrides,ensure_ascii=False))
            self.invalidate('本产品覆盖已更新');self._refresh_preview()
        def clear_product_override(self,sender=None,event=None):
            es=self.selected_entities();key=self.project_key()
            if not key or not es:return
            overrides=self.load_project_overrides();old=json.dumps(overrides,ensure_ascii=False)
            for e in es:overrides.pop(e['id'],None)
            sc.doc.Strings.SetString(key+'.History.'+datetime.datetime.now().strftime('%Y%m%d%H%M%S%f'),old)
            sc.doc.Strings.SetString(key,json.dumps(overrides,ensure_ascii=False));self.invalidate('已清除选中材料的本产品覆盖');self._refresh_preview()
        def _refresh_preview(self):
            original=self.library
            try:
                if self.catalog_ready:self.library=self.effective_library()
                self._preview_overlay=True
                super()._refresh_preview()
                for issue in self.issues:
                    if issue['kind']=='包材参数' and issue['message'].startswith(('纸箱单位重量','泡沫密度')):issue['kind']='包材重量'
                if self.rows and self.library.get('packaging',{}).get('corner_count',4)>0 and not self.library.get('packaging',{}).get('corner_kg_each'):
                    self.add_issue('包材重量','选用护角缺少单重或单位','rates','',False)
                self.display_issues()
            finally:self.library=original;self._preview_overlay=False
            if self.catalog_ready:self.refresh_book()
        def commit_book(self,candidate):
            super().commit_book(cat.apply(cat.ensure(candidate)))
        def catalog_snapshot(self,lib):return cat.snapshot(lib,self.rows+self.extra090)
        def show_result(self,result):
            super().show_result(result)
            if not result.get('weight_complete',True):self.result_detail.Text='重量尚未完整；以下为已知重量小计，补密度/单重后重算。\n'+self.result_detail.Text
            self.output.Text+='\n价格快照已随本次结果保存在模型；底表后续改价不会改写此记录。'

        def resolve_issue(self,all_same):
            i=int(self.issue_grid.SelectedRow)
            if 0<=i<len(self.issue_groups):
                issue=self.issue_groups[i][0]
                if issue['kind'] in ('物料重量','采购单位待复核'):
                    row=next((r for r in self.rows if r['object_id']==issue.get('object_id')),None)
                    if row:
                        key=row.get('purchase_item');eid=self.library['catalog']['aliases'].get(key) or next((e['id'] for e in self.library['catalog']['entities'].values() if e['kind']=='purchases' and e['code']==key),None)
                        if eid:self.focus_entity(eid);self.open_spec(eid);return
                if issue['kind']=='包材重量':
                    kind='carton' if '纸箱' in issue['message'] else 'foam' if '泡沫' in issue['message'] else 'corner'
                    code=self.library.get('packaging',{}).get('selected',{}).get(kind)
                    if code:self.open_spec('packaging:'+code);return
                if issue['action']=='prices':
                    code=issue.get('material')
                    row=next((r for r in self.rows if r['object_id']==issue.get('object_id')),None)
                    code=code or ((row.get('resolved_material') or row.get('material')) if row else '')
                    eid=next((e['id'] for e in self.library['catalog']['entities'].values() if e['kind'] in ('boards','plans') and e['code']==code),None)
                    if eid:
                        self.focus_entity(eid)
                        if issue['kind'] in ('密度','材料规格/尺寸','未选封边','材料方案待确认'):self.open_spec(eid)
                        elif self.library['catalog']['entities'][eid]['kind']=='plans':self.open_spec(eid)
                        elif issue['kind']=='板材工艺未组合':self.open_board_builder()
                        else:self.open_quote(eid)
                        return
                if issue['action']=='rates':self.go_book('报价参数');return
            super().resolve_issue(all_same)

        def bind_selection(self,sender=None,event=None):
            es=self.selected_entities();rows=self.selected_rows()
            if len(es)!=1 or not rows:self._set_status('先在BOM选中部件，再在底表选一种物料/方案关联。');return
            e=es[0]
            if e['kind'] in ('boards','plans'):
                if any(r['role']!='BOARD' for r in rows):self._set_status('板材/方案只能关联板件。');return
                if not self.can_open_inline(1):return
                policy.compatible(rows,self.library['materials'][e['code']],self.library['settings'])
                editor=h['BOMEditor'](self,rows)
                for mask in editor.masks.values():mask.Checked=False
                editor.masks['material'].Checked=True;ctrl=editor.inputs['material'];ctrl.SelectedIndex=[k for k,title in list(ctrl.Tag)].index(e['code'])
                self.show_inline(editor,1,'确认材料关联并保存');self.tabs.SelectedIndex=1
            elif e['kind']=='purchases':
                if any(r['role']=='BOARD' for r in rows):self._set_status('采购物料只关联非板件，板件请选择材料方案。');return
                if any(cat.selected_net(self.library,e,s) is None for s in ('internal','external')):self.open_quote(e['id']);self._set_status('先选用内部/外部报价，再关联采购物料。');return
                self.edit_process(rows=rows)
                self.active_editors[6].purchase.Text=e['code']
            else:self._set_status('工艺在“特殊工艺/人工”分配，包材用“选择包材”；饰面/封边在材料方案中选择。')
        def link_book_purchase(self):self.bind_selection()
        def export_catalog(self,sender=None,event=None):
            headers=['编码','名称','分类','规格数据','内部选用价（原税口径）','外部选用价（原税口径）','单位','状态']
            rows=[headers]+[[e['code'],e['name'],e['category'],json.dumps({k:e.get(k) for k in ('thickness_mm','raw_length_mm','raw_width_mm','density_kg_m3','weight_kg')},ensure_ascii=False),qtext(self.library,e,'internal'),qtext(self.library,e,'external'),e['unit'],'；'.join(states)] for e,states in self.catalog_all]
            self.write_csv('导出当前筛选分类（全部分页）',rows,'家具底表规格与选用价.csv')

        def export_price_template(self,sender=None,event=None):
            rows=cat.price_csv_rows(self.library,[e['id'] for e,state in self.catalog_all])
            self.write_csv('导出调价模板（空白不修改；保持单位与税口径）',rows,'家具报价调价模板.csv')
        def import_prices(self,sender=None,event=None):
            if not self.can_open_inline(5):return
            dialog=F.OpenFileDialog();dialog.Title='选择已编辑的报价CSV'
            dialog.Filters.Add(F.FileFilter('CSV报价文件','*.csv'))
            if dialog.ShowDialog(self)!=F.DialogResult.Ok:return
            try:self.show_inline(ImportEditor(self,dialog.FileName),5,'报价导入预览（保存前未生效）')
            except Exception as ex:self._set_status('导入未生效：'+str(ex))

    h.update(CatalogSpecEditor=SpecEditor,CatalogQuoteEditor=QuoteEditor,CatalogBatchEditor=BatchEditor,CatalogRuleEditor=RuleEditor,CatalogPlanEditor=PlanEditor,CatalogImportEditor=ImportEditor)
    return QuoteDialog
