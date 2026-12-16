#! python 3
# -*- coding: utf-8 -*-
"""Same-window source ledger, board composition and packaging selection."""
import copy
import datetime
import json
import Eto.Forms as F


def install(h, base):
    book = h['core'].pricebook
    migration = book.migration
    tools = h['PriceUITools']
    label, grid, data, panel, form, combo, checkbox, display = (tools[k] for k in ('label','grid','data','panel','field_form','combo','checkbox','display_value'))
    box = h['_textbox']
    Editor = h['PriceInlineEditor']

    class SourceEditor(Editor):
        def __init__(self, owner, keys):
            super().__init__(owner)
            self.keys = keys
            r = owner.library['source_prices'][keys[0]]
            self.value = box('' if len(keys)>1 or r['value'] is None else r['value'])
            self.tax = box('' if len(keys)>1 or r.get('tax') is None else r['tax'])
            self.unit = box(r['unit'] if len(keys)==1 else '')
            self.note = box('')
            self.confirm = checkbox('已核对本次价格、计价单位和税率；这是工作值，原始证据保留')
            self.controls = [self.value,self.tax,self.unit,self.note,self.confirm]
            content = panel()
            content.Add(label('选中%d条；空白表示保留原工作值。批量统一价格/单位仅限原单位相同；可只批量确认税率。'%len(keys)),True)
            if len(keys)==1:
                content.Add(label(r['source']+'\n原输入/公式：'+str(r['original'])+'\n原缓存：'+str(r['cached'])+'\n'+r.get('note','')),True)
            content.Add(form([('原口径价格（例如元/张；含税与否看税率）',self.value),('税率：未税填0；含13%税填0.13；未知请留空',self.tax),('计价单位',self.unit),('复核来源 / 说明',self.note)]),True)
            content.Add(self.confirm,True)
            content.Add(label('保存会刷新明确关联的核价单价与成品板组合价；不会重新执行Excel整表公式。未确认税率的价格不能自动转未税。'),True)
            self.finish(content,self.save,'保存工作值并更新关联核价')

        def save(self,sender=None,event=None):
            try:
                if not self.confirm.Checked:raise ValueError('请先勾选核对确认')
                candidate=copy.deepcopy(self.owner.library)
                records=[candidate['source_prices'][k] for k in self.keys]
                price=book.numeric(self.value.Text,'原口径价格',optional=True)
                tax=book.numeric(self.tax.Text,'税率',optional=True)
                if tax is not None and tax>=1:raise ValueError('税率须小于1，例如13%填0.13')
                unit=str(self.unit.Text).strip()
                if (price is not None or unit) and len({r['unit'] for r in records})>1:
                    raise ValueError('不同单位禁止统一设价/改单位；可单独批量确认税率')
                for r in records:
                    if price is not None:r['value']=price
                    if tax is not None:r['tax']=tax
                    if unit:r['unit']=migration.unit(unit)
                    r['updated']=datetime.date.today().isoformat()
                    r['review_note']=str(self.note.Text)
                self.owner.commit_book(migration.sync(candidate))
                self.owner.finish_inline_save(self)
            except Exception as error:self.message.Text='未保存：'+str(error)

    class BoardEditor(Editor):
        def __init__(self,owner):
            super().__init__(owner)
            self.keys={k:sorted(owner.library.get('board_components',{}).get(k,{})) for k in ('bases','finishes','presses','edges')}
            self.choices={k:combo(v,v[0] if v else '') for k,v in self.keys.items()}
            # Explicit initial form selections; nothing is committed before Save.
            for k,want in [('bases','12刨花板'),('finishes','暖白WH（无光微麻） · 素色'),('presses','双贴三胺纸厚板热压'),('edges','0.6*16素色')]:
                if want in self.keys[k]:self.choices[k].SelectedIndex=self.keys[k].index(want)
            self.code=box('12刨花板_暖白_双贴_参考')
            self.sides=combo(['单贴','双贴','双贴（背平衡纸）'],'双贴')
            self.density=box('736.7')
            def base_changed(sender=None,event=None):
                k=self.keys['bases'][int(self.choices['bases'].SelectedIndex)]
                mass=owner.library['board_components']['bases'][k].get('density_kg_m3')
                self.density.Text='' if mass is None else str(mass)
            self.choices['bases'].SelectedIndexChanged+=base_changed
            self.ack=checkbox('已确认基材、单双面、压贴方式和封边规格；价格是原表历史参考价')
            self.controls=[self.code,self.sides,self.density,self.ack]+list(self.choices.values())
            self.preview=label('')
            content=panel()
            content.Add(label('成品板每张价=基材+压贴+正面+背面；单贴背面0，双贴同正面，平衡纸按原表3.8元/张。先转未税，再除原板面积；封边另按米核算，不重复计入板价。'),True)
            content.Add(form([('新规格唯一名称（保存后在BOM选择）',self.code),('基材',self.choices['bases']),('正面饰面',self.choices['finishes']),('单双面',self.sides),('压贴费用条目（请按工厂工艺选择，不自动猜测）',self.choices['presses']),('封边规格/花色',self.choices['edges']),('密度 kg/m³（原表未提供的规格须补充）',self.density)]),True)
            content.Add(self.ack,True)
            content.Add(owner.actions([('预览组合价格',self.calculate)]),True)
            content.Add(self.preview,True)
            self.finish(content,self.save,'保存为新成品板规格')

        def candidate(self):
            code=str(self.code.Text).strip()
            if code in self.owner.library['materials']:raise ValueError('规格名称已存在；请输入新的唯一名称，已有价格可在底表修改')
            selected={k:v[int(self.choices[k].SelectedIndex)] for k,v in self.keys.items()}
            return migration.compose(self.owner.library,code,selected['bases'],selected['finishes'],selected['presses'],selected['edges'],['单贴','双贴','双贴（背平衡纸）'][int(self.sides.SelectedIndex)],self.density.Text)

        def calculate(self,sender=None,event=None):
            try:
                m=self.candidate()['materials'][str(self.code.Text).strip()]
                self.preview.Text='内部：未税 %.4f 元/㎡（%.4f 元/张），封边 %.4f 元/米\n外部：未税 %.4f 元/㎡（%.4f 元/张），封边 %.4f 元/米'%(m['internal_price_per_m2'],m['internal_price_per_m2']*2.44*1.22,m['internal_edge_per_m'],m['external_price_per_m2'],m['external_price_per_m2']*2.44*1.22,m['external_edge_per_m'])
            except Exception as error:self.preview.Text='请修正：'+str(error)

        def save(self,sender=None,event=None):
            try:
                if not self.ack.Checked:raise ValueError('请确认所选工艺与工厂实际一致')
                self.owner.commit_book(self.candidate())
                self.owner.finish_inline_save(self)
                self.owner._set_status('成品板规格已保存；在BOM双击板件，将材料关联到新规格。')
            except Exception as error:self.message.Text='未保存：'+str(error)

    class PackEditor(Editor):
        def __init__(self,owner):
            super().__init__(owner)
            catalog=owner.library.get('packaging_catalog',{})
            self.keys={k:[c for c,v in catalog.items() if migration.unit(v['unit'])==u and v.get('kind')==k] for k,u in [('carton','平方米'),('foam','立方米'),('corner','个')]}
            self.choices={}
            for kind,keys in self.keys.items():
                values=[k+' · '+catalog[k]['name'] for k in keys]
                current=owner.library['packaging'].get('selected',{}).get(kind)
                self.choices[kind]=combo(values,values[keys.index(current)] if current in keys else values[0])
            self.ack=checkbox('已核对纸箱、泡沫、护角适用于本产品运输包装')
            self.controls=list(self.choices.values())+[self.ack]
            content=panel()
            content.Add(label('按运输包装选择参考材料，保存同时回填内部/外部价格、纸板克重和泡沫密度。其它包材也已迁入原表全集，可按实际用量作为采购项计费；不要重复加入已按本页计算的纸箱/泡沫/护角。'),True)
            content.Add(form([('纸板（元/平方米）',self.choices['carton']),('泡沫（元/立方米）',self.choices['foam']),('护角（元/个）',self.choices['corner'])]),True)
            content.Add(self.ack,True)
            self.finish(content,self.save,'保存包材规格并更新价格/重量')

        def save(self,sender=None,event=None):
            try:
                if not self.ack.Checked:raise ValueError('请确认包装材料适用性')
                keys={k:v[int(self.choices[k].SelectedIndex)] for k,v in self.keys.items()}
                self.owner.commit_book(migration.select_packaging(self.owner.library,keys['carton'],keys['foam'],keys['corner']))
                self.owner.finish_inline_save(self)
            except Exception as error:self.message.Text='未保存：'+str(error)

    class ApplyEditor(Editor):
        def __init__(self,owner,key):
            super().__init__(owner)
            self.key=key
            r=owner.library['source_prices'][key]
            self.code=box('SRC-'+key.replace('!','-'))
            self.name=box(r['name'])
            self.kind=combo(['采购物料','整项工艺人工','整项工艺费用'],'采购物料')
            self.mass=box('')
            self.ack=checkbox('已核对税率、计价单位及费用内容；内部/外部暂同取此条参考价，后续可分别改价')
            self.controls=[self.code,self.name,self.kind,self.mass,self.ack]
            content=panel()
            content.Add(label(r['source']+'；此操作将本条原口径工作价转未税，建立可直接核算的底表项。原价保留，明确关联的单价会随原表工作价更新。'),True)
            content.Add(form([('新底表唯一编码',self.code),('名称',self.name),('费用类型',self.kind),('每采购单位重量 kg（仅采购项；可稍后补）',self.mass)]),True)
            content.Add(self.ack,True)
            self.finish(content,self.save,'生成可核算底表项')

        def save(self,sender=None,event=None):
            try:
                if not self.ack.Checked:raise ValueError('请先确认价格口径')
                candidate=copy.deepcopy(self.owner.library)
                record=candidate['source_prices'][self.key]
                migration.source_value(candidate,self.key,True)
                unit=migration.unit(record['unit'])
                if unit not in book.UNITS:raise ValueError('计价单位未明确；先在原表全集修改单位')
                code,name=str(self.code.Text).strip(),str(self.name.Text).strip()
                kind=int(self.kind.SelectedIndex)
                scope='purchases' if kind==0 else 'processes'
                if not code or not name or code in candidate[scope]:raise ValueError('编码/名称不能为空，编码必须唯一')
                item=dict(name=name,unit=unit,source=record['source']+' 原表工作价关联',updated=record.get('updated',''),confirmed=True,source_links={})
                if kind==0:
                    item['weight_kg']=book.numeric(self.mass.Text,'采购单位重量',optional=True)
                    fields=['internal','external']
                else:
                    item.update({f:0 for f in book.RATE_FIELDS})
                    fields=['internal_labor','external_labor'] if kind==1 else ['internal_fee','external_fee']
                for field in fields:item['source_links'][field]=dict(id=self.key,untaxed=True)
                candidate[scope][code]=item
                self.owner.commit_book(migration.sync(candidate))
                self.owner.finish_inline_save(self)
                self.owner._set_status('已生成核价底表项：'+code+'；在BOM工序/采购关联中选择。')
            except Exception as error:self.message.Text='未保存：'+str(error)

    class QuoteDialog(base):
        def __init__(self,library,path):
            self.source_ready=False
            self.source_grid=grid([('来源单元格',260),('原项目 / 字段',240),('原单位',90),('原口径工作价',110),('税率',80),('原日期',110),('状态',230)])
            self.source_search=box('')
            self.source_search.PlaceholderText='搜索名称、编码、规格、来源单元格'
            self.source_sheets=['全部工作表']+list(dict.fromkeys(v['sheet'] for v in library.get('source_prices',{}).values() if v.get('role')!='核价选用'))
            self.source_sheet=combo(self.source_sheets,'全部工作表')
            self.source_prices_only=checkbox('只显示价格字段（取消可查全部数值/公式）')
            self.source_prices_only.Checked=True
            self.source_info=label('')
            self.source_filtered=[]
            self.source_page=0
            self.source_all=[]
            super().__init__(library,path)
            content=panel()
            content.Add(label('原表价格全集：保留原始输入、公式、缓存、日期和来源。工作价按原表税口径显示；核价底表已转未税。双击在本页修正，Ctrl/Shift多选可批量改价或确认税率。'),True)
            content.Add(self.actions([('修改选中 / 批量确认税率',self.edit_source),('批量百分比调价',self.source_percent),('生成核价底表项',self.apply_source),('导出全集 CSV',self.export_sources),('成品板组合',lambda s,e:self.open_board_builder()),('核价价格底表',lambda s,e:self.go_book())]),True)
            content.Add(self.source_sheet,True)
            content.Add(self.source_search,True)
            content.Add(self.source_prices_only,True)
            content.Add(self.source_info,True)
            content.Add(self.actions([('上一页',lambda s,e:self.turn_sources(-1)),('下一页',lambda s,e:self.turn_sources(1))]),True)
            self.source_toolbar=content
            outer=panel();outer.Add(content,True);outer.Add(self.embedded_list(self.source_grid,7),True,True)
            self._add_page('原表价格全集',outer)
            self.source_grid.CellDoubleClick+=lambda s,e:self.edit_source()
            self.source_search.TextChanged+=self.refresh_sources
            self.source_sheet.SelectedIndexChanged+=self.refresh_sources
            self.source_prices_only.CheckedChanged+=self.refresh_sources
            self.help_output.Text+='\n\n0.5.0：已迁移原表历史报价。价格底表用于直接核算；原表价格全集用于查原值、公式、供应商和历史版本。未注明税率的记录先确认税率。板件先组合成品板规格再在BOM选择；基材价不含饰面与封边。包材按钮选择实际规格；工艺按原单位填写工作量。历史报价需要按工厂最新报价复核。'
            self.source_ready=True
            self.refresh_sources()

        def refresh_book(self,sender=None,event=None):
            super().refresh_book(sender,event)
            if self.source_ready:self.refresh_sources()

        def show_inline(self,editor,page,title):
            super().show_inline(editor,page,title)
            toolbar=getattr(self,'source_toolbar' if page==7 else 'book_toolbar' if page==5 else '_no_toolbar',None)
            if toolbar is not None:
                toolbar.Visible=False
                self.editor_splitters[page].RelativePosition=.22

        def close_inline(self,editor,cancelled=True):
            page=getattr(editor,'page',None)
            was_active=self.active_editors.get(page) is editor
            super().close_inline(editor,cancelled)
            if was_active:
                toolbar=getattr(self,'source_toolbar' if page==7 else 'book_toolbar' if page==5 else '_no_toolbar',None)
                if toolbar is not None:toolbar.Visible=True

        def refresh_sources(self,sender=None,event=None):
            if not self.source_ready or self._closing:return
            query=str(self.source_search.Text).strip().lower()
            sheet=self.source_sheets[max(0,int(self.source_sheet.SelectedIndex))]
            if sender is not None:self.source_page=0
            self.source_all=[(k,r) for k,r in self.library.get('source_prices',{}).items() if r.get('role')!='核价选用' and (sheet=='全部工作表' or r['sheet']==sheet) and (not self.source_prices_only.Checked or r['role']=='价格') and (not query or query in (k+' '+r['name']+' '+r['source']+' '+str(r['original'])).lower())]
            self.source_page=max(0,min(self.source_page,max(0,(len(self.source_all)-1)//200)))
            self.source_filtered=self.source_all[self.source_page*200:(self.source_page+1)*200]
            data(self.source_grid,[(r['source'],r['name'],r['unit'] or '未注明',display(r['value']),'待确认' if r['tax'] is None else '%g%%'%(r['tax']*100),r['updated'] or '未注明',('缺价/未解析' if r['value'] is None else '原表零值待核对' if r['value']==0 else '历史参考')+' '+r.get('review_note',r.get('note',''))) for k,r in self.source_filtered])
            self.source_info.Text='筛选%d条；第%d/%d页（200行/页）。共18表，历史价按来源保留。'%(len(self.source_all),self.source_page+1,max(1,(len(self.source_all)+199)//200))

        def turn_sources(self,step):
            self.source_page+=step
            self.refresh_sources()

        def open_sources(self):
            self.tabs.SelectedIndex=7
            self.refresh_sources()

        def edit_source(self,sender=None,event=None):
            keys=[self.source_filtered[int(i)][0] for i in self.source_grid.SelectedRows if 0<=int(i)<len(self.source_filtered)]
            if not keys:self._set_status('先选择原表价格行，可Ctrl/Shift多选。');return
            if self.can_open_inline(7):self.show_inline(SourceEditor(self,keys),7,'原页修改原表工作价 / 税率')

        def source_percent(self,sender=None,event=None):
            selected=[self.source_filtered[int(i)] for i in self.source_grid.SelectedRows if 0<=int(i)<len(self.source_filtered)]
            if not selected:self._set_status('先选择需要批量调整的原表价格。');return
            entries=[dict(path=('source_prices',k,'value'),value=r['value'],unit='元/'+r['unit'],title=r['name']) for k,r in selected]
            if self.can_open_inline(7):
                e=h['PriceBookBatchEditor'](self,entries)
                e.mode.SelectedIndex=2
                self.show_inline(e,7,'原页批量调整原表工作价')

        def open_board_builder(self):
            if not self.library.get('board_components'):self._set_status('当前价格库没有原表组件，请使用全量迁移版底表。');return
            if self.can_open_inline(5):self.show_inline(BoardEditor(self),5,'原页组合成品板价格')
            self.tabs.SelectedIndex=5

        def open_pack_selector(self):
            if not self.library.get('packaging_catalog'):self._set_status('当前底表没有原表包材，请使用全量迁移版底表。');return
            if self.can_open_inline(5):self.show_inline(PackEditor(self),5,'原页选择包材规格')
            self.tabs.SelectedIndex=5

        def apply_source(self,sender=None,event=None):
            index=int(self.source_grid.SelectedRow)
            if not 0<=index<len(self.source_filtered):self._set_status('先选择一条明确的原表报价。');return
            if self.can_open_inline(7):self.show_inline(ApplyEditor(self,self.source_filtered[index][0]),7,'原页生成核价底表项')

        def link_book_purchase(self):
            selected=[self.book_filtered[int(i)] for i in self.book_grid.SelectedRows if 0<=int(i)<len(self.book_filtered)]
            codes={r['code'] for r in selected if r['path'][0]=='purchases'}
            rows=self.selected_rows()
            if len(codes)!=1 or not rows:self._set_status('先在BOM选中零件，再在价格底表选择同一采购物料的价格行，点击关联。');return
            if any(r.get('role','BOARD')=='BOARD' for r in rows):self._set_status('采购项只关联非板件；板件请在BOM中选择板材规格。');return
            if self.can_open_inline(6):
                e=h['ProcessRouteEditor'](self,rows)
                e.purchase.Text=next(iter(codes))
                self.show_inline(e,6,'关联采购项：填写用量后保存')
                self.tabs.SelectedIndex=6

        def export_sources(self,sender=None,event=None):
            cols=['来源','项目','单位','原税率','工作税率','原输入/公式','原缓存','工作价','原日期/复核日期','复核说明']
            rows=[cols]+[[r['source'],r['name'],r['unit'],r.get('original_tax'),r['tax'],r['original'],r['cached'],r['value'],r['updated'],r.get('review_note','')] for r in self.library.get('source_prices',{}).values()]
            self.write_csv('导出完整原表价格记录',rows,'Orford原表价格全集.csv')

    h['SourcePriceEditor'],h['BoardCompositionEditor'],h['PackagingSelectionEditor'],h['SourceApplyEditor']=SourceEditor,BoardEditor,PackEditor,ApplyEditor
    return QuoteDialog
