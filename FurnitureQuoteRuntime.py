"""Document binding, progress and cooperative cancellation for the native UI."""
import contextlib
import time
import Rhino
import Eto.Forms as F
import scriptcontext as sc
from System import Action
from System.Windows.Threading import Dispatcher, DispatcherPriority


def install(h,base):
    core=h['core'];active=[None]

    def check():
        dialog=active[0]
        if dialog is not None:dialog.check_cancel()
    def wrap(obj,name,label=None):
        original=getattr(obj,name)
        def wrapped(*args,**kwargs):
            check()
            if active[0] is not None and label:active[0].report_progress(label)
            value=original(*args,**kwargs)
            check()
            return value
        setattr(obj,name,wrapped)
    for name,label in [('_dimensions_mm','读取/核对零件尺寸'),('_scan_board_rows','汇总板材与重量'),('_run_packing','运行包装模拟')]:
        original=h[name]
        def host_wrap(fn,text):
            def wrapped(*args,**kwargs):
                check()
                if active[0] is not None:active[0].report_progress(text)
                result=fn(*args,**kwargs);check();return result
            return wrapped
        h[name]=host_wrap(original,label)
    for obj,name,label in [(core,'nest_group','分组开料排版'),(core,'_nest_trial',None),(h['packer'],'standardize_part',None),
        (h['packer'],'_find_3d_candidate',None),(h['packer'],'_find_composite_cavity_candidate',None),
        (h['packer'],'_support_ratio',None),(h['packer'],'_simulate_layer_plan',None),
        (h['packer'],'_simulate_structured_shelf_plan',None)]:
        if hasattr(obj,name):wrap(obj,name,label)

    class QuoteDialog(base):
        def __init__(self,library,library_path):
            self.document=sc.doc;self.action_running=False;self.cancel_requested=False;self.last_pump=0;self.last_progress=0
            self.cancel_controls=[]
            super().__init__(library,library_path)
            self.progress_note=self.status
            self.help_output.Text+='\n\n0.7.1：窗口绑定打开时的文档；换文档后请重新打开。未变化尺寸使用缓存；核价不再重复转换整份原表档案。底部显示当前步骤，上方“取消计算”可停止，已保存的BOM保留。'

        def actions(self,specs):
            specs=list(specs)
            if any(any(word in title for word in ('核价','核算','包装','刷新BOM')) for title,handler in specs):
                specs.append(('取消计算',lambda s,e:self.request_cancel()))
            return super().actions(specs)

        @contextlib.contextmanager
        def document_scope(self):
            document=self.document;current=Rhino.RhinoDoc.ActiveDoc
            if document is None:raise core.QuoteError('当前窗口没有有效文档，请重新打开FQ100。')
            if not document.IsHeadless and current is not None and current.RuntimeSerialNumber!=document.RuntimeSerialNumber:
                raise core.QuoteError('模型文档已切换；此窗口绑定上一份模型，请关闭后在当前模型重新输入FQ100。')
            old=sc.doc
            try:sc.doc=document;yield
            finally:sc.doc=old

        def request_cancel(self):
            if self.action_running:
                self.cancel_requested=True
                self.progress_note.Text='正在取消：将在当前候选步骤结束后停止。已保存的BOM保留。'

        def check_cancel(self):
            if self.cancel_requested or self._closing or self.IsDisposed:
                raise core.QuoteError('本次计算已取消；已保存的BOM保留，未完成结果不作为报价。')
            now=time.perf_counter()
            if now-self.last_pump>.12:
                self.last_pump=now
                # Eto/WPF input and DispatcherTimers need their dispatcher queue
                # serviced as well as Rhino's native message queue.
                Dispatcher.CurrentDispatcher.Invoke(Action(lambda: None),DispatcherPriority.Background)
                Rhino.RhinoApp.Wait()
            if self.cancel_requested:raise core.QuoteError('本次计算已取消；已保存的BOM保留，未完成结果不作为报价。')

        def report_progress(self,message):
            now=time.perf_counter()
            if now-self.last_progress>.1:
                self.last_progress=now;self.progress_note.Text=message+'…';self._set_status(message+'，请稍候；可点击上方“取消计算”。')
            self.check_cancel()

        def _page_button(self,title,handler):
            if title=='取消计算':
                button=h['_button'](title);button.Enabled=False
                button.Click+=lambda s,e:self.request_cancel();self.cancel_controls.append(button)
                return button
            def bound(sender,event):
                if active[0] is not None and active[0] is not self:
                    self._set_status('另一个核价窗口正在计算，请等待其结束或取消。');return
                if self.action_running:
                    self._set_status('当前步骤尚未结束，请等待或点击“取消计算”。');return
                self.action_running=True;self.cancel_requested=False;started=time.perf_counter();active[0]=self
                for button in self.cancel_controls:button.Enabled=True
                self._set_status(title+'…')
                try:
                    with self.document_scope():return handler(sender,event)
                finally:
                    active[0]=None;self.action_running=False
                    if not self.IsDisposed:
                        for button in self.cancel_controls:button.Enabled=False
                        self._set_status(('已取消；已保存BOM保留' if self.cancel_requested else self.status.Text)+' · %.2f 秒'%(time.perf_counter()-started))
            return super()._page_button(title,bound)

        def _refresh_preview(self):
            with self.document_scope():
                value=super()._refresh_preview()
                self.ignored080.intersection_update(h['policy'].ignored_key(i) for i in self.issues)
                return value
        def stamp(self):
            with self.document_scope():return super().stamp()
        def preflight(self):
            with self.document_scope():return super().preflight()
        def _on_bom_double_click(self,sender,event):
            try:
                with self.document_scope():return super()._on_bom_double_click(sender,event)
            except Exception as error:self._show_error(error)
        def _on_issue_double_click(self,sender,event):
            try:
                with self.document_scope():return super()._on_issue_double_click(sender,event)
            except Exception as error:self._show_error(error)
        def check_stale(self,sender,event):
            if self.action_running:return
            try:
                with self.document_scope():return super().check_stale(sender,event)
            except Exception:
                self.resize_timer.Stop();self.invalidate('模型文档已切换，请在当前模型重新打开FQ100')

    h['RuntimeActiveDialog']=active
    return QuoteDialog
