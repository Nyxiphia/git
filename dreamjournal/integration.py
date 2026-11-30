# -*- coding: utf-8 -*-
"""AI 解析任务的执行控制（实验8 2.2 / 2.3 / 2.4）。

界面只负责显示，所有“能不能开始、能不能取消、结果算不算数”的判断都在这里，
这样同一套逻辑可以被界面和无界面的端到端测试共用。

关键约定：
  · 同一时刻只允许一个任务在跑（重复提交直接拒绝，避免两次解析的结果互相覆盖）；
  · 取消只做两件事：置取消标志 + 把状态改成 cancelled。**模型调用本身无法中断**
    （HTTP 请求已经在路上），所以迟到的结果必须被丢弃并记录 `late_result=1`；
  · 采纳（写入 parsed_field）是唯一会产生数据变更的步骤，因此它必须由用户显式触发，
    且重复采纳要幂等（同一 task 只写一次）。
"""
import queue
import threading
import traceback

from dreamjournal import ai_task as S


class JobError(Exception):
    """可以展示给用户的错误（输入不合法、已有任务在跑等）。"""


class AIJobController:
    def __init__(self, prototype, store, record_service, review_service,
                 on_event=None):
        self.prototype = prototype
        self.store = store
        self.records = record_service
        self.reviews = review_service
        self.on_event = on_event
        self.events = queue.Queue()
        self._thread = None
        self._cancel = threading.Event()
        self.task = None            # 当前（或最近一次）任务
        self._lock = threading.Lock()

    # ---------------- 供界面查询 ----------------
    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def emit(self, kind, **data):
        payload = {'kind': kind, 'task': self.task}
        payload.update(data)
        self.events.put(payload)
        if self.on_event:
            try:
                self.on_event(kind, data)
            except Exception:            # noqa: BLE001
                pass

    def drain(self):
        """界面用：把队列里的事件全部取走。"""
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                return out

    # ---------------- 启动 ----------------
    def start(self, record_id, profile='v2', model=None):
        with self._lock:
            if self.busy or (self.task is not None and
                             self.task.state in (S.WAITING, S.RUNNING)):
                raise JobError('上一个解析任务（%s）还在处理中，请等它结束或先取消。'
                               % (self.task.task_id if self.task else '?'))

        # 取记录：不存在与“原文为空”是两种完全不同的情况，提示必须分开
        # （缺陷 D1：早期版本笼统报“原文为空”，用户会去改原文，而真正原因是记录没了）
        rec = None
        try:
            rec = self.records.get(record_id)
        except Exception:                      # noqa: BLE001
            rec = None
        if rec is None:
            raw = self._raw_of(record_id)
            if raw is None:
                raise JobError('记录 #%s 不存在（可能已被删除），请刷新列表后重试。'
                               % record_id)
        else:
            raw = getattr(rec, 'raw_text', None)
            if raw is None:
                raw = self._raw_of(record_id)

        if not raw or not raw.strip():
            raise JobError('记录 #%s 的原文为空，没有可解析的内容，请先补充文本。'
                           % record_id)

        task = S.Task(record_id, profile=profile,
                      model=model or getattr(self.prototype, 'mc', {}).get('name', ''))
        self.task = task
        self.store.save(task)
        self._cancel.clear()
        self.emit('created')

        self.store.set_state(task, S.RUNNING)
        self.emit('running')
        self._thread = threading.Thread(target=self._run, args=(task, raw),
                                        daemon=True)
        self._thread.start()
        return task

    def _raw_of(self, record_id):
        repo = getattr(self.records, 'repo', None)
        if repo is None:
            return None
        rec = repo.get(record_id)
        return getattr(rec, 'raw_text', None) if rec else None

    # ---------------- 执行（工作线程） ----------------
    def _run(self, task, raw):
        try:
            res = self.prototype.parse(raw)
        except Exception as e:                    # noqa: BLE001
            self.store.set_state(task, S.FAILED, 'harness_error',
                                 '%s: %s' % (type(e).__name__, e))
            self.emit('failed', error=str(e))
            return

        task.elapsed_ms = res.get('latency_ms') or 0.0
        task.tokens = (res.get('usage') or {}).get('total_tokens') or 0

        # 取消后迟到的结果：丢弃，但记录“迟到过”
        if self._cancel.is_set():
            task.late_result = True
            self.store.save(task)
            self.emit('late_discarded')
            return

        if res.get('status') == 'ok':
            task.result = res
            self.store.set_state(task, S.SUCCESS)
            self.emit('success', result=res)
        else:
            task.result = res
            self.store.set_state(task, S.FAILED,
                                 res.get('error_code') or res.get('status') or 'failed',
                                 res.get('error') or '解析失败')
            self.emit('failed', error=res.get('error') or res.get('status'))

    # ---------------- 取消 ----------------
    def cancel(self):
        # 用“状态”而不是“线程是否还活着”判断，否则模型还在等响应时
        # 可以反复取消（缺陷 D2）
        if self.task is None or self.task.state != S.RUNNING:
            raise JobError('当前没有正在进行的解析任务（状态：%s）。'
                           % (self.task.state_cn if self.task else '无任务'))
        self._cancel.set()
        try:
            self.store.set_state(self.task, S.CANCELLED, 'user_cancelled', '用户取消')
        except ValueError:
            pass
        self.emit('cancelled')
        return self.task

    # ---------------- 结果处理 ----------------
    def adopt(self):
        """把当前任务的结果写入 parsed_field。幂等：同一任务只写一次。"""
        t = self.task
        if t is None or t.state != S.SUCCESS or not t.result:
            raise JobError('当前没有可采纳的解析结果。')
        if t.adopted:
            raise JobError('这个任务的结果已经采纳过了（任务 %s）。' % t.task_id)

        rows = self.prototype.to_db_rows(t.result)
        # 缺陷 D3：没有字段时不能“采纳 0 条却把任务标成已采纳”
        if not rows:
            raise JobError('这次解析没有产生任何字段（可能是信息量过低），'
                           '无法采纳。可以重新生成，或改用右侧“添加字段”手动标注。')
        added, skipped = [], []
        for r in rows:
            try:
                f = self.reviews.add_field(t.record_id, r['field_type'], r['label'],
                                           confidence=r['confidence'],
                                           needs_confirm=r['needs_confirm'])
                added.append(f.id)
            except Exception as e:                # noqa: BLE001
                skipped.append('%s/%s（%s）' % (r['field_type'], r['label'], e))
        t.adopted = True
        self.store.save(t)
        if added:
            self.reviews.confirm_record(t.record_id) if hasattr(
                self.reviews, 'confirm_record') else None
        self.emit('adopted', added=len(added), skipped=skipped)
        return added, skipped

    def discard(self):
        """放弃结果：清空结果内容，状态保持 success（用于统计），但不采纳。"""
        t = self.task
        if t is None:
            raise JobError('当前没有任务。')
        t.result = None
        self.store.save(t)
        self.emit('discarded')

    # ---------------- 恢复 ----------------
    def restore(self):
        """程序启动时调用：中断未完成任务，并返回最近一次任务供界面显示。"""
        n = self.store.mark_interrupted()
        last = self.store.latest()
        if last is not None:
            self.task = last
        self.emit('restored', interrupted=n)
        return n, last
