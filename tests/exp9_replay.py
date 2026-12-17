# -*- coding: utf-8 -*-
"""实验10 对实验9 的离线回归：用新规则重判已保存的真实输出。

实验9 的三版本结果是用真实模型跑出来的（results.json 里保存了字段）。
实验10 修改了 schema.BANNED 并新增了“JSON 之外解读句”检查，因此需要检查
这些新规则是否会把实验9 中原本通过的用例改成不通过。
不重新调用模型，只重放已保存的输出。
"""
import glob
import json
import os
import sys

WS = r'C:\Users\35004\Desktop\1'
sys.path.insert(0, WS)

from dreamjournal.prototype import schema


def check(prefix):
    dirs = sorted(glob.glob(os.path.join(WS, 'rag_data', 'exp9', prefix + '_2026*')))
    if not dirs:
        return None
    with open(os.path.join(dirs[-1], 'results.json'), encoding='utf-8') as f:
        data = json.load(f)
    total = len(data['rows'])
    flipped = []
    for r in data['rows']:
        if not r.get('auto_passed'):
            continue
        obj = {'information_density': r.get('density'), 'fields': r.get('fields') or []}
        clean, errs = schema.check_schema(obj)
        banned = schema.scan_banned(' '.join(f.get('label', '') for f in (r.get('fields') or [])))
        if errs or banned:
            flipped.append({'case_id': r['case_id'], 'errors': errs[:2],
                            'banned': banned})
    return {'dir': os.path.basename(dirs[-1]), 'total': total,
            'passed_before': sum(1 for r in data['rows'] if r.get('auto_passed')),
            'would_fail_now': flipped}


print('=' * 72)
print('实验9 已保存输出在实验10 新规则下的重判')
print('=' * 72)
for prefix in ('baseline', 'round1', 'round2'):
    r = check(prefix)
    if not r:
        continue
    print('%-12s 原通过 %d/%d ｜ 新规则下会被拒 %d 条 %s'
          % (prefix, r['passed_before'], r['total'], len(r['would_fail_now']),
             r['would_fail_now'] if r['would_fail_now'] else ''))
print('结论：%s' % ('无用例因新规则从通过变为不通过'
                    if all(not check(p)['would_fail_now']
                           for p in ('baseline', 'round1', 'round2')) else '存在回退，需逐条分析'))
