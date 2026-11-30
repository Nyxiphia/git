# -*- coding: utf-8 -*-
"""结果查看窗口（实验7 2.4 的“展示”环节）。

原型的主链路是命令行的，结果只有一段文本。为了能一眼看出“抽出了什么、
哪几个与金标准对得上、置信度多少”，补一个只读的查看窗口。

数据来源：
  · 解析结果：`rag_data/exp7_eval.json`（真实模型跑评测时留下的结果，无需联网）；
  · 输入原文：`eval/exp7_cases.json`（评测集里带原文与金标准）。
两处都拿不到时明确提示，不显示假数据。

表格里同时给出**严格匹配**（类型+标签全等）与**宽松匹配**（忽略类型、标签字符
重合 ≥0.5）两列——因为中文标签同义不同词很常见，只看严格匹配会把“抽到了但叫法
不同”误判成完全失败。
"""
import json
import os
import tkinter as tk
from tkinter import ttk

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EVAL_PATH = os.path.join(ROOT, 'rag_data', 'exp7_eval.json')
CASES_PATH = os.path.join(ROOT, 'eval', 'exp7_cases.json')
FIELD_CN = {'emotion': '情绪', 'character': '人物', 'scene': '场景', 'symbol': '意象'}
BG = '#f5f7fa'
THRESH_LOOSE = 0.5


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


def _gold_of(case_id):
    """从评测集取金标准与原文。"""
    if not os.path.isfile(CASES_PATH):
        return [], ''
    with open(CASES_PATH, encoding='utf-8') as f:
        data = json.load(f)
    for c in data.get('cases') or []:
        if c.get('id') == case_id:
            return c.get('gold') or [], c.get('raw_text') or ''
    return [], ''


def _candidate_files():
    """优先当前结果，其次是被覆盖前留下的备份（新的在前）。"""
    yield EVAL_PATH
    import glob
    pat = os.path.join(ROOT, 'rag_data', 'exp7_eval_prev-*.json')
    for p in sorted(glob.glob(pat), reverse=True):
        yield p


def load_case_from_eval(case_id, profile='v2'):
    """从评测结果里取某个样例的某方案结果。返回 (row, when) 或 (None, 原因)。"""
    if not os.path.isfile(EVAL_PATH):
        return None, '没有评测结果文件，请先运行 eval'
    tried, why = [], []
    for path in _candidate_files():
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        tried.append(os.path.basename(path))
        block = (data.get('methods') or {}).get(profile)
        if not block:
            why.append('%s 里没有方案 %s' % (os.path.basename(path), profile))
            continue
        for row in block.get('rows') or []:
            if row.get('id') == case_id:
                return row, data.get('when', '')
        why.append('%s 里没有样例 %s' % (os.path.basename(path), case_id))
    return None, ('；'.join(why) if why else '没有可用的评测结果（试过：%s）'
                  % ', '.join(tried))


def _match_info(row, gold):
    """为每个预测字段算出严格/宽松两种匹配结果。"""
    strict_gold = {(g['field_type'], g['label']) for g in gold}
    out = []
    for p in row.get('pred') or []:
        ft, lb = p.get('field_type'), p.get('label')
        strict = (ft, lb) in strict_gold
        best, best_g = 0.0, ''
        for g in gold:
            j = _jaccard(lb, g['label'])
            if j > best:
                best, best_g = j, g['label']
        loose = best >= THRESH_LOOSE
        out.append({'type': ft, 'label': lb,
                    'conf': float(p.get('confidence') or 0),
                    'strict': strict, 'loose': loose,
                    'best': best_g, 'best_j': best})
    return out


def build_window(root, case_id, profile='v2'):
    """把一次解析结果铺成一屏。返回 True 表示成功构建。"""
    row, extra = load_case_from_eval(case_id, profile)
    if row is None:
        tk.Label(root, text='无法显示：%s' % extra, font=('Microsoft YaHei', 12),
                 bg=BG, fg='#c0392b').pack(pady=40)
        return False

    gold_from_cases, raw_text = _gold_of(case_id)
    gold = row.get('gold') or gold_from_cases

    root.title('原型结果查看 —— %s（%s）' % (case_id, profile))
    root.geometry('1180x760')
    root.configure(bg=BG)

    head = tk.Frame(root, bg='#e6e6e6')
    head.pack(fill='x')
    tk.Label(head, text='核心 AI 能力原型 · 结果查看', font=('Microsoft YaHei', 13, 'bold'),
             bg='#e6e6e6').pack(side='left', padx=14, pady=8)
    tk.Label(head, text='模型 deepseek-chat ｜ 配置 config/exp7_%s.json' % profile,
             font=('Microsoft YaHei', 9), bg='#e6e6e6', fg='#666').pack(side='right',
                                                                         padx=14)

    body = tk.Frame(root, bg=BG)
    body.pack(fill='both', expand=True, padx=10, pady=8)

    left = tk.LabelFrame(body, text='① 输入（梦境自由文本）',
                         font=('Microsoft YaHei', 10), bg=BG)
    left.pack(side='left', fill='both', expand=True, padx=(0, 8))
    txt = tk.Text(left, height=7, font=('Microsoft YaHei', 11), wrap='word',
                  bg='#ffffff', relief='solid', borderwidth=1)
    txt.pack(fill='both', expand=True, padx=6, pady=6)
    txt.insert('1.0', raw_text or '（评测集里找不到这条样例的原文）')
    txt.config(state='disabled')

    right = tk.Frame(body, bg=BG)
    right.pack(side='left', fill='both', expand=True)

    tb = tk.LabelFrame(right, text='② 解析结果（字段）', font=('Microsoft YaHei', 10), bg=BG)
    tb.pack(fill='both', expand=True)

    cols = ('type', 'label', 'conf', 'pending', 'strict', 'loose')
    tv = ttk.Treeview(tb, columns=cols, show='headings', height=8)
    for c, w, t in zip(cols, (80, 170, 80, 80, 120, 190),
                       ('类型', '标签', '置信度', '待确认', '严格匹配', '宽松匹配（最接近的金标准）')):
        tv.heading(c, text=t)
        tv.column(c, width=w, anchor='center' if c != 'loose' else 'w')
    tv.tag_configure('hit', background='#e8f6ec')
    tv.tag_configure('loose', background='#fff9e6')
    tv.tag_configure('miss', background='#fdf0ef')

    matched = _match_info(row, gold)
    n_strict = sum(1 for m in matched if m['strict'])
    n_loose = sum(1 for m in matched if m['loose'])
    for m in matched:
        if m['strict']:
            tag, s_txt, l_txt = 'hit', '命中 ✓', '≈ %s（%.1f）' % (m['best'], m['best_j'])
        elif m['loose']:
            tag, s_txt, l_txt = 'loose', '未命中', '≈ %s（%.1f）' % (m['best'], m['best_j'])
        else:
            tag, s_txt, l_txt = 'miss', '未命中', ('≠ %s（%.1f）' % (m['best'], m['best_j'])
                                                 if m['best'] else '无对应')
        tv.insert('', 'end', values=(FIELD_CN.get(m['type'], m['type']), m['label'],
                                     '%.2f' % m['conf'],
                                     '是' if m['conf'] < 0.6 else '否',
                                     s_txt, l_txt), tags=(tag,))
    tv.pack(fill='both', expand=True, padx=6, pady=6)

    info = tk.LabelFrame(right, text='③ 与金标准比对 / 运行指标',
                         font=('Microsoft YaHei', 10), bg=BG)
    info.pack(fill='both', expand=True, pady=(8, 0))
    lines = [
        '状态：%s　｜　信息量：%s　｜　耗时：%.0f ms　｜　tokens：%s'
        % (row.get('status'), row.get('density'), row['latency_ms'],
           (row.get('usage') or {}).get('total_tokens', '-')),
        '严格匹配：P=%.2f  R=%.2f  F1=%.2f　｜　本屏统计：严格命中 %d 个、宽松命中 %d 个'
        '（共预测 %d 个）'
        % (row.get('p', 0), row.get('r', 0), row.get('f1', 0),
           n_strict, n_loose, len(matched)),
        '金标准：%s' % ('、'.join('%s/%s' % (FIELD_CN.get(g['field_type'], g['field_type']),
                                          g['label']) for g in gold) or '（空——应弃权）'),
    ]
    if row.get('error'):
        lines.append('错误：%s' % row['error'][:120])
    for ln in lines:
        tk.Label(info, text=ln, font=('Microsoft YaHei', 10), bg=BG, anchor='w',
                 justify='left', wraplength=560).pack(fill='x', padx=8, pady=2)

    tk.Label(root, text='数据来源：rag_data/exp7_eval.json（%s 实测）＋ eval/exp7_cases.json（原文与金标准）'
             % (extra or '时间未知'),
             font=('Microsoft YaHei', 9), bg=BG, fg='#777').pack(anchor='w', padx=14,
                                                                pady=(0, 6))
    return True
