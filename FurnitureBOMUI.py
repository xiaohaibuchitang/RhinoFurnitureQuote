#! python 3
# -*- coding: utf-8 -*-
"""All product confirmations stay in the BOM page, with explicit batch masks."""
import copy
import datetime
import json
import hashlib
import Eto.Forms as F
import Eto.Drawing as D
import scriptcontext as sc
from System import Guid, Array, String
import FurnitureBOMChoices as choices


def install(h,base):
    choices=h['bomchoices']
    core=h['core'];book=core.pricebook;cat=h['catalog']
    tools=h['PriceUITools'];label,panel,form,data,grid=(tools[k] for k in ('label','panel','field_form','data','grid'))
    box=h['_textbox'];ParentEditor=h['PriceInlineEditor']
    roles=[('BOARD','板件 BOARD'),('ROD','圆棒/条材 ROD'),('HARDWARE','五金 HARDWARE'),('STEEL','钢架/金属 STEEL'),('GLASS','玻璃 GLASS'),('OTHER','其他 OTHER')]

    def select(options,value=None):
        c=F.DropDown();put(c,options,value);return c
    def put(c,options,value=None):
        c.Items.Clear();c.Tag=list(options)
        for key,title in options:c.Items.Add(str(title))
        keys=[x[0] for x in options];c.SelectedIndex=keys.index(value) if value in keys else -1
    def get(c):
        i=int(c.SelectedIndex)
        if i<0:raise ValueError('有下拉项尚未选择；批量修改只勾选需要应用的字段')
        return list(c.Tag)[i][0]
    def display(value):return tools['display_value'](value)
    def scroll(content):
        c=F.Scrollable();c.Content=content;c.ExpandContentWidth=True;return c

    def write_rows(owner,rows,changes,extra_write=None):
        snapshots=[]
        reserved=h['_reserved_board_ids']([Guid(r['object_id']) for r in rows])
        for row,attrs in zip(rows,changes):
            obj=sc.doc.Objects.FindId(Guid(row['object_id']))
            if obj is None or (obj.Geometry.DataCRC(0),h['_attribute_revision'](obj))!=tuple(row['revision']):
                raise ValueError('模型或BOM已被修改，请取消当前输入并刷新后重试')
            old=obj.Attributes.Duplicate();new=old.Duplicate()
            name=attrs.get('FQS_PART_ID',row['part_id'])
            if not name or name in reserved:raise ValueError('编号为空或重复，请先修复唯一编号')
            reserved.add(name)
            for key,value in attrs.items():new.SetUserString(key,str(value))
            if old.Name and not old.GetUserString('FQS090_ORIGINAL'):new.SetUserString('FQS090_ORIGINAL',old.Name)
            new.Name=name;new.SetUserString('FQS_PART_ID',name)
            snapshots.append((obj,old,new))
        undo=sc.doc.BeginUndoRecord('家具核价：BOM下拉与批量确认');changed=[]
        try:
            for obj,old,new in snapshots:
                if not sc.doc.Objects.ModifyAttributes(obj,new,True):raise ValueError('写入失败，本次修改已恢复')
                changed.append((obj,old))
            if extra_write:extra_write()
        except Exception:
            for obj,old in reversed(changed):sc.doc.Objects.ModifyAttributes(obj,old,True)
            raise
        finally:sc.doc.EndUndoRecord(undo)
        owner.invalidate('BOM选择已保存，请重新核算');owner._refresh_preview();sc.doc.Views.Redraw()

    class Editor(ParentEditor):
        def __init__(self,owner):
            super().__init__(owner)
        def input_stamp(self):
            return repr([bool(c.Checked) if isinstance(c,F.CheckBox) else int(c.SelectedIndex) if isinstance(c,(F.DropDown,F.ComboBox)) else str(c.Text) for c in self.controls])

    class ConfirmEditor(Editor):
        def __init__(self,owner,rows):
            super().__init__(owner);self.rows=rows;self.inputs={};self.masks={};self.field_types={};self.loading=True
            self.library=owner.effective_library();self.library_stamp=hashlib.sha256(json.dumps(self.library,sort_keys=True).encode('utf-8')).hexdigest()
            with open(owner.library_path,'rb') as handle:self.disk_stamp=hashlib.sha256(handle.read()).hexdigest()
            r=choices.state(rows[0],book)
            try:self.lines=book.routes(r);broken=False
            except book.PriceBookError:self.lines=[];broken=True
            self.initial_lines=json.dumps(self.lines,sort_keys=True,ensure_ascii=False)
            tabs=F.TabControl();self.sections={}
            for title in ['零件与尺寸','材料 / 采购 / 价格','封边与纹向','工序与人工']:
                pg=F.TabPage();pg.Text=title;content=panel();pg.Content=scroll(content);tabs.Pages.Add(pg);self.sections[title]=content
            self.sections['零件与尺寸'].Add(label('选项直接写入当前零件；Ctrl/Shift多选后只应用勾选字段，不会统一覆盖未勾选项。'),True)
            self.sections['零件与尺寸'].Add(label('当前Rhino文档单位：'+str(sc.doc.ModelUnitSystem)+'；以下尺寸统一换算为毫米显示，请核对实物尺度。'),True)
            def add(section,key,title,options=None,kind='text',value=None):
                v=r.get(key,'') if value is None else value
                mask=F.CheckBox();mask.Text='应用';mask.Checked=len(rows)==1
                if key in ('length_mm','width_mm','thickness_mm') and not r.get('dimension_override'):mask.Checked=False
                if key=='part_id' and len(rows)>1:mask.Checked=False;mask.Enabled=False
                c=select(options,v) if options is not None else box('' if v is None else v)
                if key=='part_id' and len(rows)>1:c.Enabled=False
                self.inputs[key]=c;self.masks[key]=mask;self.field_types[key]='choice' if options is not None else kind
                self.controls.extend([mask,c]);p=self.sections[section]
                title_control=label(title);title_control.Width=140
                field_row=F.TableLayout();field_row.Spacing=D.Size(7,4)
                field_row.Rows.Add(F.TableRow(F.TableCell(mask,False),F.TableCell(title_control,False),F.TableCell(c,True)))
                p.Add(field_row,True)
                return c
            add('零件与尺寸','part_id','唯一编号')
            add('零件与尺寸','geometry_state','零件对应关系',choices.CHOICES['geometry_state'])
            add('零件与尺寸','role','分类',roles)
            add('零件与尺寸','quantity','每套数量（包装只读取已有模型实体）',kind='integer')
            add('零件与尺寸','dimension_override','尺寸来源',[(False,'自动识别模型尺寸'),(True,'手填核价尺寸（不修改模型）')])
            add('零件与尺寸','dimension_basis','模型尺寸口径',choices.CHOICES['dimension_basis'])
            for key,title in [('length_mm','长 mm'),('width_mm','宽 mm'),('thickness_mm','厚 mm')]:add('零件与尺寸',key,title,kind='positive')
            add('零件与尺寸','weight_mode','重量来源',choices.CHOICES['weight_mode'])
            add('零件与尺寸','weight_kg','手填单件净重 kg',kind='number')
            add('零件与尺寸','packing_review','包装实物核对',choices.CHOICES['packing_review'])
            add('材料 / 采购 / 价格','cost_mode','计价方式',choices.CHOICES['cost_mode'])
            material_options=[('','非板件不适用 / 待选择材料')]+[(name,('%s · %gmm'%(name,m.get('thickness_mm',0)))) for name,m in sorted(self.library['materials'].items())]
            self.material_options=material_options;self.material_search=box('');self.material_search.PlaceholderText='筛选材料/厚度/方案名称'
            self.sections['材料 / 采购 / 价格'].Add(self.material_search,True)
            add('材料 / 采购 / 价格','material','板材规格 / 产品材料方案',material_options)
            purchases=[e for e in self.library['catalog']['entities'].values() if e['kind']=='purchases']
            purchase_options=[('','无采购关联')]+[(e['code'],e['name']+' · 元/'+e['unit']+' · '+e['code']) for e in sorted(purchases,key=lambda e:e['name'])]
            if r.get('purchase_item') and r['purchase_item'] not in dict(purchase_options):
                item=self.library['purchases'].get(r['purchase_item'],{});purchase_options.append((r['purchase_item'],item.get('name',r['purchase_item'])+' · 原有关联'))
            self.purchase_options=purchase_options;self.purchase_search=box('');self.purchase_search.PlaceholderText='筛选五金/采购件名称或编码'
            self.sections['材料 / 采购 / 价格'].Add(self.purchase_search,True)
            add('材料 / 采购 / 价格','purchase_item','采购件',purchase_options)
            add('材料 / 采购 / 价格','purchase_usage','每件采购用量（单位同所选物料）',kind='positive',value=r.get('purchase_usage') or '1')
            self.purchase_unit=label('');self.sections['材料 / 采购 / 价格'].Add(self.purchase_unit,True)
            add('材料 / 采购 / 价格','unit_review','采购价格 / 单位 / 用量核对',choices.CHOICES['unit_review'])
            add('材料 / 采购 / 价格','price_review','价格采用依据',choices.CHOICES['price_review'])
            for key,title in [('extra_internal','内部手填费用 元/件'),('extra_external','外部手填费用 元/件'),('independent_internal','内部独立部件费用 元/件'),('independent_external','外部独立部件费用 元/件')]:add('材料 / 采购 / 价格',key,title,kind='number')
            add('材料 / 采购 / 价格','cost_confirmed','非板件手填费用和重量核对',[(False,'尚未核对（零值不自动当作免费）'),(True,'已核对，包括有意为0的费用')])
            self.sections['材料 / 采购 / 价格'].Add(label('选定材料方案后会引用基材、饰面、压贴、封边；本页上方“材料方案配置”“选价/改价”可修改。采购关联会替代旧手填费用，额外加工请添加工序。'),True)
            finishes=sorted(set(['随材料方案']+[e['name'] for e in self.library['catalog']['entities'].values() if e['kind']=='finishes']+[x.get('finish','') for x in rows if x.get('finish')]))
            add('封边与纹向','finish','花色 / 饰面标记',[('', '未确认')]+[(s,s) for s in finishes])
            add('封边与纹向','edge_rule','封哪些边',[(k,k) for k in core.EDGE_RULES])
            add('封边与纹向','grain','纹向',[(k,k) for k in ['不限','顺长','顺宽']])
            add('封边与纹向','allow_rotate','排版旋转',[(True,'允许90°旋转（仅不限纹向时生效）'),(False,'禁止90°旋转')])
            add('工序与人工','process_state','工艺确认',choices.CHOICES['process_state'])
            add('工序与人工','labor_mode','常规人工计算方式',choices.CHOICES['labor_mode'])
            for side in ('internal','external'):add('工序与人工','labor_'+side+'_override',('内部' if side=='internal' else '外部')+'常规人工 元/件（手填模式使用）',kind='optional')
            self.route_mask=F.CheckBox();self.route_mask.Text='应用此工序清单（批量时明确替换所选零件原清单）';self.route_mask.Checked=False;self.controls.append(self.route_mask)
            p=self.sections['工序与人工'];p.Add(self.route_mask,True)
            self.route_grid=grid([('工序',155),('每件工作量',90),('单位',55),('计价状态',180)]);self.route_grid.Height=110;p.Add(self.route_grid,True)
            self.process_codes=sorted(self.library['processes'])
            self.process=select([('','选择工序'),('__CUSTOM__','自定义特殊工艺（底表中没有）')]+[(k,self.library['processes'][k]['name']+' · '+k) for k in self.process_codes],'')
            self.process_unit=select([(u,u) for u in book.UNITS],'件')
            self.process_code=box('');self.process_title=box('');self.workload=box('1')
            self.time_unit=select([('UNIT','按所选单位输入'),('MINUTE','按分钟输入（自动换算小时）')],'UNIT')
            self.process_mode=select([('bundle','沿用底表整项/分项方式'),('split','本零件单独分项报价')],'bundle')
            self.zero=select([(False,'覆盖零价尚未确认'),(True,'覆盖零价已确认 / 无需收费')],False)
            self.rates={key:box('') for key in book.RATE_FIELDS}
            p.Add(form([('从底表选择工艺',self.process),('自定义工艺编码',self.process_code),('工艺名称',self.process_title),('计价单位',self.process_unit),('每件工作量',self.workload),('工作量输入方式',self.time_unit),('工艺计价',self.process_mode)]+[(title+'（空白引用底表）',self.rates[key]) for key,title in zip(book.RATE_FIELDS,book.RATE_TITLES)]+[('有意为0的覆盖价',self.zero)]),True)
            p.Add(owner.actions([('加入工序',self.add_line),('载入所选工序',self.load_line),('替换所选工序',self.replace_line),('删除所选工序',self.remove_line),('清空工序输入',self.clear_line)]),True)
            self.line_controls=[self.process,self.process_unit,self.process_code,self.process_title,self.workload,self.time_unit,self.process_mode,self.zero]+list(self.rates.values())
            self.controls.extend(self.line_controls)
            self.process.SelectedIndexChanged+=self.choose_process
            self.material_search.TextChanged+=lambda s,e:self.filter_choices('material',self.material_options,str(self.material_search.Text))
            self.purchase_search.TextChanged+=lambda s,e:self.filter_choices('purchase_item',self.purchase_options,str(self.purchase_search.Text))
            self.inputs['purchase_item'].SelectedIndexChanged+=self.purchase_changed
            self.inputs['role'].SelectedIndexChanged+=self.role_changed
            layout=panel();layout.Add(tabs,True,True);layout.Add(self.message,True)
            self.save_button=owner._page_button('保存BOM选择并重新检查',self.save)
            layout.AddSeparateRow(self.save_button,owner._page_button('取消 / 收起',lambda s,e:owner.close_inline(self)),None)
            self.Content=layout;self.tabs=tabs
            for section in self.sections.values():section.AddSpace(True,True)
            def fit(s=None,e=None):
                width=int(self.Size.Width)
                if width>250:
                    for section in self.sections.values():section.Width=max(220,width-62)
            self.SizeChanged+=fit;self.fit_fields=fit
            self.refresh_lines();self.loading=False;self.purchase_changed();self.initial=self.input_stamp();self.line_initial=self.line_stamp()
            if broken:self.message.Text='原工序记录损坏：请在工序页重新配置，或明确确认无特殊工艺后保存；保存前原记录保留。'

        def filter_choices(self,field,options,query):
            c=self.inputs[field];selected=get(c) if c.SelectedIndex>=0 else None
            filtered=[(k,v) for k,v in options if not query or query.lower() in v.lower() or k==selected]
            self.loading=True
            try:put(c,filtered,selected)
            finally:self.loading=False
        def role_changed(self,s=None,e=None):
            if self.loading or len(self.rows)!=1:return
            role=get(self.inputs['role']);mode='MATERIAL' if role=='BOARD' else 'PURCHASE' if get(self.inputs['purchase_item']) else 'MANUAL'
            self.inputs['cost_mode'].SelectedIndex=[x[0] for x in self.inputs['cost_mode'].Tag].index(mode)
            weight='GEOMETRY' if role=='BOARD' else 'PURCHASE' if mode=='PURCHASE' else 'MANUAL'
            self.inputs['weight_mode'].SelectedIndex=[x[0] for x in self.inputs['weight_mode'].Tag].index(weight)
        def purchase_changed(self,s=None,e=None):
            if self.loading:return
            key=get(self.inputs['purchase_item']) if self.inputs['purchase_item'].SelectedIndex>=0 else ''
            item=self.library['purchases'].get(key,{})
            self.purchase_unit.Text='采购单位：'+item.get('unit','未选择')+'；内部未税 '+display(item.get('internal'))+'，外部未税 '+display(item.get('external'))+'。用量按这个采购单位填写。'
            if s is not None and key and len(self.rows)==1 and get(self.inputs['role'])!='BOARD':
                self.inputs['cost_mode'].SelectedIndex=1;self.inputs['weight_mode'].SelectedIndex=1
                self.inputs['unit_review'].SelectedIndex=0
        def line_stamp(self):
            return repr([int(c.SelectedIndex) if isinstance(c,F.DropDown) else str(c.Text) for c in self.line_controls])
        def dirty(self):return super().dirty() or json.dumps(self.lines,sort_keys=True,ensure_ascii=False)!=self.initial_lines
        def choose_process(self,s=None,e=None):
            code=get(self.process)
            if code in self.library['processes']:
                master=self.library['processes'][code];self.process_code.Text=code;self.process_title.Text=master['name']
                self.process_unit.SelectedIndex=book.UNITS.index(master['unit']);self.process_unit.Enabled=False;self.process_code.ReadOnly=True
            else:self.process_unit.Enabled=True;self.process_code.ReadOnly=False;self.process_code.Text='';self.process_title.Text=''
        def line_value(self):
            line=dict(code=str(self.process_code.Text).strip(),name=str(self.process_title.Text).strip(),unit=get(self.process_unit),quantity=book.numeric(self.workload.Text,'工序工作量',.000000001),confirmed=get(self.zero))
            if get(self.time_unit)=='MINUTE':
                if line['unit']!='小时':raise ValueError('只有小时制工艺支持按分钟换算')
                line['quantity']/=60
            if get(self.process_mode)=='split':line['pricing_mode']='split'
            for key,c in self.rates.items():line[key]=book.numeric(c.Text,key,optional=True)
            book.process_line(line,self.library);return line
        def refresh_lines(self):
            values=[]
            for line in self.lines:
                try:
                    result=book.process_line(line,self.library)
                    values.append((result['name'],result['quantity'],result['unit'],'缺价：'+','.join(result['missing']) if result['missing'] else '单件覆盖' if result['unregistered'] else '底表 / 覆盖'))
                except Exception as ex:values.append((line.get('name',line.get('code','错误工序')),line.get('quantity',''),line.get('unit',''),'错误：'+str(ex)))
            data(self.route_grid,values)
        def add_line(self,s=None,e=None):
            try:self.lines.append(self.line_value());self.route_changed()
            except Exception as ex:self.message.Text='未添加：'+str(ex)
        def replace_line(self,s=None,e=None):
            try:
                i=int(self.route_grid.SelectedRow)
                if i<0:raise ValueError('先选择工序行')
                self.lines[i]=self.line_value();self.route_changed()
            except Exception as ex:self.message.Text='未替换：'+str(ex)
        def route_changed(self):
            self.refresh_lines();self.route_mask.Checked=True;self.masks['process_state'].Checked=True
            self.inputs['process_state'].SelectedIndex=2 if self.lines else 0;self.line_initial=self.line_stamp()
        def load_line(self,s=None,e=None):
            try:
                if self.line_stamp()!=self.line_initial:raise ValueError('工序输入尚未加入清单，请先加入/替换或清空输入')
                i=int(self.route_grid.SelectedRow)
                if i<0:return
                line=self.lines[i];code=line.get('code','')
                self.process.SelectedIndex=[x[0] for x in self.process.Tag].index(code) if code in self.process_codes else 1
                self.process_code.Text=code;self.process_title.Text=line.get('name','');self.workload.Text=str(line['quantity'])
                self.process_unit.SelectedIndex=book.UNITS.index(line.get('unit','件'));self.time_unit.SelectedIndex=0
                self.process_mode.SelectedIndex=1 if line.get('pricing_mode')=='split' else 0;self.zero.SelectedIndex=1 if line.get('confirmed') else 0
                for key,c in self.rates.items():c.Text='' if line.get(key) is None else str(line[key])
                self.line_initial=self.line_stamp()
            except Exception as ex:self.message.Text='未载入：'+str(ex)
        def remove_line(self,s=None,e=None):
            i=int(self.route_grid.SelectedRow)
            if i>=0:del self.lines[i];self.route_changed()
        def clear_line(self,s=None,e=None):
            self.process.SelectedIndex=0;self.process_code.Text='';self.process_title.Text='';self.workload.Text='1';self.time_unit.SelectedIndex=0;self.process_mode.SelectedIndex=0;self.zero.SelectedIndex=0
            for c in self.rates.values():c.Text=''
            self.line_initial=self.line_stamp()
        def values(self):
            if self.line_stamp()!=self.line_initial:raise ValueError('工序输入尚未加入清单：先点击加入工序或替换所选工序')
            values={}
            for key,c in self.inputs.items():
                if not self.masks[key].Checked:continue
                kind=self.field_types[key]
                values[key]=get(c) if kind=='choice' else core.positive_integer(c.Text,key) if kind=='integer' else book.numeric(c.Text,key,.001 if kind=='positive' else 0,optional=kind=='optional') if kind in ('positive','number','optional') else str(c.Text).strip()
            if self.route_mask.Checked:values['process_json']=json.dumps(self.lines,ensure_ascii=False)
            if not values:raise ValueError('请勾选要应用的字段')
            if values.get('dimension_override'):
                for key in ('length_mm','width_mm','thickness_mm'):values[key]=book.numeric(self.inputs[key].Text,key,.001)
            return values
        def save(self,s=None,e=None):
            try:
                with open(self.owner.library_path,'rb') as handle:disk_stamp=hashlib.sha256(handle.read()).hexdigest()
                if disk_stamp!=self.disk_stamp:raise ValueError('公共底表文件已变化，请取消后重新读取底表再编辑；当前输入仍保留')
                if hashlib.sha256(json.dumps(self.owner.effective_library(),sort_keys=True).encode('utf-8')).hexdigest()!=self.library_stamp:raise ValueError('材料或价格在编辑期间已变化，请取消后刷新BOM再保存；当前输入仍保留')
                values=self.values();changes=[choices.stage(row,values,self.library,book,core) for row in self.rows]
                write_rows(self.owner,self.rows,changes);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class MaterialEditor(Editor):
        def __init__(self,owner,rows):
            super().__init__(owner);self.rows=rows;lib=owner.effective_library();es=lib['catalog']['entities']
            oldcode=rows[0].get('material') if rows else '';old=lib['materials'].get(oldcode,{}).get('catalog_plan',{})
            self.existing=oldcode if old else None;self.code=box(self.existing or '');self.code.ReadOnly=bool(self.existing)
            self.operation=select([('EDIT','修改现有方案（所有引用同步变化）'),('NEW','新建 / 复制方案（关联所选板件）')],'EDIT' if self.existing else 'NEW')
            if not self.existing:self.operation.SelectedIndex=1
            self.mode=select([(k,k) for k in ['加工基材','外购饰面整板','裸板直接用']],old.get('mode','加工基材'))
            self.choices={}
            for key,kind in [('base','boards'),('front','finishes'),('back','finishes'),('press','presses'),('edge','edges')]:
                opts=[('', '无/不适用')]+[(e['id'],e['name']+(' · %gmm'%e['thickness_mm'] if kind=='boards' else '')) for e in es.values() if e['kind']==kind]
                self.choices[key]=select(opts,old.get(key,''))
            if not old and 'boards:'+str(oldcode) in es:self.choices['base'].SelectedIndex=[x[0] for x in self.choices['base'].Tag].index('boards:'+oldcode)
            self.coverage=select([(False,'费用范围待核对'),(True,'已核对：已含饰面/压贴不再重复计入')],False)
            self.bind=select([(True,'保存后关联所选BOM板件'),(False,'仅保存方案，稍后手动关联')],True)
            self.controls=[self.operation,self.code,self.mode,self.coverage,self.bind]+list(self.choices.values());content=panel()
            content.Add(label('在BOM本页下拉组合基材、正背面、压贴与封边。原材料价格保持不变；新增/修改方案会保存到底表并备份。'),True)
            content.Add(form([('方案保存方式',self.operation),('方案唯一名称',self.code),('供料方式',self.mode)]+[(title,self.choices[k]) for k,title in [('base','基材 / 外购整板'),('front','正面饰面'),('back','背面饰面'),('press','压贴工艺'),('edge','封边条规格')]]+[('费用包含范围核对',self.coverage),('关联BOM',self.bind)]),True)
            self.preview=label('');content.Add(owner.actions([('预览组合价',self.calculate)]),True);content.Add(self.preview,True);self.finish(content,self.save,'保存材料方案')
            self.operation.SelectedIndexChanged+=self.operation_changed
        def operation_changed(self,s=None,e=None):
            editing=get(self.operation)=='EDIT'
            self.code.ReadOnly=editing
            self.code.Text=(self.existing or '') if editing else (self.existing+'-新方案' if self.existing else '')
        def candidate(self):
            values={k:get(c) or None for k,c in self.choices.items()}
            if not values['base']:raise ValueError('请选择基材')
            if get(self.operation)=='EDIT' and not self.existing:raise ValueError('没有现有方案，请选择新建方案')
            lib=cat.plan(self.owner.library,str(self.code.Text).strip(),**values,mode=get(self.mode),edit=get(self.operation)=='EDIT')
            m=lib['materials'][str(self.code.Text).strip()]
            if m.get('plan_error'):raise ValueError(m['plan_error'])
            return lib
        def calculate(self,s=None,e=None):
            try:
                m=self.candidate()['materials'][str(self.code.Text).strip()]
                self.preview.Text='内部未税 '+display(m.get('internal_price_per_m2'))+' 元/㎡；外部未税 '+display(m.get('external_price_per_m2'))+' 元/㎡；封边厚 '+display(m.get('edge_thickness_mm'))+' mm'
            except Exception as ex:self.preview.Text='请修正：'+str(ex)
        def save(self,s=None,e=None):
            try:
                if not get(self.coverage):raise ValueError('请下拉确认费用包含范围')
                candidate=self.candidate();code=str(self.code.Text).strip()
                # Model revisions/roles are checked before committing the shared definition.
                if get(self.bind):
                    h['policy'].compatible(self.rows,candidate['materials'][code],candidate['settings'])
                    if any(r['role']!='BOARD' for r in self.rows):raise ValueError('材料方案只能关联板件')
                    for r in self.rows:
                        o=sc.doc.Objects.FindId(Guid(r['object_id']))
                        if o is None or (o.Geometry.DataCRC(0),h['_attribute_revision'](o))!=tuple(r['revision']):raise ValueError('模型已变更，请刷新')
                if not get(self.bind):self.owner.commit_book(candidate)
                if get(self.bind):
                    rows=[next(x for x in self.owner.rows if x['object_id']==r['object_id']) for r in self.rows]
                    write_rows(self.owner,rows,[{'FQS_MATERIAL':code,'FQS_PRICE_REVIEW':'PENDING'} for r in rows],lambda:self.owner.commit_book(candidate))
                self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class PriceEditor(Editor):
        def __init__(self,owner,rows):
            super().__init__(owner);self.rows=rows;self.lib=owner.effective_library();es=self.lib['catalog']['entities'];refs=cat.references(self.lib,rows)
            self.entity=select([(eid,es[eid]['name']+' · '+es[eid].get('unit','')+' · '+eid) for eid in refs if eid in es and es[eid]['kind'] not in ('plans','rules')],next((eid for eid in refs if eid in es and es[eid]['kind'] not in ('plans','rules')),None))
            self.target=select([('internal','内部'),('external','外部')],'internal');self.history=select([])
            self.mode=select([('KEEP','沿用当前选用价'),('HISTORY','选用下方历史报价（仅本产品）'),('NEW','输入本次询价（仅本产品）')],'KEEP')
            self.amount=box('');self.basis=select([('net','未税'),('gross','含税')],'net');self.tax=box('');self.supplier=box('');self.date=box('');self.zero=select([(False,'零价未确认'),(True,'确认确实无需收费')],False)
            self.controls=[self.entity,self.target,self.history,self.mode,self.amount,self.basis,self.tax,self.supplier,self.date,self.zero]
            content=panel();content.Add(label('所选BOM直接和间接引用的物料都列在这里。改价只作用于本产品引用的同一规格，不改公共底表。供应商、日期、单位随报价一起保留。'),True)
            content.Add(form([('物料 / 工艺',self.entity),('内部 / 外部口径',self.target),('价格选择方式',self.mode),('可用历史报价',self.history),('本次询价单价',self.amount),('报价税口径',self.basis),('含税税率（13%填0.13）',self.tax),('供应商/来源',self.supplier),('询价日期 YYYY-MM-DD',self.date),('有意为零的价格',self.zero)]),True)
            self.info=label('');content.Add(self.info,True);self.finish(content,self.save,'保存本产品选用价')
            self.bound_key=owner.project_key();self.bound_stamp=owner.stamp()
            self.loaded_form=None;self.current_entity=-1;self.current_target=-1
            self.entity.SelectedIndexChanged+=self.entity_changed;self.target.SelectedIndexChanged+=self.target_changed;self.busy=False;self.entity_changed();self.initial=self.input_stamp()
        def form_stamp(self):return repr([int(c.SelectedIndex) if isinstance(c,F.DropDown) else str(c.Text) for c in [self.mode,self.history,self.amount,self.basis,self.tax,self.supplier,self.date,self.zero]])
        def entity_changed(self,s=None,e=None):
            if getattr(self,'busy',False) or self.entity.SelectedIndex<0:return
            if self.loaded_form is not None and self.form_stamp()!=self.loaded_form:
                self.busy=True
                try:self.entity.SelectedIndex=self.current_entity
                finally:self.busy=False
                self.message.Text='当前报价有未保存输入；先保存或取消，再切换物料，输入仍保留。';return
            self.busy=True
            try:
                ent=self.lib['catalog']['entities'][get(self.entity)]
                targets=[(k,{'internal':'内部','external':'外部','internal_fee':'内部工艺费','external_fee':'外部工艺费','internal_labor':'内部人工','external_labor':'外部人工'}[k]) for k in (book.RATE_FIELDS if ent['kind']=='processes' and ent.get('pricing_mode')=='split' else ('internal','external'))]
                put(self.target,targets,targets[0][0])
            finally:self.busy=False
            self.current_entity=int(self.entity.SelectedIndex);self.loaded_form=None
            self.target_changed()
        def target_changed(self,s=None,e=None):
            if self.busy or self.entity.SelectedIndex<0:return
            if self.loaded_form is not None and self.form_stamp()!=self.loaded_form:
                self.busy=True
                try:self.target.SelectedIndex=self.current_target
                finally:self.busy=False
                self.message.Text='当前报价有未保存输入；先保存或取消，再切换口径，输入仍保留。';return
            ent=self.lib['catalog']['entities'][get(self.entity)];target=get(self.target);opts=[]
            for qid in reversed(ent['quotes']):
                q=self.lib['catalog']['quotes'][qid]
                if q.get('target')!=target:continue
                try:cat.quote_net(q,ent)
                except ValueError:continue
                opts.append((qid,display(q['amount'])+' 元/'+q['unit']+' · '+('含税' if q['basis']=='gross' else '未税')+' · '+(q.get('supplier') or '未注明来源')+' · '+(q.get('quote_date') or '未注明日期')))
            current=ent.get('selected',{}).get(target);put(self.history,opts,current)
            current_quote=self.lib['catalog']['quotes'].get(current,{})
            if current_quote and current not in dict(opts):
                try:
                    cat.quote_net(current_quote,ent)
                    opts.insert(0,(current,'当前产品覆盖：'+display(current_quote['amount'])+' 元/'+ent['unit']));put(self.history,opts,current)
                except ValueError:pass
            self.info.Text='当前选用 '+(current_quote.get('supplier') or '无来源')+' · '+(current_quote.get('quote_date') or '无日期')+' · '+('工厂' if current_quote.get('factory080') else '参考')+'：'+display(current_quote.get('amount'))+' 元/'+ent['unit']+'；'+('含税' if current_quote.get('basis')=='gross' else '未税' if current_quote.get('basis')=='net' else '税待确认')+'。保存后同一产品中引用这项规格的零件会一起更新。'
            self.amount.Text='';self.tax.Text='';self.supplier.Text='';self.date.Text=''
            self.mode.SelectedIndex=0;self.zero.SelectedIndex=0;self.basis.SelectedIndex=0
            self.current_target=int(self.target.SelectedIndex);self.loaded_form=self.form_stamp()
        def save(self,s=None,e=None):
            try:
                if self.owner.project_key()!=self.bound_key or self.owner.stamp()!=self.bound_stamp:raise ValueError('模型或底表已变更，请取消后重开选价')
                eid=get(self.entity);field=get(self.target);mode=get(self.mode)
                if mode=='KEEP':self.owner.close_inline(self);return
                if mode=='HISTORY':q=copy.deepcopy(self.lib['catalog']['quotes'][get(self.history)])
                else:
                    temp,qid=cat.revise_quote(self.lib,eid,field,dict(factory080=True,amount=self.amount.Text,unit=self.lib['catalog']['entities'][eid]['unit'],basis=get(self.basis),tax=self.tax.Text,supplier=self.supplier.Text,quote_date=self.date.Text,confirmed=get(self.zero)))
                    q=temp['catalog']['quotes'][qid]
                self.message.Text=''
                overrides=self.owner.load_project_overrides();overrides.setdefault(eid,{})[field]=q
                cat.overlay(self.owner.library,overrides)
                key=self.owner.project_key();old=sc.doc.Strings.GetValue(key)
                if old:sc.doc.Strings.SetString(key+'.History.'+datetime.datetime.now().strftime('%Y%m%d%H%M%S%f'),old)
                sc.doc.Strings.SetString(key,json.dumps(overrides,ensure_ascii=False));self.owner.invalidate('BOM选价已保存');self.owner._refresh_preview()
                self.bound_stamp=self.owner.stamp()
                self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class PackingEditor(Editor):
        def __init__(self,owner):
            super().__init__(owner);lib=owner.effective_library();stored=owner.bom_settings();self.mode=select([('AUTO','包装模拟 / 有效缓存；无缓存时粗估'),('MANUAL','使用已核对的手填运输外尺寸')],'MANUAL' if owner.manual_package.Checked else 'AUTO')
            self.batch=box(owner.batch_size.Text);self.shipping=[box(c.Text) for c in owner.shipping_fields];self.pack={}
            for key in ('carton','foam','corner'):
                opts=[(e['code'],e['name']+' · '+e['unit']) for e in lib['catalog']['entities'].values() if e['kind']=='packaging' and e.get('packaging_kind')==key]
                self.pack[key]=select(opts,lib['packaging'].get('selected',{}).get(key))
            self.review=select([(False,'包材与运输方案尚未确认'),(True,'已核对本套数量、包材与运输外尺寸')],stored.get('confirmed',False))
            self.controls=[self.mode,self.batch,self.review]+self.shipping+list(self.pack.values());content=panel()
            content.Add(label('本页设置只保存到当前产品。运输尺寸以整套实物为准；包装模拟始终保留原Group，不会拆开源模型。'),True)
            content.Add(form([('生产套数（区别于单个零件数量）',self.batch),('运输尺寸来源',self.mode)]+[(title,c) for title,c in zip(['运输长 mm','运输宽 mm','运输高 mm'],self.shipping)]+[(title,self.pack[k]) for k,title in [('carton','纸箱规格'),('foam','泡沫规格'),('corner','护角规格')]]+[('方案核对',self.review)]),True)
            self.finish(content,self.save,'保存本产品包材与运输设置')
        def save(self,s=None,e=None):
            try:
                batch=core.positive_integer(self.batch.Text,'生产套数');manual=get(self.mode)=='MANUAL'
                shipping=[book.numeric(c.Text,'运输尺寸',.001 if manual else 0) for c in self.shipping]
                settings=dict(selected={k:get(c) for k,c in self.pack.items()},confirmed=get(self.review),batch=batch,manual=manual,shipping=shipping)
                candidate=copy.deepcopy(self.owner.library);candidate['packaging']['selected']=settings['selected'];cat.apply(candidate)
                key=self.owner.bom_settings_key()
                if not key:raise ValueError('先选择产品')
                sc.doc.Strings.SetString(key,json.dumps(settings,ensure_ascii=False))
                self.owner.batch_size.Text=str(batch);self.owner.manual_package.Checked=manual
                for c,v in zip(self.owner.shipping_fields,shipping):c.Text=str(v)
                self.owner.invalidate('BOM包装设置已更改');self.owner._refresh_preview();self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class PurchaseSpecEditor(Editor):
        def __init__(self,owner,eid):
            super().__init__(owner);self.eid=eid;ent=owner.library['catalog']['entities'][eid]
            self.unit=select([(u,u) for u in book.UNITS],ent['unit']);self.weight=box('' if ent.get('weight_kg') is None else ent['weight_kg'])
            self.review=select([(False,'价格单位 / 用量换算尚未核对'),(True,'已核对：采购单位、对应单价与用量换算一致')],False)
            self.controls=[self.unit,self.weight,self.review];content=panel()
            content.Add(label(ent['name']+'。此处修改公共物料规格；修改单位会使旧报价失效，需在BOM“选价 / 改价”重新输入新单位价格。普通保存不会自动清除单位警告。'),True)
            content.Add(form([('采购计价单位',self.unit),('每采购单位重量 kg（空白待补）',self.weight),('单位复核',self.review)]),True)
            self.finish(content,self.save,'保存采购规格并重新检查')
        def save(self,s=None,e=None):
            try:
                candidate=cat.edit_spec(self.owner.library,self.eid,dict(unit=get(self.unit),weight_kg=self.weight.Text,unit_review_confirmed=get(self.review)))
                self.owner.commit_book(candidate);self.owner.finish_inline_save(self)
            except Exception as ex:self.message.Text='未保存：'+str(ex)

    class QuoteDialog(base):
        def __init__(self,library,library_path):
            self.bom_choices_ready=False;self.loaded_bom_settings_key=None
            super().__init__(library,library_path);self.bom_choices_ready=True
            self.tabs.Pages[1].Text='BOM · 识别与五金'
            self.bom_grid.Columns.Clear()
            for i,(title,width) in enumerate([('编号',190),('识别 / 分类',105),('尺寸 mm',135),('数量',50),('材料 / 采购',200),('尺寸口径',120),('工艺确认',115),('价格依据',125),('几何工艺 / 处理提示',280)]):
                col=F.GridColumn();col.HeaderText=title;col.DataCell=F.TextBoxCell(i);col.Editable=False;col.Width=width;col.Resizable=True;col.Expand=i==8;self.bom_grid.Columns.Add(col)
            self.bom_info.Text='双击零件：本页下拉选择分类、材料、采购件、封边、纹向、工艺、人工和重量；Ctrl/Shift多选，只改勾选字段。上方按钮可在BOM配置方案、改价、选包材。'
            self.filter_rows()
            self.SizeChanged+=lambda s,e:self.fit_bom()
            self.help_output.Text+='\n\n0.7.0：需要确认的离散选项集中到BOM下拉确认页；数值仍直接填写。旧模型的零件对应关系、尺寸口径、工艺和价格依据默认待核对。报价依赖的选择保存到FQS属性；本产品价格/包材设置保存在模型内。'
        def _refresh_preview(self):
            if self.bom_choices_ready:
                key=self.bom_settings_key()
                if key and key!=self.loaded_bom_settings_key:
                    settings=self.bom_settings();self.loaded_bom_settings_key=key
                    self.batch_size.Text=str(settings.get('batch',1));self.manual_package.Checked=settings.get('manual',False)
                    for control,value in zip(self.shipping_fields,settings.get('shipping',[0,0,0])):control.Text=str(value)
            return super()._refresh_preview()
        def _bom_layout(self):
            layout=panel();layout.Add(self.bom_info,True)
            layout.Add(self.actions([('纯板自动核算',self.auto_quote),('几何工艺 / 改价',self.geometry_open),('清除高亮',self.clear110),('结构选材',self.smart_open),('辅料 / 工艺 / 补价',self.open_kit),('配五金 / 改数量',lambda s,e:self.smart_open(hardware=True)),('刷新BOM',self._on_preview),('下拉编辑 / 批量',lambda s,e:self.edit_bom()),('套用成品板',lambda s,e:self.choose_plan(self.selected_rows(),1)),('新建 / 改方案',lambda s,e:self.open_bom_material()),('选价 / 改价',lambda s,e:self.open_bom_price()),('采购单位 / 单重',lambda s,e:self.open_bom_purchase()),('包材 / 运输 / 批量',lambda s,e:self.open_bom_packing()),('修复唯一编号',self._on_name),('排除所选',lambda s,e:self.exclude_rows(self.selected_rows())),('导出BOM',self.export_bom)]),True)
            layout.Add(self.filter,True);layout.Add(self.embedded_list(self.bom_grid,1),True,True);return layout
        def filter_rows(self):
            if not self.bom_choices_ready:return super().filter_rows()
            search=str(self.filter.Text).strip().lower();self.filtered=[r for r in self.rows if not search or search in json.dumps(r,ensure_ascii=False).lower()]
            values=[]
            for r in self.filtered:
                state=choices.state(r,book)
                purchase=r.get('purchase_item');material_label=self.library.get('purchases',{}).get(purchase,{}).get('name',purchase) if purchase else r.get('resolved_material',r['material'])
                values.append((r['part_id'] or '待命名',r.get('function090') or dict(roles).get(r['role'],r['role']),'%g × %g × %g'%(r['length_mm'],r['width_mm'],r['thickness_mm']),r['quantity'],material_label,dict(choices.CHOICES['dimension_basis']).get(state['dimension_basis'],'待确认'),dict(choices.CHOICES['process_state'])[state['process_state']],dict(choices.CHOICES['price_review']).get(state['price_review'],'待核对'),('【'+r['work110']+'】' if r.get('work110') else '')+r.get('geometry110','')+'  '+('；'.join(r['state']) or '通过')))
            data(self.bom_grid,values)
            self.fit_bom()
        def fit_bom(self):
            if not self.bom_choices_ready:return
            editing=1 in self.active_editors;wide=editing and self.ClientSize.Width>=1300
            available=max(300,int(self.ClientSize.Width-64))
            if wide:available=int(available*.40)-10
            compact=editing or self.ClientSize.Width<1300
            for i in (5,6,7):self.bom_grid.Columns[i].Visible=not compact
            for i in (2,3):self.bom_grid.Columns[i].Visible=not wide
            weights=[.25,.18,0,0,.35,0,0,0,.22] if wide else [.19,.11,.17,.045,.24,0,0,0,.245] if compact else [.16,.09,.13,.04,.18,.10,.10,.10,.10]
            for i,w in enumerate(weights):
                if w:self.bom_grid.Columns[i].Width=max(28,int(available*w)-3)
            if editing:
                splitter=self.editor_splitters[1];splitter.Orientation=F.Orientation.Horizontal if wide else F.Orientation.Vertical
                splitter.Panel1MinimumSize=260 if wide else 70;splitter.Panel2MinimumSize=400 if wide else 240
                splitter.RelativePosition=.40 if wide else .20
        def show_inline(self,editor,page,title):
            super().show_inline(editor,page,title)
            if page==1:self.fit_bom()
        def close_inline(self,editor,cancelled=True):
            super().close_inline(editor,cancelled)
            if self.bom_choices_ready:self.fit_bom()
        def edit_bom(self,rows=None,page=1):
            rows=rows if rows is not None else self.selected_rows()
            if not rows:self._set_status('先在BOM选中零件，可Ctrl/Shift多选');return
            if not self.can_open_inline(page):return
            editor=ConfirmEditor(self,rows);self.show_inline(editor,page,'BOM下拉确认 · %d件'%len(rows));return editor
        def open_bom_material(self):
            rows=self.selected_rows()
            if not rows:self._set_status('先在BOM选择要配置材料的板件');return
            if self.can_open_inline(1):
                editor=MaterialEditor(self,rows);self.show_inline(editor,1,'BOM材料方案下拉配置');return editor
        def open_bom_price(self):
            rows=self.selected_rows()
            if not rows:self._set_status('先在BOM选择要核对价格的零件');return
            if self.can_open_inline(1):
                editor=PriceEditor(self,rows);self.show_inline(editor,1,'BOM选价 / 本产品改价');return editor
        def open_bom_packing(self):
            if self.can_open_inline(1):
                editor=PackingEditor(self);self.show_inline(editor,1,'BOM包材 / 运输 / 生产批量');return editor
        def price_for_bom(self,s=None,e=None):return self.open_bom_price()
        def open_bom_purchase(self):
            rows=self.selected_rows()
            if not rows or not rows[0].get('purchase_item'):self._set_status('先在BOM选择已关联采购件的零件');return
            key=rows[0]['purchase_item'];eid=self.library['catalog']['aliases'].get(key) or next((e['id'] for e in self.library['catalog']['entities'].values() if e['kind']=='purchases' and e['code']==key),None)
            if eid and self.can_open_inline(1):
                editor=PurchaseSpecEditor(self,eid);self.show_inline(editor,1,'BOM采购单位 / 单重');return editor
        def bom_settings_key(self):return self.project_key()+'.BOMSettings' if self.project_key() else ''
        def bom_settings(self):
            raw=sc.doc.Strings.GetValue(self.bom_settings_key()) if self.bom_settings_key() else None
            return json.loads(raw) if raw else {}
        def effective_library(self):
            lib=super().effective_library()
            if getattr(self,'_preview_overlay',False):return lib
            settings=self.bom_settings()
            if settings.get('selected'):
                lib=copy.deepcopy(lib);lib['packaging']['selected']=settings['selected'];lib=cat.apply(lib)
            return lib
        def stamp(self):return hashlib.sha256((super().stamp()+json.dumps(self.bom_settings(),sort_keys=True)+str(sc.doc.ModelUnitSystem)).encode('utf-8')).hexdigest()
        def _quote(self,ids,packaging):
            packaging=copy.deepcopy(packaging);settings=self.bom_settings()
            confirmed=settings.get('confirmed',False) and all(h['_object_user_text'](o,'FQS_PACKING_REVIEW','PENDING')=='CONFIRMED' for o in h['_direct_objects'](ids))
            if not confirmed:packaging.setdefault('packing_warnings',[]).append('包装尚未确认：在BOM核对每件包装数量，并在“包材 / 运输 / 批量”下拉确认运输方案')
            return super()._quote(ids,packaging)
        def resolve_issue(self,all_same):
            i=int(self.issue_grid.SelectedRow)
            if 0<=i<len(self.issue_groups):
                issue=self.issue_groups[i][0]
                if issue['kind'] in ('采购单位待复核','物料重量'):
                    row=next((r for r in self.rows if r['object_id']==issue['object_id']),None)
                    if row:
                        key=row.get('purchase_item');eid=self.library['catalog']['aliases'].get(key) or next((e['id'] for e in self.library['catalog']['entities'].values() if e['kind']=='purchases' and e['code']==key),None)
                        if eid and self.can_open_inline(1):
                            editor=PurchaseSpecEditor(self,eid);self.show_inline(editor,1,'BOM采购单位 / 单重');return editor
                if issue['action'] in ('bom','process') or issue['kind'] in ('尺寸口径待确认','工艺待核对','价格待核对','采购用量待核对','包装数量不一致'):
                    selected=[x for x in self.issues if x['kind']==issue['kind']] if all_same else self.issue_groups[i]
                    ids={x['object_id'] for x in selected};return self.edit_bom([r for r in self.rows if r['object_id'] in ids],1)
            return super().resolve_issue(all_same)
        def export_bom(self,s=None,e=None):
            self._refresh_preview();columns=['part_id','geometry110','work110','role','quantity','material','purchase_item','purchase_unit','purchase_usage','length_mm','width_mm','thickness_mm','dimension_basis','geometry_state','finish','edge_rule','edge_override_json','edge_geometry_json','grain','allow_rotate','price_review','unit_review','process_reviewed','special_required','process_json','labor_internal_override','labor_external_override','weight_override','weight_kg','packing_review']
            columns+=['function090','reason090','source090']
            extra=[dict(r,quantity=r['purchase_usage'],purchase_usage=1,function090=r['part_id'],reason090='额外补配，不生成几何',source090=self.ref090[r['purchase_item']]['source']) for r in self.extra090]
            self.write_csv('导出生产BOM及补算明细',[columns]+[[r.get(k,'') for k in columns] for r in self.rows+extra]+[[]]+h['kit100'].export(self.kitrows),'家具BOM与五金.csv')

    h.update(BOMEditor=ConfirmEditor,BOMConfirmEditor=ConfirmEditor,BOMMaterialEditor=MaterialEditor,BOMPriceEditor=PriceEditor,BOMPackingEditor=PackingEditor,BOMPurchaseSpecEditor=PurchaseSpecEditor,BOMChoices=choices,BOMWriteRows=write_rows)
    return QuoteDialog
