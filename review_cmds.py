# -*- coding: utf-8 -*-
"""review_cmds.py —— 复核核心命令：证据审计、自动评分核对、待核原因、解读与要点、体检、规则快照、规则校验。

P2-1 第 4 步（2026-11-27）：自 server.H 原样搬出（含 _run_command 里内联的 check_rules），
去掉对 HTTP 处理对象的依赖：
  原 `return self._send(code, body)` → `return (code, body)`
  原 `return self._err(code, msg)`   → `return (code, {'ok': False, 'error': msg})`（与 H._err 等价）
server.H 上保留同名薄包装（self._xxx(params) → self._send(*review_cmds.xxx(params))），
/api/run 命令名、参数、返回结构均不变。

依赖 server.py 的名字由 server 在导入完成后调用 bind() 注入（server 以 __main__ 启动时
`import server` 会得到第二份模块，故不在此 import server）。
"""

_FROM_SERVER = ['HERE', '_basis_conclusion_score', '_reachable', '_read_kept_section', '_und_seq', 'as_text', 'atomic_write_json', 'auto_pending_reason', 'backup_once', 'json', 'load_project_rules', 'now', 'os', 'project_dir_for', 're', 'read_fields', 'rule_summary', 'rules_fingerprint', 'split_requirements', 'traceback', 'verify_result_evidence', 'walk_files']
_BOUND = [False]


def bind(server_module):
    """由 server.py 在模块末尾调用，注入 server 里的依赖名。"""
    g = globals()
    for n in _FROM_SERVER:
        g[n] = getattr(server_module, n)
    _BOUND[0] = True


def _rc_reply(code, body):
    return (code, body)


def _rc_reply_err(code, msg):
    try:
        msg = re.sub(r"[A-Za-z]:\\[^\s'\"]*", '.', str(msg))
    except Exception:
        pass
    return (code, {'ok': False, 'error': msg})


def autoscore_check(params):
    """用规则独立复算「规则可复算」的项，与复核得分比对（v1.7.7）。

    只报"规则真的算出来了、且与复核得分不一致"的项；规则算不出来的
    （正文里没有金额+日期行）单列为"无法复算"，不当作差异。
    目的是交叉校验，不替代复核结论。
    """
    import autoscore

    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    rd = os.path.join(pd, '复核报告') if pd else None
    if not rd or not os.path.isdir(rd):
        return _rc_reply_err(404, '项目「%s」没有复核报告目录' % pname)
    rules, rpath = load_project_rules(pname)
    if rules is None:
        return _rc_reply_err(404, '项目「%s」尚未保存评分标准' % pname)

    # 规则 → {名称: (判定方式, 评分标准文本)}
    rule_map = {}
    for g in rules.get('分组') or []:
        for it in g.get('项') or []:
            nm = (it.get('名称') or '').strip()
            if not nm:
                continue
            txt = (it.get('评分标准') or '').strip()
            c = autoscore.mine(txt) if txt else {}
            if c.get('分级档位'):
                way = '分级计数式'
            elif c.get('单项分') is not None:
                way = '计数式'
            else:
                way = '条件判定式'
            rule_map[nm] = (way, txt, c)

    # 投标正文（按单位）：取该单位目录下**信息量最大**的 .txt
    # （.txt 是文字层抽取，.ocr.txt 是整页 OCR 结果，后者常常更全）
    bdir = os.path.join(pd, '投标文件')
    txt_of = {}
    if os.path.isdir(bdir):
        for u in os.listdir(bdir):
            up = os.path.join(bdir, u)
            if not os.path.isdir(up):
                continue
            cands = []
            for fn in os.listdir(up):
                if not fn.endswith('.txt'):
                    continue
                fp = os.path.join(up, fn)
                if not os.path.isfile(fp):
                    continue
                try:
                    sz = os.path.getsize(fp)
                except Exception:
                    sz = 0
                cands.append((sz, fp))
            if not cands:
                continue
            cands.sort(reverse=True)
            txt_of[u] = cands[0][1]

    only_unit = (params.get('投标单位') or '').strip()
    files = sorted(fn for fn in os.listdir(rd) if fn.endswith('_复核结果.json'))
    if only_unit:
        target = only_unit + '_复核结果.json'
        files = [fn for fn in files if fn == target]
    if not files:
        return _rc_reply_err(404, '没有复核结果文件')

    checked, same, diff, cannot, arith, basis_diff = 0, 0, [], [], [], []
    for fn in files:
        try:
            with open(os.path.join(rd, fn), encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            continue
        unit = d.get('投标人') or fn.replace('_复核结果.json', '')
        lines = []
        if txt_of.get(unit):
            try:
                with open(txt_of[unit], encoding='utf-8',
                          errors='ignore') as f:
                    lines = f.read().split('\n')
            except Exception:
                lines = []
        for it in (d.get('评分') or []):
            # (0) S1b：依据结论数字 vs 得分（对所有项，只读候选，不阻断）
            try:
                _got = float(it.get('得分') or 0)
            except Exception:
                _got = 0.0
            _concl = _basis_conclusion_score(as_text(it.get('依据')))
            if _concl is not None and abs(_concl - _got) > 0.01:
                basis_diff.append({
                    '投标人': unit, '序号': it.get('序号'),
                    '名称': (it.get('名称') or '')[:18],
                    '得分': round(_got, 2), '依据结论': round(_concl, 2),
                    '依据片段': (as_text(it.get('依据')) or '')[:60]})
            nm = (it.get('名称') or '').strip()
            hit = rule_map.get(nm)
            if not hit:
                continue
            way, txt, cond = hit
            if way == '条件判定式':
                continue                      # 只能读文判，不参与规则复算
            checked += 1
            try:
                a = float(it.get('得分') or 0)
            except Exception:
                a = 0.0
            try:
                fv = float(it.get('分值') or 0)
            except Exception:
                fv = 0.0

            # (1) 算术自检：不需要正文，任何项目都能做
            per = cond.get('单项分')
            cap = cond.get('封顶') or fv
            levels = cond.get('分级档位') or []
            if a > fv + 0.01:
                arith.append({'投标人': unit, '名称': nm,
                              '问题': '得分 %s 超过该项分值 %s' % (a, fv)})
            elif per and not levels:
                if not (abs(a - cap) <= 0.01 or
                        abs(a / float(per) - round(a / float(per))) <= 1e-6):
                    arith.append({'投标人': unit, '名称': nm,
                                  '问题': '得 %s 分不是单项分 %s 的整数倍'
                                          '（也不是封顶 %s）' % (a, per, cap)})
            elif levels:
                vals = [float(x.get('单项分') or 0) for x in levels]
                vals = [v for v in vals if v > 0]
                if vals and not _reachable(a, vals, cap):
                    arith.append({'投标人': unit, '名称': nm,
                                  '问题': '得 %s 分无法由档位分值 %s 相加得到'
                                          % (a, vals)})

            # (2) 正文复算：正文里能找到"金额+日期"数据行时才有结果
            try:
                r = autoscore.score_item(txt, lines) if lines else \
                    {'分值': 0.0, '命中': 0, '依据': '没有正文'}
            except Exception as e:
                cannot.append({'投标人': unit, '名称': nm,
                               '原因': '规则异常：%r' % e})
                continue
            if not r.get('命中'):
                cannot.append({'投标人': unit, '名称': nm,
                               '原因': r.get('依据') or '正文无可识别数据行'})
                continue
            rv = round(float(r.get('分值') or 0), 2)
            if abs(rv - round(a, 2)) <= 0.01:
                same += 1
            else:
                diff.append({'投标人': unit, '名称': nm,
                             '复核得分': round(a, 2), '规则复算': rv,
                             '方向': '规则多（复核可能漏算）' if rv > a
                                     else '规则少（多为扫描件数不到）',
                             '规则依据': (r.get('依据') or '')[:120]})

    return _rc_reply(200, {
        'ok': True, '任务': 'autoscore_check', '项目': pname,
        '规则来源': rpath,
        '检查项数': checked, '一致': same,
        '差异数': len(diff), '差异': diff[:50],
        '算术可疑数': len(arith), '算术可疑': arith[:50],
        '依据数字可疑数': len(basis_diff), '依据数字可疑': basis_diff[:50],
        '无法复算数': len(cannot), '无法复算': cannot[:30],
        '说明': ('分三层：①「算术自检」不需要正文——得分是否超过分值、'
                 '是否单项分的整数倍、分级项能否由档位相加得到；'
                 '②「正文复算」只在正文能找到"金额+日期"数据行时才有结论，'
                 '算不出来就记为「无法复算」，属正常；'
                 '③「依据数字可疑」（S1b）＝依据文字里的结论数字与得分字段'
                 '不一致，已排除假设句，仅作候选、不阻断，需人工判断。'
                 '「差异」里看「方向」：规则多＝复核可能漏算，要重点看；'
                 '规则少＝多为业绩表是扫描件、规则只数到文字层，属常见。'),
    })


def audit_citations(params):
    pname = (params.get('项目') or '').strip()
    fix = bool(params.get('修正'))
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _rc_reply_err(404, '项目不存在：%s' % pname)
    rd = os.path.join(pd, '复核报告')
    bdir = os.path.join(pd, '投标文件')
    rows, bad = [], 0
    for fp in walk_files(rd, '_复核结果.json') if os.path.isdir(rd) else []:
        try:
            with open(fp, encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            continue
        unit = d.get('投标人') or ''
        # G10：按册加载正文（多册项目每册页码独立，不能只用第一册判断）
        # M35（v1.9.16）：册名口径＝**文件名去扩展名**。PDF/Word 的正文名是
        # `技术册.pdf.txt`，splitext 只去 `.txt` 会得到 `技术册.pdf`，与结果里
        # 按口径写的 `技术册p12` 对不上 → 取不到正文 → 文字层页被误报「实际 OCR」。
        # 现在同一份正文同时登记 `技术册.pdf` 与 `技术册` 两个键：新口径可用，
        # 历史结果里的带扩展写法也照样查得到。
        vol_lines = {}
        up = os.path.join(bdir, unit)
        if os.path.isdir(up):
            for x in sorted(os.listdir(up)):
                if x.endswith('.txt') and not x.endswith('.pages.txt'):
                    vol = os.path.splitext(x)[0]
                    names = [vol]
                    _low = vol.lower()
                    for _ext in ('.pdf', '.docx', '.doc'):
                        if _low.endswith(_ext):
                            names.append(vol[:-len(_ext)])
                            break
                    try:
                        with open(os.path.join(up, x), encoding='utf-8') as f:
                            _ls = f.read().split('\n')
                    except Exception:
                        continue
                    for _nm in names:
                        vol_lines[_nm] = _ls
        if not vol_lines:
            continue
        lines = next(iter(vol_lines.values()))

        def has_text(pg, vol=None):
            ls = vol_lines.get(vol) if vol else lines
            if not ls:
                return False
            if 1 <= pg <= len(ls):
                return len((ls[pg - 1] or '').strip()) > 40
            return False

        changed = False
        for it in (d.get('评分') or []):
            cit = as_text(it.get('出处'))
            if not cit:
                continue
            for m in re.finditer(
                    r'(?P<vol>[^\s、，,]*?)p(?P<a>\d+)(?:\s*-\s*(?P<b>\d+))?（(?P<lab>文字层|OCR)）',
                    cit):
                a = int(m.group('a'))
                b = int(m.group('b')) if m.group('b') else a
                vol = m.group('vol')
                lab = m.group('lab')
                for pg in range(a, b + 1):
                    real = '文字层' if has_text(pg, vol) else 'OCR'
                    if real != lab:
                        bad += 1
                        rows.append({'投标人': unit, '序号': it.get('序号'),
                                     '页': pg, '标注': lab, '实际': real})
            # 未按规范逐页标注的，给出提示
            if not re.search(r'（(文字层|OCR)', cit):
                rows.append({'投标人': unit, '序号': it.get('序号'),
                             '页': '—', '标注': '未标注来源',
                             '实际': '建议改为 pN（文字层）/pN（OCR）'})
        if fix and not rows:
            pass
        if fix:
            # G10：只重写「册名?pN（文字层|OCR）」片段里的来源标签，
            # 保留册名前缀与描述文字，不再整串覆盖（否则会丢掉册名）。
            _cite_re = re.compile(
                r'(?P<vol>[^\s、，,]*?)p(?P<a>\d+)(?:\s*-\s*(?P<b>\d+))?（(?:文字层|OCR)）')

            def _fix_label(m):
                vol = m.group('vol') or ''
                a = int(m.group('a'))
                b = int(m.group('b')) if m.group('b') else a
                if b < a:
                    a, b = b, a
                labs = ['文字层' if has_text(pg, vol) else 'OCR'
                        for pg in range(a, b + 1)]
                if len(set(labs)) == 1:
                    rng = ('p%d-%d' % (a, b)) if b > a else ('p%d' % a)
                    return '%s%s（%s）' % (vol, rng, labs[0])
                return '、'.join(
                    '%sp%d（%s）' % (vol, pg,
                                    '文字层' if has_text(pg, vol) else 'OCR')
                    for pg in range(a, b + 1))

            for it in (d.get('评分') or []):
                cit = as_text(it.get('出处'))
                if not cit:
                    continue
                new = _cite_re.sub(_fix_label, cit)
                if new != cit:
                    it['出处'] = new
                    changed = True
        if fix and changed:
            try:
                atomic_write_json(fp, d)
            except Exception:
                traceback.print_exc()
    return _rc_reply(200, {
        'ok': True, '任务': 'audit_citations', '项目': pname,
        '不符条数': bad, '明细': rows[:80],
        '已修正': bool(fix),
        '规范': '出处须逐页标注来源：p76（文字层）、p79（OCR）；'
                '连续同类页可合并为 p444-455（OCR）'})


def fix_pending(params):
    """批量补「待核原因」（默认干跑；写入=true 才落盘）。

    只补 需人工=true 且 待核原因/连带说明 都为空的项；格式固定为三行：
        要点：…
        出处：…
        疑问：…

    `覆盖=true` 时，会把"看起来是自动生成的"旧文本（以 要点/① 谁：开头）
    一并重写，并把历史遗留的 `待核原因_来源` 字段删掉。
    """
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    rd = os.path.join(pd, '复核报告') if pd else None
    if not rd or not os.path.isdir(rd):
        return _rc_reply_err(404, '项目「%s」没有复核报告目录' % pname)
    want_write = bool(params.get('写入'))
    overwrite = bool(params.get('覆盖'))
    only_unit = (params.get('投标单位') or '').strip()
    files = sorted(fn for fn in os.listdir(rd) if fn.endswith('_复核结果.json'))
    if only_unit:
        target = only_unit + '_复核结果.json'
        files = [fn for fn in files if fn == target]
    if not files:
        return _rc_reply_err(404, '没有复核结果文件')
    out = []
    for fn in files:
        fp = os.path.join(rd, fn)
        try:
            with open(fp, encoding='utf-8') as f:
                d = json.load(f)
        except Exception as e:
            out.append({'文件': fn, '错误': repr(e)})
            continue
        unit = d.get('投标人') or fn.replace('_复核结果.json', '')
        filled, preview, dropped_mark = 0, [], 0
        for it in (d.get('评分') or []):
            if not it.get('需人工'):
                continue
            cur = str(it.get('待核原因') or '').strip()
            if it.pop('待核原因_来源', None) is not None:
                dropped_mark += 1
            if cur:
                auto_like = (cur.startswith('要点：')
                             or cur.startswith('① 谁：'))
                if not (overwrite and auto_like):
                    continue
            reason = auto_pending_reason(unit, it)
            it['待核原因'] = reason
            filled += 1
            if len(preview) < 2:
                preview.append({'序号': it.get('序号'),
                                '名称': it.get('名称'),
                                '待核原因': reason[:200]})
        if filled and want_write:
            try:
                atomic_write_json(fp, d)
            except Exception as e:
                out.append({'文件': fn, '错误': '写入失败：%r' % e})
                continue
        out.append({'文件': fn, '投标人': unit, '已补': filled,
                    '已写入': bool(filled and want_write),
                    '清掉旧标记': dropped_mark, '样例': preview})
    total = sum(x.get('已补', 0) for x in out)
    return _rc_reply(200, {
        'ok': True, '任务': 'fix_pending', '项目': pname,
        '干跑': not want_write, '共补': total, '明细': out,
        '说明': '格式固定为三行：要点：… / 出处：… / 疑问：…；'
                '请复核人核对「疑问」那句是否说到了点上。'})


def verify_evidence(params):
    """P1-1：证据强校验命令——agent 结单前自查出处页码与依据数字是否真实可查。

    参数：项目、投标单位。读该单位 `复核报告\\<单位>_复核结果.json`，
    返回「存疑」清单（页码缺失/证据存疑）。
    """
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if any(c in unit for c in '\\/:*?"<>|') or unit in ('.', '..'):
        return _rc_reply_err(400, '投标单位名称非法：%s' % unit)
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    if not unit:
        return _rc_reply_err(400, '缺少「投标单位」参数')
    pd = project_dir_for(pname)
    if not pd:
        return _rc_reply_err(404, '项目「%s」不存在' % pname)
    fp = os.path.join(pd, '复核报告', unit + '_复核结果.json')
    if not os.path.isfile(fp):
        return _rc_reply_err(404, '未找到「%s」的复核结果（%s）' % (unit, fp))
    try:
        with open(fp, encoding='utf-8') as f:
            d = json.load(f)
    except Exception as e:
        return _rc_reply_err(500, '读取结果失败：%r' % e)
    evd = verify_result_evidence(d, pname, d.get('投标人') or unit)
    sus = evd['存疑']
    if sus:
        d['证据存疑'] = sus
        try:
            with open(fp, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
        except Exception:
            traceback.print_exc()
    else:
        d.pop('证据存疑', None)
        try:
            with open(fp, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
        except Exception:
            traceback.print_exc()
    return _rc_reply(200, {
        'ok': True, '任务': 'verify_evidence', '项目': pname,
        '投标单位': d.get('投标人') or unit,
        '存疑条数': len(sus), '存疑': sus[:60],
        '说明': '「页码缺失」= 出处该页无文字层也无 OCR；'
                '「证据存疑」= 依据里的长数字串在该页文本找不到，'
                '可能是编造证据或 OCR 漏识别，须回原图核对后再结单。'})


def audit_evidence(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _rc_reply_err(404, '项目「%s」不存在' % pname)
    try:
        import evidence_spec as es
    except Exception as e:
        return _rc_reply_err(500, '证据清单模块不可用：%r' % e)
    spec = es.load_spec(pd)
    if not spec:
        return _rc_reply_err(400, '项目「%s」尚无证据清单，请先生成' % pname)
    rd = os.path.join(pd, '复核报告')
    units = []
    for fn in sorted(os.listdir(rd)) if os.path.isdir(rd) else []:
        if not fn.endswith('_复核结果.json'):
            continue
        try:
            with open(os.path.join(rd, fn), encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            continue
        r = es.check_result(d, spec)
        units.append({'投标人': d.get('投标人') or fn, '可结单': r['通过'],
                      '阻断': r['阻断'], '警告': r['警告'],
                      '提示': r['提示'], '结论': r['结论'],
                      '未确认项数': r['未确认项数']})
    blocked = [u['投标人'] for u in units if not u['可结单']]
    return _rc_reply(200, {'ok': True, '任务': 'audit_evidence',
                            '项目': pname, '单位': units,
                            '不可结单': blocked,
                            '说明': '阻断＝明细表缺整列或无明细表，须补表格；'
                                    '警告＝个别单元格漏填，允许结单；'
                                    '提示＝投标人确实未提供材料，已计入得分。'})


def gen_points(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    rules, rpath = load_project_rules(pname)
    if rules is None:
        return _rc_reply_err(404, '项目「%s」尚未保存评分标准' % pname)
    import autoscore
    # 项目守卫（2026-11-27）：要写 项目要点.md / 删骨架文件，目录必须真实存在
    import project_guard as _pg
    pd = _pg.existing_project_dir(pname)
    if not pd:
        return _rc_reply_err(404, '项目不存在：%s' % pname)
    items = []
    total = 0.0
    for g in rules.get('分组') or []:
        for it in g.get('项') or []:
            v = it.get('分值')
            if isinstance(v, (int, float)):
                total += v
            items.append((g.get('名称'), it))
    L = []
    L.append('# 项目要点 —— %s\n' % pname)
    L.append('> 本文件由程序按评分标准原文自动生成：计分规则、必须提供、'
             '本项注意均从原文抽取；标注「原文未写明」的，表示评分标准里'
             '确实没有对应表述，需人工补充。\n')
    L.append('> 通用方法见程序目录下《复核方法.md》；'
             '跨项目通用口径见《通用口径.md》（已自动嵌入本文件第〇节）。')
    L.append('> **本项目内多家投标人：每家独立判定，不参考其他投标人的结果。**\n')
    L.append('---\n')
    # ===== 〇、通用口径（全局共享，自动嵌入） =====
    _common_fp = os.path.join(HERE, '通用口径.md')
    if os.path.isfile(_common_fp):
        try:
            _ctxt = open(_common_fp, encoding='utf-8').read()
        except Exception:
            _ctxt = ''
        if _ctxt.strip():
            L.append('## 〇、通用口径（跨项目复用，自动生成）\n')
            L.append('> 本节来自程序目录的《通用口径.md》，对所有项目生效。'
                     '如需修改判断，改那份文件后重新生成要点即可。\n')
            # 去掉原文件的一级标题，降级嵌入
            _lines = _ctxt.split('\n')
            _skipped = False
            for _ln in _lines:
                if (not _skipped) and _ln.startswith('# '):
                    _skipped = True
                    continue
                # 二/三级标题降一级，避免与本文档层级冲突
                if _ln.startswith('### '):
                    _ln = '#### ' + _ln[4:]
                elif _ln.startswith('## '):
                    _ln = '### ' + _ln[3:]
                L.append(_ln)
            L.append('')
            L.append('---\n')
    L.append('## 一、评分标准总览\n')
    L.append('| 项目 | 内容 |')
    L.append('|---|---|')
    L.append('| 总分 | **%s 分** |' % (round(total, 2)))
    L.append('| 项数 | %d 项 |' % len(items))
    L.append('| 分组 | %s |' % '、'.join(
        (g.get('名称') or '') for g in (rules.get('分组') or [])))
    L.append('')
    L.append('| 序 | 评分项 | 分值 |')
    L.append('|---|---|---|')
    for gname, it in items:
        L.append('| %s | %s | %s |' % (it.get('序号'), it.get('名称'),
                                       it.get('分值')))
    L.append('')
    L.append('---\n')
    # 汇总已复核结果里的「出处」，用于回填证据位置
    evidence_places = {}
    _rd = os.path.join(pd, '复核报告') if pd else None
    if _rd and os.path.isdir(_rd):
        for _fp in walk_files(_rd, '_复核结果.json'):
            try:
                with open(_fp, encoding='utf-8') as _f:
                    _d = json.load(_f)
            except Exception:
                continue
            _unit = (_d.get('投标人') or '').strip()
            for _it in (_d.get('评分') or []):
                _k = str(_it.get('序号') or '')
                _v = as_text(_it.get('出处')).strip()
                if _k and _v:
                    evidence_places.setdefault(_k, [])
                    _pair = (_unit, _v)
                    if _pair not in evidence_places[_k]:
                        evidence_places[_k].append(_pair)
    L.append('## 二、逐项口径与证据位置\n')
    for gname, it in items:
        nm = it.get('名称') or ''
        txt = (it.get('评分标准') or '').strip()
        seq = str(it.get('序号') or '')
        L.append('### 项%s %s（%s 分）\n' % (seq, nm, it.get('分值')))
        parts = split_requirements(txt)
        cond = {}
        if txt:
            try:
                cond = autoscore.mine(txt)
            except Exception:
                cond = {}
        rs = rule_summary(cond)
        # 规则句取最短的一条（长句往往混着条件描述）
        _rules = sorted(parts['计分规则'], key=len) if parts['计分规则'] else []
        _r0 = _rules[0] if _rules else ''
        if rs and _r0:
            L.append('- **计分规则**：%s\n  - 原文表述：%s' % (rs, _r0))
        elif rs:
            L.append('- **计分规则**：%s' % rs)
        elif _r0:
            L.append('- **计分规则**：%s' % _r0)
        else:
            L.append('- **计分规则**：原文未写明计分方式，需人工确认')
        # 必须提供
        if parts['必须提供']:
            L.append('- **必须提供**：')
            for x in parts['必须提供']:
                L.append('  - %s' % x)
        else:
            L.append('- **必须提供**：原文未写明须提供何种材料，需人工确认')
        # 本项注意
        if parts['本项注意']:
            L.append('- **本项注意**：')
            for x in parts['本项注意']:
                L.append('  - %s' % x)
        else:
            L.append('- **本项注意**：原文未写明限制条件')
        # 证据位置（复核完成后回填）
        places = evidence_places.get(seq) or []
        if places:
            _same = len({p[1] for p in places}) == 1
            if _same:
                L.append('- **证据位置**：%s（%d 家复核结果的出处一致）'
                         % (places[0][1], len(places)))
            else:
                seg_txt = '；'.join('%s→%s' % (u or '未知单位', v)
                                    for u, v in places[:6])
                L.append('- **证据位置**：%s' % seg_txt)
        else:
            L.append('- **证据位置**：尚未复核，复核完成后自动回填')
        L.append('- **原文（备查）**：%s'
                 % (txt if txt else '（评分标准中未填写文本）'))
        L.append('')
    L.append('---\n')
    L.append('## 三、本项目特有的坑\n')
    # 重新生成时保留上一次手写的第三节内容（该节程序无法推导）
    _kept = _read_kept_section(pd, '## 三、', ('## 四、',))
    if _kept:
        L.append(_kept)
        L.append('')
        L.append('> 本节为手工维护内容，重新生成要点时自动保留。\n')
        L.append('---\n')
        _skip_placeholder = True
    else:
        _skip_placeholder = False
    if not _skip_placeholder:
        L.append('（以下为本项目特有、无法从评分标准文本直接推出的经验判断，'
                 '由复核人补充）\n')
        L.append('**【待补】** 逐条列出（示例：奖项地方名称的级别归属、'
                 '评审计数规则、社保月份、职称门槛是"高级"还是"副高级"等）\n')
    L.append('---\n')
    # 已复核结果
    rdir = os.path.join(pd, '复核报告') if pd else None
    rows = []
    if rdir and os.path.isdir(rdir):
        for fp in walk_files(rdir, '_复核结果.json'):
            try:
                with open(fp, encoding='utf-8') as f:
                    d = json.load(f)
                rows.append((d.get('投标人'), d.get('小计'),
                             d.get('满分'), d.get('未决项') or [],
                             d.get('复核时间') or ''))
            except Exception:
                pass
    if rows:
        rows.sort(key=lambda x: (x[1] if isinstance(x[1], (int, float)) else -1),
                  reverse=True)
        L.append('## 四、已复核结果（仅供参考，不作判分依据）\n')
        L.append('| 投标单位 | 得分 | 满分 | 未决项 | 复核时间 |')
        L.append('|---|---|---|---|---|')
        for u, s, fu, und, t in rows:
            L.append('| %s | %s | %s | %s | %s |'
                     % (u, s, fu, '、'.join(_und_seq(und)) if und else '无', t))
        L.append('')
        L.append('> 复核新投标人时，**不要参考上表结论**，逐项独立取证。')
    else:
        L.append('## 四、已复核结果\n')
        L.append('（暂无）')

    out = os.path.join(pd, '项目要点.md')
    existed = os.path.isfile(out)
    if existed:
        # 覆盖前备份，避免冲掉可能的手写内容
        backup_once(out)
    with open(out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L))
        f.flush()
        os.fsync(f.fileno())
    # 清理历史遗留的 _骨架 文件，避免用户看到陈旧副本
    stale = os.path.join(pd, '项目要点_骨架.md')
    cleaned = False
    if os.path.isfile(stale):
        try:
            os.remove(stale)
            cleaned = True
        except Exception:
            traceback.print_exc()
    return _rc_reply(200, {
        'ok': True, '任务': 'gen_points', '项目': pname,
        '评分项数': len(items), '总分': round(total, 2),
        '已覆盖': existed, '备份': (out + '.bak') if existed else None,
        '已清理旧骨架': cleaned, '文件': out,
        '说明': ('已重新生成 项目要点.md（旧文件备份为 项目要点.md.bak）'
                 if existed else '已生成 项目要点.md')})


def selfcheck(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    want = (params.get('投标单位') or '').strip()
    pd = project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _rc_reply_err(404, '项目不存在：%s' % pname)
    bdir = os.path.join(pd, '投标文件')
    units = {}
    if os.path.isdir(bdir):
        for d in sorted(os.listdir(bdir)):
            dp = os.path.join(bdir, d)
            if not os.path.isdir(dp) or d.endswith('.pages'):
                continue
            fs = [os.path.join(dp, x) for x in os.listdir(dp)
                  if not x.endswith(('.txt', '.json'))
                  and os.path.isfile(os.path.join(dp, x))]
            if fs:
                units[d] = os.path.join(dp, fs[0])
    if want:
        units = {k: v for k, v in units.items() if k == want}
    if not units:
        return _rc_reply_err(404, '没有可自检的投标文件')
    CHECKS = [
        ('业绩表', ['业绩一览表', '类似工程业绩', '类似项目业绩']),
        ('获奖表', ['获奖一览表', '获奖情况']),
        ('工法材料', ['工法']),
        ('项目管理机构人员配备表', ['项目管理机构人员配备表', '项目管理机构人员']),
        ('主要人员简历表', ['简历表']),
        ('注册安全工程师', ['注册安全工程师']),
        ('一级/注册造价工程师', ['注册造价工程师', '一级注册造价']),
        ('一级建造师', ['一级建造师', '一级注册建造师']),
    ]
    out = []
    for unit, bid in units.items():
        txt = bid + '.txt'
        res = {'投标单位': unit, '投标文件': os.path.basename(bid),
               '检查': [], '提示': []}
        if not os.path.isfile(txt):
            res['提示'].append('正文尚未抽取，请先点「开始解读」提交任务')
            out.append(res)
            continue
        with open(txt, encoding='utf-8') as f:
            body = f.read()
        lines = body.split('\n')
        cjk = len(re.findall(r'[\u4e00-\u9fff]', body))
        ratio = round(100.0 * cjk / max(1, len(body)), 2)
        res['页数'] = len(lines)
        res['中文字符'] = cjk
        res['中文占比'] = ratio
        res['文字层'] = ('良好' if ratio >= 30 else
                         ('部分可用' if ratio >= 1 else '不可用'))
        pdir = bid + '.pages'
        n_img = 0
        if os.path.isdir(pdir):
            n_img = len([x for x in os.listdir(pdir)
                         if x.lower().endswith(('.jpg', '.png', '.jpeg'))])
        res['扫描页图片数'] = n_img
        try:
            import ocr_text as _ot3
            _aud = _ot3.audit_images(pdir)
            res['页数'] = _aud['页数']
            res['多图页数'] = len(_aud['多图页'])
            res['扩展名'] = _aud['扩展名']
            if _aud['警告']:
                res['扫描页警告'] = _aud['警告']
        except Exception as _e:
            res['扫描页警告'] = ['审计失败：%r' % _e]
        for label, kws in CHECKS:
            pages = sorted({i + 1 for i, l in enumerate(lines)
                            for k in kws if k in l})
            state = '找到' if pages else '未找到'
            note = ''
            if label == '主要人员简历表' and not pages and n_img > 30:
                state = '可能为扫描件'
                note = '正文未见「简历表」字样，但有 %d 张扫描页，需 OCR 核实' % n_img
            res['检查'].append({'项目': label, '状态': state,
                                '找到': bool(pages),
                                '命中页数': len(pages),
                                '前几页': pages[:6], '说明': note})
        if ('联合体' in unit) or ('主）' in unit and '（成）' in unit):
            pages = sorted({i + 1 for i, l in enumerate(lines)
                            if '联合体协议' in l or '联合体投标协议' in l})
            res['检查'].append({'项目': '联合体协议（联合体投标必查）',
                                '状态': '找到' if pages else '未找到',
                                '找到': bool(pages), '命中页数': len(pages),
                                '前几页': pages[:6], '说明': ''})
        n_resume = len({i + 1 for i, l in enumerate(lines) if '简历表' in l})
        res['简历表页数'] = n_resume
        m = re.search(r'总计\s*(\d+)', body)
        res['配备表总人数'] = int(m.group(1)) if m else None
        if n_resume == 0 and n_img > 30:
            res['提示'].append('「简历表」正文未见文字，但有 %d 张扫描页，'
                               '人员职称需 OCR 或人工核实' % n_img)
        elif n_resume == 0:
            res['提示'].append('未见「简历表」，人员职称可能无法核实')
        if res['配备表总人数'] and res['配备表总人数'] != 13:
            res['提示'].append('配备表总人数为 %s，招标要求 13 岗'
                               % res['配备表总人数'])
        if res['文字层'] == '不可用':
            res['提示'].append('文字层几乎无中文，需依赖 OCR 识读')
        out.append(res)
    return _rc_reply(200, {'ok': True, '任务': 'selfcheck', '项目': pname,
                            '单位数': len(out), '结果': out})


def parse_rules(params):
    """解析评分标准（结构化：每项判定方式 / 需读字段 / 挖到的条件）。"""
    import autoscore
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数：解读必须指定项目，'
                              '避免套用其他项目的标准')
    rules, rpath = load_project_rules(pname)
    if rules is None:
        return _rc_reply_err(404, '项目「%s」尚未保存评分标准（预期文件：%s）'
                              % (pname, rpath))
    items = []
    for g in rules.get('分组') or []:
        for it in g.get('项') or []:
            txt = (it.get('评分标准') or '').strip()
            rec = {'分组': g.get('名称'), '序号': it.get('序号'),
                   '名称': it.get('名称'), '分值': it.get('分值'),
                   '标准字数': len(txt), '标准': txt}
            rec['需读字段'] = read_fields(txt)
            if it.get('主观项'):
                rec['判定方式'] = '主观分档（评委打分）'
                rec['判定方'] = 'agent读文'
                rec['模式'] = '主观分档（由评委/agent 判断档位）'
                rec['可自动'] = False
            elif not txt:
                rec['判定方式'] = '缺文本'
                rec['判定方'] = '无法判定'
                rec['模式'] = '缺少评分标准文本'
                rec['可自动'] = False
            else:
                c = autoscore.mine(txt)
                rec['挖出条件'] = {k: v for k, v in c.items() if k != '原文'}
                if c.get('分级档位'):
                    rec['判定方式'] = '分级计数式'
                    rec['判定方'] = '规则可复算'
                    rec['模式'] = '分级计数式（按级别计数，可程序复算）'
                    rec['可自动'] = True
                elif c.get('单项分') is not None:
                    rec['判定方式'] = '计数式'
                    rec['判定方'] = '规则可复算'
                    rec['模式'] = '计数式（每项得X分，可程序复算）'
                    rec['可自动'] = True
                else:
                    rec['判定方式'] = '条件判定式'
                    rec['判定方'] = 'agent读文'
                    rec['模式'] = ('条件判定式（需读材料判断，由复核 agent 完成，'
                                   '不需要人工）')
                    rec['可自动'] = False
            items.append(rec)
    have_score = len([i for i in items
                      if isinstance(i.get('分值'), (int, float))])
    no_score = len(items) - have_score
    graded = len([i for i in items if (i.get('挖出条件') or {}).get('分级档位')])

    def _sum_score(rows):
        t = 0.0
        for r0 in rows:
            try:
                t += float(r0.get('分值') or 0)
            except Exception:
                pass
        return round(t, 2)

    auto_items = [i for i in items if i.get('可自动')]
    auto_score = _sum_score(auto_items)
    manual_items = [i for i in items if not i.get('可自动')]
    manual_score = _sum_score(manual_items)
    total_score = _sum_score(items)
    report = {'项目': rules.get('项目'), '生成时间': now(),
              '评分项数': len(items), '总分': total_score,
              '有分值项数': have_score, '未填分值项数': no_score,
              '分级计分项数': graded,
              # 新口径（v1.7.7）：说的"能不能被程序独立复算"，不是"要不要人"
              '规则可复算项数': len(auto_items),
              '规则可复算分': auto_score,
              '需读文项数': len(manual_items),
              '需读文分': manual_score,
              # 旧字段保留（兼容旧界面/旧报告）
              '可自动项数': len(auto_items),
              '可自动分': auto_score, '需人工分': manual_score,
              '说明': ('「规则可复算」= 程序能按"每项X分/分级"直接算出分数，'
                       '用于复核后交叉校验；「需读文判定」= 要读证书、工龄、'
                       '注册证等材料才能判，由复核 agent 完成，'
                       '不需要人工。两者都是自动复核。'),
              '结果': items}
    pf = None
    if pname:
        pd0 = project_dir_for(pname)
        if pd0:
            pf = os.path.join(pd0, '评分标准_解读.json')
            try:
                with open(pf, 'w', encoding='utf-8') as f:
                    json.dump(report, f, ensure_ascii=False, indent=1)
            except Exception:
                traceback.print_exc()
    report.update({'ok': True, '任务': 'parse_rules', '项目': pname,
                   '规则来源': rpath, '解读文件': pf})
    return _rc_reply(200, report)


def health(params):
    """检查投标文件的解析完整性：图片解码、文字层、空页。

    专门用来发现「不报错但少了东西」的问题：
      - 图片对象数 vs 解码成功数（滤镜不支持会静默失败）
      - 无文字页中有多少页其实也没有图片（可能是漏导出或真空白）
    """
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    pd = project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _rc_reply_err(404, '项目不存在：%s' % pname)
    bdir = os.path.join(pd, '投标文件')
    units = []
    if os.path.isdir(bdir):
        for d in sorted(os.listdir(bdir)):
            dp = os.path.join(bdir, d)
            if not os.path.isdir(dp) or d.endswith('.pages'):
                continue
            if unit and d != unit:
                continue
            pdfs = [x for x in os.listdir(dp)
                    if x.lower().endswith(('.pdf', '.docx', '.doc'))]
            if not pdfs:
                continue
            # L6：遍历全部文件（多册项目每册都要体检，不能只看第一个）
            for pdf in pdfs:
                units.append((d, dp, os.path.join(dp, pdf)))

    out = []
    for name, dp, pdf in units:
        item = {'投标单位': name, '文件': os.path.basename(pdf),
               '告警': []}
        txt = pdf + '.txt'
        pdir = pdf + '.pages'
        pages = 0
        no_text = 0
        if os.path.isfile(txt):
            with open(txt, encoding='utf-8', errors='ignore') as f:
                lines = f.read().split('\n')
            pages = len(lines)
            no_text = sum(1 for x in lines if len(x.strip()) <= 2)
        item['页数'] = pages
        item['无文字页'] = no_text
        nimgs = 0
        if os.path.isdir(pdir):
            for fn in os.listdir(pdir):
                if fn.lower().endswith(('.jpg', '.jpeg', '.png', '.bmp',
                                        '.webp', '.tif', '.tiff')):
                    nimgs += 1
        item['已导出图片'] = nimgs
        sp = os.path.join(pdir, '.export_stats.json')
        if os.path.isfile(sp):
            try:
                with open(sp, encoding='utf-8') as f:
                    st = json.load(f)
            except Exception:
                st = None
            if st:
                item['图片对象'] = st.get('图片对象')
                item['解码成功'] = st.get('解码成功')
                item['解码失败'] = st.get('解码失败') or {}
                item['滤镜类型'] = st.get('滤镜类型') or {}
                bad = sum((item['解码失败'] or {}).values())
                if bad:
                    item['告警'].append(
                        '有 %d 个图片对象解码失败：%s'
                        % (bad, '、'.join(list(item['解码失败'])[:3])))
        if pages and no_text > 0 and nimgs < no_text * 0.5:
            item['告警'].append(
                '无文字页 %d 页，但只导出 %d 张图——可能有页面未导出'
                % (no_text, nimgs))
        if pages and no_text > pages * 0.8 and nimgs == 0:
            item['告警'].append('几乎所有页面无文字且无图片，可能解析失败')
        item['结论'] = '正常' if not item['告警'] else '需检查'
        out.append(item)

    return _rc_reply(200, {'ok': True, '项目': pname, '单位': out,
                            '需检查': [x['投标单位'] for x in out
                                      if x['告警']],
                            '说明': '体检项：页数 / 无文字页 / 已导出图片 / '
                                    '图片对象与解码结果 / 滤镜类型'})


def rules_snapshot(params):
    """S13-4：一次取全规则——通用口径 + 评分标准 + 项目要点 的全文与 hash。

    让 agent 一次取全，避免"只读了分值字段、没读规则原文"。
    """
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    gk = ''
    if os.path.isfile(os.path.join(HERE, '通用口径.md')):
        try:
            with open(os.path.join(HERE, '通用口径.md'), encoding='utf-8') as f:
                gk = f.read()
        except Exception:
            pass
    rules_txt, points_txt = '', ''
    pd = project_dir_for(pname)
    if pd:
        for name, key in (('评分标准.json', '评分标准'),
                          ('项目要点.md', '项目要点')):
            f = os.path.join(pd, name)
            if os.path.isfile(f):
                try:
                    with open(f, encoding='utf-8') as fh:
                        if key == '评分标准':
                            rules_txt = fh.read()
                        else:
                            points_txt = fh.read()
                except Exception:
                    pass
    return _rc_reply(200, {
        'ok': True, '任务': 'rules_snapshot', '项目': pname,
        '通用口径': gk, '评分标准': rules_txt, '项目要点': points_txt,
        '口径版本': rules_fingerprint(pname),
        '说明': '「口径版本」= 各规则文件的 sha1 短码 + mtime，'
                '结单时请确保按当前这版规则判分。'})


def check_rules(params):
    """对照招标文件校验评分标准（P2-1：自 _run_command 内联分支原样搬出）。"""
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _rc_reply_err(400, '缺少「项目」参数')
    rules, rpath = load_project_rules(pname)
    if rules is None:
        return _rc_reply_err(404, '项目「%s」尚未保存评分标准' % pname)
    pd = project_dir_for(pname)
    tdir = os.path.join(pd, '招标文件') if pd else None
    txts = walk_files(tdir, '.txt') if tdir else []
    if not txts:
        return _rc_reply_err(400, '项目「%s」的招标文件目录下没有正文(.txt)，'
                              '请先上传招标文件' % pname)
    tender = ''
    for f in txts:
        try:
            with open(f, encoding='utf-8') as fh:
                tender += fh.read() + '\n'
        except Exception:
            pass
    issues, items = [], []
    NUM = re.compile(r'(\d+(?:\.\d+)?)\s*分')

    TOTAL_RE = re.compile(
        r'(?:最多得|最高得|本项最高|本项最多得|合计|总分)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*分')
    total = 0.0
    for g in rules.get('分组') or []:
        for it in g.get('项') or []:
            nm = (it.get('名称') or '').strip()
            v = it.get('分值')
            if isinstance(v, (int, float)):
                total += v
            key = re.sub(r'[（(].*?[)）]', '', nm).strip()
            pos = tender.find(key) if key else -1
            rec = {'分组': g.get('名称'), '序号': it.get('序号'),
                   '名称': nm, '分值': v, '在招标文件中': pos >= 0}
            if pos < 0:
                issues.append({'级别': '未找到', '项': nm,
                               '说明': '评分项名称未在招标文件正文中出现，'
                                       '可能是名称写法不同或漏项'})
            # 用「该项自己的评分标准文本」校验分值是否自相矛盾：
            # 若文本里写了「最多得 X 分 / 本项最高 X 分」，应与分值一致。
            # 这样做不受招标文件排版影响，不会把"每项 0.5 分"误当项满分。
            own = (it.get('评分标准') or '').replace('\n', '')
            caps = [float(m.group(1)) for m in TOTAL_RE.finditer(own)]
            if caps:
                rec['文本中的本项满分'] = caps[0] if len(caps) == 1 else caps
                # 一项内含多个子项封顶时（如幕墙8分+装修8分=16分），
                # 子项封顶之和等于分值即属正常
                ok_val = False
                if isinstance(v, (int, float)):
                    if len(caps) > 1 and abs(sum(caps) - float(v)) < 1e-6:
                        ok_val = True
                    elif abs(caps[0] - float(v)) < 1e-6:
                        ok_val = True
                if isinstance(v, (int, float)) and not ok_val:
                    if len(caps) > 1:
                        issues.append({
                            '级别': '疑似不一致', '项': nm,
                            '说明': '你填 %s 分；该项文本里的封顶之和为 %s 分'
                                    '（各子项：%s），请确认分值口径'
                                    % (v, round(sum(caps), 2), caps)})
                    else:
                        issues.append({
                            '级别': '疑似不一致', '项': nm,
                            '说明': '你填的分值是 %s 分，但该项评分标准文本'
                                    '写的是「%s」= %s 分'
                                    % (v, TOTAL_RE.search(own).group(0).strip(),
                                       caps[0])})
            else:
                rec['文本中的本项满分'] = None
            if it.get('主观项') and it.get('名称'):
                rec['主观项'] = True
            items.append(rec)
    nums = [float(x) for x in
            re.findall(r'评分合计\s*\|?\s*(\d+(?:\.\d+)?)', tender)]
    tender_total = nums[0] if nums else None
    if tender_total is not None and abs(tender_total - total) > 1e-6:
        if tender_total > total:
            # 常见情形：招标文件总分 100（技术60+商务40），而只录入了其中一部分
            issues.append({'级别': '提示', '项': '全部',
                           '说明': '你设置合计 %s 分，招标文件评分合计 %s 分。'
                                   '若你只录入了其中某一部分（例如仅商务部分），'
                                   '属正常；若应录全表则可能漏项。'
                                   % (round(total, 2), tender_total)})
        else:
            issues.append({'级别': '合计不符', '项': '全部',
                           '说明': '你设置合计 %s 分，招标文件评分合计 %s 分'
                                   % (round(total, 2), tender_total)})
    if not issues:
        issues.append({'级别': '通过', '项': '—',
                       '说明': '未发现明显问题（已核对：评分项名称是否出现在'
                               '招标文件、每项分值与该评分标准文本里的'
                               '「最多得X分」是否一致、总分合计是否相符；'
                               '分档细节仍需人工确认）'})
    rep = {'项目': pname, '生成时间': now(), '规则来源': rpath,
           '招标文件数': len(txts), '你设置合计': round(total, 2),
           '招标文件合计': tender_total,
           '问题数': len([i for i in issues
                        if i['级别'] in ('疑似不一致', '未找到',
                                        '合计不符')]),
           '问题': issues, '明细': items}
    pf = os.path.join(pd, '评分标准_校验.json')
    try:
        with open(pf, 'w', encoding='utf-8') as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
    except Exception:
        traceback.print_exc()
    rep.update({'ok': True, '任务': 'check_rules', '校验文件': pf})
    return _rc_reply(200, rep)
