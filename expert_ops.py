# -*- coding: utf-8 -*-
"""expert_ops.py —— 评委打分编排。

P2-1 拆分（2026-11-27）：自 server.H 原样搬出，去掉对 HTTP 处理对象的依赖：
  `self._send(code, body[, ctype])` → 返回 `(code, body[, ctype])`；
  `self._err(code, msg)` → 返回 `(code, {'ok': False, 'error': msg})`（与 H._err 等价）；
  `self.path` → 参数 `req_path`；`self._body()` → 参数 `read_body()`（读请求体时机不变）；
  同组方法互调 → 本模块同名函数；H 的静态方法 → `_S.H.<名字>`。
server.H 上保留同名薄包装（`self._reply(...)` 发送响应），路由、命令名、参数与返回结构均不变。
依赖 server.py 的名字一律经 `_S.<名字>` 实时读取（bind() 保存 server 模块引用）。
"""
import datetime
import glob
import hashlib
import io
import json
import os
import project_guard
import shutil
import threading
import traceback
import urllib.parse

_S = None


def bind(server_module):
    """由 server.py 在模块末尾调用。"""
    global _S
    _S = server_module


def _ex_reply(code, body, ctype=None):
    return (code, body) if ctype is None else (code, body, ctype)


def _ex_reply_err(code, msg):
    return (code, {'ok': False, 'error': msg})


def upload_expert(req_path, read_body):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    name = (qs.get('name') or [''])[0].strip()
    if not pname:
        return _ex_reply_err(400, '缺少 project 参数')
    if not name:
        return _ex_reply_err(400, '缺少 name 参数（文件名）')
    name = _S.clean_filename_for_msg(os.path.basename(name))
    if not name.lower().endswith(('.pdf', '.xlsx', '.xls', '.csv',
                                  '.docx', '.doc', '.jpg', '.jpeg', '.png')):
        return _ex_reply_err(400, '不支持的文件类型：%s' % name)
    pd, d = expert_dir(pname, create=True)
    if not pd:
        return _ex_reply_err(404, '项目「%s」不存在，请先保存项目信息' % pname)
    raw = read_body()
    if not raw:
        return _ex_reply_err(400, '文件为空')

    # ---- 按内容哈希去重：同一份文件不重复落盘 ----
    digest = hashlib.sha256(raw).hexdigest()
    dup_name = None
    try:
        for nm in os.listdir(d):
            fp2 = os.path.join(d, nm)
            if not os.path.isfile(fp2):
                continue
            if not nm.lower().endswith(('.pdf', '.png', '.jpg', '.jpeg',
                                        '.xlsx', '.csv', '.docx')):
                continue
            if os.path.getsize(fp2) != len(raw):
                continue
            with open(fp2, 'rb') as fh:
                if hashlib.sha256(fh.read()).hexdigest() == digest:
                    dup_name = nm
                    break
    except Exception:
        traceback.print_exc()

    has_result = os.path.isfile(os.path.join(d, '_录入.json'))
    if dup_name:
        return _ex_reply(200, {
            'ok': True, '文件': dup_name, '目录': d, '字节': len(raw),
            '重复': True, '已有结果': has_result,
            '说明': '已存在内容相同的文件（SHA256 %s…），直接复用，未重复保存'
                    % digest[:12]})

    fp = os.path.join(d, name)
    base, ext = os.path.splitext(name)
    i = 1
    while os.path.isfile(fp):
        fp = os.path.join(d, '%s(%d)%s' % (base, i, ext))
        i += 1
    with open(fp, 'wb') as f:
        f.write(raw)
    return _ex_reply(200, {'ok': True, '文件': os.path.basename(fp),
                            '目录': d, '字节': len(raw),
                            '重复': False, '已有结果': has_result,
                            '哈希': digest[:16]})


def expert_reset(params):
    """重置专家打分比对：清空录入与提取结果，可选择性删除打分表"""
    pname = (params.get('项目') or '').strip()
    # 项目守卫（2026-11-27）：目录必须真实存在；任务按项目ID匹配
    pd = project_guard.existing_project_dir(pname)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    d = os.path.join(pd, '评委打分')
    _pid = project_guard.project_id(pd, create=False)
    removed = []
    keep = ['_录入.json', '_提取.json']
    for nm in keep:
        fp = os.path.join(d, nm)
        if os.path.isfile(fp):
            try:
                os.remove(fp)
                removed.append(nm)
            except Exception as e:
                traceback.print_exc()
                return _ex_reply_err(500, '删除 %s 失败：%r' % (nm, e))
    if params.get('删除打分表') and os.path.isdir(d):
        for nm in os.listdir(d):
            if nm.startswith('_'):
                continue
            fp = os.path.join(d, nm)
            if os.path.isfile(fp) and nm.lower().endswith(
                    ('.pdf', '.png', '.jpg', '.jpeg', '.xlsx', '.csv')):
                try:
                    os.remove(fp)
                    removed.append(nm)
                except Exception:
                    traceback.print_exc()
            elif os.path.isdir(fp) and nm.endswith('.pages'):
                try:
                    shutil.rmtree(fp, ignore_errors=True)
                    removed.append(nm + '/')
                except Exception:
                    pass
    # 相关队列任务标记为已取消（保留记录，不删文件）
    cancelled = []
    for qf, t in project_guard.active_tasks(pname, _pid, kinds=('专家打分解析',)):
        t['状态'] = '已取消'
        t['完成时间'] = _S.now()
        with open(qf, 'w', encoding='utf-8') as fh:
            json.dump(t, fh, ensure_ascii=False, indent=1)
        cancelled.append(t.get('id'))
    return _ex_reply(200, {'ok': True, '项目': pname,
                            '已清除': removed, '已取消任务': cancelled})


def expert_submit(params):
    """导入打分表 → 写入队列 → 唤醒 agent 解析"""
    pname = (params.get('项目') or '').strip()
    pd, d = expert_dir(pname, create=True)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    fname = (params.get('文件') or '').strip()
    fp = os.path.join(d, os.path.basename(fname)) if fname else None
    if not fp or not os.path.isfile(fp):
        # 未指定则取目录里最新的打分表
        cands = [x for x in glob.glob(os.path.join(d, '*'))
                 if x.lower().endswith(('.pdf', '.png', '.jpg', '.jpeg'))]
        if not cands:
            return _ex_reply_err(400, '评委打分目录下没有打分表，请先上传')
        fp = max(cands, key=os.path.getmtime)
    tid = 'E' + datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    task = {'id': tid, '类型': '专家打分解析', '项目': pname,
            '文件': fp, '文件名': os.path.basename(fp),
            '评分标准': os.path.join(pd, '评分标准.json'),
            '提交时间': _S.now(), '状态': '待处理',
            '说明': params.get('说明') or '',
            '结果文件': os.path.join(d, '_录入.json'),
            '错误': None}
    project_guard.stamp_task(task, pd)   # 项目守卫：记项目ID
    os.makedirs(_S.QUEUE, exist_ok=True)
    with open(_S.task_path(tid), 'w',
              encoding='utf-8') as fh:
        json.dump(task, fh, ensure_ascii=False, indent=1)
    woke, winfo = False, None
    try:
        import wake as wake_mod
        woke, winfo = wake_mod.wake(
            '【第一步必做】调接口 POST /api/run '
            '{"任务":"stopcheck","参数":{"id":"%s"}}，'
            '返回 "已停止": true 即任务已被停止，此时不得处理。'
            '【自动唤醒·专家打分】项目「%s」导入了评委打分表：%s。'
            '请读取该 PDF，按本项目评分标准逐项解析出各投标单位得分，'
            '写入 项目\\%s\\评委打分\\_录入.json（结构：'
            '{"专家":["评委名"],"分数":{"投标单位|项号":{"评委名":分数}}}），'
            '并把任务 %s 标记为已完成。'
            % (tid, pname, os.path.basename(fp), pname, tid), project=pname)
    except Exception as e:
        traceback.print_exc()
        winfo = '唤醒异常：%r' % e
    return _ex_reply(200, {'ok': True, '任务': tid,
                            '文件': os.path.basename(fp),
                            '已唤醒': woke, '唤醒说明': winfo})


def expert_import(params):
    """导入即完成：异步解析打分表 → 保存 → 比对；返回批次号供轮询进度

    参数 同步=True 时退化为同步调用（兼容脚本/测试）。
    """
    pname = (params.get('项目') or '').strip()
    pd, d = expert_dir(pname, create=True)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)

    if params.get('同步'):
        try:
            import expert_scores
            r = expert_scores.import_and_compare(pd)
        except Exception as e:
            traceback.print_exc()
            return _ex_reply_err(500, '解析失败：%r' % e)
        r['ok'] = True
        r['项目'] = pname
        return _ex_reply(200, r)

    jid = 'EXP' + datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    _S.EXPERT_JOBS[jid] = {'进度': 2, '阶段': '排队', '完成': False,
                        '结果': None, '错误': None, '项目': pname}

    def _worker():
        def _prog(msg, pct):
            j = _S.EXPERT_JOBS.get(jid)
            if j:
                j['阶段'] = msg
                j['进度'] = max(j.get('进度') or 0, min(99, int(pct)))

        try:
            import expert_scores
            r = expert_scores.import_and_compare(pd, on_progress=_prog)
            r['ok'] = True
            r['项目'] = pname
            _S.EXPERT_JOBS[jid].update({'结果': r, '进度': 100,
                                     '阶段': '完成', '完成': True})
        except Exception as e:
            traceback.print_exc()
            _S.EXPERT_JOBS[jid].update({'错误': repr(e), '完成': True,
                                     '阶段': '失败', '进度': 100})

    threading.Thread(target=_worker, daemon=True).start()
    return _ex_reply(200, {'ok': True, '批次': jid, '项目': pname})


def expert_status(params):
    """轮询：agent 是否已解析完成；完成则返回比对结果"""
    pname = (params.get('项目') or '').strip()
    tid = (params.get('任务') or '').strip()
    pd, d = expert_dir(pname, create=False)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    tf = _S.task_path(tid) if tid else None
    st, err, done_at = None, None, None
    if tf and os.path.isfile(tf):
        try:
            with open(tf, encoding='utf-8') as _fh:
                t = json.load(_fh)
            st = t.get('状态')
            err = t.get('错误')
            done_at = t.get('完成时间')
        except Exception:
            pass
    # 判完成：任务已完成，或 _录入.json 比任务提交时间新
    ready = (st == '已完成')
    if not ready and tid and tf and os.path.isfile(tf):
        ent = os.path.join(d or '', '_录入.json')
        if os.path.isfile(ent):
            try:
                t = json.load(io.open(tf, encoding='utf-8'))
                import time as _tm
                if os.path.getmtime(ent) > _tm.time() - 3600:
                    ready = True
            except Exception:
                pass
    out = {'ok': True, '状态': st or '待处理', '完成': bool(ready),
           '错误': err, '完成时间': done_at}
    if ready:
        try:
            import expert_scores
            out['比对'] = expert_scores.compare(pd)
            ent = expert_scores.load_entries(pd)
            out['专家'] = ent.get('专家') or []
        except Exception as e:
            out['错误'] = repr(e)
    return _ex_reply(200, out)


def expert_load(params):
    pname = (params.get('项目') or '').strip()
    pd, d = expert_dir(pname, create=True)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    import expert_scores
    ent = expert_scores.load_entries(pd)
    files = []
    if d and os.path.isdir(d):
        for x in sorted(os.listdir(d)):
            if x.startswith('_'):
                continue
            fp = os.path.join(d, x)
            if os.path.isfile(fp):
                files.append({'文件': x,
                              '大小KB': round(os.path.getsize(fp) / 1024, 1)})
    return _ex_reply(200, {'ok': True, '项目': pname, '文件': files,
                            '录入': ent,
                            '有录入': bool(ent.get('专家'))})


def expert_extract(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _ex_reply_err(400, '缺少「项目」参数')
    pd, d = expert_dir(pname, create=True)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    try:
        import expert_scores
        r = expert_scores.extract(pd)
    except Exception as e:
        traceback.print_exc()
        return _ex_reply_err(500, '提取失败：%r' % e)
    return _ex_reply(200, {'ok': True, '项目': pname,
                            '文件数': len(r.get('文件') or []),
                            '告警': r.get('告警') or [],
                            '结果': r})


def expert_save(params):
    """保存人工确认后的录入：{专家:[...], 分数:{'投标人|序号':{专家:分}}}"""
    pname = (params.get('项目') or '').strip()
    pd, d = expert_dir(pname, create=True)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    experts = params.get('专家') or []
    scores = params.get('分数') or {}
    if not isinstance(experts, list) or not isinstance(scores, dict):
        return _ex_reply_err(400, '数据结构不符：需要 专家 数组与 分数 对象')
    import expert_scores
    ent = expert_scores.save_entries(pd, {'专家': experts, '分数': scores})
    n = sum(len(v or {}) for v in scores.values())
    return _ex_reply(200, {'ok': True, '专家数': len(experts),
                            '分数条数': n, '更新时间': ent.get('更新时间')})


def expert_compare(params):
    pname = (params.get('项目') or '').strip()
    pd, d = expert_dir(pname)
    if not pd:
        return _ex_reply_err(404, '项目不存在：%s' % pname)
    warn = params.get('关注阈值')
    alert = params.get('警示阈值')
    import expert_scores
    r = expert_scores.compare(
        pd,
        warn=float(warn) if isinstance(warn, (int, float)) else 0.5,
        alert=float(alert) if isinstance(alert, (int, float)) else 1.5)
    r['ok'] = True
    r['项目'] = pname
    return _ex_reply(200, r)


def expert_progress(params):
    jid = (params.get('批次') or '').strip()
    j = _S.EXPERT_JOBS.get(jid)
    if not j:
        return _ex_reply_err(404, '批次不存在：%s' % jid)
    return _ex_reply(200, {'ok': True, '批次': jid,
                            '进度': j.get('进度') or 0,
                            '阶段': j.get('阶段') or '',
                            '完成': bool(j.get('完成')),
                            '错误': j.get('错误'),
                            '结果': j.get('结果') if j.get('完成') else None})


def expert_dir(pname, create=False):
    """评委打分目录。项目守卫（2026-11-27）：项目必须已存在——
    原先 create=True 时经 project_dir_for(create=True) 会**凭空建出项目**
    （上传打分表 / 读取 / 保存录入时项目名写错，就多出一个幽灵项目）。
    现在只在已存在的项目下按需建「评委打分」子目录；项目不存在返回 (None, None) → 调用方 404。"""
    pd = project_guard.existing_project_dir(pname)
    if not pd:
        return None, None
    d = os.path.join(pd, '评委打分')
    if create:
        os.makedirs(d, exist_ok=True)
    return pd, d
