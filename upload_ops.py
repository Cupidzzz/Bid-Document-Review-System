# -*- coding: utf-8 -*-
"""upload_ops.py —— 上传（招标 / 投标文件）。

P2-1 拆分（2026-11-27）：自 server.H 原样搬出，去掉对 HTTP 处理对象的依赖：
  `self._send(code, body[, ctype])` → 返回 `(code, body[, ctype])`；
  `self._err(code, msg)` → 返回 `(code, {'ok': False, 'error': msg})`（与 H._err 等价）；
  `self.path` → 参数 `req_path`；`self._body()` → 参数 `read_body()`（读请求体时机不变）；
  同组方法互调 → 本模块同名函数；H 的静态方法 → `_S.H.<名字>`。
server.H 上保留同名薄包装（`self._reply(...)` 发送响应），路由、命令名、参数与返回结构均不变。
依赖 server.py 的名字一律经 `_S.<名字>` 实时读取（bind() 保存 server 模块引用）。
"""
import hashlib
import json
import os
import re
import threading
import traceback
import urllib.parse

_S = None


def bind(server_module):
    """由 server.py 在模块末尾调用。"""
    global _S
    _S = server_module


def _up_reply(code, body, ctype=None):
    return (code, body) if ctype is None else (code, body, ctype)


def _up_reply_err(code, msg):
    return (code, {'ok': False, 'error': msg})


def upload_tender(req_path, read_body):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    name = os.path.basename((q.get('name') or ['tender.docx'])[0])
    name = re.sub(r'[\\/:*?"<>|\s]+', '_', name) or 'tender.docx'
    pname = (q.get('project') or [''])[0].strip()
    raw = read_body()
    if not raw:
        return _up_reply_err(400, '上传内容为空')
    if not pname:
        return _up_reply_err(400, '缺少 project 参数：招标文件必须归档到指定项目')
    pd = _S.project_dir_for(pname, create=False)
    if not pd or not os.path.isdir(pd):
        return _up_reply_err(404, '项目「%s」不存在，请先保存项目信息' % pname)

    ext = os.path.splitext(name)[1].lower()
    head = raw[:8]
    if head[:4] == b'PK\x03\x04':
        kind = 'docx'
    elif head[:5] == b'%PDF-':
        kind = 'pdf'
    elif head[:4] == b'\xd0\xcf\x11\xe0':
        kind = 'doc'
    else:
        kind = 'text'

    os.makedirs(_S.TMP_DIR, exist_ok=True)
    # M4：临时名带 pid + 线程 id，两个浏览器同时上传不互相截断；临时文件统一放 work\tmp
    tmp = os.path.join(_S.TMP_DIR, '_tmp_tender_upload.%d.%d'
                       % (os.getpid(), threading.get_ident()))
    with open(tmp, 'wb') as f:
        f.write(raw)
    try:
        if kind == 'docx':
            import docx_text
            r = docx_text.extract(tmp)
        elif kind == 'pdf':
            import pdf_text
            r = pdf_text.extract(tmp)
        elif kind == 'doc':
            import doc_text
            r = doc_text.extract(tmp)
        else:
            body0 = raw.decode('utf-8', 'replace')
            cjk = len(re.findall(r'[\u4e00-\u9fff]', body0))
            r = {'段落数': body0.count('\n') + 1, '表格数': 0,
                 '总字符': len(body0), '中文字符': cjk,
                 '中文占比': round(100.0 * cjk / max(1, len(body0)), 2),
                 '文字层质量': '良好' if cjk else '无中文', '正文': body0,
                 '表格': None}
    except Exception as e:
        traceback.print_exc()
        try:
            os.remove(tmp)
        except Exception:
            pass
        return _up_reply_err(400, '解析失败：%r' % e)
    body = r.pop('正文')
    tables = r.pop('表格', None)

    tdir = os.path.join(pd, '招标文件')
    os.makedirs(tdir, exist_ok=True)
    h = hashlib.sha256(raw).hexdigest()[:8]
    stem, _e = os.path.splitext(name)
    # M-7：后缀由魔数识别出的类型决定，不信任用户文件名
    name = '%s__%s%s' % (stem, h, _S._KIND_EXT[kind])
    fp = os.path.join(tdir, name)
    os.replace(tmp, fp)

    with open(fp + '.txt', 'w', encoding='utf-8') as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    out = {'文件': name, '项目': pname, '格式': kind, '大小': len(raw),
           '保存路径': _S._rel(fp), '正文路径': _S._rel(fp) + '.txt'}
    out.update(r)
    if tables:
        out['表格数'] = len(tables)
        with open(fp + '.tables.json', 'w', encoding='utf-8') as f:
            json.dump(tables, f, ensure_ascii=False)
        out['表格摘要'] = [{'表序': i, '行数': len(tb),
                            '表头': (tb[0] if tb else [])[:12]}
                           for i, tb in enumerate(tables)]
    else:
        out.setdefault('表格数', 0)
    with open(fp + '.json', 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return _up_reply(200, {'ok': True, '结果': out})


def upload_bid(req_path, read_body):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    name = os.path.basename((q.get('name') or ['bid.pdf'])[0])
    name = re.sub(r'[\\/:*?"<>|\s]+', '_', name) or 'bid.pdf'
    pname = (q.get('project') or [''])[0].strip()
    bidder = (q.get('bidder') or [''])[0].strip()
    raw = read_body()
    if not raw:
        return _up_reply_err(400, '上传内容为空')
    if not pname:
        return _up_reply_err(400, '缺少 project 参数：投标文件必须归档到指定项目')
    if not bidder:
        return _up_reply_err(400, '缺少 bidder 参数：投标文件按投标单位分文件夹存放，'
                              '请填写投标单位名称')
    _e = _S.check_name(bidder, '投标单位名称')
    if _e:
        return _up_reply_err(400, _e)
    pd = _S.project_dir_for(pname, create=False)
    if not pd or not os.path.isdir(pd):
        return _up_reply_err(404, '项目「%s」不存在，请先保存项目信息' % pname)

    head = raw[:8]
    if head[:4] == b'PK\x03\x04':
        kind = 'docx'
    elif head[:5] == b'%PDF-':
        kind = 'pdf'
    elif head[:4] == b'\xd0\xcf\x11\xe0':
        kind = 'doc'
    else:
        return _up_reply_err(400, '格式无法识别：只支持 doc / docx / pdf')

    bdir = os.path.join(pd, '投标文件', _S.safe_name(bidder, '未识别投标单位'))
    os.makedirs(bdir, exist_ok=True)
    h = hashlib.sha256(raw).hexdigest()[:8]
    stem, ext = os.path.splitext(name)
    # M-7：后缀由魔数识别出的类型决定，不信任用户文件名
    name = '%s__%s%s' % (stem, h, _S._KIND_EXT[kind])
    fp = os.path.join(bdir, name)
    # B-2：原子写——先写临时文件并 fsync，再 os.replace，崩溃不留半截文件
    _tmp = fp + '.part.%d' % threading.get_ident()
    try:
        with open(_tmp, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(_tmp, fp)
    except Exception:
        try:
            os.remove(_tmp)
        except Exception:
            pass
        raise
    out = {'文件': name, '项目': pname, '投标单位': bidder, '格式': kind,
           '大小': len(raw), '保存路径': _S._rel(fp), '已抽取': False}
    with open(fp + '.json', 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return _up_reply(200, {'ok': True, '结果': out})
