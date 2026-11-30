# -*- coding: utf-8 -*-
"""routes_get.py —— GET 接口体。

P2-1 拆分（2026-11-27）：自 server.H 原样搬出，去掉对 HTTP 处理对象的依赖：
  `self._send(code, body[, ctype])` → 返回 `(code, body[, ctype])`；
  `self._err(code, msg)` → 返回 `(code, {'ok': False, 'error': msg})`（与 H._err 等价）；
  `self.path` → 参数 `req_path`；`self._body()` → 参数 `read_body()`（读请求体时机不变）；
  同组方法互调 → 本模块同名函数；H 的静态方法 → `_S.H.<名字>`。
server.H 上保留同名薄包装（`self._reply(...)` 发送响应），路由、命令名、参数与返回结构均不变。
依赖 server.py 的名字一律经 `_S.<名字>` 实时读取（bind() 保存 server 模块引用）。
"""
import json
import os
import re
import time
import traceback
import urllib.parse

_S = None


def bind(server_module):
    """由 server.py 在模块末尾调用。"""
    global _S
    _S = server_module


def _rg_reply(code, body, ctype=None):
    return (code, body) if ctype is None else (code, body, ctype)


def _rg_reply_err(code, msg):
    try:
        msg = re.sub(r"[A-Za-z]:\\[^\s'\"]*", '.', str(msg))
    except Exception:
        pass
    return (code, {'ok': False, 'error': msg})


def _safe_proj(only):
    """P1-2：project 查询参数不得含路径穿越字符；非法返回 None。"""
    if not only:
        return only
    if only in ('.', '..') or any(c in only for c in '\\/:*?"<>|'):
        return None
    return only


def get_bid_files(req_path, p):
    """GET /api/bid_files（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    unit = (qs.get('unit') or qs.get('投标单位') or [''])[0].strip()
    pd = _S.project_dir_for(pname) if pname else None
    up = os.path.join(pd, '投标文件', unit) if pd else None
    files = _S.pick_bid_files(up)
    infos = [_S.bid_file_info(fp) for fp in files]
    return _rg_reply(200, {'ok': True, '项目': pname, '投标单位': unit,
                            '文件数': len(infos), '文件': infos,
                            '说明': '册名=文件名去扩展；出处请写「册名+p页码」'
                                    '（如 技术册p45）'})
    return _S._GET_FALLTHROUGH


def get_bids(req_path, p):
    """GET /api/bids（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    out = []
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    only = _safe_proj((qs.get('project') or [''])[0].strip())
    if only is None:
        return _rg_reply(200, {'ok': True, '文件': []})
    bsearch = (os.path.join(_S.PROJ, only, '投标文件')
               if only else _S.BIDS)
    for fp in _S.walk_files(bsearch, '.pdf.json'):
        try:
            with open(fp, encoding='utf-8') as f:
                d = json.load(f)
            d['项目'] = os.path.basename(
                os.path.dirname(os.path.dirname(
                    os.path.dirname(fp))))
            d['投标人'] = os.path.basename(os.path.dirname(fp))
            out.append(d)
        except Exception:
            pass
    out.sort(key=lambda x: x.get('文件') or '')
    return _rg_reply(200, out)
    return _S._GET_FALLTHROUGH


def get_busy(req_path, p):
    """GET /api/busy（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    rows = _S.submit_inflight_rows()
    if pname:
        rows = [r for r in rows if r.get('项目') == pname]
    tasks = _S.queue_list()
    if pname:
        tasks = [t for t in tasks if (t.get('项目') or '') == pname]
    cnt = {}
    running = []
    for t in tasks:
        st = t.get('状态') or ''
        cnt[st] = cnt.get(st, 0) + 1
        if st == '处理中':
            running.append(t.get('投标人') or '')
    pre = [v for v in (_S._PREWARM_STATE or {}).values()
           if isinstance(v, dict) and v.get('状态') == '运行中']
    pd = _S.project_dir_for(pname) if pname else None
    unrev, total_units = [], 0
    summary = False
    summary_mtime = None
    summary_stale = False
    if pd and os.path.isdir(pd):
        fp_sum = os.path.join(pd, '复核结果汇总.md')
        if os.path.isfile(fp_sum):
            summary = True
            try:
                _st_sum = os.path.getmtime(fp_sum)
                summary_mtime = time.strftime(
                    '%Y-%m-%d %H:%M', time.localtime(_st_sum))
                # S2：汇总是否落后于结果文件
                _rdir0 = os.path.join(pd, '复核报告')
                if os.path.isdir(_rdir0):
                    for _fn0 in os.listdir(_rdir0):
                        if not _fn0.endswith('_复核结果.json'):
                            continue
                        try:
                            if os.path.getmtime(
                                    os.path.join(_rdir0, _fn0)) > _st_sum + 1:
                                summary_stale = True
                                break
                        except Exception:
                            pass
            except Exception:
                pass
        bdir = os.path.join(pd, '投标文件')
        rdir = os.path.join(pd, '复核报告')
        all_u = []
        if os.path.isdir(bdir):
            for d in sorted(os.listdir(bdir)):
                dp = os.path.join(bdir, d)
                if os.path.isdir(dp) and not d.endswith('.pages'):
                    fs = [x for x in os.listdir(dp)
                          if not x.endswith(('.txt', '.json'))
                          and os.path.isfile(os.path.join(dp, x))]
                    if fs:
                        all_u.append(d)
        total_units = len(all_u)
        for u in all_u:
            if not os.path.isfile(os.path.join(rdir, u + '_复核结果.json')):
                unrev.append(u)
    return _rg_reply(200, {
        'ok': True, '项目': pname or None,
        '提交中': [r.get('投标单位') or '' for r in rows],
        '待处理': cnt.get('待处理', 0),
        '处理中': cnt.get('处理中', 0),
        '复核中单位': running,
        '未完成任务': cnt.get('待处理', 0) + cnt.get('处理中', 0),
        '预热中': len(pre),
        '汇总': summary, '汇总时间': summary_mtime,
        '汇总过期': summary_stale,
        '总单位数': total_units, '未复核': unrev,
        '完全可导出': bool(summary) and not unrev,
    })
    return _S._GET_FALLTHROUGH


def get_doc(req_path, p):
    """GET /api/doc（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    nm = (qs.get('name') or ['项目要点.md'])[0].strip()
    ALLOW = ('项目要点.md', '复核结果汇总.md', '项目要点_骨架.md',
             '评分标准.json', '项目信息.json', '复核方法.md')   # L2：补进白名单
    if nm not in ALLOW:
        return _rg_reply_err(400, '不允许读取该文件：%s' % nm)
    if nm == '复核方法.md':
        fp = os.path.join(_S.HERE, '复核方法.md')
    else:
        pd = _S.project_dir_for(pname) if pname else None
        if not pd or not os.path.isdir(pd):
            return _rg_reply_err(404, '项目不存在：%s' % pname)
        fp = os.path.join(pd, nm)
    if not os.path.isfile(fp):
        return _rg_reply_err(404, '文件不存在：%s（可点「生成要点」/「生成汇总」创建）'
                         % nm)
    try:
        with open(fp, encoding='utf-8') as f:
            txt = f.read()
    except Exception as e:
        return _rg_reply_err(500, '读取失败：%r' % e)
    return _rg_reply(200, {'ok': True, '文件': fp, '名称': nm,
                            '字节': len(txt), '内容': txt})
    return _S._GET_FALLTHROUGH


def get_health(p):
    """GET /api/health（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    return _rg_reply(200, {'ok': True, '时间': _S.now(),
                            '队列': len(_S.queue_list()),
                            '项目数': len(os.listdir(_S.PROJ))
                            if os.path.isdir(_S.PROJ) else 0})
    return _S._GET_FALLTHROUGH


def get_index(p):
    """GET / /index.html（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    fp = os.path.join(_S.HERE, 'ui', 'main.html')
    if not os.path.isfile(fp):
        return _rg_reply(500, '<h1>ui/main.html 缺失</h1>',
                          'text/html; charset=utf-8')
    with open(fp, encoding='utf-8') as f:
        return _rg_reply(200, f.read(), 'text/html; charset=utf-8')
    return _S._GET_FALLTHROUGH


def get_issues(req_path, p):
    """GET /api/issues（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    return _rg_reply(200, {'ok': True, '问题反馈': _S.issue_list(pname),
                            '数量': len(_S.issue_list(pname))})
    return _S._GET_FALLTHROUGH


def get_method_doc(p):
    """GET /api/method_doc（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    fp = os.path.join(_S.HERE, '复核方法.md')
    if not os.path.isfile(fp):
        return _rg_reply_err(404, '复核方法.md 不存在')
    with open(fp, encoding='utf-8') as f:
        txt = f.read()
    return _rg_reply(200, {'ok': True, '文件': fp, '名称': '复核方法.md',
                            '字节': len(txt), '内容': txt})
    return _S._GET_FALLTHROUGH


def get_prewarm(p):
    """GET /api/prewarm（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    _S._prune_prewarm_state()   # L3：返回前清掉已结束超 60 分钟的旧状态
    return _rg_reply(200, _S._PREWARM_STATE)
    return _S._GET_FALLTHROUGH


def get_project(p):
    """GET /api/project（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    out = []
    if os.path.isdir(_S.PROJ):
        for d in sorted(os.listdir(_S.PROJ)):
            fp = os.path.join(_S.PROJ, d, '项目信息.json')
            if os.path.isfile(fp):
                try:
                    with open(fp, encoding='utf-8') as f:
                        out.append(json.load(f))
                except Exception:
                    pass
            else:
                out.append({'项目名称': d, '项目编号': '',
                            '目录': os.path.join(_S.PROJ, d)})
    return _rg_reply(200, out)
    return _S._GET_FALLTHROUGH


def get_queue(req_path, p):
    """GET /api/queue（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    tid = (qs.get('id') or [''])[0]
    if tid:
        fp = _S.task_path(tid)
        if not fp:
            return _rg_reply_err(400, '非法任务 id：%s' % tid[:64])
        if not os.path.isfile(fp):
            return _rg_reply_err(404, '任务不存在：%s' % tid)
        with open(fp, encoding='utf-8') as f:
            return _rg_reply(200, json.load(f))
    only = (qs.get('project') or [''])[0].strip()
    rows = _S.queue_list()
    if only:
        rows = [x for x in rows if (x.get('项目') or '') == only]
    return _rg_reply(200, rows)
    return _S._GET_FALLTHROUGH


def get_rescue(req_path, p):
    """GET /api/rescue（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    _n = int((qs.get('n') or ['30'])[0] or 30)
    items = []
    try:
        if os.path.isfile(_S.RESCUE_LOG):
            with open(_S.RESCUE_LOG, encoding='utf-8') as f:
                items = (json.load(f) or [])[-max(1, min(_n, 300)):]
    except Exception:
        traceback.print_exc()
    return _rg_reply(200, {
        'ok': True, '自动兜底': '开' if _S.AUTO_RESCUE else '关',
        '巡检间隔秒': _S.RESCUE_TICK,
        '唤醒宽限分钟': _S.WAKE_GRACE_MIN,
        '最多唤醒次数': _S.WAKE_MAX_TRIES,
        '僵死阈值分钟': _S.STALE_MIN,
        '记录': items})
    return _S._GET_FALLTHROUGH


def get_rules(req_path, p):
    """GET /api/rules（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    want = (qs.get('project') or [''])[0].strip()
    # 指定了项目：只读该项目的标准；没有就返回空标准，绝不借用其它项目的
    if want:
        pd = _S.project_dir_for(want)
        pf = os.path.join(pd, '评分标准.json') if pd else None
        if pf and os.path.isfile(pf):
            try:
                with open(pf, encoding='utf-8') as f:
                    d = json.load(f)
                d['_来源'] = pf
                return _rg_reply(200, d)
            except Exception:
                traceback.print_exc()
        return _rg_reply(200, {'项目': {'名称': want, '编号': ''},
                                '分组': [], '_来源': '(该项目尚无评分标准，'
                                                  '请录入后保存)'})
    pf = _S.project_file('评分标准.json')
    if pf and os.path.isfile(pf):
        try:
            with open(pf, encoding='utf-8') as f:
                d = json.load(f)
            d['_来源'] = pf
            return _rg_reply(200, d)
        except Exception:
            pass
    return _rg_reply(200, _S.load_rules())
    return _S._GET_FALLTHROUGH


def get_scores(req_path, p):
    """GET /api/scores（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    out, seen = [], set()
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    only = _safe_proj((qs.get('project') or [''])[0].strip())
    if only is None:
        return _rg_reply(200, {'ok': True, '明细': [], '单位数': 0})
    proj_list = [only] if only else (
        sorted(os.listdir(_S.PROJ)) if os.path.isdir(_S.PROJ) else [])
    for proj in proj_list:
        if True:
            rdir = os.path.join(_S.PROJ, proj, '复核报告')
            for fp in _S.walk_files(rdir, '.json'):
                # 重做复核的旧结果归档在 _历史\，不计入当前明细
                if os.path.sep + '_历史' + os.path.sep in fp:
                    continue
                try:
                    with open(fp, encoding='utf-8') as f:
                        d = json.load(f)
                    if isinstance(d, dict) and d.get('评分'):
                        d.setdefault('项目', proj)
                        _bad = _S.check_result_shape(d)
                        if _bad:
                            d['_数据异常'] = _bad
                        out.append(d)
                        seen.add(os.path.basename(fp))
                except Exception:
                    pass
    sd = os.path.join(_S.WORK, 'scores')
    if not only and os.path.isdir(sd):
        for fn in sorted(os.listdir(sd)):
            if fn.endswith('.json') and fn not in seen:
                try:
                    with open(os.path.join(sd, fn), encoding='utf-8') as f:
                        out.append(json.load(f))
                except Exception:
                    pass
    return _rg_reply(200, out)
    return _S._GET_FALLTHROUGH


def get_session_health(req_path, p):
    """GET /api/session/health（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    _proj = (qs.get('project') or [''])[0].strip()
    return _rg_reply(200, _S.session_health(_proj or None))
    return _S._GET_FALLTHROUGH


def get_submit_last(req_path, p):
    """GET /api/submit/last（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname0 = (qs.get('project') or [''])[0].strip()
    left = _S.submit_last_failed()
    rows = (left.get('未完成') or [])
    if pname0:
        rows = [r for r in rows if r.get('项目') == pname0]
    return _rg_reply(200, {'ok': True, '遗留未完成': rows,
                            '遗留时间': left.get('时间'),
                            '最近': _S.submit_log_list(pname0)})
    return _S._GET_FALLTHROUGH


def get_submit_progress(req_path, p):
    """GET /api/submit_progress（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    bid = ((qs.get('batch') or qs.get('批次') or [''])[0] or '').strip()
    snap = _S.submit_snapshot(bid or None)
    if bid and not snap:
        return _rg_reply_err(404, '批次不存在或已过期：%s' % bid)
    return _rg_reply(200, {'ok': True, '批次': snap})
    return _S._GET_FALLTHROUGH


def get_tenders(req_path, p):
    """GET /api/tenders（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    out = []
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    only = _safe_proj((qs.get('project') or [''])[0].strip())
    if only is None:
        return _rg_reply(200, {'ok': True, '文件': []})
    plist = [only] if only else (
        sorted(os.listdir(_S.PROJ)) if os.path.isdir(_S.PROJ) else [])
    if True:
        for proj in plist:
            tdir = os.path.join(_S.PROJ, proj, '招标文件')
            for fp in _S.walk_files(tdir, '.json'):
                if fp.endswith('.tables.json'):
                    continue
                try:
                    with open(fp, encoding='utf-8') as f:
                        d = json.load(f)
                    d['项目'] = proj
                    out.append(d)
                except Exception:
                    pass
    out.sort(key=lambda x: (x.get('项目') or '', x.get('文件') or ''))
    return _rg_reply(200, out)
    return _S._GET_FALLTHROUGH


def get_units(req_path, p):
    """GET /api/units（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    if not pname:
        d0 = _S.current_project_dir()
        pname = os.path.basename(d0) if d0 else ''
    pd = _S.project_dir_for(pname) if pname else None
    if not pd or not os.path.isdir(pd):
        return _rg_reply_err(404, '项目不存在：%s' % pname)
    bdir = os.path.join(pd, '投标文件')
    rdir = os.path.join(pd, '复核报告')
    out = []
    if os.path.isdir(bdir):
        for u in sorted(os.listdir(bdir)):
            up = os.path.join(bdir, u)
            if not os.path.isdir(up) or u.endswith('.pages'):
                continue
            files = _S.pick_bid_files(up)
            if not files:
                continue
            rec = {'投标单位': u, '投标文件': files[0],
                   '文件数': len(files),
                   '文件大小MB': round(sum(os.path.getsize(x)
                                          for x in files) / 1048576.0, 1),
                   '已复核': False, '得分': None, '满分': None,
                   '未决项': [], '复核时间': None,
                   '提交中': _S.submit_inflight_busy(pname, u)}
            # ---- 耗时估算 + OCR 状态：遍历每个文件的 .pages ----
            try:
                n_img = 0
                need_ocr = 0
                done_ocr = 0
                for _fp in files:
                    pdir = _fp + '.pages'
                    if not os.path.isdir(pdir):
                        continue
                    # 该文件的正文行：判断每页是否已有文字层（>40 字不需要 OCR）
                    _txt_lines = []
                    _txt_path = _fp + '.txt'
                    if os.path.isfile(_txt_path):
                        try:
                            with open(_txt_path, encoding='utf-8',
                                      errors='ignore') as _tf:
                                _txt_lines = _tf.read().split('\n')
                        except Exception:
                            _txt_lines = []
                    for fn in os.listdir(pdir):
                        if not fn.lower().endswith(('.jpg', '.jpeg',
                                                    '.png', '.bmp',
                                                    '.webp', '.tif',
                                                    '.tiff')):
                            continue
                        n_img += 1
                        # 页号从文件名 pNNNN_iN.jpg 解析；有文字层的页不 OCR
                        _m = re.match(r'[pP](\d+)', fn)
                        _pg = int(_m.group(1)) if _m else 0
                        if _pg and 1 <= _pg <= len(_txt_lines) \
                                and len((_txt_lines[_pg - 1] or '').strip()) > 40:
                            continue
                        need_ocr += 1
                    cache = os.path.join(pdir, '.ocr_cache')
                    if os.path.isdir(cache):
                        done_ocr += len([x for x in os.listdir(cache)
                                         if x.endswith('.json')])
                rec['图片数'] = n_img
                rec['需OCR页'] = need_ocr
                rec['已OCR页'] = done_ocr
                rec['已导页'] = n_img > 0
                rec['OCR完成'] = (need_ocr > 0 and done_ocr >= need_ocr)
                if n_img:
                    rec['预计分钟'] = round(n_img * _S.OCR_PER_IMG / 60.0, 1)
                txt = os.path.join(up, files[0] + '.txt')
                if os.path.isfile(txt):
                    with open(txt, encoding='utf-8', errors='ignore') as f:
                        rec['页数'] = f.read().count('\n') + 1
            except Exception:
                pass
            rf = os.path.join(rdir, u + '_复核结果.json')
            if os.path.isfile(rf):
                try:
                    with open(rf, encoding='utf-8') as f:
                        d2 = json.load(f)
                    rec['已复核'] = True
                    rec['得分'] = d2.get('小计')
                    rec['满分'] = d2.get('满分')
                    rec['未决项'] = d2.get('未决项') or []
                    rec['复核时间'] = d2.get('复核时间')
                    try:
                        import glob as _g
                        for qf in _g.glob(os.path.join(_S.QUEUE, '*.json')):
                            with open(qf, encoding='utf-8') as qfh:
                                t2 = json.load(qfh)
                            if t2.get('项目') != pname or \
                                    t2.get('投标人') != u:
                                continue
                            a2 = _S._dt_parse(t2.get('提交时间'))
                            b2 = _S._dt_parse(t2.get('完成时间'))
                            if a2 and b2 and b2 > a2:
                                rec['实际分钟'] = round(
                                    (b2 - a2).total_seconds() / 60.0, 1)
                                rec['队列号'] = t2.get('id')
                            break
                    except Exception:
                        pass
                    bad = _S.check_result_shape(d2)
                    if bad:
                        rec['数据异常'] = '结果文件缺少或类型不符：' + '、'.join(bad)
                except Exception as e:
                    rec['数据异常'] = '结果文件无法解析：%r' % e
            out.append(rec)
    return _rg_reply(200, {'项目': pname, '单位数': len(out),
                            '已复核': len([x for x in out if x['已复核']]),
                            '单位': out})
    return _S._GET_FALLTHROUGH
