# -*- coding: utf-8 -*-
"""AI 梦境记录与解析 —— 界面层（实验3 图 3-5 页面结构与导航、图 3-6/3-7/3-8 原型）。

v0.2.0 修订版：补齐“记录 → 列表 → 详情与人工标注 → 确认 → 趋势 → 检索 → 导出 →
删除”闭环，并把界面层与控制层之间的异常处理补全（实验4 审查项 R2）：
界面只捕获 ValidationError / StorageError 并弹出提示，绝不让异常打断主循环。

技术栈说明：实验3 ADR-01 选择 PySide6，但本次开发环境无法安装（无网络）。
依据实验3 ADR-03 的分层设计，界面层是唯一依赖 GUI 框架的层，
业务层与数据层完全不 import tkinter，因此替换为 tkinter 未影响其余各层。
"""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from . import domain
from .logging_setup import get_logger
from .store import StorageError
from .services import ValidationError

FONT = ('Microsoft YaHei', 10)
FONT_B = ('Microsoft YaHei', 11, 'bold')
FONT_T = ('Microsoft YaHei', 14, 'bold')
FONT_S = ('Microsoft YaHei', 9)
LOG = get_logger()


class DreamApp:
    def __init__(self, root, services, db_path='', ai_online=True):
        self.root = root
        self.svc = services
        self.db_path = db_path
        self.ai_online = ai_online
        self.current_id = None
        self.ai_job = None          # AIJobController（实验8）
        self.ai_task = None
        root.title('AI 梦境记录与解析 v0.4.0')
        root.geometry('1240x780')
        root.configure(bg='#f4f6fa')
        self._init_ai()
        self._build()
        self.refresh()
        self._after_build_ai()
        LOG.info('界面启动，数据库=%s，AI=%s', db_path,
                 '在线' if ai_online else '离线')

    # ================= AI 解析任务的初始化（实验8）=================
    def _init_ai(self):
        """装配任务状态机与控制器；失败时界面照常可用（降级为纯手动标注）。"""
        self.ai_error = ''
        try:
            from dreamjournal.ai_task import TaskStore
            from dreamjournal.integration import AIJobController

            parse = self.svc.get('parse')
            if parse is None or not self.db_path:
                self.ai_error = '未装配解析原型'
                return
            store = TaskStore(self.db_path)
            self.ai_job = AIJobController(parse, store, self.svc['record'],
                                          self.svc['review'])
        except Exception as e:                    # noqa: BLE001
            self.ai_error = '%s: %s' % (type(e).__name__, e)
            LOG.warning('AI 解析不可用：%s', e)

    def _after_build_ai(self):
        """界面建好后：恢复上次任务状态，并开始轮询控制器事件。"""
        if self.ai_job is None:
            self._ai_state('AI 解析不可用（%s），仍可手动标注。' % self.ai_error,
                            '#c0392b')
            self._ai_enable(parse=False)
            return
        n, last = self.ai_job.restore()
        if n:
            LOG.info('启动时把 %d 个未完成任务标记为中断', n)
        if last is not None and last.state == 'interrupted':
            self._ai_state('上次解析任务 %s 被中断（程序曾异常退出），请重新解析。'
                            % last.task_id, '#c07800')
        else:
            self._ai_state('就绪：选中一条记录后点「AI 解析」。', '#555')
        self.root.after(150, self._poll_ai)

    # ================= 界面构建 =================
    def _build(self):
        head = tk.Frame(self.root, bg='#e6e6e6')
        head.pack(fill='x')
        tk.Label(head, text='我的梦境', font=FONT_T, bg='#e6e6e6').pack(
            side='left', padx=14, pady=8)
        tk.Label(head, text='v0.3.0 · 接入 RAG 知识问答 · 数据仅保存在本机',
                 font=FONT_S, bg='#e6e6e6', fg='#666').pack(side='right', padx=14)

        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill='both', expand=True, padx=8, pady=8)

        self.tab_dream = tk.Frame(self.nb, bg='#f4f6fa')
        self.tab_trend = tk.Frame(self.nb, bg='#f4f6fa')
        self.tab_qa = tk.Frame(self.nb, bg='#f4f6fa')
        self.tab_set = tk.Frame(self.nb, bg='#f4f6fa')
        self.nb.add(self.tab_dream, text='  梦境  ')
        self.nb.add(self.tab_trend, text='  趋势  ')
        self.nb.add(self.tab_qa, text='  知识问答  ')
        self.nb.add(self.tab_set, text='  设置  ')
        self._build_dream(self.tab_dream)
        self._build_trend(self.tab_trend)
        self._build_qa(self.tab_qa)
        self._build_setting(self.tab_set)

        self.status = tk.Label(self.root, text='就绪', font=FONT_S, anchor='w',
                               bg='#e6e6e6', fg='#333', relief='sunken')
        self.status.pack(fill='x', side='bottom')

    # ---------------- 知识问答页（实验5 新增） ----------------
    def _build_qa(self, p):
        top = tk.Frame(p, bg='#f4f6fa')
        top.pack(fill='x', padx=12, pady=(10, 4))
        tk.Label(top, text='问题', font=FONT, bg='#f4f6fa').pack(side='left')
        self.q_var = tk.StringVar(value='这个项目为什么不做解梦功能？')
        ent = tk.Entry(top, textvariable=self.q_var, font=FONT)
        ent.pack(side='left', fill='x', expand=True, padx=8)
        ent.bind('<Return>', lambda e: self.on_ask())
        tk.Button(top, text='提问', font=FONT_B, bg='#dce9ff',
                  command=self.on_ask).pack(side='left')

        tip = ('当前为【离线演示模式】：无 API Key，不产生模型输出，只演示'
               '“检索 → 上下文 → 回答与出处”的链路。'
               if not self.ai_online else
               '在线模式：已连接云端模型，回答由模型生成并附来源编号。')
        tk.Label(p, text=tip, font=FONT_S, bg='#f4f6fa',
                 fg='#c07800' if not self.ai_online else '#3d8b3d').pack(
            anchor='w', padx=12)

        self.qa_answer = tk.Text(p, height=12, font=FONT, wrap='word',
                                 relief='solid', borderwidth=1, bg='#fbfdff')
        self.qa_answer.pack(fill='both', expand=True, padx=12, pady=6)

        src = tk.LabelFrame(p, text='检索到的资料与出处', font=FONT, bg='#f4f6fa')
        src.pack(fill='both', expand=True, padx=12, pady=(0, 8))
        self.qa_sources = tk.Text(src, height=8, font=('Consolas', 9), wrap='word',
                                  relief='solid', borderwidth=1, bg='#f7f7f7')
        self.qa_sources.pack(fill='both', expand=True, padx=8, pady=8)

        self.qa_meta = tk.Label(p, text='', font=FONT_S, bg='#f4f6fa', fg='#666')
        self.qa_meta.pack(anchor='w', padx=12, pady=(0, 6))

    def on_ask(self):
        q = self.q_var.get().strip()
        if not q:
            self._msg('请输入问题', 'warn')
            return
        pipe = self.svc.get('ai')
        if pipe is None:
            self._msg('AI 适配层未装配', 'error')
            return
        res = pipe.ask(q, group='rag', k=4)
        self.qa_answer.delete('1.0', 'end')
        head = '【状态】%s' % res['status']
        if res['offline']:
            head += '　【离线演示，非模型输出】'
        self.qa_answer.insert('1.0', head + '\n\n' + (res['answer'] or '(无回答)'))

        self.qa_sources.delete('1.0', 'end')
        if res['retrieved']:
            for c in res['retrieved']:
                self.qa_sources.insert(
                    'end', '[%d] %-12s 分数 %.2f  %s\n     %s\n     %s\n\n'
                    % (c['rank'], c['chunk_id'], c['score'], c['locator'],
                       c['source'], c['text'][:110].replace('\n', ' ')))
        else:
            self.qa_sources.insert('1.0', '（未检索到相关片段，按设计要求返回“资料不足”）')

        self.qa_meta.config(
            text='检索：%s ｜ Top-k=%d ｜ 输入 %d 字 / 约 %d tokens ｜ 耗时 %.0f ms'
                 % (res['retrieval_info'].get('method', '-'), res['k'],
                    res['meta'].get('chars', 0), res['meta'].get('est_tokens', 0),
                    res['latency_ms']))
        self._msg('问答完成：%s' % res['status'])

    # ---------------- 梦境页 ----------------
    def _build_dream(self, p):
        body = tk.Frame(p, bg='#f4f6fa')
        body.pack(fill='both', expand=True, padx=8, pady=8)

        left = tk.LabelFrame(body, text='记录一个梦（核心任务页）', font=FONT, bg='#f4f6fa')
        left.pack(side='left', fill='both', expand=True, padx=(0, 8))
        tk.Label(left, text='日期（YYYY-MM-DD，留空取今天）', font=FONT_S,
                 bg='#f4f6fa').pack(anchor='w', padx=10, pady=(8, 2))
        self.date_var = tk.StringVar()
        tk.Entry(left, textvariable=self.date_var, font=FONT, width=20).pack(
            anchor='w', padx=10)
        tk.Label(left, text='梦境内容（非空，≤2000 字）', font=FONT_S,
                 bg='#f4f6fa').pack(anchor='w', padx=10, pady=(8, 2))
        self.text = tk.Text(left, height=9, font=FONT, wrap='word',
                            relief='solid', borderwidth=1)
        self.text.pack(fill='both', expand=True, padx=10)
        tk.Button(left, text='保存记录', font=FONT_B, bg='#ffe3c2',
                  command=self.on_save).pack(anchor='w', padx=10, pady=8)

        # ---- AI 解析面板（实验8：把实验7 的原型接进正常入口）----
        ai = tk.LabelFrame(left, text='AI 解析（自动抽取字段）', font=FONT, bg='#f4f6fa')
        ai.pack(fill='x', padx=10, pady=(0, 10))
        abar = tk.Frame(ai, bg='#f4f6fa')
        abar.pack(fill='x', padx=8, pady=(6, 2))
        self.btn_ai = tk.Button(abar, text='AI 解析这条记录', font=FONT_B,
                                bg='#dce9ff', command=self.on_ai_parse)
        self.btn_ai.pack(side='left')
        self.btn_ai_cancel = tk.Button(abar, text='取消', font=FONT_S,
                                       command=self.on_ai_cancel, state='disabled')
        self.btn_ai_cancel.pack(side='left', padx=6)
        self.ai_prog = ttk.Progressbar(ai, mode='indeterminate', length=240)
        self.ai_prog.pack(anchor='w', padx=8)
        self.ai_state = tk.Label(ai, text='就绪', font=FONT_S, bg='#f4f6fa', fg='#555',
                                 anchor='w', justify='left', wraplength=340)
        self.ai_state.pack(fill='x', padx=8, pady=(2, 8))

        right = tk.LabelFrame(body, text='梦境列表（首页）', font=FONT, bg='#f4f6fa')
        right.pack(side='left', fill='both', expand=True)

        bar = tk.Frame(right, bg='#f4f6fa')
        bar.pack(fill='x', padx=10, pady=(8, 4))
        tk.Label(bar, text='关键词', font=FONT_S, bg='#f4f6fa').pack(side='left')
        self.kw_var = tk.StringVar()
        ent = tk.Entry(bar, textvariable=self.kw_var, font=FONT, width=16)
        ent.pack(side='left', padx=6)
        ent.bind('<Return>', lambda e: self.on_search())
        tk.Button(bar, text='检索', font=FONT_S, command=self.on_search).pack(side='left')
        tk.Button(bar, text='全部', font=FONT_S, command=self.refresh).pack(side='left', padx=4)
        tk.Button(bar, text='导出', font=FONT_S, command=self.on_export).pack(side='right')

        cols = ('id', 'date', 'text', 'fields', 'status')
        self.tree = ttk.Treeview(right, columns=cols, show='headings', height=12)
        for c, t, w in (('id', 'ID', 46), ('date', '日期', 92), ('text', '摘要', 230),
                        ('fields', '标签', 150), ('status', '状态', 78)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor='w')
        self.tree.pack(fill='both', expand=True, padx=10)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.on_select())

        rbar = tk.Frame(right, bg='#f4f6fa')
        rbar.pack(fill='x', padx=10, pady=6)
        tk.Button(rbar, text='删除选中记录', font=FONT_S,
                  command=self.on_delete).pack(side='left')
        self.count = tk.Label(rbar, text='共 0 条', font=FONT_S, bg='#f4f6fa', fg='#555')
        self.count.pack(side='right')

        # 详情与人工标注
        det = tk.LabelFrame(right, text='详情与人工标注（结果页）', font=FONT, bg='#f4f6fa')
        det.pack(fill='both', expand=True, padx=10, pady=(0, 8))
        self.detail = tk.Text(det, height=6, font=FONT_S, wrap='word',
                              relief='solid', borderwidth=1, bg='#ffffff')
        self.detail.pack(fill='both', expand=True, padx=8, pady=6)
        self.detail.config(state='disabled')

        add = tk.Frame(det, bg='#f4f6fa')
        add.pack(fill='x', padx=8, pady=(0, 8))
        tk.Label(add, text='类型', font=FONT_S, bg='#f4f6fa').pack(side='left')
        self.ft_var = tk.StringVar(value=domain.FIELD_TYPE_CN[domain.FIELD_EMOTION])
        ttk.Combobox(add, textvariable=self.ft_var, width=6, state='readonly',
                     values=[domain.FIELD_TYPE_CN[k] for k in domain.FIELD_TYPES]
                     ).pack(side='left', padx=4)
        tk.Label(add, text='标签', font=FONT_S, bg='#f4f6fa').pack(side='left')
        self.label_var = tk.StringVar()
        tk.Entry(add, textvariable=self.label_var, font=FONT_S, width=14).pack(
            side='left', padx=4)
        self.pending_var = tk.BooleanVar(value=False)
        tk.Checkbutton(add, text='待确认', variable=self.pending_var, font=FONT_S,
                       bg='#f4f6fa').pack(side='left', padx=4)
        tk.Button(add, text='添加字段', font=FONT_S, command=self.on_add_field).pack(
            side='left', padx=4)
        tk.Button(add, text='确认记录', font=FONT_S, command=self.on_confirm).pack(
            side='left', padx=4)

        # ---- AI 解析结果核对区（采纳/重生成/转人工/放弃）----
        aires = tk.LabelFrame(right, text='AI 解析结果（待核对 · 低置信度已标待确认）',
                              font=FONT, bg='#f4f6fa')
        aires.pack(fill='both', expand=True, padx=10, pady=(0, 8))
        cols2 = ('ft', 'lb', 'cf', 'pd')
        self.ai_tree = ttk.Treeview(aires, columns=cols2, show='headings', height=5)
        for c, t, w in (('ft', '类型', 70), ('lb', '标签', 170),
                        ('cf', '置信度', 70), ('pd', '待确认', 70)):
            self.ai_tree.heading(c, text=t)
            self.ai_tree.column(c, width=w, anchor='center' if c != 'lb' else 'w')
        self.ai_tree.tag_configure('pending', background='#fff9e6')
        self.ai_tree.pack(fill='both', expand=True, padx=8, pady=(6, 0))
        aib = tk.Frame(aires, bg='#f4f6fa')
        aib.pack(fill='x', padx=8, pady=6)
        self.btn_adopt = tk.Button(aib, text='全部采纳', font=FONT_S,
                                   command=self.on_ai_adopt, state='disabled')
        self.btn_adopt.pack(side='left')
        self.btn_regen = tk.Button(aib, text='重新生成', font=FONT_S,
                                   command=self.on_ai_regen, state='disabled')
        self.btn_regen.pack(side='left', padx=4)
        self.btn_manual = tk.Button(aib, text='转人工标注', font=FONT_S,
                                    command=self.on_ai_manual, state='disabled')
        self.btn_manual.pack(side='left', padx=4)
        self.btn_discard = tk.Button(aib, text='放弃结果', font=FONT_S,
                                     command=self.on_ai_discard, state='disabled')
        self.btn_discard.pack(side='left', padx=4)
        self.ai_hint = tk.Label(aires, text='解析结果必须人工核对才能入库；'
                                            '「全部采纳」会写入这条记录并置为已确认。',
                                font=FONT_S, bg='#f4f6fa', fg='#777', anchor='w',
                                justify='left', wraplength=520)
        self.ai_hint.pack(fill='x', padx=8, pady=(0, 6))

    # ================= AI 解析：界面逻辑（实验8）=================
    AI_ERROR_TEXT = {
        'empty_input': '原文为空，请先补充内容',
        'too_short': '文本太短，无法抽取字段（至少 6 字）',
        'no_model': '未配置 API Key，无法调用模型；可改用手动标注',
        'call_failed': '模型调用失败（网络中断或超时），可重试',
        'bad_json': '模型返回的内容无法解析，可重试',
        'schema_invalid': '输出不符合字段规范（已重试一次），可重试或转人工',
        'user_cancelled': '已取消',
        'harness_error': '内部错误，请查看日志',
    }

    def _ai_text(self, code, msg=''):
        return self.AI_ERROR_TEXT.get(code or '') or (msg or '未知错误')

    def _ai_state(self, text, color='#555'):
        if hasattr(self, 'ai_state'):
            self.ai_state.config(text=text, fg=color)

    def _ai_buttons(self, parse=None, cancel=None, result=None):
        def s(name, val):
            b = getattr(self, name, None)
            if b is not None and val is not None:
                b.config(state='normal' if val else 'disabled')
        s('btn_ai', parse)
        s('btn_ai_cancel', cancel)
        for n in ('btn_adopt', 'btn_regen', 'btn_manual', 'btn_discard'):
            s(n, result)

    def _ai_show_fields(self, result):
        if not hasattr(self, 'ai_tree'):
            return
        for iid in self.ai_tree.get_children():
            self.ai_tree.delete(iid)
        for f in (result or {}).get('fields') or []:
            conf = float(f.get('confidence') or 0)
            # 结果里带 needs_confirm 就用它；缺字段时按同一阈值兜底，
            # 避免“置信度 0.45 却不显示待确认”这种误导
            pend = f.get('needs_confirm')
            if pend is None:
                pend = conf < 0.6
            self.ai_tree.insert(
                '', 'end',
                values=(domain.FIELD_TYPE_CN.get(f.get('field_type'), f.get('field_type')),
                        f.get('label'), '%.2f' % conf,
                        '是' if pend else '否'),
                tags=('pending',) if pend else ())

    def on_ai_parse(self):
        if self.ai_job is None:
            self._msg('AI 解析不可用：%s' % self.ai_error, 'error')
            return
        if self.current_id is None:
            self._msg('请先在右侧列表选中一条记录', 'warn')
            return
        try:
            task = self.ai_job.start(self.current_id)
        except Exception as e:                      # noqa: BLE001
            self._ai_state(self._ai_text('', str(e)), '#c0392b')
            self._msg(str(e), 'error')
            return
        self.ai_task = task
        self.ai_prog.start(12)
        self._ai_buttons(parse=False, cancel=True, result=False)
        self._ai_show_fields(None)
        self._ai_state('处理中…（任务 %s）\n模型调用无法中断，取消只会停止等待。'
                       % task.task_id, '#b8860b')

    def on_ai_cancel(self):
        if self.ai_job is None:
            return
        try:
            self.ai_job.cancel()
        except Exception as e:                      # noqa: BLE001
            self._msg(str(e), 'warn')

    def on_ai_adopt(self):
        if self.ai_job is None:
            return
        try:
            added, skipped = self.ai_job.adopt()
        except Exception as e:                      # noqa: BLE001
            self._msg(str(e), 'error')
            return
        self._msg('已采纳 %d 个字段' % len(added)
                  + ('，跳过 %d 个' % len(skipped) if skipped else ''))
        self.refresh()
        self.on_select()

    def on_ai_regen(self):
        self._ai_state('重新生成：将发起一个新任务…', '#555')
        self.on_ai_parse()

    def on_ai_manual(self):
        self.ai_hint.config(text='已转人工标注：AI 结果不会自动写入，请用上方「添加字段」。',
                            fg='#2d7d46')
        self._msg('已转人工：用「添加字段」手动标注', 'info')

    def on_ai_discard(self):
        if self.ai_job is None:
            return
        try:
            self.ai_job.discard()
        except Exception as e:                      # noqa: BLE001
            self._msg(str(e), 'warn')

    def _poll_ai(self):
        try:
            if self.ai_job is not None:
                for ev in self.ai_job.drain():
                    self._on_ai_event(ev)
        finally:
            self.root.after(150, self._poll_ai)

    def _on_ai_event(self, ev):
        t = ev.get('task')
        kind = ev.get('kind')
        if hasattr(self, 'ai_prog'):
            self.ai_prog.stop()
        if kind == 'success':
            r = ev.get('result') or {}
            n = len(r.get('fields') or [])
            self._ai_show_fields(r)
            self._ai_state('成功：%d 个字段，耗时 %.0f ms，tokens %s（任务 %s）'
                           % (n, t.elapsed_ms if t else 0,
                              (r.get('usage') or {}).get('total_tokens', '-'),
                              t.task_id if t else '?'), '#2d7d46')
            self._ai_buttons(parse=True, cancel=False, result=bool(n))
            if not n:
                self.ai_hint.config(text='这次没有抽出字段：可重新生成或转人工。',
                                    fg='#b8860b')
        elif kind == 'failed':
            self._ai_state('失败：%s\n（任务 %s）'
                           % (self._ai_text(t.error_code if t else '',
                                            t.error_msg if t else ''), 
                              t.task_id if t else '?'), '#c0392b')
            self._ai_buttons(parse=True, cancel=False, result=False)
        elif kind in ('cancelled',):
            self._ai_state('已取消（任务 %s）' % (t.task_id if t else '?'), '#c07800')
            self._ai_buttons(parse=True, cancel=False, result=False)
        elif kind == 'late_discarded':
            self._ai_state('已取消；模型结果迟到，已丢弃（任务 %s）'
                           % (t.task_id if t else '?'), '#c07800')
        elif kind == 'adopted':
            self._msg('已采纳 %d 个字段（跳过 %d 个）'
                      % (ev.get('added', 0), len(ev.get('skipped') or [])))
        elif kind == 'discarded':
            self._ai_show_fields(None)
            self._ai_state('已放弃本次结果（任务 %s）'
                           % (t.task_id if t else '?'), '#777')
            self._ai_buttons(parse=True, cancel=False, result=False)

    # ---------------- 趋势页 ----------------
    def _build_trend(self, p):
        box = tk.LabelFrame(p, text='本地趋势统计（近 30 天 · 不使用模型）',
                            font=FONT, bg='#f4f6fa')
        box.pack(fill='both', expand=True, padx=12, pady=12)
        self.trend_text = tk.Text(box, font=('Consolas', 11), wrap='word',
                                  relief='solid', borderwidth=1, bg='#fbfdff')
        self.trend_text.pack(fill='both', expand=True, padx=10, pady=10)
        bar = tk.Frame(box, bg='#f4f6fa')
        bar.pack(fill='x', padx=10, pady=(0, 10))
        tk.Button(bar, text='刷新统计', font=FONT, command=self.on_trend).pack(side='left')

    # ---------------- 设置页 ----------------
    def _build_setting(self, p):
        box = tk.LabelFrame(p, text='设置与数据（仅本地）', font=FONT, bg='#f4f6fa')
        box.pack(fill='both', expand=True, padx=12, pady=12)
        self.set_text = tk.Text(box, height=14, font=FONT, wrap='word',
                                relief='solid', borderwidth=1, bg='#fbfdff')
        self.set_text.pack(fill='both', expand=True, padx=10, pady=10)
        bar = tk.Frame(box, bg='#f4f6fa')
        bar.pack(fill='x', padx=10, pady=(0, 10))
        tk.Button(bar, text='一键清空全部数据', font=FONT,
                  command=self.on_clear).pack(side='left')
        tk.Button(bar, text='导出 Markdown', font=FONT,
                  command=self.on_export).pack(side='left', padx=6)
        self._fill_setting()

    def _fill_setting(self):
        txt = ('数据文件：%s\n'
               '日志文件：%s\n\n'
               '隐私说明\n'
               '· 梦境原文与标签仅保存在本机 SQLite 文件中，本版本不上传任何数据；\n'
               '· 导出的 Markdown 含私人内容，请勿上传到第三方服务；\n'
               '· “一键清空”不可恢复，操作前请先导出备份。\n\n'
               '样例数据\n'
               '· 初始化：python main.py --seed\n'
               '· 清空：    python main.py --reset\n'
               % (self.db_path, os.path.join(
                   os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   'logs', 'app.log')))
        self.set_text.delete('1.0', 'end')
        self.set_text.insert('1.0', txt)

    # ================= 行为 =================
    def _msg(self, text, level='info'):
        self.status.config(text=text)
        LOG.info('%s', text)
        if level == 'error':
            messagebox.showerror('操作失败', text)
        elif level == 'warn':
            messagebox.showwarning('请注意', text)

    def on_save(self):
        raw = self.text.get('1.0', 'end-1c')
        try:
            rec = self.svc['record'].create(raw, self.date_var.get() or None)
        except ValidationError as e:
            self._msg(str(e), 'error')
            return None
        except StorageError as e:
            self._msg(str(e), 'error')
            return None
        self.text.delete('1.0', 'end')
        self.date_var.set('')
        self._msg('已保存记录 #%d（状态 draft）' % rec.id)
        self.refresh()
        return rec

    def refresh(self):
        try:
            rows = self.svc['record'].list_recent()
        except StorageError as e:
            self._msg(str(e), 'error')
            return []
        for i in self.tree.get_children():
            self.tree.delete(i)
        for r in rows:
            labels = '、'.join(f.label for f in self.svc['review'].list_fields(r.id)[:3])
            self.tree.insert('', 'end', iid=str(r.id),
                             values=(r.id, r.dream_date, r.summary(), labels, r.status))
        self.count.config(text='共 %d 条' % len(rows))
        self.on_trend()
        return rows

    def on_search(self):
        kw = self.kw_var.get()
        try:
            rows = self.svc['record'].search(kw)
        except ValidationError as e:
            self._msg(str(e), 'error')
            return []
        for i in self.tree.get_children():
            self.tree.delete(i)
        for r in rows:
            labels = '、'.join(f.label for f in self.svc['review'].list_fields(r.id)[:3])
            self.tree.insert('', 'end', iid=str(r.id),
                             values=(r.id, r.dream_date, r.summary(), labels, r.status))
        self.count.config(text='检索“%s”命中 %d 条' % (kw, len(rows)))
        self._msg('检索“%s”命中 %d 条' % (kw, len(rows)))
        return rows

    def on_select(self):
        sel = self.tree.selection()
        if not sel:
            return
        rid = int(sel[0])
        self.current_id = rid
        try:
            rec = self.svc['record'].require(rid)
        except ValidationError as e:
            self._msg(str(e), 'error')
            return
        fields = self.svc['review'].list_fields(rid)
        lines = ['#%d  %s  状态：%s' % (rec.id, rec.dream_date, rec.status),
                 '原文：%s' % rec.raw_text, '']
        if fields:
            for f in fields:
                lines.append('  [%s] %s  置信度 %.2f%s%s'
                             % (domain.FIELD_TYPE_CN[f.field_type], f.label, f.confidence,
                                '  待确认' if f.needs_confirm else '',
                                '  已人工修改' if f.user_edited else ''))
        else:
            lines.append('  （暂无解析字段，可手动添加；此记录的“信息量”视为低）')
        pending = sum(1 for f in fields if f.needs_confirm)
        if pending:
            lines.append('')
            lines.append('  ⚠ 仍有 %d 个待确认字段，确认前不计入趋势统计' % pending)
        self.detail.config(state='normal')
        self.detail.delete('1.0', 'end')
        self.detail.insert('1.0', '\n'.join(lines))
        self.detail.config(state='disabled')

        # 选中记录后允许发起 AI 解析；正在跑任务时保持禁用（实验8）
        if self.ai_job is not None:
            running = (self.ai_task is not None and
                       self.ai_task.state in ('waiting', 'running'))
            self._ai_buttons(parse=not running, cancel=running)

    def on_add_field(self):
        if self.current_id is None:
            self._msg('请先在列表中选中一条记录', 'warn')
            return
        m = {v: k for k, v in domain.FIELD_TYPE_CN.items()}
        try:
            self.svc['review'].add_field(self.current_id, m[self.ft_var.get()],
                                         self.label_var.get(),
                                         needs_confirm=self.pending_var.get())
        except ValidationError as e:
            self._msg(str(e), 'error')
            return
        self.label_var.set('')
        self.pending_var.set(False)
        self._msg('已添加字段')
        self.on_select()
        self.refresh()

    def on_confirm(self):
        if self.current_id is None:
            self._msg('请先在列表中选中一条记录', 'warn')
            return
        try:
            pending = self.svc['review'].confirm_record(self.current_id)
        except ValidationError as e:
            self._msg(str(e), 'error')
            return
        self._msg('记录 #%d 已确认，仍有 %d 个待确认字段' % (self.current_id, pending))
        self.on_select()
        self.refresh()

    def on_delete(self):
        if self.current_id is None:
            self._msg('请先在列表中选中一条记录', 'warn')
            return
        if not messagebox.askyesno('二次确认', '删除后不可恢复，确定删除记录 #%d 吗？'
                                                % self.current_id):
            return
        try:
            self.svc['record'].delete(self.current_id)
        except ValidationError as e:
            self._msg(str(e), 'error')
            return
        self._msg('已删除记录 #%d' % self.current_id)
        self.current_id = None
        self.detail.config(state='normal')
        self.detail.delete('1.0', 'end')
        self.detail.config(state='disabled')
        self.refresh()

    def on_trend(self):
        res = self.svc['trend'].top_symbols()
        lines = ['近 30 天趋势统计（本地聚合，不调用模型）', '=' * 46, '']
        if res['insufficient']:
            lines.append('样本过少，暂不出统计：当前 %d 条，需要满 %d 条。'
                         % (res['records'], res['need']))
            lines.append('（这条提示本身就是设计要求的空数据状态）')
        else:
            lines.append('有效记录：%d 条' % res['records'])
            lines.append('')
            lines.append('意象 Top5')
            for i, it in enumerate(res['symbols'], 1):
                lines.append('  %d. %-10s %s  (%d 次)'
                             % (i, it['label'], '█' * it['count'], it['count']))
            lines.append('')
            lines.append('情绪频次')
            for it in res['emotions']:
                lines.append('  %-10s %s  (%d 次)'
                             % (it['label'], '█' * it['count'], it['count']))
            lines.append('')
            lines.append('说明：待确认字段不计入统计。')
        self.trend_text.delete('1.0', 'end')
        self.trend_text.insert('1.0', '\n'.join(lines))
        return res

    def on_export(self):
        path = filedialog.asksaveasfilename(
            title='导出梦境档案', defaultextension='.md',
            initialfile='dreams.md', filetypes=[('Markdown', '*.md'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            n = self.svc['export'].export_markdown(path)
        except ValidationError as e:
            self._msg(str(e), 'error')
            return
        self._msg('已导出 %d 条记录到 %s' % (n, path))
        messagebox.showinfo('导出成功', '已导出 %d 条记录到\n%s\n\n'
                                        '提示：该文件含私人内容，请勿上传到第三方服务。'
                            % (n, path))

    def on_clear(self):
        if not messagebox.askyesno('二次确认', '将清空全部梦境数据且不可恢复，确定继续吗？'):
            return
        try:
            self.svc['record'].repo.clear_all()
        except StorageError as e:
            self._msg(str(e), 'error')
            return
        self.current_id = None
        self.refresh()
        self._msg('已清空全部数据')
