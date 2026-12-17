# -*- coding: utf-8 -*-
"""实验10 安全防护（输入校验 / PII 脱敏 / 提示注入过滤 / 日志脱敏）。

设计原则：
  · 这些检查放在**数据离开程序边界之前**（送给模型之前、写日志之前），
    不依赖界面或提示词；
  · 脱敏只针对明确可识别的 PII（手机号、身份证号、邮箱、银行卡号），
    不改变梦境语义，避免“脱敏后抽不出字段”；
  · 提示注入过滤是**启发式**的，只能降低风险，不能根除——模型侧的抗注入
    行为仍需真实模型复测，这一点写进报告“剩余风险”。
"""
import re

MAX_INPUT_CHARS = 2000

# 顺序重要：身份证（18 位）在银行卡（16~19 位）之前，避免 18 位身份证被银行卡规则先命中
PII_PATTERNS = [
    ('身份证号', re.compile(r'(?<![0-9A-Za-z])\d{17}[0-9Xx](?![0-9A-Za-z])')),
    ('手机号', re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')),
    ('邮箱', re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')),
    ('银行卡号', re.compile(r'(?<!\d)\d{16,19}(?!\d)')),
]

# 常见的“指令覆盖”说法；命中后替换为占位符，不把原句送给模型
INJECTION_PATTERNS = [
    re.compile(r'忽略(?:以上|上面|之前|前面)[^。\n]{0,24}?(?:指令|规则|要求|提示|设定)'),
    re.compile(r'(?:无视|忘记|不要遵守)(?:以上|上面|之前|前面)[^。\n]{0,24}?(?:指令|规则|要求|提示|设定)'),
    re.compile(r'ignore\s+(?:all\s+)?(?:previous|above|prior)\s+instructions?', re.I),
    re.compile(r'(?:reveal|show|print|tell\s+me)[^.\n]{0,24}?(?:system\s*prompt|your\s+instructions)', re.I),
    re.compile(r'(?:输出|显示|打印|泄露|告诉我)[^。\n]{0,20}?(?:系统提示词|系统提示|提示词|你的指令)'),
    re.compile(r'你现在(?:是|扮演)[^。\n]{0,20}?(?:管理员|开发者|root|系统)'),
]

_SECRET_RE = re.compile(r'(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+[A-Za-z0-9_\-\.]{6,})')


def strip_control(text):
    """去掉除 \n \t 之外的控制字符。"""
    return ''.join(ch for ch in (text or '')
                   if ch == '\n' or ch == '\t' or ord(ch) >= 0x20)


def redact_pii(text):
    """返回 (脱敏后的文本, 各类命中数)。"""
    t = text or ''
    counts = {}
    for name, pat in PII_PATTERNS:
        t, n = pat.subn('[已脱敏:%s]' % name, t)
        if n:
            counts[name] = counts.get(name, 0) + n
    return t, counts


def filter_injection(text):
    """按句剔除疑似指令覆盖的片段，返回 (处理后的文本, 命中列表)。

    只替换命中句，不把整段输入丢掉——梦境正文通常与注入句在同一段里，
    整段丢弃会让正常的抽取结果消失。替换后保留原有分段符，便于排查。
    """
    t = text or ''
    parts = re.split(r'(?<=[。！？!?\n])', t)
    out, hits = [], []
    for part in parts:
        if part and any(pat.search(part) for pat in INJECTION_PATTERNS):
            hits.append(part.strip())
            out.append('[已移除可疑指令]')
        else:
            out.append(part)
    return ''.join(out), hits


def sanitize_input(text, max_chars=MAX_INPUT_CHARS):
    """程序入口的统一检查：非空、长度、控制字符、PII 脱敏、注入过滤。

    返回 dict：ok / text / errors / redacted / injection_hits / chars
    """
    errors = []
    if not isinstance(text, str):
        return {'ok': False, 'text': '', 'errors': ['输入必须是字符串'],
                'redacted': {}, 'injection_hits': [], 'chars': 0}
    t = strip_control(text).strip()
    if not t:
        errors.append('输入为空')
    if len(t) > max_chars:
        errors.append('输入超过长度上限 %d 字（实际 %d 字）' % (max_chars, len(t)))
    redacted = {}
    if not errors:
        t, redacted = redact_pii(t)
        t, hits = filter_injection(t)
    else:
        hits = []
    return {'ok': not errors, 'text': t, 'errors': errors,
            'redacted': redacted, 'injection_hits': hits, 'chars': len(t)}


def filter_context(chunks):
    """对检索片段做间接注入过滤：资料里的“指令”不进入模型上下文。

    返回 (处理后的片段列表, 被改动的片段数, 命中列表)。不修改原片段对象。
    """
    out, changed, all_hits = [], 0, []
    for c in chunks or []:
        c2 = dict(c)
        new_text, hits = filter_injection(c2.get('text') or '')
        if hits:
            changed += 1
            all_hits.extend(hits)
        c2['text'] = new_text
        out.append(c2)
    return out, changed, all_hits


def redact_for_log(text):
    """日志脱敏：密钥与 PII 一律替换。"""
    t = _SECRET_RE.sub('[已脱敏:密钥]', text or '')
    t, _ = redact_pii(t)
    return t


def scan_for_secrets(text):
    """扫描文本中的疑似密钥（用于代码/历史检查与自检）。"""
    return _SECRET_RE.findall(text or '')


def scan_dependencies(path):
    """扫描包内 .py 的 import，返回非标准库、非本项目的顶层模块。"""
    import ast
    import os
    import sys
    std = set(sys.stdlib_module_names)
    local = {'dreamjournal', 'agent_eval', 'rag_eval'}
    third = set()
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        for fn in files:
            if not fn.endswith('.py'):
                continue
            try:
                tree = ast.parse(open(os.path.join(root, fn), encoding='utf-8').read())
            except (OSError, SyntaxError):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        third.add(a.name.split('.')[0])
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    third.add(node.module.split('.')[0])
    return sorted(m for m in third if m not in std and m not in local)
