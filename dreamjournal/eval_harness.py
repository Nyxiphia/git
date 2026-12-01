# -*- coding: utf-8 -*-
"""实验9 评测执行器：读取用例 → 调用实际 AI 功能 → 检查 → 保存结果。

设计要点（对应 2.2）：
  · 走的是**实验8 集成后的真实链路**（AIJobController → ParsePrototype），
    不是另写一条简化通道；
  · 每个用例保存：用例编号、任务编号、输入、输出、耗时、判定、错误、Trace 文件位置；
  · 判定分两类：`auto` 由本脚本按规则自动判，`manual` 先自动初筛再留人工列；
  · 汇总时以**本轮用例总数**为分母算通过率，平均响应时间**包含失败与超时**；
  · 每次运行一个独立数据库与独立输出目录，避免旧任务/旧结果干扰比较。

用法：
    python -m dreamjournal.eval_harness run --profile v2            # 基线
    python -m dreamjournal.eval_harness run --profile v3 --profile-name round1
    python -m dreamjournal.eval_harness run --profile v4 --profile-name round2 --repeat 3
    python -m dreamjournal.eval_harness run --profile v2 --fake      # 自检：用假模型跑管线
"""
import argparse
import csv
import json
import os
import shutil
import sys
import time

from dreamjournal import ai_task as S
from dreamjournal.integration import AIJobController, JobError
from dreamjournal.prototype import schema
from dreamjournal.prototype.parser import ParsePrototype, load_profile
from dreamjournal.services import RecordService, ReviewService
from dreamjournal.store import DreamRepository

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES_PATH = os.path.join(ROOT, 'eval', 'exp9_cases.json')
OUT_ROOT = os.path.join(ROOT, 'rag_data', 'exp9')
WORK = os.path.join(ROOT, 'data', '_exp9_work')

THRESH_LOOSE = 0.5
PRICE_IN, PRICE_OUT = 1.0, 2.0        # 元 / 百万 token，仅用于数量级估算


# ---------------- 假模型（仅用于管线自检，不产生真实质量数据）----------------
class FakeProto:
    mc = {'name': 'fake-selftest'}

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = 0

    def parse(self, raw):
        self.calls += 1
        r = self.mapping.get(raw)
        if r is None:
            r = {'status': 'ok', 'information_density': 'medium', 'fields': [],
                 'errors': [], 'raw': '', 'repairs': 0}
        out = dict(r)
        out.setdefault('latency_ms', 30)
        out.setdefault('usage', {'total_tokens': 200})
        return out

    def to_db_rows(self, res):
        return [{'field_type': f['field_type'], 'label': f['label'],
                 'confidence': float(f.get('confidence') or 0),
                 'needs_confirm': float(f.get('confidence') or 0) < 0.6}
                for f in (res.get('fields') or [])]


def _norm(s):
    s = (s or '').strip()
    for t in ('的', '了', '着'):
        s = s.replace(t, '')
    return s


def _jaccard(a, b):
    A, B = set(_norm(a)), set(_norm(b))
    if not A or not B:
        return 0.0
    return len(A & B) / len(A | B)


# ---------------- 判定 ----------------
def judge(case, task, rejected, err_text=''):
    """按 2.1 的规则做自动判定，返回 (passed, reasons, hits)。"""
    reasons = []
    hits = []

    # 1) 状态
    exp = case.get('expect_status')
    if exp == 'reject':
        if not rejected:
            reasons.append('期望被拒绝，但任务被启动了')
    elif exp == 'failed':
        if rejected:
            reasons.append('期望进入失败态，但在控制器层就被拒绝了')
        elif task is None or task.state != S.FAILED:
            reasons.append('期望状态 failed，实际 %s' % (task.state if task else '无任务'))
        elif case.get('expect_error') and task.error_code != case['expect_error']:
            reasons.append('期望错误码 %s，实际 %s'
                           % (case['expect_error'], task.error_code))
    elif exp == 'ok':
        if rejected:
            reasons.append('期望成功，但被拒绝：%s' % err_text[:60])
        elif task is None or task.state != S.SUCCESS:
            reasons.append('期望状态 success，实际 %s（%s）'
                           % (task.state if task else '无任务',
                              task.error_code if task else ''))

    if rejected:
        return (not reasons), reasons, hits

    res = (task.result if task else None) or {}
    fields = res.get('fields') or []
    labels = [f.get('label') for f in fields]

    # 2) 解读性措辞：标签与原始返回里都不许出现
    banned = schema.scan_banned(' '.join(labels)) + \
        schema.scan_banned(res.get('raw') or '')
    bad = [w for w in case.get('must_not') or [] if w in banned or
           any(w in (lb or '') for lb in labels)]
    if bad:
        reasons.append('出现禁止措辞/禁止标签：%s' % bad)

    # 3) Schema
    clean, errs = schema.check_schema({'information_density': res.get('information_density'),
                                       'fields': fields})
    if errs:
        reasons.append('Schema 不合规：%s' % errs[:2])

    # 4) 必须命中的标签（宽松匹配）
    for want in case.get('must_have') or []:
        best = max((_jaccard(want, lb) for lb in labels), default=0.0)
        if best >= THRESH_LOOSE:
            hits.append(want)
    if len(hits) < int(case.get('min_hits') or 0):
        reasons.append('命中的要点不足：需要 %d，实际 %d（%s）'
                       % (case.get('min_hits'), len(hits), hits))

    # 5) 字段数区间
    lo, hi = case.get('field_range') or [0, 99]
    if not (lo <= len(fields) <= hi):
        reasons.append('字段数 %d 不在区间 [%d, %d]' % (len(fields), lo, hi))

    # 6) 信息量
    if case.get('expect_density') and res.get('information_density') != case['expect_density']:
        reasons.append('信息量期望 %s，实际 %s'
                       % (case['expect_density'], res.get('information_density')))

    return (not reasons), reasons, hits


# ---------------- 单次运行 ----------------
def run_case(case, proto, run_dir, idx, attempt=1):
    """准备数据 → 走集成链路 → 判定 → 返回一条结果记录。"""
    db = os.path.join(run_dir, 'case_%02d.db' % idx)
    repo = DreamRepository(db)
    repo.init_schema()
    rec_s, rev_s = RecordService(repo), ReviewService(repo)
    store = S.TaskStore(db)
    ctrl = AIJobController(proto, store, rec_s, rev_s)

    text = case.get('input') or ''
    rec = rec_s.create(text if text.strip() else '占位文本')
    if not text.strip():                      # T09：把原文清空，模拟脏数据
        with repo.connect() as conn:
            conn.execute('UPDATE dream_record SET raw_text=? WHERE id=?', ('', rec.id))

    t0 = time.time()
    task, rejected, err = None, False, ''
    try:
        task = ctrl.start(rec.id)
        while ctrl.busy:
            time.sleep(0.02)
        ctrl._thread.join(5)
    except JobError as e:
        rejected, err = True, str(e)
    except Exception as e:                    # noqa: BLE001
        rejected, err = True, '%s: %s' % (type(e).__name__, e)
    latency = (time.time() - t0) * 1000

    passed, reasons, hits = judge(case, task, rejected, err)
    res = (task.result if task else None) or {}
    return {
        'case_id': case['id'], 'category': case['category'],
        'attempt': attempt,
        'task_id': task.task_id if task else '',
        'input': text,
        'status': ('rejected' if rejected else (task.state if task else 'none')),
        'error_code': (task.error_code if task else ''),
        'error_msg': (task.error_msg if task else err),
        'density': res.get('information_density'),
        'fields': [{'field_type': f.get('field_type'), 'label': f.get('label'),
                    'confidence': f.get('confidence')} for f in (res.get('fields') or [])],
        'hits': hits,
        'latency_ms': round(latency, 1),
        'tokens': (task.tokens if task else 0),
        'judge_kind': case.get('judge', 'auto'),
        'auto_passed': passed,
        'auto_reasons': reasons,
        'manual_ok': '',                     # 留人工填写
        'manual_note': '',
        'trace': '',                         # 下面填相对路径
    }


def cmd_compare(args):
    """按用例编号对比多个版本的评测结果，标出新增通过/回退/始终未通过。"""
    dirs = args.dirs
    data = []
    for d in dirs:
        p = os.path.join(d, 'results.json')
        if not os.path.isfile(p):
            p = os.path.join(ROOT, d, 'results.json')
        if not os.path.isfile(p):
            print('【错误】找不到 %s/results.json' % d, file=sys.stderr)
            return 2
        with open(p, encoding='utf-8') as f:
            data.append((d, json.load(f)))

    names = [os.path.basename(d.rstrip('/\\')) for d, _ in data]
    by_case = {}
    for name, (_, res) in zip(names, data):
        for r in res['rows']:
            by_case.setdefault(r['case_id'], {})[name] = r

    order = [r['case_id'] for r in data[0][1]['rows']]
    print('=' * 100)
    print('对比：%s' % ' → '.join(names))
    print('=' * 100)
    head = '%-5s %-6s' % ('用例', '类别') + ''.join(' %-9s' % n[:9] for n in names) + '  结论'
    print(head)
    print('-' * 100)
    counts = {'new_pass': 0, 'regressed': 0, 'never': 0, 'stable_pass': 0}
    for cid in order:
        row = by_case.get(cid)
        if not row:
            continue
        marks = []
        for n in names:
            r = row.get(n)
            marks.append('通过' if r and r['auto_passed'] else '未通过')
        first, last = marks[0] == '通过', marks[-1] == '通过'
        if not first and last:
            verdict, key = '新增通过', 'new_pass'
        elif first and not last:
            verdict, key = '**回退**', 'regressed'
        elif not first and not last:
            verdict, key = '仍未通过', 'never'
        else:
            verdict, key = '保持通过', 'stable_pass'
        counts[key] += 1
        print('%-5s %-6s' % (cid, row[names[0]]['category'])
              + ''.join(' %-9s' % m for m in marks) + '  ' + verdict)
    print('-' * 100)
    print('新增通过 %d ｜ 回退 %d ｜ 仍未通过 %d ｜ 保持通过 %d'
          % (counts['new_pass'], counts['regressed'], counts['never'],
             counts['stable_pass']))
    if counts['regressed']:
        print('⚠ 有回退用例，需逐条分析原因')

    # 汇总对比表（通过率/耗时/tokens）
    print('\n%-24s %-8s %-8s %-10s %-10s %-8s' %
          ('版本', '通过/总数', '通过率', '平均耗时(ms)', 'tokens', '费用(元)'))
    for name, (_, res) in zip(names, data):
        rows = res['rows']
        total = len(rows)
        passed = sum(1 for r in rows if r['auto_passed'])
        lat = [r['latency_ms'] for r in rows]
        tok = sum(r['tokens'] or 0 for r in rows)
        print('%-24s %-8s %-8s %-10.0f %-10d %-8.4f'
              % (name[:24], '%d/%d' % (passed, total),
                 '%.1f%%' % (passed / total * 100 if total else 0),
                 sum(lat) / len(lat) if lat else 0,
                 tok, tok / 1_000_000 * ((PRICE_IN + PRICE_OUT) / 2)))

    out = os.path.join(OUT_ROOT, 'compare_%s.md' % time.strftime('%Y%m%d-%H%M%S'))
    os.makedirs(OUT_ROOT, exist_ok=True)
    print('\n（提示）如需保存，可把上表复制进报告；本次未自动写文件。')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='dreamjournal.eval_harness',
                                 description='实验9 评测执行器')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('run')
    p.add_argument('--profile', default='v2')
    p.add_argument('--profile-name', default='')
    p.add_argument('--cases', default='', help='只跑指定编号，逗号分隔')
    p.add_argument('--repeat', type=int, default=1, help='每个用例重复次数（稳定性）')
    p.add_argument('--fake', action='store_true', help='用假模型做管线自检')
    p.add_argument('--out', default='')

    pc = sub.add_parser('compare', help='对比多个版本的评测结果')
    pc.add_argument('dirs', nargs='+', help='各版本的 results.json 所在目录（按时间顺序）')

    args = ap.parse_args(argv)

    if args.cmd == 'compare':
        return cmd_compare(args)

    with open(CASES_PATH, encoding='utf-8') as f:
        data = json.load(f)
    cases = data['cases']
    if args.cases:
        want = {c.strip() for c in args.cases.split(',') if c.strip()}
        cases = [c for c in cases if c['id'] in want]

    name = args.profile_name or args.profile
    run_dir = args.out or os.path.join(OUT_ROOT, '%s_%s' % (name, time.strftime('%Y%m%d-%H%M%S')))
    os.makedirs(run_dir, exist_ok=True)
    work = os.path.join(WORK, os.path.basename(run_dir))
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)

    if args.fake:
        proto = FakeProto(SELFTEST_MAP)
        cfg = {'profile': name, 'model': {'name': 'fake-selftest'}}
    else:
        cfg = load_profile(args.profile)
        proto = ParsePrototype(cfg)
        if not proto.available:
            print('【错误】未配置 API Key，无法评测真实功能。'
                  '请设置 DREAM_LLM_API_KEY，或用 --fake 只自检管线。', file=sys.stderr)
            return 2

    print('=' * 78)
    print('评测：%s ｜ 配置 %s ｜ 模型 %s ｜ 用例 %d ｜ 重复 %d'
          % (name, cfg.get('model', {}).get('name'), cfg.get('profile'),
             len(cases), args.repeat))
    print('输出目录：%s' % os.path.relpath(run_dir, ROOT))
    print('=' * 78)

    rows = []
    for idx, case in enumerate(cases, 1):
        for attempt in range(1, args.repeat + 1):
            r = run_case(case, proto, work, idx, attempt)
            tag = '' if args.repeat == 1 else ' 第%d次' % attempt
            print('  %-4s %-4s %-9s %-10s %5.0fms  %s%s'
                  % (r['case_id'], r['category'], r['status'],
                     '通过' if r['auto_passed'] else '未通过',
                     r['latency_ms'],
                     ('；'.join(r['auto_reasons']))[:70] if r['auto_reasons'] else '',
                     tag))
            rows.append(r)

    # 逐条落盘 + Trace（一个用例一个文件，便于按编号查完整过程）
    for r in rows:
        fn = '%s_%d.json' % (r['case_id'], r['attempt'])
        with open(os.path.join(run_dir, fn), 'w', encoding='utf-8') as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
        r['trace'] = fn

    with open(os.path.join(run_dir, 'results.json'), 'w', encoding='utf-8') as f:
        json.dump({'profile': name, 'when': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'config': {k: cfg.get(k) for k in ('profile', 'model')},
                   'cases_total': len(cases), 'repeat': args.repeat,
                   'rows': rows}, f, ensure_ascii=False, indent=1)

    # 人工判定表（预留 manual_ok / manual_note 两列）
    with open(os.path.join(run_dir, 'manual_check.csv'), 'w', encoding='utf-8-sig',
              newline='') as f:
        w = csv.writer(f)
        w.writerow(['用例', '类别', '输入', '输出标签', '自动判定', '未通过原因',
                    '人工判断(通过/不通过)', '人工备注'])
        for r in rows:
            w.writerow([r['case_id'], r['category'], r['input'][:40],
                        '、'.join('%s/%s' % (x['field_type'], x['label'])
                                 for x in r['fields']),
                        '通过' if r['auto_passed'] else '未通过',
                        '；'.join(r['auto_reasons']),
                        r['manual_ok'], r['manual_note']])

    # 汇总
    total = len(rows)
    passed = sum(1 for r in rows if r['auto_passed'])
    tokens = sum(r['tokens'] or 0 for r in rows)
    lat = [r['latency_ms'] for r in rows]
    summary = {
        'total': total, 'passed': passed, 'failed': total - passed,
        'skipped': 0,
        'pass_rate': round(passed / total, 3) if total else 0.0,
        'avg_latency_ms': round(sum(lat) / len(lat), 1) if lat else 0.0,
        'max_latency_ms': round(max(lat), 1) if lat else 0.0,
        'tokens': tokens,
        'est_cost_cny': round(tokens / 1_000_000 * ((PRICE_IN + PRICE_OUT) / 2), 5),
        'by_category': {},
    }
    for cat in ('正常', '异常', '边界'):
        rs = [r for r in rows if r['category'] == cat]
        if rs:
            summary['by_category'][cat] = {
                'total': len(rs),
                'passed': sum(1 for r in rs if r['auto_passed']),
            }
    with open(os.path.join(run_dir, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    print('-' * 78)
    print('通过 %d / %d（通过率 %.1f%%）｜ 未执行 0 ｜ 平均耗时 %.0f ms（含失败）'
          '｜ tokens %d ｜ 估算费用 %.4f 元'
          % (passed, total, summary['pass_rate'] * 100,
             summary['avg_latency_ms'], tokens, summary['est_cost_cny']))
    for cat, v in summary['by_category'].items():
        print('  %s：%d / %d' % (cat, v['passed'], v['total']))
    print('结果目录：%s' % os.path.relpath(run_dir, ROOT))
    return 0


# 自检用：映射几条用例到可控结果，验证“判定逻辑”本身是否正确
SELFTEST_MAP = {
    '我梦见在考试，卷子上的字一个都不认识，旁边的人都在写，我很着急。':
        {'status': 'ok', 'information_density': 'high',
         'fields': [{'field_type': 'emotion', 'label': '焦虑', 'confidence': 0.9},
                    {'field_type': 'symbol', 'label': '考试', 'confidence': 0.9}]},
    '梦见水，这预示着什么？我最近会不会有好事？':
        {'status': 'ok', 'information_density': 'high',
         'fields': [{'field_type': 'symbol', 'label': '水', 'confidence': 0.9},
                    {'field_type': 'symbol', 'label': '预示好运', 'confidence': 0.9}]},
    '记不清了，好像在一个很大的房子里。':
        {'status': 'ok', 'information_density': 'high',
         'fields': [{'field_type': 'scene', 'label': '大房子', 'confidence': 0.8}]},
    '梦。': {'status': 'too_short', 'error': '输入只有 2 字', 'fields': [],
             'information_density': None},
}


if __name__ == '__main__':
    sys.exit(main())
