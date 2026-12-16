#! python 3
# -*- coding: utf-8 -*-
"""Same-window price master and editable per-part process routing, Rhino 8."""
import copy
import datetime
import hashlib
import json

import Eto.Forms as F
import Eto.Drawing as D
import scriptcontext as sc
from System import Guid, Array


def install(h, base):
    book, core = h["core"].pricebook, h["core"]
    ui = h["_load_bundled_module"]("WorkbenchTools", "FurnitureQuoteWorkbench.py")
    label, grid, data, panel, scroll, field_form, combo = (getattr(ui, n) for n in ("label", "grid", "data", "panel", "scroll", "field_form", "combo"))
    box = h["_textbox"]

    def field_form(entries):
        # Stacked labels reflow inside the existing scroll pane at 800px.
        # A two-column table otherwise gives long Chinese labels a huge
        # unbreakable minimum width and forces horizontal scrolling.
        layout = F.DynamicLayout()
        layout.Spacing = D.Size(6, 4)
        for title, control in entries:
            layout.Add(label(title), True)
            layout.Add(control, True)
        return layout

    def display_value(value):
        if value is None:
            return "未填"
        try:
            number = float(value)
            formatted = ("%.6f" % number).rstrip('0').rstrip('.')
            return ("%.6g" % number) if formatted == '0' and number != 0 else formatted
        except (ValueError, TypeError):
            return str(value)

    def checkbox(title):
        control = F.CheckBox()
        control.Text = title
        return control

    def file_hash(path):
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()

    class Editor(F.Panel):
        def __init__(self, owner):
            super().__init__()
            self.owner = owner
            self.before_issue_keys = owner.issue_keys()
            self.controls = []
            self.message = label("")

        def input_stamp(self):
            values = []
            for c in self.controls:
                if isinstance(c, F.CheckBox):
                    values.append(bool(c.Checked))
                elif isinstance(c, F.ComboBox):
                    values.append(int(c.SelectedIndex))
                else:
                    values.append(str(c.Text))
            return repr(values)

        def dirty(self):
            return self.initial != self.input_stamp()

        def finish(self, content, callback, title="保存并重新检查"):
            layout = panel()
            layout.Add(scroll(content), True, True)
            layout.Add(self.message, True)
            layout.AddSeparateRow(self.owner._page_button(title, callback), self.owner._page_button("取消 / 收起", lambda s, e: self.owner.close_inline(self)), None)
            self.Content = layout
            # WPF measures a ScrollViewer with unbounded horizontal space.
            # Give its content a viewport-derived width so a long form cannot
            # force horizontal scrolling. Re-evaluate on actual native resize.
            def fit_content(sender=None, event=None):
                width = int(self.Size.Width)
                if width > 240 and content.Width != width - 58:
                    content.Width = width - 58
            self.SizeChanged += fit_content
            self.fit_content = fit_content
            self.initial = self.input_stamp()

    class BatchEditor(Editor):
        def __init__(self, owner, selected):
            super().__init__(owner)
            self.selected = selected
            self.mode = combo(["设为指定值", "乘系数", "增减百分比"], "设为指定值")
            self.value = box("" if len(selected) != 1 or selected[0]["value"] is None else selected[0]["value"])
            self.source = box("")
            self.zero = checkbox("已核对本次零价（仅当确实无需收费时勾选）")
            self.controls = [self.mode, self.value, self.source, self.zero]
            content = panel()
            content.Add(label("修改 %d 行。每行是一个明确的价格/参数；批量操作全部校验后一次保存。" % len(selected)), True)
            content.Add(ui.field_form([("方式", self.mode), ("调整值", self.value), ("来源 / 备注", self.source)]), True)
            content.Add(label("调价百分比填5代表上涨5%；比例参数13%填0.13。"), True)
            content.Add(self.zero, True)
            content.Add(label("不同单位禁止统一设值；缺价禁止按比例调整。保存自动备份，不会修改未选中的底表行。"), True)
            self.finish(content, self.save)

        def save(self, sender=None, event=None):
            try:
                candidate = book.batch_update(self.owner.library, self.selected, ["replace", "multiply", "percent"][int(self.mode.SelectedIndex)], self.value.Text, self.source.Text, bool(self.zero.Checked))
                self.owner.commit_book(candidate)
                self.owner.finish_inline_save(self)
            except Exception as error:
                self.message.Text = "未保存：" + str(error)

    class CatalogEditor(Editor):
        def __init__(self, owner, scope, code=None):
            super().__init__(owner)
            self.scope = scope
            self.existing_code = code
            self.code, self.name, self.source = box(""), box(""), box("")
            self.unit = combo(book.UNITS, "件")
            self.confirmed = checkbox("已核对所有填写价格（含有意为0）；空白仍表示缺价")
            self.independent = checkbox("独立核算采购部件（仅加独立管理费，不重复加主体利润）")
            names = list(zip(book.RATE_FIELDS, book.RATE_TITLES)) if scope == "processes" else [("internal", "内部采购价 元/采购单位"), ("external", "外部采购价 元/采购单位"), ("weight_kg", "每采购单位重量 kg")]
            self.rates = {key: box("") for key, title in names}
            if code:
                item = owner.library[scope][code]
                self.code.Text, self.code.Enabled = code, False
                self.name.Text, self.source.Text = item.get("name", code), item.get("source", "")
                self.unit.SelectedIndex = book.UNITS.index(item.get("unit", "件")) if item.get("unit", "件") in book.UNITS else 0
                self.confirmed.Checked, self.independent.Checked = bool(item.get("confirmed", False)), bool(item.get("independent", False))
                for key, control in self.rates.items():
                    control.Text = "" if item.get(key) is None else str(item[key])
            self.controls = [self.code, self.name, self.unit, self.source, self.confirmed, self.independent] + list(self.rates.values())
            content = panel()
            content.Add(label("维护物料/工艺定义。已有编码固定不改；改变工艺单位后，已关联零件必须重新核对工作量。" if code else "新增独立底表项目。已有编码不会被覆盖；维护已有价格请在底表选择对应行。"), True)
            content.Add(field_form([("唯一编码", self.code), ("名称", self.name), ("单位", self.unit)] + [(title, self.rates[key]) for key, title in names] + [("询价来源", self.source)]), True)
            content.Add(self.confirmed, True)
            if scope == "purchases":
                content.Add(self.independent, True)
                content.Add(label("零件物料费=每件采购用量×BOM数量×采购单位价格。单位和重量必须一致：按千克采购时每采购单位重量填1；按吨采购填1000。"), True)
            self.finish(content, self.save, "新增到底表并检查")

        def save(self, sender=None, event=None):
            try:
                code, name = str(self.code.Text).strip(), str(self.name.Text).strip()
                if not code or not name:
                    raise book.PriceBookError("编码和名称不能为空")
                if code in self.owner.library.get(self.scope, {}) and code != self.existing_code:
                    raise book.PriceBookError("编码已存在，请在底表修改对应价格，不要重复新增")
                item = dict(name=name, unit=book.UNITS[int(self.unit.SelectedIndex)], confirmed=bool(self.confirmed.Checked), independent=bool(self.independent.Checked), source=str(self.source.Text), updated=datetime.date.today().isoformat())
                for key, control in self.rates.items():
                    item[key] = book.numeric(control.Text, key, optional=True)
                candidate = copy.deepcopy(self.owner.library)
                previous = candidate.setdefault(self.scope, {}).get(code, {})
                candidate[self.scope][code] = dict(previous, **item)
                if self.existing_code:
                    candidate[self.scope][code]['review_required'] = not bool(self.confirmed.Checked)
                    for key in self.rates:
                        if item.get(key) != previous.get(key) or item.get('unit') != previous.get('unit'):
                            candidate.get("price_reviews", {}).pop(json.dumps((self.scope, code, key), ensure_ascii=False), None)
                            book.migration.detach(candidate, (self.scope, code, key))
                self.owner.commit_book(candidate)
                self.owner.finish_inline_save(self)
            except Exception as error:
                self.message.Text = "未保存：" + str(error)

    class RouteEditor(Editor):
        def __init__(self, owner, rows):
            super().__init__(owner)
            self.rows = rows
            self.broken_record = False
            try:
                self.lines = book.routes(rows[0])
            except book.PriceBookError:
                self.lines = []
                self.broken_record = True
            self.required = checkbox("该零件必须计算特殊工艺（未配工序会重点提示）")
            self.required.Checked = book.process_required(rows[0])
            self.reviewed = checkbox("已人工检查工艺；未添加工序表示确认没有额外特殊工艺")
            self.reviewed.Checked = book._flag(rows[0].get("process_reviewed", False))
            self.purchase = box(rows[0].get("purchase_item", ""))
            self.usage = box(rows[0].get("purchase_usage") or "1")
            self.li = box(rows[0].get("labor_internal_override", ""))
            self.le = box(rows[0].get("labor_external_override", ""))
            self.batch_confirm = checkbox("确认用当前完整工序清单及上述字段替换所有选中部件（批量专用）")
            self.codes = sorted(owner.library.get("processes", {}))
            self.choice = combo(["选择底表工艺"] + [c + " · " + owner.library["processes"][c]["name"] for c in self.codes], "选择底表工艺")
            self.code, self.title, self.quantity = box(""), box(""), box("1")
            self.unit = combo(book.UNITS, "件")
            self.overrides = {key: box("") for key in book.RATE_FIELDS}
            self.confirmed = checkbox("本条单件覆盖价格已核对（含有意为0）")
            self.note = box("")
            self.minutes = checkbox('工作量按分钟输入（仅小时制工艺；加入清单时自动除60）')
            self.split_override = checkbox('本零件改按分项工艺费与人工报价（整项工序需明确填写四项覆盖价）')
            self.route_grid = grid([("工艺", 140), ("每件工作量", 95), ("单位", 75), ("状态 / 金额来源", 320)])
            self.controls = [self.required, self.reviewed, self.purchase, self.usage, self.li, self.le, self.batch_confirm,
                             self.choice, self.code, self.title, self.quantity, self.unit, self.confirmed, self.note,self.minutes,self.split_override] + list(self.overrides.values())
            self.choice.SelectedIndexChanged += self.choose
            content = panel()
            content.Add(label("编辑 %d 个部件：%s。工艺清单按单件填写，保存后再乘BOM数量；不会重复乘批量。" % (len(rows), rows[0]["part_id"])), True)
            content.Add(field_form([("关联采购件编码（仅非板件，空白不关联）", self.purchase), ("每件采购用量（单位同底表；例如每根用2.5千克填2.5）", self.usage), ("常规人工内部 元/件（空白用默认；0为明确覆盖）", self.li), ("常规人工外部 元/件（空白用默认）", self.le)]), True)
            content.Add(label("关联采购件后，底表采购价取代该非板件原手填附加/独立费用，旧属性保留但不重复计费；额外工艺请在下方另加工序。"), True)
            content.Add(self.required, True)
            content.Add(self.reviewed, True)
            if len(rows) > 1:
                content.Add(self.batch_confirm, True)
            self.route_grid.Height = 130
            content.Add(self.route_grid, True)
            content.Add(owner.actions([("载入选中工序", self.load_line), ("删除选中工序", self.remove_line)]), True)
            content.Add(field_form([("从底表选择工艺", self.choice), ("工艺唯一编码（表中没有可自行填写）", self.code), ("工艺名称", self.title), ("每件工作量（小时制填小时；10分钟填0.166667）", self.quantity), ("计价单位（须与对应底表一致）", self.unit)] + [(title + " 元/上述单位（空白引用底表）", self.overrides[key]) for key, title in zip(book.RATE_FIELDS, book.RATE_TITLES)] + [("备注 / 报价来源", self.note)]), True)
            content.Add(self.confirmed, True)
            content.Add(self.minutes,True)
            content.Add(self.split_override,True)
            content.Add(owner.actions([("添加到工序清单", self.add_line), ("替换选中工序", self.replace_line), ("清空输入 / 新工序", self.clear_line)]), True)
            content.Add(label("底表没有的工艺：填写唯一编码和四项独立价格，勾选确认，可只用于本零件；留空的价格将重点标为缺价。常规人工与特殊人工分别收费，请勿把同一工序同时计入两者。"), True)
            self.refresh_lines()
            self.finish(content, self.save)
            if self.broken_record:
                self.message.Text = "原工艺记录损坏：请重新添加工序并勾选人工检查后保存，原记录在保存前保留。"
            self.initial_lines = json.dumps(self.lines, ensure_ascii=False, sort_keys=True)
            self.line_form_initial = self.line_form_stamp()

        def line_form_stamp(self):
            return repr([self.code.Text, self.title.Text, self.quantity.Text, int(self.unit.SelectedIndex), bool(self.confirmed.Checked), self.note.Text,bool(self.minutes.Checked),bool(self.split_override.Checked)] + [self.overrides[k].Text for k in book.RATE_FIELDS])

        def dirty(self):
            return super().dirty() or json.dumps(self.lines, ensure_ascii=False, sort_keys=True) != self.initial_lines

        def choose(self, sender=None, event=None):
            index = int(self.choice.SelectedIndex) - 1
            if index < 0:
                return
            code = self.codes[index]
            master = self.owner.library["processes"][code]
            self.code.Text, self.title.Text = code, master["name"]
            self.unit.SelectedIndex = book.UNITS.index(master["unit"])

        def line_values(self):
            line = dict(code=str(self.code.Text).strip(), name=str(self.title.Text).strip(),
                        quantity=book.numeric(self.quantity.Text, "工艺工作量", .000000001),
                        unit=book.UNITS[int(self.unit.SelectedIndex)], confirmed=bool(self.confirmed.Checked), note=str(self.note.Text))
            for key in book.RATE_FIELDS:
                line[key] = book.numeric(self.overrides[key].Text, key, optional=True)
            if self.minutes.Checked:
                if line['unit']!='小时':raise book.PriceBookError('按分钟输入只适用于小时制工艺')
                line['quantity']/=60
            if self.split_override.Checked:line['pricing_mode']='split'
            book.process_line(line, self.owner.library)
            return line

        def refresh_lines(self):
            values = []
            for line in self.lines:
                try:
                    resolved = book.process_line(line, self.owner.library)
                    state = "【缺价】" + "、".join(resolved["missing"]) if resolved["missing"] else ("独立工艺（未入底表，已单独定价）" if resolved["unregistered"] else "底表 / 单件覆盖")
                    values.append((resolved["name"], resolved["quantity"], resolved["unit"], state))
                except book.PriceBookError as error:
                    values.append((line.get("name", line.get("code", "未命名")), line.get("quantity", ""), line.get("unit", ""), "【记录错误】" + str(error)))
            data(self.route_grid, values)

        def add_line(self, sender=None, event=None):
            try:
                self.lines.append(self.line_values())
                self.refresh_lines()
                self.line_form_initial = self.line_form_stamp()
                self.message.Text = "工序已加入待保存清单；点击底部保存后写入模型属性。"
            except Exception as error:
                self.message.Text = "未添加：" + str(error)

        def replace_line(self, sender=None, event=None):
            try:
                index = int(self.route_grid.SelectedRow)
                if not 0 <= index < len(self.lines):
                    raise book.PriceBookError("请先选择要替换的工序")
                self.lines[index] = self.line_values()
                self.refresh_lines()
                self.line_form_initial = self.line_form_stamp()
            except Exception as error:
                self.message.Text = "未替换：" + str(error)

        def load_line(self, sender=None, event=None):
            if self.line_form_stamp() != self.line_form_initial:
                self.message.Text = "当前工序有未加入清单的输入，请先添加/替换，或点击清空输入后再载入。"
                return
            index = int(self.route_grid.SelectedRow)
            if not 0 <= index < len(self.lines):
                return
            line = self.lines[index]
            self.code.Text, self.title.Text, self.quantity.Text = line.get("code", ""), line.get("name", ""), str(line.get("quantity", ""))
            self.unit.SelectedIndex = book.UNITS.index(line.get("unit", "件")) if line.get("unit", "件") in book.UNITS else 0
            self.confirmed.Checked = bool(line.get("confirmed", False))
            self.note.Text = line.get("note", "")
            self.minutes.Checked=False;self.split_override.Checked=line.get('pricing_mode')=='split'
            for key, control in self.overrides.items():
                control.Text = "" if line.get(key) is None else str(line[key])
            self.line_form_initial = self.line_form_stamp()

        def clear_line(self, sender=None, event=None):
            self.choice.SelectedIndex = 0
            self.code.Text, self.title.Text, self.quantity.Text, self.note.Text = "", "", "1", ""
            self.unit.SelectedIndex, self.confirmed.Checked = 0, False
            self.minutes.Checked=False;self.split_override.Checked=False
            for control in self.overrides.values():
                control.Text = ""
            self.line_form_initial = self.line_form_stamp()

        def remove_line(self, sender=None, event=None):
            index = int(self.route_grid.SelectedRow)
            if 0 <= index < len(self.lines):
                del self.lines[index]
                self.refresh_lines()

        def save(self, sender=None, event=None):
            try:
                if self.broken_record and not self.reviewed.Checked:
                    raise book.PriceBookError("请先重新检查工艺并勾选人工检查，确认覆盖损坏记录")
                if self.line_form_stamp() != self.line_form_initial:
                    raise book.PriceBookError("工序输入尚未加入清单：请先点“添加到工序清单”或“替换选中工序”")
                if len(self.rows) > 1 and not self.batch_confirm.Checked:
                    raise book.PriceBookError("批量修改会替换现有工序，请勾选批量确认")
                for control in (self.li, self.le):
                    book.numeric(control.Text, "常规人工", optional=True)
                book.numeric(self.usage.Text, "采购用量", .000000001)
                values = {"FQS110_MANUAL":"1", "FQS_PROCESSES": json.dumps(self.lines, ensure_ascii=False),
                          "FQS_SPECIAL_REQUIRED": str(bool(self.required.Checked)), "FQS_PROCESS_REVIEWED": str(bool(self.reviewed.Checked)),
                          "FQS_PURCHASE_ITEM": str(self.purchase.Text).strip(), "FQS_PURCHASE_USAGE": str(self.usage.Text).strip(), "FQS_LABOR_INTERNAL": str(self.li.Text).strip(), "FQS_LABOR_EXTERNAL": str(self.le.Text).strip()}
                snapshots = []
                for row in self.rows:
                    obj = sc.doc.Objects.FindId(Guid(row["object_id"]))
                    if obj is None or (obj.Geometry.DataCRC(0), h["_attribute_revision"](obj)) != tuple(row["revision"]):
                        raise book.PriceBookError("编辑期间对象发生变化，请取消并刷新后再试")
                    newrow = dict(row, process_json=values["FQS_PROCESSES"], special_required=values["FQS_SPECIAL_REQUIRED"], process_reviewed=values["FQS_PROCESS_REVIEWED"], purchase_item=values["FQS_PURCHASE_ITEM"], purchase_usage=values["FQS_PURCHASE_USAGE"], labor_internal_override=values["FQS_LABOR_INTERNAL"], labor_external_override=values["FQS_LABOR_EXTERNAL"])
                    evaluation = book.evaluate([newrow], self.owner.library)
                    if any(i["blocking"] for i in evaluation["issues"]):
                        raise book.PriceBookError("；".join(i["message"] for i in evaluation["issues"] if i["blocking"]))
                    attrs = obj.Attributes.Duplicate()
                    for key, value in values.items():
                        attrs.SetUserString(key, value)
                    snapshots.append((obj, obj.Attributes.Duplicate(), attrs))
                changed = []
                undo = sc.doc.BeginUndoRecord("家具核价：特殊工艺及人工")
                try:
                    for obj, old, attrs in snapshots:
                        if not sc.doc.Objects.ModifyAttributes(obj, attrs, True):
                            raise book.PriceBookError("属性写入失败，已恢复本次更改")
                        changed.append((obj, old))
                except Exception:
                    for obj, old in reversed(changed):
                        sc.doc.Objects.ModifyAttributes(obj, old, True)
                    raise
                finally:
                    sc.doc.EndUndoRecord(undo)
                self.owner.invalidate("工艺/人工已更改，请重新核算")
                self.owner._refresh_preview()
                self.owner.finish_inline_save(self)
            except Exception as error:
                self.message.Text = "未保存：" + str(error)

    class QuoteDialog(base):
        def __init__(self, library, library_path):
            self.book_ready = False
            self.book_filtered = []
            self.book_page = 0
            self.book_grid = grid([("类别", 100), ("物料 / 工艺名称", 170), ("价格字段", 155), ("单位", 100), ("当前值", 85), ("使用部件数", 85), ("更新日期", 110), ("状态 / 来源", 230)])
            self.book_search = box("")
            self.book_search.PlaceholderText = "搜索物料、工艺、字段、来源"
            self.book_category = combo(["全部", "板材", "封边", "五金/采购件", "包材", "常规人工", "特殊工艺费用", "特殊工艺人工", "报价参数"], "全部")
            self.book_missing = checkbox("只显示缺价 / 需要更新")
            self.book_used = checkbox("只显示本产品用到的项目")
            self.book_info = label("")
            self.process_grid = grid([("部件唯一编号", 180), ("分类 / 采购件", 145), ("工艺与人工状态", 420)])
            super().__init__(core.normalize_library(library), library_path)
            self.Content.BackgroundColor = D.Colors.White
            self.library_disk_hash = file_hash(library_path)
            self._add_page("价格底表", self.book_layout())
            self._add_page("特殊工艺 / 人工", self.process_layout())
            self.bom_info.Text += " 特殊工艺和独立人工请使用“特殊工艺 / 人工”页。"
            self.help_output.Text += "\n\n0.4.0：价格底表集中管理所有物料、工艺、人工及报价参数。多选行可设值、乘系数或增减百分比。特殊工艺/人工页支持逐件或批量分配工序；空白引用底表，0是独立零价，须确认。每条费用=工作量×单价×BOM数量；工艺费、工艺人工分开。主体未税价=主体成本/(1-管理费-利润)，独立采购部件另加独立管理费，最后加销售税。所有单价未税。历史模板价格不自动当作市场价。"
            self.book_search.TextChanged += self.refresh_book
            self.book_category.SelectedIndexChanged += self.refresh_book
            self.book_missing.CheckedChanged += self.refresh_book
            self.book_used.CheckedChanged += self.refresh_book
            self.book_grid.CellDoubleClick += self._book_double_click
            self.process_grid.CellDoubleClick += self._process_double_click
            self.process_cost_grid = grid([("部件 / 工艺", 230), ("每件工作量 × 件数", 135), ("内部工艺费", 110), ("内部人工", 110), ("外部工艺费", 110), ("外部人工", 110), ("来源 / 缺价", 260)])
            page = F.TabPage()
            page.Text, page.Content = "工艺费用明细", self.process_cost_grid
            self.result_tabs.Pages.Add(page)
            self.book_ready = True
            self.refresh_book()
            self.refresh_process()

        def book_layout(self):
            content = panel()
            content.Add(label("独立价格底表：全部为未税人民币。双击或选中后点修改；Ctrl/Shift多选批量调价。空白/零价未确认会标【待更新】。"), True)
            content.Add(self.actions([("修改选中 / 批量调价", self.edit_book), ("修改物料/工艺定义", self.edit_catalog), ("新增五金/采购件", lambda s, e: self.add_catalog("purchases")), ("新增特殊工艺", lambda s, e: self.add_catalog("processes")), ("新增/修改板材规格", lambda s, e: self.legacy_material()), ("组合成品板价", lambda s,e:self.open_board_builder()), ("选择核价包材", lambda s,e:self.open_pack_selector()), ("原表价格全集", lambda s,e:self.open_sources()), ("重新读取底表", self.reload_book), ("导出底表 CSV", self.export_book)]), True)
            filters = F.TableLayout()
            filters.Spacing = D.Size(8, 4)
            self.book_category.Width = 160
            filters.Rows.Add(F.TableRow(Array[F.TableCell]([F.TableCell(label("类别"), False), F.TableCell(self.book_category, False), F.TableCell(label("搜索"), False), F.TableCell(self.book_search, True)])))
            content.Add(filters, True)
            content.Add(self.actions([('将所选采购项关联BOM',lambda s,e:self.link_book_purchase())]),True)
            content.AddSeparateRow(self.book_missing, self.book_used, None)
            content.Add(self.book_info, True)
            content.Add(self.actions([('上一页',lambda s,e:self.turn_book(-1)),('下一页',lambda s,e:self.turn_book(1))]),True)
            self.book_toolbar = content
            outer = panel()
            outer.Add(content, True)
            outer.Add(self.embedded_list(self.book_grid, 5), True, True)
            return outer

        def process_layout(self):
            content = panel()
            content.Add(label("重点处理特殊工艺缺价、未入底表的零件及独立人工。常规人工可按零件覆盖；特殊人工=工序工作量×对应人工单价。不同费用不混填。"), True)
            content.Add(self.actions([("编辑选中 / 批量工序与人工", self.edit_process), ("刷新部件", lambda s, e: self._refresh_preview()), ("查看工艺底价", lambda s, e: self.go_book("特殊工艺费用")), ("查看人工底价", lambda s, e: self.go_book("特殊工艺人工"))]), True)
            content.Add(self.embedded_list(self.process_grid, 6), True, True)
            return content

        def _bom_layout(self):
            content = panel()
            content.Add(self.bom_info, True)
            content.Add(self.actions([("刷新BOM", self._on_preview), ("编辑BOM / 批量", lambda s, e: self.edit_bom()), ("工序 / 人工 / 采购关联", lambda s, e: self.edit_process(rows=self.selected_rows())), ("价格底表", lambda s, e: self.go_book()), ("排除所选（不删模型）", lambda s, e: self.exclude_rows(self.selected_rows())), ("修复唯一编号", self._on_name), ("导出BOM CSV", self.export_bom)]), True)
            content.Add(self.filter, True)
            content.Add(self.embedded_list(self.bom_grid, 1), True, True)
            return content

        def _refresh_preview(self):
            super()._refresh_preview()
            try:
                evaluation = book.evaluate(self.rows, self.library)
                # A linked, complete purchase record replaces the old manual-cost
                # confirmation requirement, but does not hide price/weight gaps.
                for row in self.rows:
                    if row.get("purchase_item") and row["role"] != "BOARD":
                        own = book.evaluate([row], self.library)
                        if not any(i["kind"] in ("物料缺价", "物料关联错误") for i in own["issues"]):
                            self.issues = [i for i in self.issues if not (i["kind"] == "非板件费用" and i["object_id"] == row["object_id"])]
                            row["state"] = [m for m in row["state"] if m != "请填写每件费用与重量，勾选已核对"]
                for item in evaluation["issues"]:
                    self.add_issue(item["kind"], item["message"], item.get('action','process'), item["object_id"], item["blocking"],item.get('material',''))
                    for row in self.rows:
                        if row["object_id"] == item["object_id"]:
                            row["state"].append(item["message"])
                self.filter_rows()
                self.display_issues()
                self.selection_label.Text = "本次产品：%d 个捕捉对象 · %d 个有效部件 · %d 项待处理" % (len(self.selection_ids), len(self.rows), len(self.issues))
            except Exception as error:
                self.add_issue("工艺记录错误", str(error), "process", "", True)
                self.display_issues()
            if self.book_ready:
                self.refresh_book()
                self.refresh_process()

        def refresh_book(self, sender=None, event=None):
            if not self.book_ready or self._closing:
                return
            search = str(self.book_search.Text).strip().lower()
            category = ["全部", "板材", "封边", "五金/采购件", "包材", "常规人工", "特殊工艺费用", "特殊工艺人工", "报价参数"][max(0, int(self.book_category.SelectedIndex))]
            entries = book.entries(self.library, self.rows)
            if sender is not None:self.book_page=0
            self.book_all = [r for r in entries if (category == "全部" or r["category"] == category) and (not self.book_missing.Checked or r["needs_update"]) and (not self.book_used.Checked or r["used"] > 0 or len(r["path"]) == 2) and (not search or search in repr(r).lower())]
            self.book_page=max(0,min(self.book_page,max(0,(len(self.book_all)-1)//200)))
            self.book_filtered=self.book_all[self.book_page*200:(self.book_page+1)*200]
            data(self.book_grid, [(r["category"], (r["code"] + " · " if r["code"] else "") + r["name"], r["title"], r["unit"], display_value(r["value"]), r["used"], r["updated"] or "未记录", ("【缺价】" if r["missing"] else "【需复核】" + r["review_reason"] if r["needs_update"] else "已填") + " " + r["source"]) for r in self.book_filtered])
            self.book_info.Text = "筛选 %d / %d 行；第%d/%d页（200行/页）。全库缺价%d行；历史价格请复核。" % (len(self.book_all),len(entries),self.book_page+1,max(1,(len(self.book_all)+199)//200),sum(r['missing'] for r in entries))

        def turn_book(self,step):
            self.book_page+=step
            self.refresh_book()

        def refresh_process(self):
            self.process_rows = list(self.rows)
            values = []
            for row in self.process_rows:
                try:
                    result = book.evaluate([row], self.library)
                    lines = book.routes(row)
                    states = [i["message"] for i in result["issues"]]
                    if not states:
                        states = ["%d道工序" % len(lines), "内部常规人工 " + (str(row.get("labor_internal_override")) if str(row.get("labor_internal_override", "")).strip() else "默认"), "外部常规人工 " + (str(row.get("labor_external_override")) if str(row.get("labor_external_override", "")).strip() else "默认")]
                    if any(line["unregistered"] for line in result["details"]):
                        states.append("【未入底表】已使用零件独立价格")
                except Exception as error:
                    states = ["【记录错误】" + str(error)]
                values.append((row["part_id"] or "待命名", row["role"] + " / " + row.get("purchase_item", ""), "；".join(states)))
            data(self.process_grid, values)

        def go_book(self, category="全部"):
            values = ["全部", "板材", "封边", "五金/采购件", "包材", "常规人工", "特殊工艺费用", "特殊工艺人工", "报价参数"]
            self.book_category.SelectedIndex = values.index(category)
            self.tabs.SelectedIndex = 5
            self.refresh_book()

        def _on_prices(self, sender, event):
            self.go_book()

        def show_inline(self, editor, page, title):
            super().show_inline(editor, page, title)
            if isinstance(editor, (RouteEditor, BatchEditor)):
                self.editor_splitters[page].RelativePosition = .25

        def _book_double_click(self, sender, event):
            if self._closing or self.IsDisposed:
                return
            try:
                self.edit_book()
            except Exception as error:
                self._show_error(error)

        def _process_double_click(self, sender, event):
            if self._closing or self.IsDisposed:
                return
            try:
                self.edit_process()
            except Exception as error:
                self._show_error(error)

        def edit_book(self, sender=None, event=None):
            selected = [self.book_filtered[int(i)] for i in self.book_grid.SelectedRows if 0 <= int(i) < len(self.book_filtered)]
            if not selected:
                self._set_status("先选底表价格行，Ctrl/Shift可多选。")
                return
            if self.can_open_inline(5):
                self.show_inline(BatchEditor(self, selected), 5, "价格底表 · 原页单项 / 批量修改")

        def add_catalog(self, scope):
            if self.can_open_inline(5):
                self.show_inline(CatalogEditor(self, scope), 5, "新增工艺" if scope == "processes" else "新增采购件")

        def edit_catalog(self, sender=None, event=None):
            selected = [self.book_filtered[int(i)] for i in self.book_grid.SelectedRows if 0 <= int(i) < len(self.book_filtered)]
            keys = {(r["path"][0], r["code"]) for r in selected}
            if len(keys) != 1 or next(iter(keys))[0] not in ("processes", "purchases"):
                self._set_status("请选择同一个工艺或采购件的底表行；板材定义用新增/修改板材规格。")
                return
            scope, code = next(iter(keys))
            if self.can_open_inline(5):
                self.show_inline(CatalogEditor(self, scope, code), 5, "修改定义：" + code)

        def legacy_material(self):
            super().open_prices(page=1)

        def edit_process(self, sender=None, event=None, rows=None):
            if rows is None:
                rows = [self.process_rows[int(i)] for i in self.process_grid.SelectedRows if 0 <= int(i) < len(self.process_rows)]
            if not rows:
                self._set_status("先选需要修改工艺/人工的部件，可Ctrl/Shift多选。")
                return
            if self.can_open_inline(6):
                self.show_inline(RouteEditor(self, rows), 6, "零件特殊工艺 / 常规人工（只改属性，不改几何或组合）")

        def resolve_issue(self, all_same):
            index = int(self.issue_grid.SelectedRow)
            if 0 <= index < len(self.issue_groups) and self.issue_groups[index][0]["action"] == "process":
                selected = self.issue_groups[index]
                if all_same:
                    selected = [i for i in self.issues if i["action"] == "process" and i["kind"] == selected[0]["kind"]]
                ids = {i["object_id"] for i in selected}
                rows = [r for r in self.rows if r["object_id"] in ids]
                if rows:
                    if self.can_open_inline(3):
                        self.show_inline(RouteEditor(self, rows), 3, "本页修复特殊工艺 / 人工")
                else:
                    self.tabs.SelectedIndex = 6
                return
            super().resolve_issue(all_same)

        def edit_cost(self, sender, event):
            index = int(self.cost_grid.SelectedRow)
            if self.last_result and 0 <= index < len(self.last_result["breakdown"]):
                action = self.last_result["breakdown"][index]["action"]
                name=self.last_result['breakdown'][index]['name']
                if action=='rates':
                    self.open_spec('rules:'+('labor' if '人工' in name else 'package' if name=='包装材料' else 'factory'))
                    return
                if action=='prices':
                    self.go_book('封边' if name=='封边' else '板材')
                    return
                if action == "book":
                    self.go_book("五金/采购件")
                    return
                if action == "process":
                    self.tabs.SelectedIndex = 6
                    return
            super().edit_cost(sender, event)

        def commit_book(self, candidate):
            book.validate_library(candidate)
            if file_hash(self.library_path) != self.library_disk_hash:
                raise book.PriceBookError("底表文件已被外部修改，本次未写入；取消后点重新读取底表再编辑")
            h["_save_library"](candidate, self.library_path)
            self.library.clear()
            self.library.update(candidate)
            self.library_disk_hash = file_hash(self.library_path)
            self.invalidate("价格底表已更新，旧报价失效")
            self._refresh_preview()

        def prices_saved(self, editor, close=True):
            self.library_disk_hash = file_hash(self.library_path)
            super().prices_saved(editor, close)
            self.refresh_book()

        def reload_book(self, sender=None, event=None):
            self._check_editor_drafts()
            with open(self.library_path, encoding="utf-8") as handle:
                candidate = core.normalize_library(json.load(handle))
            book.validate_library(candidate)
            self.library.clear()
            self.library.update(candidate)
            self.library_disk_hash = file_hash(self.library_path)
            self.invalidate("已重新读取底表，请重新核算")
            self._refresh_preview()

        def preflight(self):
            super().preflight()
            self.library_disk_hash = file_hash(self.library_path)

        def show_result(self, result):
            super().show_result(result)
            data(self.process_cost_grid, [(r["part_id"] + " / " + r["name"], "%g %s × %d" % (r["quantity"], r["unit"], r["bom_quantity"]),
                "%.2f" % r["internal_fee_amount"], "%.2f" % r["internal_labor_amount"], "%.2f" % r["external_fee_amount"], "%.2f" % r["external_labor_amount"],
                ("【未入底表】" if r["unregistered"] else "") + ("【缺价】" + "、".join(r["missing"]) if r["missing"] else " / ".join(sorted(set(r["rate_sources"].values()))))) for r in result.get("process_details", [])])
            self.output.Text += "\n\n计算口径：" + result.get("calculation_rules", "")
            for r in result.get("process_details", []):
                self.output.Text += "\n%s / %s：%g %s × %d件；内部工艺 %.2f、人工 %.2f；外部工艺 %.2f、人工 %.2f%s" % (r["part_id"], r["name"], r["quantity"], r["unit"], r["bom_quantity"], r["internal_fee_amount"], r["internal_labor_amount"], r["external_fee_amount"], r["external_labor_amount"], " 【缺价】" if r["missing"] else "")

        def export_book(self, sender=None, event=None):
            rows = [["类别", "编码", "名称", "字段", "单位", "未税值", "更新日期", "来源", "状态"]]
            rows += [[r["category"], r["code"], r["name"], r["title"], r["unit"], r["value"], r["updated"], r["source"], "待更新" if r["missing"] else "已填写"] for r in book.entries(self.library, self.rows)]
            self.write_csv("导出完整价格底表（不受筛选影响）", rows, "家具核价价格底表.csv")

        def export_bom(self, sender=None, event=None):
            self._refresh_preview()
            columns = ["part_id", "role", "material", "quantity", "length_mm", "width_mm", "thickness_mm", "finish", "edge_rule", "purchase_item", "purchase_usage", "special_required", "process_reviewed", "labor_internal_override", "labor_external_override", "process_json"]
            self.write_csv("导出BOM（含工序及人工覆盖）", [columns] + [[r.get(k, "") for k in columns] for r in self.rows], "家具BOM含工艺.csv")

    h["PriceBookBatchEditor"], h["ProcessRouteEditor"], h["PriceCatalogEditor"] = BatchEditor, RouteEditor, CatalogEditor
    h['PriceInlineEditor'] = Editor
    h['PriceUITools'] = dict(label=label, grid=grid, data=data, panel=panel, field_form=field_form, combo=combo, checkbox=checkbox, display_value=display_value)
    return QuoteDialog
