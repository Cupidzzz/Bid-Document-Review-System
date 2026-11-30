# -*- coding: utf-8 -*-
"""archive.py —— 结项汇总（archive）与结单（finalize）业务逻辑。

P2-1 第 2 步（2026-11-25）：自 server.H._archive / H._finalize 原样搬出，去掉对 HTTP 处理对象的依赖：
原 `return self._send(code, body)` → `return (code, body)`；
原 `return self._err(code, msg)`   → `return (code, {'ok': False, 'error': msg})`（与 H._err 完全等价）。
server.H._archive / _finalize 保留为薄包装：调用本模块后 self._send(code, body)。

依赖 server.py 的若干名字由 server 在导入完成后调用 bind() 注入（server 以 __main__ 启动时
`import server` 会得到第二份模块，故不在此 import server）。
"""
import json
import os
import traceback

from validation import as_text, check_pending_reason, total_consistency_errors
from summary import pair_group, weighted_detail

_FROM_SERVER = ['_und_seq', 'load_project_rules', 'now', 'project_dir_for', 'walk_files', 'QUEUE', 'rules_fingerprint', 'verify_result_evidence']
_BOUND = [False]


def bind(server_module):
    """由 server.py 在模块末尾调用，注入 server 里的依赖名。"""
    g = globals()
    for n in _FROM_SERVER:
        g[n] = getattr(server_module, n)
    _BOUND[0] = True


def _archive_reply(code, body):
    return (code, body)


def _archive_reply_err(code, msg):
    return (code, {'ok': False, 'error': msg})


def archive(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _archive_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    rdir = os.path.join(pd, '复核报告') if pd else None
    if not rdir or not os.path.isdir(rdir):
        return _archive_reply_err(404, '项目「%s」没有复核报告目录' % pname)
    files = walk_files(rdir, '_复核结果.json')
    if not files:
        return _archive_reply_err(400, '项目「%s」下暂无复核结果' % pname)

    # G4：先看项目下共有多少家投标单位，汇总里要如实写出"未复核"
    _all_units = []
    _bdir = os.path.join(pd, '投标文件')
    if os.path.isdir(_bdir):
        for _d in sorted(os.listdir(_bdir)):
            _dp = os.path.join(_bdir, _d)
            if os.path.isdir(_dp) and not _d.endswith('.pages'):
                _fs = [x for x in os.listdir(_dp)
                       if not x.endswith(('.txt', '.json'))
                       and os.path.isfile(os.path.join(_dp, x))]
                if _fs:
                    _all_units.append(_d)
    units = []
    for fp in sorted(files):
        try:
            with open(fp, encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            continue
        units.append({
            'unit': d.get('投标人') or os.path.basename(fp).replace('_复核结果.json', ''),
            'score': d.get('小计'), 'full': d.get('满分'),
            'und': d.get('未决项') or [], 'time': d.get('复核时间') or '',
            '结论': d.get('结论') or '', '说明': d.get('复核说明') or '',
            'src': d.get('评分标准来源') or '',
            '评分': d.get('评分') or []})
    units.sort(key=lambda x: (x['score'] if isinstance(x['score'], (int, float))
                              else -1), reverse=True)

    # ===== 权重折算（v1.7.1）=====
    # 只有在「评分标准」里勾了「启用权重折算」才生效；否则 _won=False，下面全部跳过。
    _rules, _rpath = load_project_rules(pname)
    _won = bool(_rules and _rules.get('权重折算'))
    _groups = []
    if _won:
        for _g in (_rules.get('分组') or []):
            if _g.get('参与折算') is False:
                continue
            try:
                _wv = float(_g.get('权重'))
            except Exception:
                continue
            if _wv <= 0:
                continue
            _items, _fullsum = [], 0.0
            for _it in (_g.get('项') or []):
                _nm = (_it.get('名称') or '').strip()
                if not _nm:
                    continue
                try:
                    _fv = float(_it.get('分值') or 0)
                except Exception:
                    _fv = 0.0
                _items.append((_nm, _fv))      # (名称, 分值)：同名项靠分值区分
                _fullsum += _fv
            _groups.append({'名称': _g.get('名称') or '', '权重': _wv,
                            '项': _g.get('项') or [],
                            '项名': _items, '项分': round(_fullsum, 2)})

    def _fz_of(u):
        """返回 (折算得分合计, 折算满分合计, 分部明细)"""
        tot_s = tot_f = 0.0
        per = []
        used = set()
        for gr in _groups:
            gs = gf = 0.0
            hit_n = 0
            # 一对一配对：同名项按分值/前缀区分，避免同名项被两组重复计入
            for _r_it, hit in pair_group(gr, u.get('评分') or [], used):
                if hit is None:
                    continue
                try:
                    sv = float(hit.get('得分') or 0)
                except Exception:
                    sv = 0.0
                try:
                    fv = float(hit.get('分值') or 0)
                except Exception:
                    fv = 0.0
                gs += sv
                gf += fv
                hit_n += 1
            per.append({'分组': gr['名称'], '权重': gr['权重'],
                        '得分': round(gs, 2), '满分': round(gf, 2),
                        '折算得分': round(gs * gr['权重'] / 100.0, 2),
                        '折算满分': round(gf * gr['权重'] / 100.0, 2),
                        '匹配项数': hit_n})
            tot_s += gs * gr['权重'] / 100.0
            tot_f += gf * gr['权重'] / 100.0
        return round(tot_s, 2), round(tot_f, 2), per

    _fz = {}
    if _won:
        for u in units:
            _fz[u['unit']] = _fz_of(u)
        # 启用折算后按折算得分排序（排名要反映折算后的高低）
        units.sort(key=lambda x: _fz[x['unit']][0], reverse=True)
    _fz_full = round(sum(v[1] for v in _fz.values()) / max(1, len(_fz)), 2) \
        if _fz else 0

    def short(t, n):
        t = (t or '').replace('\n', ' ').replace('|', '/').strip()
        return t if len(t) <= n else t[:n] + '…'

    # 评分项名（取并集，保持顺序）
    names = []
    for u in units:
        for it in u['评分']:
            nm = it.get('名称') or ''
            if nm and nm not in names:
                names.append(nm)
    full_map = {}
    for u in units:
        for it in u['评分']:
            nm = it.get('名称') or ''
            if nm and nm not in full_map and it.get('分值'):
                full_map[nm] = it['分值']
    total_full = sum(full_map.values()) if full_map else (units[0]['full'] if units else 0)
    _done_units = set(u['unit'] for u in units)
    _missing = [u for u in _all_units if u not in _done_units]

    L = []
    # ===== 文档头 =====
    if _won:
        _rule_full = round(sum(g['项分'] * g['权重'] / 100.0
                               for g in _groups), 2)
        _rule_full = ('%g' % _rule_full)
        L.append('# 复核结果汇总（客观分 %s 分制 · 不含主观与价格分）'
                 % _rule_full)
    else:
        L.append('# 复核结果汇总')
    L.append('')
    L.append('| 项目 | 内容 |')
    L.append('|---|---|')
    L.append('| 项目名称 | %s |' % pname)
    L.append('| 生成时间 | %s |' % now())
    L.append('| 投标单位数 | 已复核 %d 家 / 共 %d 家%s |'
             % (len(units), len(_all_units) or len(units),
                ('（**未复核：%s**）' % '、'.join(_missing)) if _missing else '（全部已复核）'))
    L.append('| 评分标准 | 合计 %s 分，共 %d 个评分项 |'
             % (total_full, len(names)))
    if _won:
        L.append('| 计分口径 | **客观分折算**：%s；折算满分合计 %s 分，'
                 '不含主观方案分与价格分 |'
                 % ('；'.join('%s × %g%%' % (g['名称'], g['权重'])
                              for g in _groups), _fz_full))
    L.append('| 复核依据 | 招标文件所载评分标准'
             '（逐项对照原文，逐条标注出处页码） |')
    L.append('')
    L.append('> **阅读说明**：本报告每一项得分都标注了证据出处页码与置信度。'
             '「置信度·高」表示有文字层或清晰证书直接支持；'
             '「待核」表示材料缺失或口径需认定，已在第五章汇总。')
    L.append('')
    L.append('---')
    L.append('')

    # ===== 一、总排名 =====
    L.append('## 一、总排名与得分概览')
    L.append('')
    _cols = ['排名', '投标单位', '得分', '满分', '得分率']
    if _won:
        _cols += ['折算得分', '折算满分']
    _cols += ['待核项', '复核时间']
    L.append('| ' + ' | '.join(_cols) + ' |')
    L.append('|' + '---|' * len(_cols))
    prev_sc, rank = None, 0
    for i, u in enumerate(units, 1):
        sc, fu = u['score'], u['full'] or total_full
        rate = ('%.1f%%' % (100.0 * sc / fu)) if (isinstance(sc, (int, float))
                                                 and fu) else '—'
        # 同分并列：得分相同则名次相同（启用折算时按折算得分并列）
        _cmp = _fz[u['unit']][0] if _won else sc
        if prev_sc is None or _cmp != prev_sc:
            rank = i
            prev_sc = _cmp
        _row = [str(rank), u['unit'], '**%s**' % sc, str(fu), rate]
        if _won:
            _row += ['**%.2f**' % _fz[u['unit']][0],
                     '%.2f' % _fz[u['unit']][1]]
        _row += [('、'.join(_und_seq(u['und'])) if u['und'] else '无'),
                 (u['time'] or '')[:19]]
        L.append('| ' + ' | '.join(_row) + ' |')
    L.append('')
    if _won:
        L.append('> 说明：「得分 / 满分」是评分标准里的原始分（客观项原分值），'
                 '「折算得分 / 折算满分」才是在总分里的实际贡献；名次按折算得分排列。')
        L.append('')

    # ===== 一之二、分部折算明细 =====
    if _won:
        L.append('## 一之二、分部折算明细')
        L.append('')
        L.append('| 投标单位 | 分部 | 权重 | 客观得分 | 客观满分 | 折算得分 | 折算满分 |')
        L.append('|---|---|---|---|---|---|---|')
        for u in units:
            for p in _fz[u['unit']][2]:
                L.append('| %s | %s | %g%% | %s | %s | **%s** | %s |'
                         % (u['unit'], p['分组'], p['权重'],
                            p['得分'], p['满分'],
                            p['折算得分'], p['折算满分']))
        L.append('')
        L.append('> 折算得分 = 客观得分 × 权重；折算满分 = 客观满分 × 权重。'
                 '主观项（如施工组织设计）与价格分不由本系统复核，未计入。')
        L.append('')
        L.append('---')
        L.append('')

    # ===== 二、逐项得分对照 =====
    L.append('## 二、逐项得分对照')
    L.append('')
    head = '| 序号 | 评分项 | 分值 | ' + ' | '.join(u['unit'] for u in units) + ' |'
    L.append(head)
    L.append('|---' * (3 + len(units)) + '|')
    # 按序号排序
    order = []
    for u in units:
        for it in u['评分']:
            seq = str(it.get('序号') or '')
            if seq and seq not in order:
                order.append(seq)
    for seq in order:
        nm, val, cells = '', '', []
        for u in units:
            hit = next((x for x in u['评分']
                        if str(x.get('序号')) == seq), None)
            if hit:
                nm = nm or (hit.get('名称') or '')
                val = val or hit.get('分值')
                cells.append(str(hit.get('得分')))
            else:
                cells.append('—')
        L.append('| %s | %s | %s | %s |' % (seq, nm, val, ' | '.join(cells)))
    L.append('| — | **合计** | **%s** | %s |'
             % (total_full, ' | '.join('**%s**' % u['score'] for u in units)))
    L.append('')
    L.append('> 未在全部单位中出现的评分项按「—」显示。')
    L.append('')
    L.append('---')
    L.append('')

    # ===== 三、逐单位复核明细 =====
    L.append('## 三、逐单位复核明细')
    L.append('')
    L.append('> 每个单位按相同顺序列四张表：① 得分构成 ② 证据出处 '
             '③ 计分依据摘要 ④ 待核事项。')
    L.append('')
    for i, u in enumerate(units, 1):
        sc, fu = u['score'], u['full'] or total_full
        L.append('### 3.%d %s' % (i, u['unit']))
        L.append('')
        L.append('**得分：%s / %s**　复核时间：%s　待核项：%s'
                 % (sc, fu, (u['time'] or '')[:19],
                    ('、'.join(_und_seq(u['und'])) if u['und'] else '无')))
        L.append('')

        # ① 得分构成
        L.append('#### 3.%d.1 得分构成' % i)
        L.append('')
        L.append('| 序号 | 评分项 | 分值 | 得分 | 置信度 | 状态 |')
        L.append('|---|---|---|---|---|---|')
        for it in u['评分']:
            if it.get('需人工'):
                st = '待核（%s）' % (it.get('待核类型')
                                      or it.get('待核原因')
                                      or '需人工确认')
            else:
                st = '已核'
            L.append('| %s | %s | %s | %s | %s | %s |'
                     % (it.get('序号', ''), it.get('名称', ''),
                        it.get('分值', ''), it.get('得分', ''),
                        it.get('置信度') or '—', st))
        L.append('| — | **合计** | **%s** | **%s** | — | — |' % (total_full, sc))
        L.append('')

        # ② 证据出处
        L.append('#### 3.%d.2 证据出处（可按页码回查）' % i)
        L.append('')
        L.append('| 序号 | 评分项 | 证据出处（页码·来源） |')
        L.append('|---|---|---|')
        for it in u['评分']:
            L.append('| %s | %s | %s |'
                     % (it.get('序号', ''), it.get('名称', ''),
                        as_text(it.get('出处')).replace('|', '/') or '—'))
        L.append('')

        # ③ 计分依据明细（有结构化明细的逐条列出）
        L.append('#### 3.%d.3 计分依据明细' % i)
        L.append('')
        for it in u['评分']:
            mx = it.get('明细')
            L.append('**项%s %s（%s/%s 分）**'
                     % (it.get('序号', ''), it.get('名称', ''),
                        it.get('得分', ''), it.get('分值', '')))
            L.append('')
            if isinstance(mx, dict) and mx.get('表头'):
                if mx.get('标题'):
                    L.append('*%s*' % mx['标题'])
                    L.append('')
                hdr = [str(x) for x in mx['表头']]
                L.append('| ' + ' | '.join(hdr) + ' |')
                L.append('|' + '---|' * len(hdr))
                for row in (mx.get('行') or []):
                    cells = [str(c).replace('|', '/') for c in row]
                    while len(cells) < len(hdr):
                        cells.append('')
                    L.append('| ' + ' | '.join(cells[:len(hdr)]) + ' |')
                L.append('')
            else:
                L.append(short(it.get('依据'), 400))
                L.append('')
            if it.get('依据'):
                L.append('> **补充说明**：%s' % short(it['依据'], 260))
                L.append('')
        L.append('')

        # ④ 待核事项
        pend = [it for it in u['评分'] if it.get('需人工')]
        L.append('#### 3.%d.4 待核事项' % i)
        L.append('')
        if not pend:
            L.append('**无。** 本投标单位 %d 个评分项均已核实，无可待人工确认事项。'
                     % len(u['评分']))
        else:
            L.append('| 序号 | 评分项 | 待核类型 | 原因与建议 |')
            L.append('|---|---|---|---|')
            for it in pend:
                L.append('| %s | %s | %s | %s |'
                         % (it.get('序号', ''), it.get('名称', ''),
                            it.get('待核类型') or '需人工',
                            short(it.get('待核原因'), 220)))
        L.append('')
        if u['结论']:
            L.append('**复核结论**：%s' % u['结论'])
            L.append('')
        L.append('---')
        L.append('')

    # ===== 四、横向差异 =====
    L.append('## 四、横向差异（仅显示存在差异的评分项）')
    L.append('')
    diff_rows = []
    for seq in order:
        vals = []
        for u in units:
            hit = next((x for x in u['评分'] if str(x.get('序号')) == seq), None)
            vals.append(hit.get('得分') if hit else None)
        uniq = set(vals)
        if len(uniq) > 1:
            nm = ''
            for u in units:
                hit = next((x for x in u['评分'] if str(x.get('序号')) == seq), None)
                if hit:
                    nm = hit.get('名称') or ''
                    break
            diff_rows.append((seq, nm, vals))
    if diff_rows:
        L.append('| 序号 | 评分项 | 分值 | ' + ' | '.join(u['unit'] for u in units) + ' |')
        L.append('|---' * (3 + len(units)) + '|')
        for seq, nm, vals in diff_rows:
            L.append('| %s | %s | %s | %s |'
                     % (seq, nm, full_map.get(nm, ''), ' | '.join(
                         '—' if v is None else str(v) for v in vals)))
        L.append('')
        L.append('> 其余评分项各单位得分相同，未在此列出。')
    else:
        L.append('**各单位在所有评分项上得分相同。**')
    L.append('')
    L.append('---')
    L.append('')

    # ===== 四·五、未复核单位（G4）=====
    if _missing:
        L.append('## 五之零、未复核单位（不计入本汇总）')
        L.append('')
        L.append('> 下列单位在本次生成汇总时**尚无复核结果**，本报告未包含它们的得分。'
                 '如需要完整汇总，请先复核这些单位再重新生成本报告。')
        L.append('')
        for _mu in _missing:
            L.append('- %s' % _mu)
        L.append('')
        L.append('---')
        L.append('')

    # ===== 五、待办汇总 =====
    L.append('## 五、待核事项汇总（按单位）')
    L.append('')
    allpend = [(u['unit'], it) for u in units for it in u['评分'] if it.get('需人工')]
    if not allpend:
        L.append('**全部投标单位的全部评分项均已核实，无待核事项。**')
    else:
        by_type = {}
        for unit, it in allpend:
            by_type.setdefault(it.get('待核类型') or '需人工', []).append((unit, it))
        L.append('| 待核类型 | 单位 | 评分项 | 原因 |')
        L.append('|---|---|---|---|')
        for typ in sorted(by_type):
            for unit, it in by_type[typ]:
                L.append('| %s | %s | 项%s %s | %s |'
                         % (typ, unit, it.get('序号', ''), it.get('名称', ''),
                            short(it.get('待核原因'), 180)))
        L.append('')
        L.append('> **类型说明**：`材料缺失` = 投标文件内未检索到该证明材料；'
                 '`口径认定` = 需评标委员会统一认定；'
                 '`证据不足` = 有相关材料但不足以支撑判定；'
                 '`OCR读数` = 识别结果存疑，需看原图。')
    L.append('')
    L.append('---')
    L.append('')

    # ===== 五之一、文字层乱码页（S9 / v1.8.0）=====
    # 乱码页的文字层不可用，复核是靠整页渲染后 OCR 读的；列出页码方便抽查。
    _garb = []
    try:
        _bdir = os.path.join(pd, '投标文件')
        if os.path.isdir(_bdir):
            for _u in sorted(os.listdir(_bdir)):
                _up = os.path.join(_bdir, _u)
                if not os.path.isdir(_up):
                    continue
                for _fn in sorted(os.listdir(_up)):
                    if not _fn.endswith('.pages.json'):
                        continue
                    try:
                        with open(os.path.join(_up, _fn), encoding='utf-8') as _f:
                            _pj = json.load(_f)
                    except Exception:
                        continue
                    _pages = (((_pj or {}).get('统计') or {}).get('乱码页')) or []
                    if _pages:
                        _garb.append((_u, _fn[:-len('.pages.json')], _pages))
    except Exception:
        traceback.print_exc()
    if _garb:
        L.append('## 五之一、文字层乱码页（已整页渲染并 OCR，建议抽查）')
        L.append('')
        L.append('| 单位 | 投标文件 | 乱码页 |')
        L.append('|---|---|---|')
        for _u, _b, _pages in _garb:
            _show = '、'.join('p%d' % x for x in _pages[:40])
            if len(_pages) > 40:
                _show += ' …（共 %d 页）' % len(_pages)
            L.append('| %s | %s | %s |' % (_u, _b, _show))
        L.append('')
        L.append('> 判定口径：该页文字层里"非常用字符占比"超过 0.5（子集字体把中文'
                 '重映射成生僻码位），系统已按无文字页处理并整页渲染 + OCR。'
                 '若抽查发现某页内容与结论不符，请指出来。')
        L.append('')
        L.append('---')
        L.append('')

    # ===== 六、复核方法说明 =====
    L.append('## 六、复核方法与说明')
    L.append('')
    L.append('- **判分依据**：招标文件所载的评分标准与评分办法原文，'
             '每个项目均重新读取原文，不套用其他项目口径。')
    L.append('- **证据来源**：文字层（PDF 可选中文字）优先；'
             '文字层无内容时，读取该页全部扫描图并作 OCR，'
             '每页多张图时逐一读取（i0/i1/i2…）。')
    L.append('- **出处标注**：每项标注页码与来源类型（文字层 / OCR / i1 第二张图 / 登记截图）。')
    L.append('- **置信度**：高＝有文字层或清晰证书直接支持；'
             '中＝有材料但需间接推断；低＝证据不足或存疑。')
    L.append('- **统计口径**：每项得分保留一位小数，合计按评分表封顶规则计算。')
    L.append('- **可追溯性**：完整依据文字（含逐项明细与页码）保存在各单位的'
             '`复核报告\\{投标单位}_复核结果.json` 中。')
    L.append('')
    L.append('> 本报告为招标人/代理机构自查用途，不替代评标委员会评审结论。')
    L.append('')

    out = os.path.join(pd, '复核结果汇总.md')
    with open(out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L))
        f.flush()
        os.fsync(f.fileno())
    _resp = {'ok': True, '任务': 'archive', '项目': pname,
             '单位数': len(units),
             '总单位数': len(_all_units) or len(units),
             '未复核': _missing,
             '完整': not _missing,
             '文件': out}
    if _won:
        _resp['权重折算'] = True
        _resp['折算满分'] = _fz_full
        _resp['折算'] = [{'投标单位': u['unit'],
                          '折算得分': _fz[u['unit']][0],
                          '折算满分': _fz[u['unit']][1],
                          '明细': _fz[u['unit']][2]} for u in units]
    return _archive_reply(200, _resp)


def finalize(params):
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if any(c in unit for c in '\\/:*?"<>|') or unit in ('.', '..'):
        return _archive_reply_err(400, '投标单位名称非法：%s' % unit)
    if not pname:
        return _archive_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _archive_reply_err(404, '项目「%s」不存在' % pname)
    rd = os.path.join(pd, '复核报告')
    if not unit:
        return _archive_reply_err(400, '缺少「投标单位」参数：结单必须显式指定，'
                              '不允许按文件名排序取第一份')
    target = unit + '_复核结果.json'
    if not os.path.isfile(os.path.join(rd, target)):
        # G1（2026-11-11）：精确匹配，防止子串命中别家、或空 unit 取错首份
        cands = ([fn for fn in sorted(os.listdir(rd))
                  if fn.endswith('_复核结果.json')]
                 if os.path.isdir(rd) else [])
        return _archive_reply_err(404, '未找到「%s」的复核结果（精确文件名 %s）%s'
                         % (unit, target,
                            ('；现有：' + '、'.join(cands)) if cands else ''))
    with open(os.path.join(rd, target), encoding='utf-8') as f:
        d = json.load(f)
    real_unit = d.get('投标人') or unit

    # 字段规整（v1.8.1）：历史上 出处 有写成数组的，统一成文本后再校验/写回
    for _it in (d.get('评分') or []):
        for _k in ('出处', '依据', '待核原因', '名称', '连带说明'):
            if _k in _it and not isinstance(_it[_k], (str, type(None))):
                _it[_k] = as_text(_it[_k])

    # S1a 数字自洽（v1.7.8；M8 抽公共函数供归档闸门复用）：
    # 小计必须等于逐项得分之和，满分必须等于逐项分值之和。
    _bad_sum = total_consistency_errors(d)
    if _bad_sum:
        return _archive_reply_err(400, '%s 的结果数字不自洽：%s\n'
                              '请先改正 小计/满分（或修改相应评分项的得分/分值）'
                              '再调用 finalize；这次没有改队列状态。'
                         % (real_unit, '；'.join(_bad_sum)))

    # 待核原因必填（v1.7.4）：需人工项若没写清"谁 / 哪份材料 / 卡在哪条要求"，
    # 汇总里只能显示一句空话，等于把解释责任推给读者。
    _miss = []
    for _it in (d.get('评分') or []):
        if not _it.get('需人工'):
            continue
        _ok, _why = check_pending_reason(_it.get('待核原因'))
        if _ok:
            continue
        _miss.append('序%s %s（%s）' % (_it.get('序号') or '?',
                                      (_it.get('名称') or '')[:18], _why))
    if _miss:
        return _archive_reply_err(400, '有 %d 个「需人工」项的待核原因不合规：\n%s\n'
                              '格式固定三行：要点：… / 出处：…（含 p12 页码）/ '
                              '疑问：…（≥12 字，写清要人判断什么）；'
                              '也可以先调 {"任务":"fix_pending",'
                              '"参数":{"项目":"%s","覆盖":true,"写入":true}} 生成初稿，'
                              '再由复核人确认。'
                         % (len(_miss), '\n'.join('· ' + x for x in _miss[:8]),
                            pname))

    # S4（v1.7.9）：启用权重折算的项目，结单时把折算写进结果文件，
    # 这样单看某家的结果也能看到"折算得分"，不必去翻汇总。
    _rules_fin, _rp_fin = load_project_rules(pname)
    _wdet, _wtot_s, _wtot_f = weighted_detail(_rules_fin, d.get('评分') or [])
    if _wdet is not None:
        d['权重折算'] = True
        d['折算'] = _wdet
        d['折算得分'] = _wtot_s
        d['折算满分'] = _wtot_f
        try:
            with open(os.path.join(rd, target), 'w', encoding='utf-8') as _wf:
                json.dump(d, _wf, ensure_ascii=False, indent=1)
        except Exception:
            traceback.print_exc()

    # S13：写口径指纹 + 结单软闸门（规则文件在判分后改过 → 警告，不阻断）
    _fp = rules_fingerprint(pname)
    if _fp:
        d['口径版本'] = _fp
    _warn_fp = []
    _rev_time = d.get('复核时间') or ''
    for _k, _v in _fp.items():
        if _rev_time and _v.get('mtime') and _v['mtime'] > _rev_time:
            _warn_fp.append('%s（%s）' % (_k, _v['mtime']))
    if _warn_fp:
        d['口径变更警告'] = ('判分后口径文件有变更：%s；请确认是否需重判'
                             % '、'.join(_warn_fp))
    else:
        d.pop('口径变更警告', None)
    try:
        with open(os.path.join(rd, target), 'w', encoding='utf-8') as _wf:
            json.dump(d, _wf, ensure_ascii=False, indent=1)
    except Exception:
        traceback.print_exc()

    # P1-1：证据强校验——出处页码真实 + 依据长数字串可查（防注入诱导编造证据）
    _evd = verify_result_evidence(d, pname, real_unit)
    if _evd['存疑']:
        d['证据存疑'] = _evd['存疑']
    else:
        d.pop('证据存疑', None)
    # P1-1：异常高分/全满分告警（提示，不阻断）
    try:
        _rows = d.get('评分') or []
        _full_f = float(d.get('满分') or 0)
        _scored = sum(float(x.get('得分')) or 0 for x in _rows)
        _maxed = _full_f > 0 and _scored >= _full_f - 0.01
        d['高分告警'] = ('全项满分，请人工复核确认' if _maxed else '')
    except Exception:
        d['高分告警'] = ''
    if not d.get('高分告警'):
        d.pop('高分告警', None)
    try:
        with open(os.path.join(rd, target), 'w', encoding='utf-8') as _wf:
            json.dump(d, _wf, ensure_ascii=False, indent=1)
    except Exception:
        traceback.print_exc()

    # 校验
    import evidence_spec as es
    spec = es.load_spec(pd)
    chk = es.check_result(d, spec) if spec else {
        '通过': True, '阻断': [], '警告': [],
        '提示': ['项目尚无证据清单，跳过齐备性校验'], '未确认项数': 0,
        '结论': '未校验'}
    blocked = not chk['通过']

    # 更新队列状态
    new_status = '复核未完成' if blocked else '已完成'
    updated = []
    import glob as _glob
    import project_guard as _pg
    _pid = _pg.project_id(pd, create=False)
    for fp in _glob.glob(os.path.join(QUEUE, '*.json')):
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception:
            continue
        if not _pg.task_belongs(t, pname, _pid) or t.get('投标人') != real_unit:
            continue
        t['状态'] = new_status
        t['齐备性校验'] = {'可结单': chk['通过'], '阻断': chk['阻断'],
                          '警告': chk['警告'], '提示': chk['提示']}
        if not blocked:
            t['结果文件'] = os.path.join(rd, target)
            t.setdefault('完成时间', now())
            t['得分'] = d.get('小计')
            t['满分'] = d.get('满分')
        with open(fp, 'w', encoding='utf-8') as f:
            json.dump(t, f, ensure_ascii=False, indent=1)
        updated.append(t.get('id'))

    if blocked:
        return _archive_reply(200, {'ok': False, '任务': 'finalize',
                                '投标人': real_unit, '状态': new_status,
                                '阻断': chk['阻断'], '警告': chk['警告'],
                                '提示': chk['提示'],
                                '错误': '证据表存在结构性缺陷，已置为'
                                        '「复核未完成」，补齐后才能结单'})
    return _archive_reply(200, {'ok': True, '任务': 'finalize',
                            '投标人': real_unit, '状态': new_status,
                            '警告': chk['警告'], '提示': chk['提示'],
                            '队列': updated,
                            '得分': d.get('小计'), '满分': d.get('满分')})
