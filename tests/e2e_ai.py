# -*- coding: utf-8 -*-
"""实验8 端到端测试（无界面）。

覆盖 2.5 要求的五类情况：正常流程、错误输入、等待/失败、重复操作、数据保存，
外加取消与迟到结果、重启恢复、两个任务交错。全部使用假原型（可控延时/可控错误），
因此结果可复现，不依赖网络。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from dreamjournal import ai_task as S                     # noqa: E402
from dreamjournal.integration import AIJobController, JobError  # noqa: E402
from dreamjournal.services import (RecordService, ReviewService)  # noqa: E402
from dreamjournal.store import DreamRepository            # noqa: E402

TMP = os.path.join(ROOT, 'data', '_e2e_tmp')
_seq = {'n': 0}


def fresh():
    """每个用例一个独立数据库文件——共用同一个文件会被上一个连接锁住（Windows 文件锁）。"""
    _seq['n'] += 1
    os.makedirs(TMP, exist_ok=True)
    db = os.path.join(TMP, 'e2e_%02d.db' % _seq['n'])
    if os.path.exists(db):
        try:
            os.remove(db)
        except PermissionError:
            db = os.path.join(TMP, 'e2e_%02d_%d.db' % (_seq['n'], int(time.time() * 1000)))
    repo = DreamRepository(db)
    repo.init_schema()
    return repo, RecordService(repo), ReviewService(repo), db


class FakeProto:
    """可控的假原型：每次 parse 按脚本返回，可设延时。"""
    mc = {'name': 'fake-model'}

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def parse(self, raw):
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        delay, res = item
        if delay:
            time.sleep(delay)
        out = dict(res)
        out.setdefault('latency_ms', (delay or 0) * 1000)
        out.setdefault('usage', {'total_tokens': 123})
        return out

    def to_db_rows(self, result):
        return [{'field_type': f['field_type'], 'label': f['label'],
                 'confidence': float(f.get('confidence') or 0),
                 'needs_confirm': float(f.get('confidence') or 0) < 0.6,
                 } for f in (result.get('fields') or [])]


def ok_result(*fields):
    return {'status': 'ok', 'information_density': 'high',
            'fields': [{'field_type': t, 'label': l, 'confidence': c}
                       for t, l, c in fields],
            'errors': [], 'raw': '{}', 'repairs': 0}


def fail_result(status, err):
    return {'status': status, 'error': err, 'fields': [],
            'information_density': None, 'errors': [], 'raw': '', 'repairs': 0}


def fresh_db():
    if os.path.isdir(TMP):
        for f in os.listdir(TMP):
            try:
                os.remove(os.path.join(TMP, f))
            except OSError:
                pass
    os.makedirs(TMP, exist_ok=True)


def wait(c, timeout=5.0):
    t0 = time.time()
    while c.busy and time.time() - t0 < timeout:
        time.sleep(0.02)
    if c._thread:
        c._thread.join(timeout)


RESULTS = []


def check(cid, name, cond, detail=''):
    RESULTS.append((cid, name, bool(cond), detail))
    print('  [%s] %-4s %s%s' % ('✓' if cond else '✗', cid, name,
                                ('　→ ' + detail) if detail and not cond else ''))


def case_01_normal():
    print('\nE2E-01 正常流程：解析→采纳→入库')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('我梦见在考试，字都不认识，很着急。')
    proto = FakeProto([(0.05, ok_result(('emotion', '焦虑', 0.9),
                                        ('symbol', '考试', 0.95),
                                        ('symbol', '陌生的字', 0.4)))])
    c = AIJobController(proto, store, rec_s, rev_s)
    task = c.start(rec.id)
    wait(c)
    check('01a', '任务成功', task.state == S.SUCCESS, task.state)
    added, skipped = c.adopt()
    fields = rev_s.list_fields(rec.id)
    check('01b', '字段已入库 3 条', len(fields) == 3, '实际 %d' % len(fields))
    check('01c', '低置信字段标待确认',
          any(f.needs_confirm for f in fields) and
          sum(1 for f in fields if f.needs_confirm) == 1,
          str([(f.label, f.needs_confirm) for f in fields]))
    check('01d', '任务记录 adopted=1', store.get(task.task_id).adopted)
    return repo, rec_s, rev_s


def case_02_empty():
    print('\nE2E-02 错误输入：原文为空')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('占位')          # 先建一条，然后把原文清空，模拟脏数据
    with repo.connect() as conn:
        conn.execute('UPDATE dream_record SET raw_text=? WHERE id=?', ('', rec.id))
    c = AIJobController(FakeProto([(0, ok_result())]), store, rec_s, rev_s)
    try:
        c.start(rec.id)
        check('02a', '空文本被拒绝', False, '竟然启动了任务')
    except JobError as e:
        check('02a', '空文本被拒绝', True, str(e)[:30])
    check('02b', '未创建任务', store.count_by_state().get(S.WAITING, 0) == 0,
          str(store.count_by_state()))


def case_03_short():
    print('\nE2E-03 错误输入：文本过短（原型返回 too_short）')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦。')
    proto = FakeProto([(0, fail_result('too_short', '输入只有 2 字，少于最小长度 6'))])
    c = AIJobController(proto, store, rec_s, rev_s)
    task = c.start(rec.id)
    wait(c)
    check('03a', '状态为 failed', task.state == S.FAILED, task.state)
    check('03b', '错误码为 too_short', task.error_code == 'too_short', task.error_code)
    check('03c', '错误信息可展示', '少于最小长度' in (task.error_msg or ''), task.error_msg)


def case_04_timeout():
    print('\nE2E-04 失败：模型超时')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦见一片水，怎么也游不到岸。')
    proto = FakeProto([(0, fail_result('call_failed', 'LLMTimeout: 请求超时（60s）'))])
    c = AIJobController(proto, store, rec_s, rev_s)
    task = c.start(rec.id)
    wait(c)
    check('04a', '状态为 failed', task.state == S.FAILED, task.state)
    check('04b', '错误码 call_failed', task.error_code == 'call_failed', task.error_code)
    check('04c', '可重试（未采纳、未写库）', len(rev_s.list_fields(rec.id)) == 0)


def case_05_schema():
    print('\nE2E-05 失败：输出校验不通过')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦见楼梯，一直往上走。')
    proto = FakeProto([(0, fail_result('schema_invalid',
                                       '第 1 个字段 的 field_type “x” 不在枚举内'))])
    c = AIJobController(proto, store, rec_s, rev_s)
    task = c.start(rec.id)
    wait(c)
    check('05a', '状态为 failed', task.state == S.FAILED)
    check('05b', '错误码 schema_invalid', task.error_code == 'schema_invalid',
          task.error_code)


def case_06_duplicate():
    print('\nE2E-06 重复操作：连点两次')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('有人追我，我跑进走廊。')
    c = AIJobController(FakeProto([(0.3, ok_result(('emotion', '恐惧', 0.8)))]),
                        store, rec_s, rev_s)
    c.start(rec.id)
    try:
        c.start(rec.id)
        check('06a', '第二次提交被拒绝', False, '第二次竟然也启动了')
    except JobError as e:
        check('06a', '第二次提交被拒绝', True, str(e)[:26])
    wait(c)
    check('06b', '仍只有一个任务', len(store.list_recent(10)) == 1,
          '任务数 %d' % len(store.list_recent(10)))


def case_07_cancel_late():
    print('\nE2E-07 取消 + 迟到结果')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦见海水涨上来，我在楼顶看。')
    c = AIJobController(FakeProto([(0.4, ok_result(('symbol', '水', 0.9)))]),
                        store, rec_s, rev_s)
    task = c.start(rec.id)
    time.sleep(0.05)
    c.cancel()
    check('07a', '取消后状态为 cancelled', task.state == S.CANCELLED, task.state)
    time.sleep(0.6)                       # 等迟到的结果回来
    reloaded = store.get(task.task_id)
    check('07b', '迟到结果被丢弃', reloaded.result is None, str(reloaded.result)[:40])
    check('07c', '迟到被记录 late_result=1', reloaded.late_result, '')
    check('07d', '未写入任何字段', len(rev_s.list_fields(rec.id)) == 0)


def case_08_adopt_idempotent():
    print('\nE2E-08 数据保存：重复采纳幂等')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦见考试，考的是完全不会的科目。')
    c = AIJobController(FakeProto([(0, ok_result(('symbol', '考试', 0.9)))]),
                        store, rec_s, rev_s)
    t = c.start(rec.id)
    wait(c)
    c.adopt()
    n1 = len(rev_s.list_fields(rec.id))
    try:
        c.adopt()
        check('08a', '第二次采纳被拒绝', False, '竟然又写了一遍')
    except JobError:
        check('08a', '第二次采纳被拒绝', True)
    n2 = len(rev_s.list_fields(rec.id))
    check('08b', '字段数没有翻倍', n1 == n2, '%d → %d' % (n1, n2))


def case_09_restore():
    print('\nE2E-09 刷新/重启：未完成任务标记为中断')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦见赶不上火车。')
    t = S.Task(rec.id)
    store.save(t)
    store.set_state(t, S.RUNNING)
    n, last = AIJobController(FakeProto([(0, ok_result())]), store,
                              rec_s, rev_s).restore()
    check('09a', '有 1 个任务被标记中断', n == 1, 'n=%d' % n)
    check('09b', '最新任务状态为 interrupted',
          last is not None and last.state == S.INTERRUPTED,
          last.state if last else 'None')


def case_10_interleave():
    print('\nE2E-10 两个任务交错：结果不混用')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    r1 = rec_s.create('第一条：梦见水。')
    r2 = rec_s.create('第二条：梦见楼梯。')
    proto = FakeProto([(0.5, ok_result(('symbol', '水', 0.9))),   # 任务 A（会被取消）
                       (0.05, ok_result(('symbol', '楼梯', 0.9)))])  # 任务 B
    c = AIJobController(proto, store, rec_s, rev_s)
    ta = c.start(r1.id)
    time.sleep(0.05)
    c.cancel()                     # 取消 A
    wait(c)
    tb = c.start(r2.id)            # 立刻开始 B
    wait(c)
    time.sleep(0.6)                # 让 A 的迟到结果回来
    labels_b = [f.label for f in rev_s.list_fields(r2.id)]
    labels_a = [f.label for f in rev_s.list_fields(r1.id)]
    check('10a', 'B 的结果是“楼梯”', tb.result and
          tb.result['fields'][0]['label'] == '楼梯',
          str(tb.result)[:60] if tb.result else 'None')
    check('10b', 'A 没有写入任何字段', labels_a == [], str(labels_a))
    check('10c', 'B 未采纳前库里无字段', labels_b == [], str(labels_b))
    c.adopt()
    labels_b = [f.label for f in rev_s.list_fields(r2.id)]
    check('10d', '采纳后只有 B 的字段进入 r2', labels_b == ['楼梯'], str(labels_b))


def case_11_record_missing():
    print('\nE2E-11 错误输入：记录不存在（缺陷 D1 回归）')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    c = AIJobController(FakeProto([(0, ok_result())]), store, rec_s, rev_s)
    try:
        c.start(999999)
        check('11a', '不存在的记录被拒绝', False, '竟然启动了')
    except JobError as e:
        msg = str(e)
        check('11a', '不存在的记录被拒绝', True)
        check('11b', '提示指向“记录不存在”而不是“原文为空”',
              '不存在' in msg and '原文为空' not in msg, msg[:50])
    check('11c', '未创建任务', store.count_by_state().get(S.WAITING, 0) == 0)


def case_12_cancel_twice():
    print('\nE2E-12 重复操作：连续取消两次（缺陷 D2 回归）')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('梦见有人追我。')
    c = AIJobController(FakeProto([(0.4, ok_result(('emotion', '恐惧', 0.9)))]),
                        store, rec_s, rev_s)
    c.start(rec.id)
    time.sleep(0.05)
    c.cancel()
    try:
        c.cancel()
        check('12a', '第二次取消被拒绝', False, '第二次也成功了')
    except JobError as e:
        check('12a', '第二次取消被拒绝', True, str(e)[:30])
    wait(c)


def case_13_empty_result():
    print('\nE2E-13 数据保存：解析结果为空时不能“采纳 0 条”（缺陷 D3 回归）')
    repo, rec_s, rev_s, DB = fresh()
    store = S.TaskStore(DB)
    rec = rec_s.create('记不清了。')
    c = AIJobController(FakeProto([(0, ok_result())]), store, rec_s, rev_s)
    t = c.start(rec.id)
    wait(c)
    try:
        c.adopt()
        check('13a', '空结果采纳被拒绝', False, '竟然采纳成功')
    except JobError as e:
        check('13a', '空结果采纳被拒绝', True, str(e)[:30])
    check('13b', '任务未被标记为已采纳', store.get(t.task_id).adopted is False)
    check('13c', '库里没有字段', len(rev_s.list_fields(rec.id)) == 0)


def main():
    print('=' * 74)
    print('实验8 端到端测试')
    print('=' * 74)
    case_01_normal()
    case_02_empty()
    case_03_short()
    case_04_timeout()
    case_05_schema()
    case_06_duplicate()
    case_07_cancel_late()
    case_08_adopt_idempotent()
    case_09_restore()
    case_10_interleave()
    case_11_record_missing()
    case_12_cancel_twice()
    case_13_empty_result()
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r[2])
    print('\n' + '=' * 74)
    print('合计 %d 个检查点：通过 %d，未通过 %d' % (total, passed, total - passed))
    for cid, name, good, detail in RESULTS:
        if not good:
            print('  未通过 %s %s %s' % (cid, name, detail))
    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
