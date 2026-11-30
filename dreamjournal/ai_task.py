# -*- coding: utf-8 -*-
"""AI 解析任务的状态与持久化（实验8 2.3）。

为什么单独建表：界面刷新、程序重启后要能恢复“这条记录解析到哪一步了”，
光靠内存变量做不到。任务只存 **record_id**，不复制梦境原文——原文已经在
`dream_record` 里，复制一份只会让隐私面变大。

状态机（只允许下列转换，其他一律拒绝）：

    waiting ──▶ running ──▶ success
                  │  │
                  │  └──▶ failed
                  ├──▶ cancelled ──▶ (迟到结果被丢弃，记录 late_result=1)
                  └──▶ interrupted   （程序异常退出/重启时由恢复逻辑置位）

保存策略：任务状态与结果保存 **30 天**，由 `cleanup()` 清理；主动“放弃”的任务
立即清空结果字段，只留状态用于统计。
"""
import json
import os
import sqlite3
import time
import uuid

WAITING = 'waiting'
RUNNING = 'running'
SUCCESS = 'success'
FAILED = 'failed'
CANCELLED = 'cancelled'
INTERRUPTED = 'interrupted'

STATES = (WAITING, RUNNING, SUCCESS, FAILED, CANCELLED, INTERRUPTED)

STATE_CN = {WAITING: '等待中', RUNNING: '处理中', SUCCESS: '成功',
            FAILED: '失败', CANCELLED: '已取消', INTERRUPTED: '已中断'}

# 只允许这些转换；多余的一律抛 ValueError，避免出现“从 success 回到 running”这种脏状态
ALLOWED = {
    WAITING: {RUNNING, CANCELLED, INTERRUPTED, FAILED},
    RUNNING: {SUCCESS, FAILED, CANCELLED, INTERRUPTED},
    SUCCESS: set(),
    FAILED: set(),
    CANCELLED: set(),
    INTERRUPTED: set(),
}

DEFAULT_RETENTION_DAYS = 30

_DDL = """
CREATE TABLE IF NOT EXISTS ai_task (
    task_id     TEXT PRIMARY KEY,
    record_id   INTEGER NOT NULL,
    profile     TEXT,
    model       TEXT,
    state       TEXT NOT NULL,
    error_code  TEXT,
    error_msg   TEXT,
    result_json TEXT,
    elapsed_ms  REAL DEFAULT 0,
    tokens      INTEGER DEFAULT 0,
    adopted     INTEGER DEFAULT 0,
    late_result INTEGER DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
)
"""


def new_task_id():
    return time.strftime('T%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:4]


class Task:
    def __init__(self, record_id, profile='v2', model='', task_id=None):
        self.task_id = task_id or new_task_id()
        self.record_id = record_id
        self.profile = profile
        self.model = model
        self.state = WAITING
        self.error_code = ''
        self.error_msg = ''
        self.result = None          # 解析结果（与 ParsePrototype.parse 的返回同构）
        self.elapsed_ms = 0.0
        self.tokens = 0
        self.adopted = False
        self.late_result = False
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        self.created_at = now
        self.updated_at = now

    @property
    def state_cn(self):
        return STATE_CN.get(self.state, self.state)

    def to_row(self):
        return {
            'task_id': self.task_id, 'record_id': self.record_id,
            'profile': self.profile, 'model': self.model, 'state': self.state,
            'error_code': self.error_code, 'error_msg': self.error_msg,
            'result_json': json.dumps(self.result, ensure_ascii=False)
            if self.result is not None else None,
            'elapsed_ms': self.elapsed_ms, 'tokens': self.tokens,
            'adopted': 1 if self.adopted else 0,
            'late_result': 1 if self.late_result else 0,
            'created_at': self.created_at, 'updated_at': self.updated_at,
        }


class TaskStore:
    """任务表的存在由本模块负责（CREATE IF NOT EXISTS），不改动实验4 的建表逻辑。"""

    def __init__(self, db_path):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or '.', exist_ok=True)
        with self._conn() as c:
            c.execute(_DDL)

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    # ---------- 写入 ----------
    def save(self, task):
        task.updated_at = time.strftime('%Y-%m-%d %H:%M:%S')
        row = task.to_row()
        cols = ', '.join(row)
        marks = ', '.join('?' for _ in row)
        with self._conn() as c:
            c.execute('INSERT OR REPLACE INTO ai_task (%s) VALUES (%s)' % (cols, marks),
                      list(row.values()))

    def set_state(self, task, state, error_code='', error_msg=''):
        if state not in STATES:
            raise ValueError('未知状态：%s' % state)
        if state != task.state and state not in ALLOWED.get(task.state, set()):
            raise ValueError('不允许的状态转换：%s → %s（任务 %s）'
                             % (task.state, state, task.task_id))
        task.state = state
        if error_code:
            task.error_code = error_code
        if error_msg:
            task.error_msg = error_msg
        self.save(task)

    # ---------- 读取 ----------
    def get(self, task_id):
        with self._conn() as c:
            r = c.execute('SELECT * FROM ai_task WHERE task_id=?', (task_id,)).fetchone()
        return self._to_task(r) if r else None

    def latest_for_record(self, record_id):
        with self._conn() as c:
            r = c.execute('SELECT * FROM ai_task WHERE record_id=? '
                          'ORDER BY created_at DESC, rowid DESC LIMIT 1',
                          (record_id,)).fetchone()
        return self._to_task(r) if r else None

    def latest(self):
        with self._conn() as c:
            r = c.execute('SELECT * FROM ai_task ORDER BY created_at DESC, rowid DESC '
                          'LIMIT 1').fetchone()
        return self._to_task(r) if r else None

    def list_recent(self, n=10):
        with self._conn() as c:
            rows = c.execute('SELECT * FROM ai_task ORDER BY created_at DESC, rowid DESC '
                             'LIMIT ?', (n,)).fetchall()
        return [self._to_task(r) for r in rows]

    def count_by_state(self):
        with self._conn() as c:
            return dict(c.execute('SELECT state, COUNT(*) FROM ai_task GROUP BY state')
                        .fetchall())

    # ---------- 恢复与清理 ----------
    def mark_interrupted(self):
        """程序启动时调用：上一轮没走完的任务标记为“已中断”。返回被标记的条数。"""
        with self._conn() as c:
            cur = c.execute("UPDATE ai_task SET state=?, updated_at=? "
                            "WHERE state IN (?, ?)",
                            (INTERRUPTED, time.strftime('%Y-%m-%d %H:%M:%S'),
                             WAITING, RUNNING))
            return cur.rowcount

    def cleanup(self, days=DEFAULT_RETENTION_DAYS):
        """删除超过保留期的**已结束**任务（waiting/running 不动）。"""
        cutoff = time.strftime('%Y-%m-%d %H:%M:%S',
                               time.localtime(time.time() - days * 86400))
        with self._conn() as c:
            cur = c.execute(
                'DELETE FROM ai_task WHERE updated_at < ? AND state IN (?,?,?,?)',
                (cutoff, SUCCESS, FAILED, CANCELLED, INTERRUPTED))
            return cur.rowcount

    def _to_task(self, r):
        t = Task(r['record_id'], r['profile'] or 'v2', r['model'] or '',
                 task_id=r['task_id'])
        t.state = r['state']
        t.error_code = r['error_code'] or ''
        t.error_msg = r['error_msg'] or ''
        t.result = json.loads(r['result_json']) if r['result_json'] else None
        t.elapsed_ms = r['elapsed_ms'] or 0.0
        t.tokens = r['tokens'] or 0
        t.adopted = bool(r['adopted'])
        t.late_result = bool(r['late_result'])
        t.created_at = r['created_at']
        t.updated_at = r['updated_at']
        return t
