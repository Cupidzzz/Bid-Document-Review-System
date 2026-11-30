# -*- coding: utf-8 -*-
"""ocr_cmds.py —— OCR / 页面命令。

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
import shutil
import traceback

_S = None


def bind(server_module):
    """由 server.py 在模块末尾调用。"""
    global _S
    _S = server_module


def _oc_reply(code, body, ctype=None):
    return (code, body) if ctype is None else (code, body, ctype)


def _oc_reply_err(code, msg):
    try:
        msg = re.sub(r"[A-Za-z]:\\[^\s'\"]*", '.', str(msg))
    except Exception:
        pass
    return (code, {'ok': False, 'error': msg})


def ocr_pages(params):
    """按页 OCR（P0-2）。

    参数：
        项目 / 投标单位（必填）
        页     : [12,13] 或 "12,13"
        范围   : "p120-140" / "120-140"（与 页 二选一）
        全部图 : 默认 true —— 同一页的 i0/i1/i2… 全部识别（漏图是主要风险源）
        强制   : 默认 false —— true 时忽略缓存重新识别
        含文字 : 默认 true —— 是否在返回里带上识别文字
        最多   : 单次页数上限，默认 20（超过请分批）

    返回：结果[每页]、覆盖{请求页数,命中,缺失}、无文字页、疑似空页。
    """
    import ocr_text as _ot

    def _page_set():
        out = []
        raw = params.get('页')
        if isinstance(raw, (list, tuple)):
            for x in raw:
                try:
                    out.append(int(x))
                except Exception:
                    pass
        elif raw not in (None, ''):
            for x in re.split(r'[,，\s]+', str(raw)):
                if x.isdigit():
                    out.append(int(x))
        rng = (params.get('范围') or '').strip()
        if rng:
            m = re.match(r'^[pP]?\s*(\d+)\s*[\-~至]\s*[pP]?\s*(\d+)$', rng)
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                if a > b:
                    a, b = b, a
                out.extend(range(a, b + 1))
            else:
                for x in re.split(r'[,，\s]+', rng.lstrip('pP')):
                    if x.isdigit():
                        out.append(int(x))
        return sorted(set(p for p in out if p > 0))

    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if any(c in unit for c in '\\/:*?"<>|') or unit in ('.', '..'):
        return _oc_reply_err(400, '投标单位名称非法：%s' % unit)
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    if not unit:
        return _oc_reply_err(400, '缺少「投标单位」参数')
    pd = _S.project_dir_for(pname)
    up = os.path.join(pd, '投标文件', unit) if pd else None
    if not up or not os.path.isdir(up):
        return _oc_reply_err(404, '项目「%s」下没有投标单位「%s」' % (pname, unit))
    bids = _S.pick_bid_files(up)
    if not bids:
        return _oc_reply_err(400, '「%s」目录下没有投标文件' % unit)
    want_file = (params.get('文件') or params.get('册') or '').strip()
    bid = None
    if want_file:
        bid = next((x for x in bids
                    if os.path.basename(x) == want_file
                    or os.path.splitext(os.path.basename(x))[0] == want_file),
                   None)
        if not bid:
            return _oc_reply_err(404, '「%s」下没有名为「%s」的投标文件（可选：%s）'
                             % (unit, want_file,
                                '、'.join(os.path.basename(x) for x in bids)))
    if not bid:
        bid = bids[0]
    pdir = bid + '.pages'
    if not os.path.isdir(pdir):
        return _oc_reply_err(400, '「%s」还没有导出扫描页（.pages 不存在）'
                         % os.path.basename(bid))

    pages = _page_set()
    if not pages:
        return _oc_reply_err(400, '缺少页范围：请传 页:[1,2] 或 范围:"p120-140"')
    cap = int(params.get('最多') or 20)
    cap = max(1, min(cap, 60))
    if len(pages) > cap:
        return _oc_reply_err(400, '一次请求 %d 页，超过上限 %d 页；'
                              '请分批（每批建议 10~20 页）'
                         % (len(pages), cap))

    info = _ot.collect_page_images(pdir)
    per = info.get('页') or {}
    all_images = bool(params.get('全部图', True))
    force = bool(params.get('强制'))
    with_text = bool(params.get('含文字', True))

    missing = [p for p in pages if p not in per]
    rows, empty_pages, suspect = [], [], []
    for p in pages:
        imgs = per.get(p) or []
        use = imgs if all_images else imgs[:1]
        texts, srcs = [], []
        for img in use:
            try:
                cached = _ot._cache_file(img)
                hit = (not force) and os.path.isfile(cached)
                # M9：与预热带锁路径统一单飞锁（HEAVY_LOCK），
                # 避免与后台预热并发时各开满线程、同一页算两遍
                with _S.HEAVY_LOCK:
                    txt = _ot.ocr_image(img, use_cache=not force,
                                        foreground=True)
            except Exception as e:
                txt = ''
                srcs.append('失败：%r' % e)
                texts.append('')
                continue
            texts.append(txt or '')
            srcs.append('缓存' if hit else '新识别')
        joined = '\n'.join(t for t in texts if t)
        rec = {'页': p, '图数': len(imgs), '读取图数': len(use),
               '识别字数': len(joined),
               '来源': '缓存' if srcs and all(x == '缓存' for x in srcs)
                       else ('新识别' if srcs else '无图')}
        if with_text:
            rec['文字'] = joined if len(joined) <= 20000 else joined[:20000]
            if len(joined) > 20000:
                rec['截断'] = True
        if not imgs:
            missing.append(p)
        elif not joined:
            rec['疑似空页'] = True
            suspect.append(p)
        rows.append(rec)

    covered = [r['页'] for r in rows if r['图数'] > 0]
    return _oc_reply(200, {
        'ok': True, '任务': 'ocr_pages', '项目': pname, '投标单位': unit,
        '页目录': pdir, '结果': rows,
        '覆盖': {'请求页数': len(pages), '命中': len(covered),
                 '缺失': sorted(set(missing))},
        '无文字页': sorted(suspect),
        '说明': ('「疑似空页」= 该页有图但识别不到文字，须回原图核对，'
                 '不得当作"没有该材料"；「覆盖.缺失」= 该页没有导出扫描图。')
    })


def ocr_files(params):
    """对勾选的文件逐个 抽正文→导页→预热 OCR（多文件 OCR 的核心）。

    参数：项目、投标单位、文件（文件名列表；缺省=该单位全部文件）。
    未勾选的文件不 OCR；返回逐文件处理结果，供界面回显。
    """
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    want = params.get('文件') or params.get('册') or []
    if isinstance(want, str):
        want = [x.strip() for x in want.split(',') if x.strip()]
    if not pname or not unit:
        return _oc_reply_err(400, '缺少「项目」或「投标单位」参数')
    pd = _S.project_dir_for(pname)
    up = os.path.join(pd, '投标文件', unit) if pd else None
    files = _S.pick_bid_files(up)
    if not files:
        return _oc_reply_err(404, '项目「%s」下投标单位「%s」没有投标文件'
                         % (pname, unit))
    if want:
        by_name = {os.path.basename(x): x for x in files}
        picked = []
        for w in want:
            w = w.strip()
            fp = by_name.get(w)
            if not fp:
                fp = next((x for x in files
                           if os.path.splitext(os.path.basename(x))[0] == w),
                          None)
            if fp:
                picked.append(fp)
    else:
        picked = files
    started = []
    for fp in picked:
        base = os.path.basename(fp)
        vol = os.path.splitext(base)[0]
        steps = []
        txt = fp + '.txt'
        # 抽正文（若缺）
        if not os.path.isfile(txt):
            try:
                with open(fp, 'rb') as fh:
                    head = fh.read(8)
                if head[:4] == b'PK\x03\x04':
                    import docx_text as m
                elif head[:5] == b'%PDF-':
                    import pdf_text as m
                else:
                    import doc_text as m
                r = m.extract(fp)
                body = r.pop('正文', '')
                with open(txt, 'w', encoding='utf-8') as fh:
                    fh.write(body)
                steps.append('抽取正文 %d 字' % len(body))
            except Exception as e:
                traceback.print_exc()
                steps.append('抽取正文失败：%r' % e)
        else:
            steps.append('正文已存在')
        # 导页（若缺）
        pdir = fp + '.pages'
        # M10：复用需认 .pages.json 索引，否则半套旧图被永久复用
        if fp.lower().endswith('.pdf') and \
                not (os.path.isdir(pdir)
                     and os.path.isfile(fp + '.pages.json')):
            try:
                import pdf_images
                idx = pdf_images.export(fp, pdir, only_blank_pages=True)
                _S.atomic_write_json(fp + '.pages.json', idx)
                steps.append('导出扫描页 %d 张' % idx.get('图片数', 0))
            except Exception as e:
                traceback.print_exc()
                steps.append('导出扫描页失败：%r' % e)
        elif os.path.isdir(pdir):
            steps.append('扫描页已存在')
        # 预热 OCR：cap=0 表示“全部缺文字层的页”（勾选即全跑，不挑锚点）
        n = _S.start_prewarm('ocr-%s-%s' % (unit, vol), unit,
                          txt if os.path.isfile(txt) else None,
                          pdir if os.path.isdir(pdir) else None,
                          cap=0)
        if n:
            steps.append('后台 OCR %d 页' % n)
        started.append({'文件': base, '册名': vol, '预热页数': n,
                        '处理': steps})
    return _oc_reply(200, {'ok': True, '任务': 'ocr_files',
                            '投标单位': unit, '已启动': started,
                            '说明': '后台识别中，可用 /api/prewarm 看进度；'
                                    '未勾选的文件不会 OCR。'})


def page_crop(params):
    """裁图：返回某页指定矩形区域放大后的 PNG（base64），供 agent 回原图核对手写/关键字段。

    参数：
        项目 / 投标单位（必填）、页（必填）
        x0,y0,x1,y1（原始像素坐标，缺省整页）
        倍数（默认 2，上限 6）
    返回：png_base64、原图尺寸、裁切范围、放大后尺寸。
    """
    import base64

    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if any(c in unit for c in '\\/:*?"<>|') or unit in ('.', '..'):
        return _oc_reply_err(400, '投标单位名称非法：%s' % unit)
    page = params.get('页')
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    if not unit:
        return _oc_reply_err(400, '缺少「投标单位」参数')
    if page in (None, ''):
        return _oc_reply_err(400, '缺少「页」参数')
    try:
        page = int(page)
    except Exception:
        return _oc_reply_err(400, '「页」必须是数字')
    pd = _S.project_dir_for(pname)
    up = os.path.join(pd, '投标文件', unit) if pd else None
    if not up or not os.path.isdir(up):
        return _oc_reply_err(404, '项目「%s」下没有投标单位「%s」' % (pname, unit))
    bids = _S.pick_bid_files(up)
    if not bids:
        return _oc_reply_err(400, '「%s」目录下没有投标文件' % unit)
    pdir = bids[0] + '.pages'
    if not os.path.isdir(pdir):
        return _oc_reply_err(400, '「%s」还没有导出扫描页（.pages 不存在）'
                         % os.path.basename(bids[0]))
    import ocr_text as _ot
    info = _ot.collect_page_images(pdir)
    per = (info or {}).get('页') or {}
    imgs = per.get(page) or []
    if not imgs:
        return _oc_reply_err(404, '第 %d 页没有扫描图（可能是文字层页，未导出图片）'
                         % page)
    img_path = imgs[0]
    import cv2
    import numpy as np
    try:
        with open(img_path, 'rb') as f:
            buf = np.frombuffer(f.read(), dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    except Exception:
        img = None
    if img is None:
        return _oc_reply_err(500, '读图失败：%s' % os.path.basename(img_path))
    h, w = img.shape[:2]

    def _n(k, default):
        v = params.get(k)
        try:
            return int(float(v))
        except Exception:
            return default

    x0 = max(0, min(w - 1, _n('x0', 0)))
    y0 = max(0, min(h - 1, _n('y0', 0)))
    x1 = max(x0 + 1, min(w, _n('x1', w)))
    y1 = max(y0 + 1, min(h, _n('y1', h)))
    try:
        zoom = float(params.get('倍数') or 2)
    except Exception:
        zoom = 2.0
    zoom = max(1.0, min(6.0, zoom))
    crop = img[y0:y1, x0:x1]
    if zoom != 1.0:
        crop = cv2.resize(crop, None, fx=zoom, fy=zoom,
                          interpolation=cv2.INTER_CUBIC)
    ok, enc = cv2.imencode('.png', crop)
    if not ok:
        return _oc_reply_err(500, 'PNG 编码失败')
    b64 = base64.b64encode(enc.tobytes()).decode('ascii')
    return _oc_reply(200, {
        'ok': True, '任务': 'page_crop', '页': page,
        '文件': os.path.basename(img_path), '原图尺寸': [w, h],
        '裁切': [x0, y0, x1, y1], '倍数': zoom,
        '尺寸': [crop.shape[1], crop.shape[0]], 'png_base64': b64})


def engine_info():
    """一次说清：现在跑的是哪个推理后端、什么版本、几路并发、吞吐多少。

    引擎是进程级配置（启动时由 OCR_ENGINE 决定），与「某次预热任务的状态」
    不是一回事，所以单独一个 /api/engine，不塞进 /api/prewarm。
    """
    _svc = _S.H._service_version()
    _wk = {}
    try:
        import wake as _wake
        _sid, _src, _title = _wake.resolve_session()
        _wk = {'sessionId': _sid, '来源': _src, '标题': _title}
    except Exception as e:
        _wk = {'错误': repr(e)[:120]}
    try:
        import ocr_text as _ot
    except Exception as e:
        return _oc_reply(200, {'ok': False, '错误': repr(e)})
    ov = (getattr(_ot, '_ENGINE_NAME', 'onnxruntime') == 'openvino')
    ver = ''
    try:
        if ov:
            import openvino
            ver = getattr(openvino, '__version__', '')
        else:
            import onnxruntime
            ver = onnxruntime.__version__
    except Exception:
        ver = ''
    device = (os.environ.get('OCR_OV_DEVICE') or 'CPU').upper() if ov else 'CPU'
    try:
        # 2026-11-02：默认 2（原 3）。每线程各自的 InferRequest 会追加提交内存，
        # 3 线程在 8 GB 机器上叠加其它 python 进程容易触顶，触发
        # 「python.exe 无法启动 0xc0000142」。要更快可显式 set OCR_PREWARM_WORKERS=3。
        workers = int(os.environ.get('OCR_PREWARM_WORKERS') or 2)
    except Exception:
        workers = 2
    # 最近一次完成的预热（按完成时间取最新，不是取最大值）；没有就回落落盘记录
    last, src = None, '本次进程'
    for st in (_S._PREWARM_STATE or {}).values():
        if not (isinstance(st, dict) and st.get('状态') == '完成'
                and st.get('页每分钟')):
            continue
        if last is None or str(st.get('完成时间') or '') > str(last.get('完成时间') or ''):
            last = st
    if last is None:
        try:
            with open(_S.OCR_STATS, encoding='utf-8') as fh:
                last = json.load(fh)
            src = '落盘记录'
        except Exception:
            last = None
    recent = last.get('页每分钟') if last else None
    # S8（v1.8.0）：参考吞吐不再写死，优先用"本机最近一次真实预热"的数字。
    # 只有拿不到落盘记录（或引擎对不上）时才回落到出厂常量，并注明来源。
    _DEFAULT_TPUT = 51.6 if ov else 16.0
    _ref, _ref_src = _DEFAULT_TPUT, '出厂常量（尚无本机实测）'
    try:
        _tput = float(recent) if recent else None
    except Exception:
        _tput = None
    if _tput and _tput > 0:
        _eng_last = str((last or {}).get('引擎') or '').lower()
        if (not _eng_last) or (_eng_last == ('openvino' if ov else 'onnxruntime')):
            _ref, _ref_src = round(_tput, 1), '本机最近一次实测'
        else:
            _ref_src = ('出厂常量（最近一次实测用的是 %s，与当前引擎不同）'
                        % _eng_last)
    return _oc_reply(200, {
        'ok': True,
        '引擎': 'openvino' if ov else 'onnxruntime',
        '显示': 'OpenVINO' if ov else 'ONNX Runtime',
        '版本': ver, '设备': device, '并发': workers,
        '服务端版本': _svc.get('版本'), '服务端构建': _svc.get('构建'),
        '最近预热页每分': round(float(recent), 1) if recent else None,
        '最近预热单位': (last or {}).get('投标单位') or (last or {}).get('单位'),
        '最近预热时间': (last or {}).get('完成时间') or (last or {}).get('时间'),
        '最近预热来源': src if last else None,
        '参考页每分': _ref,
        '参考页每分来源': _ref_src,
        '唤醒目标': _wk.get('sessionId'), '唤醒来源': _wk.get('来源'),
        '唤醒标题': _wk.get('标题'),
        '说明': '切换引擎后缓存按引擎分开，旧缓存不会命中，会重跑一次'})


def ocr_search(params):
    """扫描页 OCR 全文检索（S14）：遍历该册 .ocr_cache，返回关键词命中页/句。

    参数：
        项目 / 投标单位（必填）、关键词（列表或逗号/空格分隔）、可选 文件/册
    返回：命中[{页,关键词,命中句}]、命中页数、已覆盖页数、未覆盖页（有图但无缓存）。
    """
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if any(c in unit for c in '\\/:*?"<>|') or unit in ('.', '..'):
        return _oc_reply_err(400, '投标单位名称非法：%s' % unit)
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    if not unit:
        return _oc_reply_err(400, '缺少「投标单位」参数')
    raw_kw = params.get('关键词')
    if isinstance(raw_kw, (list, tuple)):
        kws = [str(k).strip() for k in raw_kw if str(k).strip()]
    else:
        kws = [k.strip() for k in re.split(r'[,，、\s]+', str(raw_kw or ''))
               if k.strip()]
    if not kws:
        return _oc_reply_err(400, '缺少「关键词」参数')
    pd = _S.project_dir_for(pname)
    up = os.path.join(pd, '投标文件', unit) if pd else None
    if not up or not os.path.isdir(up):
        return _oc_reply_err(404, '项目「%s」下没有投标单位「%s」' % (pname, unit))
    bids = _S.pick_bid_files(up)
    if not bids:
        return _oc_reply_err(400, '「%s」目录下没有投标文件' % unit)
    want_file = (params.get('文件') or params.get('册') or '').strip()
    bid = None
    if want_file:
        bid = next((x for x in bids
                    if os.path.basename(x) == want_file
                    or os.path.splitext(os.path.basename(x))[0] == want_file),
                   None)
    if not bid:
        bid = bids[0]
    pdir = bid + '.pages'
    if not os.path.isdir(pdir):
        return _oc_reply_err(400, '「%s」还没有导出扫描页（.pages 不存在）'
                         % os.path.basename(bid))
    import ocr_text as _ot
    cache_dir = os.path.join(pdir, _ot.CACHE_DIRNAME)
    hits, covered = [], set()
    if os.path.isdir(cache_dir):
        for fn in sorted(os.listdir(cache_dir)):
            if not fn.endswith('.json'):
                continue
            fp = os.path.join(cache_dir, fn)
            try:
                with open(fp, encoding='utf-8') as f:
                    d = json.load(f)
            except Exception:
                continue
            txt = (d or {}).get('文字') if isinstance(d, dict) else ''
            if not isinstance(txt, str) or not txt:
                continue
            m = re.match(r'[pP](\d+)', fn)
            page = int(m.group(1)) if m else None
            if page is not None:
                covered.add(page)
            for kw in kws:
                if kw not in txt:
                    continue
                idx = txt.find(kw)
                ctx = txt[max(0, idx - 20):idx + len(kw) + 20].replace('\n', ' ')
                hits.append({'页': page, '关键词': kw, '命中句': ctx})
                break
    info = _ot.collect_page_images(pdir)
    per = (info or {}).get('页') or {}
    uncovered = sorted(p for p in per if p not in covered)
    return _oc_reply(200, {
        'ok': True, '任务': 'ocr_search', '项目': pname, '投标单位': unit,
        '关键词': kws, '命中': hits,
        '命中页数': len(set(h['页'] for h in hits if h['页'] is not None)),
        '已覆盖页数': len(covered), '未覆盖页': uncovered,
        '说明': '「未覆盖页」= 有扫描图但尚无 OCR 缓存，建议先 ocr_pages 补识别再检索',
    })


def clean_pages(params):
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    if any(c in unit for c in '\\/:*?"<>|') or unit in ('.', '..'):
        return _oc_reply_err(400, '投标单位名称非法：%s' % unit)
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    pd = _S.project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _oc_reply_err(404, '项目不存在：%s' % pname)
    bdir = os.path.join(pd, '投标文件')
    targets = []
    if os.path.isdir(bdir):
        for u in sorted(os.listdir(bdir)):
            if unit and u != unit:
                continue
            up = os.path.join(bdir, u)
            if not os.path.isdir(up):
                continue
            for d in os.listdir(up):
                dp = os.path.join(up, d)
                if os.path.isdir(dp) and d.endswith('.pages'):
                    targets.append((u, dp))
    if not targets:
        return _oc_reply(200, {'ok': True, '任务': 'clean_pages',
                                '已清理': [], '释放MB': 0,
                                '说明': '没有找到扫描页目录'})
    freed = 0
    removed = []
    for u, dp in targets:
        sz = 0
        n = 0
        for f in os.listdir(dp):
            fp = os.path.join(dp, f)
            if os.path.isfile(fp):
                sz += os.path.getsize(fp)
                n += 1
        try:
            shutil.rmtree(dp)
            freed += sz
            removed.append({'投标单位': u, '目录': os.path.basename(dp),
                            '张数': n, 'MB': round(sz / 1048576.0, 1)})
        except Exception as e:
            traceback.print_exc()
    return _oc_reply(200, {'ok': True, '任务': 'clean_pages',
                            '已清理': removed,
                            '释放MB': round(freed / 1048576.0, 1),
                            '说明': '扫描页已删除；下次复核该单位时会重新导出'
                                    '（约 30~60 秒/份）'})


def ocr_prewarm(params):
    pname = (params.get('项目') or '').strip()
    unit = (params.get('投标单位') or '').strip()
    cap = params.get('上限')
    cap = _S._PREWARM_DEFAULT_CAP if cap is None else cap
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    pd = _S.project_dir_for(pname)
    bdir = os.path.join(pd, '投标文件') if pd else None
    if not bdir or not os.path.isdir(bdir):
        return _oc_reply_err(404, '项目「%s」没有投标文件' % pname)
    units = [unit] if unit else sorted(
        d for d in os.listdir(bdir) if os.path.isdir(os.path.join(bdir, d)))
    started = []
    for u in units:
        up = os.path.join(bdir, u)
        if not os.path.isdir(up):
            continue
        bids = _S.pick_bid_files(up)
        if not bids:
            continue
        extra = []
        rf = os.path.join(pd, '复核报告', u + '_复核结果.json')
        if os.path.isfile(rf):
            try:
                with open(rf, encoding='utf-8') as f:
                    d = json.load(f)
                for it in (d.get('评分') or []):
                    for m in re.finditer(r'p(\d+)', str(it.get('出处') or '')):
                        extra.append(int(m.group(1)))
            except Exception:
                pass
        for bid in bids:
            vol = os.path.splitext(os.path.basename(bid))[0]
            txt = bid + '.txt'
            pdir = bid + '.pages'
            n = _S.start_prewarm('manual-' + u + '-' + vol, u,
                              txt if os.path.isfile(txt) else None,
                              pdir if os.path.isdir(pdir) else None,
                              extra_pages=extra, cap=cap)
            started.append({'投标单位': u, '文件': os.path.basename(bid),
                            '预热页数': n})
    return _oc_reply(200, {'ok': True, '任务': 'ocr_prewarm',
                            '已启动': started,
                            '说明': '后台识别中，可用 /api/prewarm 查看进度；'
                                    '识别结果写入各页 .ocr_cache'})


def ocr_plan(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    pd = _S.project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _oc_reply_err(404, '项目「%s」不存在' % pname)
    rules_path = os.path.join(pd, '评分标准.json')
    bdir = os.path.join(pd, '投标文件')
    want = (params.get('投标单位') or '').strip()
    units = []
    if os.path.isdir(bdir):
        for name in sorted(os.listdir(bdir)):
            up = os.path.join(bdir, name)
            if not os.path.isdir(up) or name.endswith('.pages'):
                continue
            if want and name != want:
                continue
            pdfs = [os.path.join(up, x) for x in sorted(os.listdir(up))
                    if x.lower().endswith('.pdf')]
            if not pdfs:
                continue
            pdf = pdfs[0]
            txt = pdf + '.txt'
            if not os.path.isdir(pdf + '.pages') or not os.path.isfile(txt):
                units.append({'投标人': name, '状态': '尚未抽取正文/扫描页'})
                continue
            try:
                import review_plan as rp
                p = rp.plan(pdf, txt,
                            rules_path if os.path.isfile(rules_path) else
                            [{'序号': '1', '名称': '全部证据', '分值': 1}])
                units.append({'投标人': name, '状态': 'ok',
                              '计划': p, '估算': rp.estimate(p)})
            except Exception as e:
                traceback.print_exc()
                units.append({'投标人': name, '状态': '失败：%r' % e})
    if not units:
        return _oc_reply_err(404, '项目「%s」下没有可用的投标文件' % pname)
    return _oc_reply(200, {'ok': True, '任务': 'ocr_plan', '项目': pname,
                            '单位': units,
                            '说明': '按「分值/图片数」从高到低识别；'
                                    '先定位证据章节，只识别必需页'})


def check_images(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _oc_reply_err(400, '缺少「项目」参数')
    pd = _S.project_dir_for(pname)
    if not pd or not os.path.isdir(pd):
        return _oc_reply_err(404, '项目「%s」不存在' % pname)
    import ocr_text
    bdir = os.path.join(pd, '投标文件')
    units = []
    if os.path.isdir(bdir):
        for name in sorted(os.listdir(bdir)):
            up = os.path.join(bdir, name)
            if not os.path.isdir(up) or name.endswith('.pages'):
                continue
            pds = [d for d in sorted(os.listdir(up)) if d.endswith('.pages')]
            if not pds:
                units.append({'投标人': name, '状态': '未导出扫描页'})
                continue
            pdir = os.path.join(up, pds[0])
            a = ocr_text.audit_images(pdir)
            units.append({'投标人': name, '状态': a['结论'],
                          '页数': a['页数'], '图片数': a['图片数'],
                          '多图页数': len(a['多图页']),
                          '多图页': sorted(a['多图页'])[:40],
                          '扩展名': a['扩展名'], '警告': a['警告']})
    need = [u['投标人'] for u in units if u.get('警告')]
    return _oc_reply(200, {'ok': True, '任务': 'check_images', '项目': pname,
                            '单位': units, '需注意': need,
                            '说明': '「一页多图」页必须逐张读取，'
                                    '不得只读 i0；扩展名混用时不得按扩展名过滤'})
