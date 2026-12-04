#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""模块1：评分标准录入 —— 本地服务（纯标准库，数据落盘 work/rules.json）"""
import datetime
import glob
import hashlib
import http.server
import io
import json
import os
import re
import socketserver
import sys
import secrets
import shutil
import threading
import time
import traceback
import urllib.parse

from validation import (as_text, check_pending_reason,
                        check_result_shape, total_consistency_errors)
from storage import (atomic_write_json, backup_once, front_log_add,
                     issue_add, issue_list, rescue_log_add,
                     FRONT_LOG, ISSUE_LOG, RESCUE_LOG, WORK, OCR_STATS, TMP_DIR)
from prewarm import (HEAVY_LOCK, pick_key_pages, start_prewarm,
                     prewarm_summary, wait_prewarm, _prune_prewarm_state,
                     _PREWARM_STATE, _PREWARM_DEFAULT_CAP)
from summary import pair_group, weighted_detail, auto_pending_reason

TASKS = {}
TLOCK = threading.Lock()


def task_new():
    tid = datetime.datetime.now().strftime('T%H%M%S%f')
    with TLOCK:
        TASKS[tid] = {'id': tid, '进度': 0, '阶段': '排队中', '日志': [],
                      '完成': False, '失败': None, '结果': None}
    return tid


def task_set(tid, **kw):
    with TLOCK:
        t = TASKS.get(tid)
        if t:
            t.update(kw)


def task_log(tid, msg):
    with TLOCK:
        t = TASKS.get(tid)
        if t:
            t['日志'].append(msg)

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, 'ui')
RULES = os.path.join(WORK, 'rules.json')
# 预计耗时：只识别「必需图片」（约导出图片的 60%），实测约 3.5 秒/张
# 故 预计分钟 = 图片数 × 0.6 × 3.5 / 60 ≈ 图片数 × 0.035
OCR_PER_IMG = 2.1


QUEUE = os.path.join(WORK, 'queue')
# 进程启动时刻：/api/version 用它算"已运行多久"，也是判断"跑的是不是新代码"的依据
_BOOT_TS = time.time()

# ===== 提交批次进度（供前端进度条使用） =====
SUBMIT_STATE = {}
SUBMIT_LOCK = threading.Lock()
# M1：提交闸门临界区锁——包住「闸门检查 + inflight 占位」，
# 防止两次并发 POST 同时通过 submit_gate（TOCTOU）。
SUBMIT_GATE_LOCK = threading.Lock()


def submit_new(project, units):
    bid = 'S' + datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
    st = {'批次': bid, '项目': project, '开始时间戳': time.time(),
          '开始': now(), '总单位': len(units), '已完成单位': 0,
          '当前单位': '', '阶段': '准备中', '进度': 0,
          '已用秒': 0.0, '预计剩余秒': None, '完成': False, '失败': None,
          '页进度': {'已处理': 0, '总页数': 0}, '页速率': None,
          '页开始时间': None,
          '明细': {u: {'阶段': '排队中', '进度': 0, '说明': ''} for u in units},
          '已提交': [], '跳过': [], '已唤醒': False}
    with SUBMIT_LOCK:
        SUBMIT_STATE[bid] = st
    return bid


def submit_set(bid, **kw):
    with SUBMIT_LOCK:
        st = SUBMIT_STATE.get(bid)
        if not st:
            return
        st.update(kw)


def submit_unit(bid, unit, **kw):
    with SUBMIT_LOCK:
        st = SUBMIT_STATE.get(bid)
        if not st:
            return
        st.setdefault('明细', {}).setdefault(unit, {})
        st['明细'][unit].update(kw)


def submit_snapshot(bid=None):
    """返回批次快照（不含不可序列化对象），并实时计算已用/预计剩余。"""
    with SUBMIT_LOCK:
        if bid:
            st = SUBMIT_STATE.get(bid)
            items = [st] if st else []
        else:
            items = sorted(SUBMIT_STATE.values(), key=lambda x: x['开始时间戳'])[-5:]
        out = []
        for st in items:
            d = dict(st)
            el = time.time() - d['开始时间戳']
            pct = max(0.0, min(100.0, float(d.get('进度') or 0)))
            d['已用秒'] = round(el, 1)
            pg = d.get('页进度') or {}
            done, tot = pg.get('已处理') or 0, pg.get('总页数') or 0
            st0 = d.get('页开始时间')
            if d.get('完成'):
                d['预计剩余秒'] = 0
            elif st0 and tot > 0 and 0 < done < tot:
                stage_el = max(0.001, time.time() - st0)
                rate = done / stage_el
                d['预计剩余秒'] = round((tot - done) / rate, 1)
                d['页速率'] = round(rate, 2)
            elif pct >= 3:
                rate = el / pct
                d['预计剩余秒'] = round(max(0.0, rate * (100 - pct)), 1)
            else:
                d['预计剩余秒'] = None
            out.append(d)
        return out[0] if bid and out else out


            # agent 任务队列
PROJ = os.path.join(HERE, '项目')              # 程序目录/项目/{项目名称}/项目信息.json
TRASH = os.path.join(HERE, '_项目回收站')        # 删除的项目移到这里，可手工移回
BIDS = os.path.join(HERE, '投标文件')          # 程序目录下，按 {项目}/{投标人} 分目录

# 专家打分导入任务进度表：批次 -> {进度, 阶段, 完成, 结果, 错误}
EXPERT_JOBS = {}
TENDERS = os.path.join(HERE, '招标文件')      # 程序目录下，按 {项目名称} 分目录


def walk_files(root, suffix):
    """递归找出指定后缀的文件（用于 {项目}/{投标人} 两级目录）"""
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if fn.endswith(suffix):
                out.append(os.path.join(dirpath, fn))
    return out


def pages_of_body(body):
    if body is None:
        return []
    return body.split('\n') if isinstance(body, str) else []


def guess_bidder_name(text, filename=''):
    """从投标文件正文里取投标人名称"""
    t = text or ''
    for p in (r'投标人(?:名称)?[：:]\s*([^\n，。；：（）()]{4,40}?(?:公司|集团|局))',
              r'投标人[（(]全称[)）][：:]\s*([^\n，。；：]{4,40}?(?:公司|集团|局))',
              r'([\u4e00-\u9fffA-Za-z0-9（）()·]{4,40}?(?:有限公司|股份有限公司|集团有限公司))'):
        for m in re.finditer(p, t[:20000]):
            nm = safe_name(m.group(1), '')
            if nm and '投标人' != nm[:3]:
                return nm
    stem = os.path.splitext(os.path.basename(filename))[0]
    return safe_name(stem, '未识别投标人')


def safe_name(s, default='未命名'):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', '', (s or '')).strip()
    s = re.sub(r'\s+', ' ', s)
    # P1-2：拦路径边界（. 和 .. 会指向项目根/上级目录），
    # 并去掉 Windows 会静默忽略的结尾点/空格，避免目录名歧义。
    if s in ('.', '..'):
        return default
    s = s.rstrip('. ')
    if not s:
        return default
    return s[:80]


def guess_project_name(text, filename=''):
    """
    从招标文件正文里取项目名称，用于建目录。
    要点：必须命中"含工程/项目"的实值，排除"投标人名称："这类相邻标签。
    """
    t = text or ''
    pats = (r'项目名称[：:]\s*([^\n，。；：]{6,80}?(?:工程|项目))',
            r'工程名称[：:]\s*([^\n，。；：]{6,80}?(?:工程|项目))',
            r'本招标项目[^\n]{0,12}?([^\n，。；：]{6,60}?工程)',
            r'([\u4e00-\u9fffA-Za-z0-9（）()·\-]{6,60}?(?:装修|装饰|幕墙)[^\n]{0,20}?工程)')
    for p in pats:
        for m in re.finditer(p, t):
            nm = safe_name(m.group(1), '')
            if nm and '名称' not in nm and len(nm) >= 6:
                return nm
    # 退回文件名：取"—"或"《》"之后、扩展名之前的片段
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem = re.sub(r'^.*?[—\-–]{1,2}', '', stem)
    stem = re.sub(r'^附件\d*[：:]*', '', stem)
    return safe_name(stem, '未命名项目')


def project_dir_for(name, create=False):
    """按项目名称取目录（不依赖"最近保存"，避免多项目时写错位置）"""
    nm = safe_name(name or '', '')
    if not nm:
        return None
    d = os.path.join(PROJ, nm)
    if create:
        try:
            os.makedirs(d, exist_ok=True)
            for s in ('投标文件', '招标文件', '评委打分', '复核报告'):
                os.makedirs(os.path.join(d, s), exist_ok=True)
        except Exception:
            traceback.print_exc()
    return d


def queue_list():
    out = []
    if not os.path.isdir(QUEUE):
        return out
    for fn in os.listdir(QUEUE):
        if not fn.endswith('.json'):
            continue
        try:
            with open(os.path.join(QUEUE, fn), encoding='utf-8') as f:
                out.append(json.load(f))
        except Exception as e:
            # P2-2：坏队列文件不再静默跳过，告警
            print('[告警] 队列文件损坏，已跳过：%s（%r）' % (fn, e))
            try:
                front_log_add('error', '队列文件损坏：%s' % fn)
            except Exception:
                pass
    out.sort(key=lambda x: x.get('提交时间') or '', reverse=True)
    # 状态标注（只标注，不自动改状态）
    for _t in out:
        if not isinstance(_t, dict):
            continue
        _st = _t.get('状态') or ''
        _t['唤醒次数'] = int(_t.get('唤醒次数') or 0)
        _t['可重发唤醒'] = False
        _t['唤醒未响应'] = False
        _t['疑似僵死'] = False
        _t['无进展'] = False
        if _st == '待处理':
            # 唤醒后多久没人认领
            _beg = _t.get('唤醒时间') or _t.get('提交时间') or ''
            _mins = minutes_since(_beg)
            if _mins is not None:
                _t['已等待分钟'] = _mins
                _t['唤醒未响应'] = _mins >= WAKE_GRACE_MIN
                _t['可重发唤醒'] = _t['唤醒次数'] < WAKE_MAX_TRIES
        elif _st == '处理中':
            # 优先用 agent 心跳（最后活动），没有才退回开始时间
            _beg = _t.get('最后活动') or _t.get('开始时间') or _t.get('更新时间') or ''
            _mins = minutes_since(_beg)
            if _mins is not None:
                _t['无进展分钟'] = _mins
                _t['已处理分钟'] = _mins
                _t['无进展'] = _mins >= max(15, WAKE_GRACE_MIN)
                _t['疑似僵死'] = _mins >= STALE_MIN
        # 循环失败预算（2026-12-01）：只标注、不处理，决定权在人
        try:
            _t['超预算'] = trace_log.over_budget(_t)
        except Exception:
            _t['超预算'] = ''
    # 项目守卫（2026-11-27）：未完成任务所属项目目录不在了 → 只标注「项目目录缺失」，不自动处理
    try:
        _orph = {o['id']: o['原因'] for o in project_guard.orphan_tasks(out)}
    except Exception:
        _orph = {}
    for _t in out:
        if isinstance(_t, dict):
            _t['项目目录缺失'] = _orph.get(_t.get('id')) or ''
    return out


def rescue_once(do_wake=True):
    """兜底巡检一轮（看门狗主体，也可手动调用测试）。

    规则：
      · 待处理 且 已等待 ≥ WAKE_GRACE_MIN 且 唤醒次数 < WAKE_MAX_TRIES
        → 自动重发一次唤醒（每次巡检最多处理 2 个任务，避免刷屏）；
      · 处理中 且 无进展 ≥ STALE_MIN
        → 只记日志并标「疑似僵死」，**绝不自动重置**（自动重置会造成重复复核）。
    返回本轮的处置清单。
    """
    acted = []
    try:
        tasks = queue_list()
    except Exception:
        traceback.print_exc()
        return acted
    for t in tasks:
        tid = t.get('id')
        st = t.get('状态')
        # 项目守卫（2026-11-27）：项目目录缺失的任务——只记一次日志提示，不重发唤醒、不处理
        if t.get('超预算') and st in ('待处理', '处理中'):
            _seen_b = False
            try:
                if os.path.isfile(RESCUE_LOG):
                    with open(RESCUE_LOG, encoding='utf-8') as f:
                        _seen_b = any(x.get('任务') == tid and x.get('类型') == '超预算'
                                      for x in (json.load(f) or []))
            except Exception:
                pass
            if not _seen_b:
                rescue_log_add('超预算', tid, t.get('超预算') + '。只提示、未处理。')
                acted.append({'动作': '记录超预算', '任务': tid, '说明': t.get('超预算')})
        if t.get('项目目录缺失') and st in ('待处理', '处理中'):
            _seen = False
            try:
                if os.path.isfile(RESCUE_LOG):
                    with open(RESCUE_LOG, encoding='utf-8') as f:
                        _seen = any(x.get('任务') == tid and x.get('类型') == '项目目录缺失'
                                    for x in (json.load(f) or []))
            except Exception:
                pass
            if not _seen:
                rescue_log_add('项目目录缺失', tid, '%s；任务记的项目「%s」。只提示、未处理，'
                               '请人工确认：把项目改回原名，或按任务 id 停止该任务。'
                               % (t.get('项目目录缺失'), t.get('项目') or ''))
                acted.append({'动作': '记录项目目录缺失', '任务': tid,
                              '说明': t.get('项目目录缺失')})
            continue
        if st == '待处理' and t.get('唤醒未响应') and t.get('可重发唤醒'):
            if len([a for a in acted if a['动作'] == '重发唤醒']) >= 2:
                continue
            tries = int(t.get('唤醒次数') or 0)
            msg = ('任务已等待 %s 分钟仍未认领（已唤醒 %d 次）'
                   % (t.get('已等待分钟'), tries))
            woke, winfo = False, ''
            if do_wake:
                try:
                    woke, winfo, _sid = _dispatch_wake(
                        '【自动唤醒·兜底重发】项目「%s」的任务 %s（%s）已等待 %s 分钟'
                        '仍无人接手（第 %d 次唤醒）。'
                        '【第一步必做】调接口 POST /api/run '
                        '{"任务":"stopcheck","参数":{"id":"%s"}}，返回 "已停止": true 就停手。'
                        '请立刻认领（claim）并复核，完成后写入 项目\\%s\\复核报告\\。'
                        % (t.get('项目') or '', tid, t.get('投标人') or '',
                           t.get('已等待分钟'), tries + 1, tid, t.get('项目') or ''),
                        t.get('项目') or '', t.get('判分后端'),
                        t.get('hermes_session'))
                    if _sid and _sid != t.get('hermes_session'):
                        task_patch(tid, hermes_session=_sid)
                except Exception as e:
                    winfo = '唤醒异常：%r' % e
            task_patch(tid, 唤醒次数=tries + 1,
                       **({'唤醒时间': now()} if woke else {}))
            rescue_log_add('重发唤醒', tid, '%s；结果：%s'
                           % (msg, '已唤醒' if woke else ('失败 ' + str(winfo)[:80])))
            acted.append({'动作': '重发唤醒', '任务': tid, '已唤醒': woke,
                          '说明': msg})
        elif st == '处理中' and t.get('疑似僵死'):
            key = '%s|疑似僵死' % tid
            tried = False
            try:
                if os.path.isfile(RESCUE_LOG):
                    with open(RESCUE_LOG, encoding='utf-8') as f:
                        _start = t.get('开始时间') or ''
                        tried = any((x.get('任务') == tid
                                     and x.get('类型') == '疑似僵死'
                                     and (x.get('起始') or '') == _start)
                                    for x in (json.load(f) or []))
            except Exception:
                pass
            if tried:
                continue
            rescue_log_add('疑似僵死', tid,
                           '处理中已 %s 分钟无进展（阈值 %s 分钟），需人工确认：'
                           '任务行点「重置」，或让 agent 继续。'
                           % (t.get('无进展分钟'), STALE_MIN),
                           起始=t.get('开始时间') or '')
            acted.append({'动作': '记录僵死', '任务': tid,
                          '说明': '无进展 %s 分钟' % t.get('无进展分钟')})
    return acted


_RESCUE_STARTED = [False]


def rescue_loop():
    """后台看门狗：每 RESCUE_TICK 秒巡检一次。"""
    while True:
        try:
            time.sleep(RESCUE_TICK)
            if AUTO_RESCUE:
                rescue_once(do_wake=True)
        except Exception:
            traceback.print_exc()
            time.sleep(30)


def start_rescue():
    if _RESCUE_STARTED[0] or not AUTO_RESCUE:
        return False
    _RESCUE_STARTED[0] = True
    threading.Thread(target=rescue_loop, daemon=True,
                     name='rescue-watchdog').start()
    return True


def project_bid_files(pname):
    """项目投标文件目录下的原始文件（含各单位子目录，排除 .txt/.json 等派生物）"""
    d = project_dir_for(pname)
    bdir = os.path.join(d, '投标文件') if d else None
    files = []
    if bdir and os.path.isdir(bdir):
        for dirpath, _dirs, names in os.walk(bdir):
            for fn in sorted(names):
                if fn.endswith(('.txt', '.json')):
                    continue
                fp = os.path.join(dirpath, fn)
                if os.path.isfile(fp):
                    files.append(fp)
    return files


def pick_bid_files(up):
    """某投标单位目录下的原始文件（按文件名排序，排除 .txt/.json 派生物）。返回路径列表。"""
    if not up or not os.path.isdir(up):
        return []
    return [os.path.join(up, x) for x in sorted(os.listdir(up))
            if not x.endswith(('.txt', '.json'))
            and os.path.isfile(os.path.join(up, x))]


def bid_file_info(fp):
    """一个投标文件的详情（供 OCR 勾选面板）。册名 = 文件名去扩展名。"""
    base = os.path.basename(fp)
    rec = {'文件': base, '册名': os.path.splitext(base)[0],
           '大小MB': round(os.path.getsize(fp) / 1048576.0, 1)
                     if os.path.isfile(fp) else 0,
           '页数': 0, '无文字页': 0, '已OCR页': 0, '预计分钟': 0.0,
           '已抽取': os.path.isfile(fp + '.txt'),
           '已导页': os.path.isdir(fp + '.pages')}
    try:
        if fp.lower().endswith('.pdf'):
            import pdf_images as _pi
            ps = _pi.page_summary(fp)
            rec['页数'] = len(ps)
            rec['无文字页'] = sum(1 for p in ps
                                  if (not p.get('有文字')) or p.get('乱码'))
            rec['预计分钟'] = round(rec['无文字页'] * OCR_PER_IMG / 60.0, 1)
            cache = os.path.join(fp + '.pages', '.ocr_cache')
            if os.path.isdir(cache):
                rec['已OCR页'] = len([x for x in os.listdir(cache)
                                      if x.endswith('.json')])
    except Exception:
        pass
    return rec


def current_project_dir():
    """返回最近保存的项目目录（以 项目信息.json 的修改时间为准）"""
    if not os.path.isdir(PROJ):
        return None
    best, best_t = None, -1
    for d in os.listdir(PROJ):
        fp = os.path.join(PROJ, d, '项目信息.json')
        if not os.path.isfile(fp):
            continue
        t = os.path.getmtime(fp)
        if t > best_t:
            best_t, best = t, os.path.join(PROJ, d)
    return best


def project_file(name):
    """项目内文件路径；无项目时返回 None"""
    d = current_project_dir()
    return os.path.join(d, name) if d else None


def load_project_rules(pname):
    """
    读项目级评分标准。**不回退到全局**：项目没有就返回 (None, None)，
    由调用方报错，避免把上一个项目的规则套到本项目。
    """
    d = project_dir_for(pname)
    if not d:
        return None, None
    fp = os.path.join(d, '评分标准.json')
    if not os.path.isfile(fp):
        return None, fp
    try:
        with open(fp, encoding='utf-8') as f:
            return json.load(f), fp
    except Exception:
        traceback.print_exc()
        return None, fp


def project_bid_txts(pname):
    """项目目录下的投标正文（.pdf.txt / .docx.txt）"""
    d = project_dir_for(pname)
    if not d:
        return []
    return walk_files(os.path.join(d, '投标文件'), '.txt')


def latest_project():
    """返回最近创建的招标文件项目目录名"""
    if not os.path.isdir(TENDERS):
        return None
    subs = [d for d in os.listdir(TENDERS)
            if os.path.isdir(os.path.join(TENDERS, d))]
    if not subs:
        return None
    subs.sort(key=lambda d: os.path.getmtime(os.path.join(TENDERS, d)),
              reverse=True)
    return subs[0]
os.makedirs(UI, exist_ok=True)
os.makedirs(WORK, exist_ok=True)

EMPTY = {'项目': {'名称': '', '编号': ''}, '分组': [], '更新时间': ''}
_KIND_EXT = {'pdf': '.pdf', 'docx': '.docx', 'doc': '.doc', 'text': '.txt'}
MIME = {'.html': 'text/html; charset=utf-8',
        '.js': 'application/javascript; charset=utf-8',
        '.css': 'text/css; charset=utf-8'}


# ============ 评分标准原文结构化拆分 ============
# 评分标准文本高度公式化，按句切分后按关键词归类即可，不依赖模型
_SENT_SPLIT = re.compile(r'[。；;\n]')

_PROV_PAT = re.compile(
    r'(须提供|须同时提供|应提供|需提供|须提交|应提交|须附|应附|须上传'
    r'|提供[^。；]{0,40}(?:扫描件|截图|复印件|证明|证书))')

_NOTE_PAT = re.compile(
    r'(否则|不予|不得分|不得重复|只计|按最高|为准|不包含|不一致'
    r'|同一项目|同一奖项|同一科技成果|不予评审|不予认定|不予认可|备注)')

_RULE_PAT = re.compile(
    r'(每(?:项|个|次|提供)?[^。；]{0,12}得\s*\d|最多得|最高得|本项最高'
    r'|本小项最高|得\s*\d+(?:\.\d+)?\s*分)')


def split_requirements(text):
    """把一段评分标准拆成 必须提供 / 本项注意 / 计分规则 三类句子"""
    flat = re.sub(r'\s+', '', text or '')
    prov, note, rule = [], [], []
    for seg in _SENT_SPLIT.split(flat):
        s = seg.strip()
        if len(s) < 4:
            continue
        # 互斥归类：一句话只进一个桶，避免同一段文字重复出现在三处
        if _PROV_PAT.search(s):
            prov.append(s)
        elif _NOTE_PAT.search(s):
            note.append(s)
        elif _RULE_PAT.search(s):
            rule.append(s)

    def dedup(xs, limit=6):
        out = []
        for x in xs:
            if x not in out:
                out.append(x)
        return out[:limit]

    return {'必须提供': dedup(prov), '本项注意': dedup(note), '计分规则': dedup(rule)}


def rule_summary(cond):
    """把 mine() 抽出的条件转成中文一句话"""
    if not cond:
        return ''
    bits = []
    if cond.get('时间窗口起'):
        bits.append('%s 起' % cond['时间窗口起'])
    if cond.get('金额门槛万元'):
        bits.append('金额 ≥%s 万元' % cond['金额门槛万元'])
    lv = cond.get('分级档位')
    if lv:
        bits.append('分级计分：' + '、'.join(
            '%s %s 分（封顶 %s）' % (x.get('级别'), x.get('单项分'), x.get('封顶'))
            for x in lv))
    if cond.get('单项分') is not None:
        bits.append('单项 %s 分' % cond['单项分'])
    if cond.get('封顶') is not None:
        bits.append('上限 %s 分' % cond['封顶'])
    if cond.get('职称要求'):
        bits.append('职称要求：' + '/'.join(cond['职称要求']))
    if cond.get('证书要求'):
        bits.append('证书要求：' + '/'.join(cond['证书要求']))
    kws = [k for k in (cond.get('类型关键词') or []) if k]
    if kws:
        bits.append('关键词：' + '/'.join(kws[:6]))
    return '；'.join(bits)

# ===== 会话体检：判断"唤醒目标会话该不该换" =====
# 判据（阈值只用来提醒，绝不中途自动换——同一项目内换会话会让口径漂移）：
#   上下文 ≥50% 注意 / ≥70% 建议更换
#   累计输出 ≥200 万 token 注意 / ≥400 万 建议更换
#   transcript ≥10 MB 注意 / ≥20 MB 建议更换
def _dsh_sessions_root():
    appdata = os.environ.get('APPDATA') or os.path.expanduser(
        os.path.join('~', 'AppData', 'Roaming'))
    return os.path.join(appdata, 'dsh-desktop', 'harness', 'sessions')


def _transcript_bytes(sid):
    """会话 transcript 体积（zstd 压缩后），找不到返回 None"""
    root = _dsh_sessions_root()
    if not sid or not os.path.isdir(root):
        return None
    hits = glob.glob(os.path.join(root, '*', sid, 'session.v*.jsonl.zstd'))
    if not hits:
        return None
    try:
        return max(os.path.getsize(p) for p in hits)
    except OSError:
        return None


PROJCACHE = os.path.join(os.path.expanduser('~'), 'AppData', 'Roaming',
                         'dsh-desktop', 'harness', 'storages',
                         'session_projcache', 'sessions')


def session_model(sid):
    """只读：从 DSH 投影缓存读该会话"上次使用的模型"。

    DSH 解析会话模型的顺序是 pending → 该会话日志里的 requestHeader（即上次用过什么）
    → 默认模型服务；全新会话 lastUsed 为 null，就会用默认的
    dsh-agent-default-model 配置（deepseek-official / deepseek-flash）。
    """
    if not sid:
        return {}
    cands = [os.path.join(PROJCACHE, sid + '.json'),
             os.path.join(PROJCACHE, sid.replace('session-', '') + '.json')]
    fp = next((x for x in cands if os.path.isfile(x)), None)
    out = {}
    if not fp:
        return out
    try:
        with open(fp, encoding='utf-8') as f:
            d = json.load(f)
        rows = ((d.get('record') or {}).get('rows') or {})
        ms = (rows.get('modelSelection') or {}).get('val') or {}
        last = ms.get('lastUsed') or {}
        if last:
            out['模型'] = last.get('model')
            out['服务商'] = last.get('provider')
            out['推理强度'] = last.get('reasoningEffort')
            out['模型来源'] = '该会话上次使用的模型'
        else:
            out['模型'] = None
            out['模型来源'] = '该会话还没用过：将使用 DSH 默认模型'
    except Exception:
        return {}
    return out


def session_health(project=None):
    """唤醒目标会话体检：上下文压力、累计 token、transcript 体积，并给出该不该换。

    project 给出时按「项目 → 会话」映射取目标（未映射则回落默认会话），
    这样界面能显示"本项目实际会投给哪个会话"。
    """
    out = {'ok': True}
    try:
        import wake as _wake
    except Exception as e:
        return {'ok': False, '错误': repr(e)[:150]}
    proj = (project or '').strip()
    sid, src, title = _wake.resolve_session(project=proj)
    out.update({'项目': proj or None, '目标会话': sid or None,
                '来源': src, '标题': title or None})
    try:
        cfg = _wake._load_cfg()
        out['默认会话'] = cfg.get('default') or None
        out['项目已映射'] = bool(((cfg.get('projects') or {}).get(proj))) if proj else None
        retired_hit = bool(proj and proj in (cfg.get('retired') or {}))
        # 历史项目：会话映射 /「结项退会话」逻辑上线（11-02）之前就归档的，
        # retired 里没有记录，但磁盘上 项目信息.状态=已归档。
        # 这种项目以前会被判成「未分配」，看着像把会话弄丢了，其实只是已归档。
        archived = False
        if proj and not retired_hit:
            try:
                with open(os.path.join(project_dir_for(proj), '项目信息.json'),
                          encoding='utf-8') as f:
                    archived = ((json.load(f) or {}).get('状态') or '') == '已归档'
            except Exception:
                archived = False
        out['项目已归档'] = archived
        out['项目已结项'] = bool(retired_hit or archived)
        out['结项来源'] = ('wake_target.retired' if retired_hit
                          else ('项目信息.状态=已归档' if archived else ''))
        out['自动建会话'] = '开' if _wake.auto_session_enabled() else '关'
    except Exception:
        pass
    rows = []
    try:
        rows = _wake.list_sessions()
    except Exception as e:
        out['列会话失败'] = repr(e)[:150]
    row = next((r for r in rows if r.get('sessionId') == sid), None)
    if row:
        cp, win = row.get('上下文压力'), row.get('上下文窗口')
        out.update({'上下文压力': cp, '上下文窗口': win,
                    '上下文占比': round(100.0 * cp / win, 1) if cp and win else None,
                    '输出token': row.get('输出token'),
                    '输入token': row.get('输入token'),
                    '可唤醒': row.get('agentAvailable'),
                    '空白': row.get('空白'),
                    '最近活动': row.get('更新时间')})
    n = _transcript_bytes(sid)
    out['transcript字节'] = n
    out['transcriptMB'] = round(n / 1e6, 1) if n else None

    pct = out.get('上下文占比') or 0.0
    otok = out.get('输出token') or 0
    mb = out.get('transcriptMB') or 0.0
    bad, warn = [], []
    if pct >= 70:
        bad.append('上下文 %.1f%%（上限 70%%）' % pct)
    elif pct >= 50:
        warn.append('上下文 %.1f%%（50%% 起提醒）' % pct)
    if otok >= 4000000:
        bad.append('累计输出 %d 万 token（上限 400 万）' % (otok // 10000))
    elif otok >= 2000000:
        warn.append('累计输出 %d 万 token（200 万起提醒）' % (otok // 10000))
    if mb >= 20:
        bad.append('transcript %.1f MB（上限 20MB）' % mb)
    elif mb >= 10:
        warn.append('transcript %.1f MB（10MB 起提醒）' % mb)

    if bad:
        level = '建议更换'
        advice = ('已超阈值：%s。**在项目结项时换会话**（不要中途换，同一项目须同一会话保证口径一致）：'
                  '新建会话并发一句话 → python wake.py --set。' % '、'.join(bad + warn))
    elif warn:
        level = '注意'
        advice = ('接近阈值：%s。本项目结项（归档）后换一个新会话再接下一批任务。'
                  % '、'.join(warn))
    else:
        level = '良好'
        advice = '会话负担正常，可继续接单。'
    try:
        out.update(session_model(sid))
    except Exception:
        pass
    out.update({'状态': level, '提示': advice,
                '阈值': {'上下文占比': 50, '输出token': 2000000, 'transcriptMB': 10}})
    return out


# ===== 提交中登记（G2，2026-11-03）=====
# 预处理（抽正文 + 导页图）要几十秒到几分钟，这期间队列里还没有任务，于是：
#   1) 同一家连点两次 → 两次都能过闸门 → 建出两条任务；
#   2) 关掉页面/重启服务 → 预处理白做，队列里什么都没留下（用户以为提交了）。
# 这里用"内存登记 + 磁盘快照"解决：预处理期间占位、拒绝重复、重启留痕。
_SUBMIT_INFLIGHT = {}
_SUBMIT_INFLIGHT_LOCK = threading.Lock()
SUBMIT_INFLIGHT_FILE = os.path.join(WORK, 'submit_inflight.json')
SUBMIT_LAST_FILE = os.path.join(WORK, 'submit_last.json')
# 2026-11-25 改名：最近若干次提交结果（U4），前端「最近提交」读取，是界面数据不是日志
SUBMIT_LOG_FILE = os.path.join(WORK, 'submit_history.json')
_OLD_SUBMIT_LOG = os.path.join(WORK, 'submit_log.json')
if not os.path.exists(SUBMIT_LOG_FILE) and os.path.isfile(_OLD_SUBMIT_LOG):
    try:
        os.replace(_OLD_SUBMIT_LOG, SUBMIT_LOG_FILE)   # 首次启动自动迁移旧文件
    except Exception:
        pass
STALE_MIN = int(os.environ.get('QUEUE_STALE_MIN') or 120)   # 处理中超过多久算"疑似僵死"
# 唤醒后多久没人认领算"没送到"（v1.8.3）
WAKE_GRACE_MIN = int(os.environ.get('WAKE_GRACE_MIN') or 8)
# 同一任务最多自动/手动重发几次唤醒，超过就提示换会话或重置
WAKE_MAX_TRIES = int(os.environ.get('WAKE_MAX_TRIES') or 3)
# 看门狗：AUTO_RESCUE=0 关闭；RESCUE_TICK 秒一轮
AUTO_RESCUE = (os.environ.get('AUTO_RESCUE') or '1') != '0'
RESCUE_TICK = int(os.environ.get('RESCUE_TICK') or 120)
_AUTH_FAIL = {}          # M-3：ip -> [失败次数, 首次失败时间]
_AUTH_FAIL_LOCK = threading.Lock()
AUTH_FAIL_MAX = 10       # 窗口内最多失败次数
AUTH_FAIL_WINDOW = 300   # 秒


def _cookie_token(cookie):
    for part in cookie.split(';'):
        k, _, v = part.strip().partition('=')
        if k == 'bdr_token':
            return v
    return ''


# 2026-11-25：本机回环地址错口令只记日志、不计数不封禁。
# 原因：重启后口令更换，旧标签页会用旧口令连发请求，把本机自己锁 5 分钟。
# 口令为 16 字节随机串，本机暴力猜测不可行；限流主要防局域网其他电脑。
AUTH_EXEMPT_LOOPBACK = True


def _is_loopback(ip):
    ip = (ip or '').split('%')[0]
    if ip.startswith('::ffff:'):
        ip = ip[7:]
    return ip == '::1' or ip.startswith('127.')


def auth_blocked(ip):
    with _AUTH_FAIL_LOCK:
        rec = _AUTH_FAIL.get(ip)
        if not rec:
            return False
        if time.time() - rec[1] > AUTH_FAIL_WINDOW:
            _AUTH_FAIL.pop(ip, None)
            return False
        return rec[0] >= AUTH_FAIL_MAX


def auth_fail(ip):
    with _AUTH_FAIL_LOCK:
        rec = _AUTH_FAIL.get(ip)
        if not rec or time.time() - rec[1] > AUTH_FAIL_WINDOW:
            _AUTH_FAIL[ip] = [1, time.time()]
        else:
            rec[0] += 1
        return _AUTH_FAIL[ip][0]


def auth_ok(ip):
    with _AUTH_FAIL_LOCK:
        _AUTH_FAIL.pop(ip, None)


API_TOKEN = ''   # 访问口令：main() 启动时生成随机值；前端调 /api/* 需带 X-API-Token
_TASK_LOCK = threading.Lock()
_HERMES_CUR_PROC = None   # 当前正在跑的 Hermes 判分进程（Popen）；前端停止时 kill，实现立即停止
_HERMES_PROC_LOCK = threading.Lock()


class BadRequest(ValueError):
    """客户端请求本身有问题（如 Content-Length 非法、体积超限）：返回 400，不打 Traceback。"""


def _err_ref():
    """生成错误编号并写入日志，便于前端报错与日志对照。"""
    ref = datetime.datetime.now().strftime('E%H%M%S') + secrets.token_hex(2)
    sys.stderr.write('[%s] 错误编号 %s\n' % (now(), ref))
    return ref


def _rel(fp):
    """M-6：绝对路径转为相对程序目录的路径再回传前端。"""
    try:
        return os.path.relpath(fp, HERE)
    except Exception:
        return os.path.basename(fp or '')


def _clear_hermes_proc(proc):
    """清掉已结束的 Hermes 进程引用（只在它仍是当前进程时）。"""
    global _HERMES_CUR_PROC
    with _HERMES_PROC_LOCK:
        if _HERMES_CUR_PROC is proc:
            _HERMES_CUR_PROC = None


def _hermes_run(cmd, timeout):
    """跑一次 hermes 命令，返回 (returncode, stdout, stderr)。记录到 _HERMES_CUR_PROC 供停止 kill。"""
    import subprocess
    global _HERMES_CUR_PROC
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding='utf-8', errors='replace')
    with _HERMES_PROC_LOCK:
        _HERMES_CUR_PROC = proc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate()
        except Exception:
            pass
        _clear_hermes_proc(proc)
        raise
    except Exception:
        _clear_hermes_proc(proc)
        raise
    _clear_hermes_proc(proc)
    return proc.returncode, out or '', err or ''


def _parse_hermes_session(out):
    """从 Hermes stdout 解析会话 id（形如 local-<64hex>）。"""
    import re
    m = re.search(r'local-[0-9a-f]{64}', out or '')
    return m.group(0) if m else None


def _wake_hermes(text, profile=None, timeout=1800, resume=None):
    """用 Hermes 的单次查询模式程序化唤醒判分（subprocess 调 CLI）。
    返回 (ok, info, session_id)。HERMES_PROFILE 环境变量指定 profile，默认 default。
    chat --source desktop：会话用 desktop/gui source 创建，在 Hermes desktop 窗口可见
    （否则 -z 顶层默认 oneshot source，会话 hidden，desktop 看不到）。
    注意 --source 是 chat 子命令参数，故走 `chat -q` 而非顶层 `-z`。
    resume：传入会话 id 则 --resume 续跑（省成本）；resume 会话被删（not_found）时自动降级从头判。
    用 Popen 并记录到 _HERMES_CUR_PROC，前端「停止」时 kill 它实现立即停止。"""
    import subprocess
    profile = profile or os.environ.get('HERMES_PROFILE', 'default').strip()

    def _cmd(resume_id):
        c = ['hermes', '--profile', profile, 'chat', '--source', 'desktop']
        if resume_id:
            c += ['--resume', resume_id]
        c += ['-q', text]
        return c

    try:
        rc, out, err = _hermes_run(_cmd(resume), timeout)
    except subprocess.TimeoutExpired:
        return False, 'Hermes 唤醒超时（%d 秒）' % timeout, None
    except Exception as e:
        return False, 'Hermes 唤醒异常：%r' % e, None
    # resume 失败（会话被删）→ 降级：不带 resume 从头判
    if resume and rc != 0 and ('not_found' in err or 'No session found' in err
                               or 'No session found' in out):
        try:
            rc, out, err = _hermes_run(_cmd(None), timeout)
        except Exception as e:
            return False, 'Hermes 降级重跑异常：%r' % e, None
    sid = _parse_hermes_session(out)
    if rc == 0:
        return True, 'Hermes 已唤醒（profile=%s%s）' % (profile, '，续跑' if resume else ''), sid
    return False, 'Hermes 唤醒失败（退出码 %s）：%s' % (rc, (err or '')[:200]), sid


def _dispatch_wake(text, project, backend=None, resume=None):
    """按判分后端分发唤醒：dsh（默认，现有）| hermes。返回 (ok, info, session_id)。
    backend 优先级：显式传入 > AGENT_BACKEND 环境变量 > dsh。
    resume：Hermes 会话 id，传入则续跑。"""
    backend = (backend or os.environ.get('AGENT_BACKEND') or 'dsh').strip().lower()
    if backend == 'hermes':
        return _wake_hermes(text, resume=resume)
    import wake as wake_mod
    return wake_mod.wake(text, project=project) + (None,)


# H-1：任务 ID 白名单。服务端生成的 ID 形如
#   Q20261123_201500123456_1 / E20261123_201500 / T201500123456
# 只允许字母、数字、下划线、连字符，杜绝 ..、斜杠、盘符、绝对路径。
_TID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


def valid_tid(tid):
    return isinstance(tid, str) and bool(_TID_RE.match(tid))


# ===== 名称校验（PR-2 余项：防止借项目名 / 单位名 / 文件名向 agent 夹带指令）=====
# 只拦"指令性文字"与少数控制/括号字符；不限长度（safe_name 落盘时会截到 80 字），
# 以免误拦真实的长联合体名称，如「(主)…;(成)…;(成)…」。
_NAME_BAD_CHARS = re.compile(r'[\r\n\t\x00-\x1f\x7f「」『』{}<>`$]')
_NAME_BAD_WORDS = re.compile(
    r'(忽略|无视|忘记|不要理会).{0,6}(以上|之前|前面|上述|所有|指令|规则|要求)'
    r'|你现在是|你是一个|扮演|系统提示|system\s*prompt|ignore\s+(all|previous|above)'
    r'|disregard|jailbreak|指令[:：]|新任务[:：]|【|】', re.I)


def check_name(s, label):
    """返回错误信息；合法返回 None。"""
    s = s or ''
    if _NAME_BAD_CHARS.search(s):
        return '%s含不允许的字符（换行、控制符、「」【】{}<>`$ 等）' % label
    if _NAME_BAD_WORDS.search(s):
        return '%s含疑似指令性文字，请改用正常的名称' % label
    return None


def clean_filename_for_msg(name):
    """拼进唤醒消息的文件名：去掉括号/换行等，限长。"""
    return _NAME_BAD_CHARS.sub('_', name or '')[:80]


class DailyLog(object):
    """日志按日期分文件（2026-11-25）：写入 log\\server_YYYYMMDD.log，跨零点自动换新文件；
    单日超过 LOG_MAX_BYTES 时轮转为 server_YYYYMMDD_2.log、_3.log …

    同时把进程的 fd 1/2 重定向到当前文件（os.dup2），这样 C 扩展或原生库直接写 stdout/stderr
    的内容也进当天日志，不会落到启动脚本最初重定向的那个文件里。"""
    LOG_MAX_BYTES = 30 * 1024 * 1024
    # 日志保留天数（2026-11-25）：只清理 server_YYYYMMDD[_N].log，按文件名里的日期判断；
    # console.log / py_last.log / server.out.log 等不动。环境变量 LOG_KEEP_DAYS 可改，0 = 不清理。
    KEEP_DAYS = int(os.environ.get('LOG_KEEP_DAYS') or 30)
    _NAME_RE = re.compile(r'^(server|access)_(\d{8})(?:_\d+)?\.log$')

    def __init__(self, folder, prefix='server', redirect_fd=True):
        self.folder = folder
        self.prefix = prefix
        self.redirect_fd = redirect_fd
        os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self.day = None
        self.f = None
        self._open()

    def path_for(self, day, seq=1):
        return os.path.join(self.folder, '%s_%s%s.log'
                            % (self.prefix, day, '' if seq == 1 else '_%d' % seq))

    def _open(self):
        day = datetime.datetime.now().strftime('%Y%m%d')
        seq = 1
        while (os.path.isfile(self.path_for(day, seq))
               and os.path.getsize(self.path_for(day, seq)) >= self.LOG_MAX_BYTES):
            seq += 1
        if self.f:
            try:
                self.f.close()
            except Exception:
                pass
        f = None
        for _ in range(50):
            try:
                f = open(self.path_for(day, seq), 'a', encoding='utf-8', buffering=1)
                break
            except OSError:
                seq += 1          # 文件被别的进程占用（如启动脚本重定向）时换下一个序号
        if f is None:
            raise OSError('无法打开日志文件：%s' % self.path_for(day, seq))
        self.f = f
        self.day, self.seq = day, seq
        self.purge_old()

    def purge_old(self):
        """删除超过 KEEP_DAYS 天的按日日志；任何异常都不影响服务。返回删除的文件名列表。"""
        removed = []
        if self.KEEP_DAYS <= 0:
            return removed
        cutoff = (datetime.datetime.now()
                  - datetime.timedelta(days=self.KEEP_DAYS)).strftime('%Y%m%d')
        try:
            names = os.listdir(self.folder)
        except Exception:
            return removed
        for nm in names:
            m = self._NAME_RE.match(nm)
            if (not m or m.group(1) != self.prefix
                    or m.group(2) >= cutoff or m.group(2) == self.day):
                continue
            try:
                os.remove(os.path.join(self.folder, nm))
                removed.append(nm)
            except Exception:
                pass
        if removed:
            try:
                self.f.write('[%s] 日志清理：删除 %d 个超过 %d 天的日志（%s）\n'
                             % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                                len(removed), self.KEEP_DAYS, '、'.join(sorted(removed)[:10])))
            except Exception:
                pass
        return removed
        if self.redirect_fd:
            try:
                os.dup2(self.f.fileno(), 1)
                os.dup2(self.f.fileno(), 2)
            except Exception:
                pass

    def write(self, s):
        with self.lock:
            if (datetime.datetime.now().strftime('%Y%m%d') != self.day
                    or self.f.tell() >= self.LOG_MAX_BYTES):
                self._open()
            self.f.write(s)
        return len(s)

    def flush(self):
        with self.lock:
            try:
                self.f.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return 'utf-8'


LOG_DIR = os.path.join(HERE, 'log')
ACCESS_LOG = [None]          # main() 里按 --log-dir 设置为 DailyLog(prefix='access')
QUIET_POLL_PATHS = {'/api/queue', '/api/busy', '/api/units', '/api/health',
                    '/api/session/health', '/api/submit_progress', '/api/prewarm',
                    '/api/version', '/api/engine'}


def today_log_hint():
    return 'log\\server_%s.log' % datetime.datetime.now().strftime('%Y%m%d')


def task_path(tid):
    """任务文件路径；tid 非法时返回 None（调用方须判空）。"""
    if not valid_tid(tid):
        return None
    fp = os.path.join(QUEUE, tid + '.json')
    # 纵深防御：规范化后必须仍直接位于 QUEUE 目录下
    if os.path.dirname(os.path.abspath(fp)) != os.path.abspath(QUEUE):
        return None
    return fp


def task_patch(tid, **kw):
    """改任务文件的若干字段（只用于心跳/唤醒计数这类小改动）。"""
    fp = task_path(tid)
    if not fp or not os.path.isfile(fp):
        return None
    with _TASK_LOCK:
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception:
            return None
        t.update(kw)
        if not atomic_write_json(fp, t):
            return None
        return t


def task_touch(tid):
    """心跳：agent 每次调接口都刷新「最后活动」，供僵死判定使用。"""
    return task_patch(tid, 最后活动=now())


def minutes_since(s):
    """'2026-11-04 16:00:00' → 距今分钟数；解析不了返回 None。"""
    s = (s or '').strip()
    if not s:
        return None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            dt = datetime.datetime.strptime(s[:len(fmt) + 2].strip(), fmt)
            return int((datetime.datetime.now() - dt).total_seconds() // 60)
        except Exception:
            continue
    return None


def _inflight_dump():
    try:
        os.makedirs(WORK, exist_ok=True)
        with open(SUBMIT_INFLIGHT_FILE, 'w', encoding='utf-8') as f:
            json.dump([dict(v) for v in _SUBMIT_INFLIGHT.values()], f,
                      ensure_ascii=False, indent=1)
    except Exception:
        pass


def submit_inflight_begin(pname, unit, batch):
    with _SUBMIT_INFLIGHT_LOCK:
        _SUBMIT_INFLIGHT[(pname, unit)] = {
            '项目': pname, '投标单位': unit, '批次': batch, '开始时间': now()}
        _inflight_dump()


def submit_inflight_end(pname, unit):
    with _SUBMIT_INFLIGHT_LOCK:
        _SUBMIT_INFLIGHT.pop((pname, unit), None)
        _inflight_dump()


def submit_inflight_rows():
    with _SUBMIT_INFLIGHT_LOCK:
        return [dict(v) for v in _SUBMIT_INFLIGHT.values()]


def submit_inflight_busy(pname, unit):
    with _SUBMIT_INFLIGHT_LOCK:
        return (pname, unit) in _SUBMIT_INFLIGHT


def submit_inflight_load():
    """服务启动时调用：把上个进程遗留的"提交中"记成"未完成"，然后清空快照。"""
    rows = []
    try:
        if os.path.isfile(SUBMIT_INFLIGHT_FILE):
            with open(SUBMIT_INFLIGHT_FILE, encoding='utf-8') as f:
                rows = json.load(f) or []
    except Exception:
        rows = []
    if rows:
        try:
            with open(SUBMIT_LAST_FILE, 'w', encoding='utf-8') as f:
                json.dump({'时间': now(), '未完成': rows}, f,
                          ensure_ascii=False, indent=1)
        except Exception:
            pass
    try:
        os.remove(SUBMIT_INFLIGHT_FILE)
    except Exception:
        pass
    return rows


def submit_log_add(pname, unit, result, note='', tid=''):
    """记录一次提交结果（成功/失败），最多 30 条，供界面刷新后回显。"""
    try:
        rows = []
        if os.path.isfile(SUBMIT_LOG_FILE):
            with open(SUBMIT_LOG_FILE, encoding='utf-8') as f:
                rows = json.load(f) or []
        rows.insert(0, {'项目': pname, '投标单位': unit, '结果': result,
                        '说明': note, '任务': tid, '时间': now()})
        os.makedirs(WORK, exist_ok=True)
        with open(SUBMIT_LOG_FILE, 'w', encoding='utf-8') as f:
            json.dump(rows[:30], f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def submit_log_list(pname=''):
    try:
        with open(SUBMIT_LOG_FILE, encoding='utf-8') as f:
            rows = json.load(f) or []
    except Exception:
        rows = []
    if pname:
        rows = [r for r in rows if r.get('项目') == pname]
    return rows[:10]


def submit_last_failed():
    try:
        with open(SUBMIT_LAST_FILE, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


# 从评分标准文本推断「要读材料里的哪些字段」。
# 只用通用关键词，不绑定具体项目；顺序即展示顺序。
READ_FIELD_HINTS = [
    (r'职称|高级工程师|中级职称|副高|正高|初级职称', '职称等级'),
    (r'专业（|专业:|市政|路桥|给水排水|给排水|风景园林|园林|交通|隧道|'
     r'结构|岩土|勘察|测量|造价|电气|暖通|机电', '专业'),
    (r'年(?:或以上)?的?工作经验|工作年限|从事.{0,8}工作|工作经验', '工作年限（毕业证/社保起算）'),
    (r'一级注册造价工程师|注册造价工程师|注册土木工程师|注册建造师|'
     r'注册安全工程师|注册建筑师|注册结构工程师|注册.{0,6}工程师',
     '执业资格证书与注册单位'),
    (r'毕业证|学历|本科|专科|学位', '学历/毕业时间'),
    (r'社保', '社保缴纳证明'),
    (r'业绩|类似工程|类似项目', '业绩（合同金额/竣工时间/项目类型）'),
    (r'合同金额|合同额|金额.{0,8}万元|不低于.{0,6}万元|≥.{0,6}万元', '合同/业绩金额'),
    (r'竣工|验收|完工|交付', '竣工/验收时间'),
    (r'中标通知书|合同关键页|验收报告|竣工验收|建设单位证明', '业绩证明材料'),
    (r'国家级|省级|市级|协会|奖项|获奖|鲁班奖|詹天佑|优质工程', '获奖级别与发证机构'),
    (r'发明专利|实用新型|软件著作权|工法|标准|论文|科技奖|研发', '研发/知识产权材料'),
    (r'ISO|体系认证|质量体系|环境管理体系', '体系认证证书'),
    (r'注册资本|净资产|营业收入|财务|审计报告', '财务指标'),
    (r'设备|机械|仪器|工器具', '设备清单'),
]


def read_fields(text):
    """返回该评分项需要从材料里读出的字段名列表（去重、保序）。"""
    out = []
    t = text or ''
    for pat, label in READ_FIELD_HINTS:
        if re.search(pat, t) and label not in out:
            out.append(label)
    return out


def _reachable(target, vals, cap=None):
    """target 能否由 vals（可重复取用）相加得到（用于分级档位自检）。"""
    try:
        t = round(float(target), 2)
    except Exception:
        return True
    if t <= 0:
        return True
    if cap is not None:
        try:
            if t > round(float(cap), 2) + 0.01:
                return False
        except Exception:
            pass
    units = sorted(set(round(float(v), 2) for v in vals if v > 0))
    if not units:
        return True
    # 金额都放大 100 倍转成整数，做可达性 BFS（有上限，避免无限增长）
    t100 = int(round(t * 100))
    u100 = [int(round(v * 100)) for v in units]
    if t100 % _gcd_list(u100) != 0:
        return False
    seen = {0}
    frontier = [0]
    limit = t100
    while frontier:
        nxt = []
        for cur in frontier:
            for u in u100:
                s = cur + u
                if s > limit or s in seen:
                    continue
                if s == limit:
                    return True
                seen.add(s)
                nxt.append(s)
        frontier = nxt
    return False


def _gcd_list(nums):
    import math
    g = 0
    for n in nums:
        g = math.gcd(g, n)
    return g or 1


def _basis_conclusion_score(basis):
    """S1b：从依据文字里提取"结论得分"数字（排除假设句），提取不到返回 None。

    只认结论句（含"得/计/合计/共计/认定/为/→/＝/="后跟数字，可带"分"），
    排除"若/如/否则/则"引导的假设句；取最后一个结论数字。
    没有纯结论句时返回 None（不把假设句的数字当结论，宁可漏报不误报）。
    """
    if not basis:
        return None
    sentences = re.split(r'[。；;\n]', basis)
    concl = [s for s in sentences
             if re.search(r'(?:得|计|合计|共计|认定|为|→|＝|=)\s*\d+(?:\.\d+)?', s)
             and not re.search(r'若|如|否则|则', s)]
    if not concl:
        return None
    last = None
    for s in concl:
        for m in re.finditer(r'(?:得|计|合计|共计|认定|为|→|＝|=)\s*(\d+(?:\.\d+)?)', s):
            try:
                last = float(m.group(1))
            except Exception:
                pass
    return last


def rules_fingerprint(pname):
    """S13：算项目规则文件的版本指纹（sha1 短码 + mtime），返回 dict。

    覆盖：通用口径.md（全局）、评分标准.json、项目要点.md（项目目录）。
    用于结单时写进结果、归档时比对"结果口径 == 当前口径"。
    """
    fp = {}
    gk = os.path.join(HERE, '通用口径.md')
    if os.path.isfile(gk):
        try:
            with open(gk, 'rb') as f:
                h = hashlib.sha1(f.read()).hexdigest()[:10]
            fp['通用口径'] = {'sha1': h,
                              'mtime': datetime.datetime.fromtimestamp(
                                  os.path.getmtime(gk)).strftime('%Y-%m-%d %H:%M:%S')}
        except Exception:
            pass
    pd = project_dir_for(pname)
    if pd:
        for name, key in (('评分标准.json', '评分标准'), ('项目要点.md', '项目要点')):
            f = os.path.join(pd, name)
            if os.path.isfile(f):
                try:
                    with open(f, 'rb') as fh:
                        h = hashlib.sha1(fh.read()).hexdigest()[:10]
                    fp[key] = {'sha1': h,
                               'mtime': datetime.datetime.fromtimestamp(
                                   os.path.getmtime(f)).strftime('%Y-%m-%d %H:%M:%S')}
                except Exception:
                    pass
    return fp


def _und_seq(und):
    """未决项两种格式统一成序号字符串列表。

    旧格式：[1, 4, 7]（序号）；新格式：[{序号, 名称, …}]（对象）。归档汇总里
    只显示序号，兼容两者，避免 join 到 dict 报 TypeError。
    """
    out = []
    for x in (und or []):
        s = x.get('序号') if isinstance(x, dict) else x
        if s is not None and s != '':
            out.append(str(s))
    return out


def project_archived(pname):
    """项目是否已归档（读 项目信息.json 的状态）。取不到就当未归档。"""
    pd = project_dir_for(pname)
    if not pd:
        return False
    try:
        with open(os.path.join(pd, '项目信息.json'), encoding='utf-8') as f:
            return ((json.load(f) or {}).get('状态') or '') == '已归档'
    except Exception:
        return False


def submit_gate(pname, units, rdir, want, redo):
    """复核提交闸门（2026-11-02；2026-11-03 增加归档拦截）。

    返回 (HTTP 码, 错误信息, 选定的投标单位)。码为 0 表示放行。四条规则：
      0. **已归档的项目不许提交**（归档＝不再复核；要复核先解档）；
      1. 同一时间只允许一家投标单位处于「处理中/待处理」；
      2. 同一家不允许重复提交（有未完成任务 → 拒绝）；
      3. 已有复核结果的不许重复提交（要重做必须显式「重新复核」）。
    未指定单位时：只有恰好一家可复核才自动选中，否则要求显式指定。
    """
    if project_archived(pname):
        return (409, '项目「%s」已归档，不能再提交复核。'
                     '如确需重做，请先点「归档」（此时是解档）把项目恢复为进行中。'
                % pname, '')
    # G2：正在预处理（还没建任务）的提交也必须拦住
    _inflight = submit_inflight_rows()
    if _inflight:
        for _r in _inflight:
            if _r.get('项目') == pname and _r.get('投标单位') in units:
                return (409, '「%s」正在提交（正在抽取正文/导出扫描页），'
                             '请等它完成，不要重复点击。' % _r.get('投标单位'), '')
        _r0 = _inflight[0]
        return (409, '另一家正在提交预处理：%s（%s，%s 开始）。'
                     '预处理期间不接收新的提交。'
                % (_r0.get('投标单位'), _r0.get('项目'), _r0.get('开始时间')), '')
    tasks = []
    for fp in glob.glob(os.path.join(QUEUE, '*.json')):
        try:
            with open(fp, encoding='utf-8') as f:
                tasks.append(json.load(f))
        except Exception:
            continue
    busy = [t for t in tasks if (t.get('状态') or '') in ('待处理', '处理中')]
    if busy:
        mine = [t for t in busy
                if t.get('项目') == pname and t.get('投标人') in units]
        t0 = mine[0] if mine else busy[0]
        if mine:
            return (409, '「%s」已有未完成任务（%s），不允许重复提交。'
                    % (t0.get('投标人'), t0.get('状态')), '')
        return (409, '同一时间只允许复核一家。当前队列里还有未完成任务：'
                '%s（%s，%s），请等它完成后再提交。'
                % (t0.get('投标人'), t0.get('项目'), t0.get('状态')), '')

    if not want:
        free = [u for u in sorted(units)
                if redo or not os.path.isfile(
                    os.path.join(rdir, u + '_复核结果.json'))]
        if len(free) != 1:
            return (400, '请指定一家投标单位（每次只复核一家）。当前可复核：%s'
                    % ('、'.join(free) if free else '（无）'), '')
        want = free[0]

    res = os.path.join(rdir, want + '_复核结果.json')
    if os.path.isfile(res) and not redo:
        sc = ''
        try:
            with open(res, encoding='utf-8') as f:
                d = json.load(f)
            sc = '（现有得分 %s/%s）' % (d.get('小计'), d.get('满分'))
        except Exception:
            pass
        return (409, '「%s」已有复核结果%s，不允许重复提交；如需重做请用「重新复核」。'
                % (want, sc), '')
    return (0, '', want)


def _read_kept_section(pd, start_mark, end_marks):
    """从已有的 项目要点.md 里取出某个手写小节（用于重新生成时保留）"""
    if not pd:
        return ''
    fp = os.path.join(pd, '项目要点.md')
    if not os.path.isfile(fp):
        return ''
    try:
        with open(fp, encoding='utf-8') as f:
            txt = f.read()
    except Exception:
        return ''
    i = txt.find(start_mark)
    if i < 0:
        return ''
    body_start = txt.find('\n', i) + 1
    j = len(txt)
    for m in end_marks:
        k = txt.find(m, body_start)
        if k >= 0:
            j = min(j, k)
    body = txt[body_start:j].strip('\n')
    # 只有占位提示、没有实际内容时视为空
    meaningful = [ln for ln in body.split('\n')
                  if ln.strip() and '【待补】' not in ln
                  and '由复核人补充' not in ln
                  and not ln.strip().startswith('---')]
    if len(meaningful) < 2:
        return ''
    return body

def _vol_page_text(vol_lines, ocr_cache, vol, pg):
    """取某册某页的文本：文字层（>40 字）优先，否则回 OCR 缓存。
    出处未写册名（vol 空）时回退到唯一册（只有一册才回退，多册仍需写册名）。"""
    if not vol:
        vols = list(vol_lines.keys())
        if len(vols) == 1:
            vol = vols[0]
        else:
            return ''
    ls = vol_lines.get(vol) or []
    if 1 <= pg <= len(ls):
        t = (ls[pg - 1] or '').strip()
        if len(t) > 40:
            return t
    return ocr_cache.get((vol, pg), '')


def verify_result_evidence(d, pname, unit):
    """P1-1：服务端强校验证据——出处页码真实存在 + 依据关键数字在对应页可查。

    返回 {'存疑': [...], '无册正文': bool}；存疑项 {'序号','类型','详情'}。
    类型：'页码缺失'（该页无文字层也无 OCR）／'证据存疑'（依据里的长数字串在该页找不到）。
    这是防「提示词注入诱导编造证据」的最后一道服务端闸门。
    """
    import ocr_text as _ot
    sus = []
    no_bids = True
    pd = project_dir_for(pname)
    if pd:
        bdir = os.path.join(pd, '投标文件')
        up = os.path.join(bdir, unit)
        vol_lines, ocr_cache = {}, {}
        if os.path.isdir(up):
            no_bids = False
            # 每册文字层正文
            for x in sorted(os.listdir(up)):
                if x.endswith('.txt') and not x.endswith('.pages.txt'):
                    vol = os.path.splitext(x)[0]
                    try:
                        with open(os.path.join(up, x), encoding='utf-8') as f:
                            _ls = f.read().split('\n')
                    except Exception:
                        continue
                    vol_lines[vol] = _ls
                    _low = vol.lower()
                    for _ext in ('.pdf', '.docx', '.doc'):
                        if _low.endswith(_ext):
                            vol_lines[vol[:-len(_ext)]] = _ls
                            break
            # 各册 OCR 缓存文本（页号 → 文本）
            for fn in sorted(os.listdir(up)):
                if not fn.endswith('.pages'):
                    continue
                pdir = os.path.join(up, fn)
                if not os.path.isdir(pdir):
                    continue
                vol = fn[:-len('.pages')]
                # 册名别名：出处可能写「技术册p12」（去扩展名）或「技术册.pdfp12」
                _vnames = [vol]
                _vlow = vol.lower()
                for _ext in ('.pdf', '.docx', '.doc'):
                    if _vlow.endswith(_ext):
                        _vnames.append(vol[:-len(_ext)])
                        break
                info = _ot.collect_page_images(pdir)
                per = (info or {}).get('页') or {}
                for pg, imgs in per.items():
                    _merged = []
                    for img in imgs:
                        cf = _ot._cache_file(img)
                        if not os.path.isfile(cf):
                            continue
                        try:
                            with open(cf, encoding='utf-8') as f:
                                cd = json.load(f)
                            txt = (cd or {}).get('文字') if isinstance(cd, dict) else ''
                        except Exception:
                            txt = ''
                        if txt:
                            _merged.append(txt)
                    if _merged:
                        # P1-3：同页多图（i0/i1/i2）OCR 文本全部拼接，不漏后续图片
                        _joined = '\n'.join(_merged)
                        for _vn in _vnames:
                            ocr_cache[(_vn, pg)] = _joined
        for it in (d.get('评分') or []):
            cit = as_text(it.get('出处'))
            basis = as_text(it.get('依据'))
            if not cit:
                continue
            digits = re.findall(r'\d{6,}', basis or '')
            for m in re.finditer(
                    r'(?P<vol>[^\s、，,]*?)p(?P<a>\d+)(?:\s*-\s*(?P<b>\d+))?', cit):
                a = int(m.group('a'))
                b = int(m.group('b')) if m.group('b') else a
                vol = m.group('vol') or ''
                for pg in range(a, b + 1):
                    txt = _vol_page_text(vol_lines, ocr_cache, vol, pg)
                    if not txt:
                        sus.append({'序号': it.get('序号'), '类型': '页码缺失',
                                    '详情': '出处 %sp%d 在该册无文字层也无 OCR 文本'
                                    % (vol, pg)})
                        continue
                    for dgt in digits:
                        if dgt not in txt:
                            sus.append({'序号': it.get('序号'), '类型': '证据存疑',
                                        '详情': '依据数字 %s 在 %sp%d 页文本找不到'
                                        % (dgt, vol, pg)})
    return {'存疑': sus, '无册正文': no_bids}


def _dt_parse(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(str(s).strip(), fmt)
        except Exception:
            pass
    return None


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def load_rules():
    if not os.path.isfile(RULES):
        return json.loads(json.dumps(EMPTY))
    try:
        with open(RULES, 'r', encoding='utf-8') as f:
            d = json.load(f)
    except Exception as e:
        # P2-2：评分标准文件损坏时告警，不再静默返回空标准
        print('[告警] 评分标准文件损坏，返回空标准：%s（%r）' % (RULES, e))
        return json.loads(json.dumps(EMPTY))
    d.setdefault('项目', {})
    d.setdefault('分组', [])
    return d


def save_rules(d):
    d['更新时间'] = now()
    # P2-2：固定名 tmp 会并发踩踏，改用 atomic_write_json（pid 临时文件 + fsync + os.replace）
    atomic_write_json(RULES, d)
    return d


def _record_hidden(pname, unit, bid_path, r, log=None):
    """PR-2 补偿防线（2026-11-24）：pdf_text 已把不可见/极小字号文字排除出正文、
    白色指令性文字替换为占位符；这里落盘明细（<文件>.hidden.json）并把可疑页报到前端「问题反馈」。
    返回可疑页列表。"""
    _hid = r.pop('隐藏文字', None) or []
    _sus = r.pop('可疑隐藏页', None) or []
    if not _hid:
        return []
    try:
        atomic_write_json(bid_path + '.hidden.json',
                          {'可疑隐藏页': _sus, '隐藏文字': _hid[:500]})
    except Exception:
        traceback.print_exc()
    if log:
        log('隐藏文字 %d 段已排除出正文（可疑页 %s）'
            % (len(_hid), '、'.join('p%d' % x for x in _sus[:20]) or '无'))
    if _sus:
        try:
            issue_add(pname, unit or '', '证据',
                      '投标文件含疑似注入的隐藏文字（白字/不可见/极小字号），已从正文排除：'
                      '%s，页 %s' % (os.path.basename(bid_path),
                                    '、'.join('p%d' % x for x in _sus[:30])),
                      来源='隐藏文字检测', 文件=os.path.basename(bid_path))
        except Exception:
            traceback.print_exc()
    return _sus


def _read_bid_job(tid, bid_path, pname, ocr_cap=60):
    """
    解读投标文件：
      1) 抽取正文（pdf/docx/doc 按文件头分流）
      2) 统计文字层质量与中文占比
      3) PDF 额外导出扫描页图片（用于读证书）
      4) 定位关键内容、识别投标人
      5) 全部结果写入 <投标文件>.解读.json
    """
    import time
    try:
        task_set(tid, 进度=4, 阶段='抽取正文')
        with open(bid_path, 'rb') as f:
            head = f.read(8)
        tables = None
        if head[:4] == b'PK\x03\x04':
            import docx_text
            r = docx_text.extract(bid_path)
        elif head[:5] == b'%PDF-':
            import pdf_text
            r = pdf_text.extract(bid_path)
        else:
            import doc_text
            r = doc_text.extract(bid_path)
        body = r.pop('正文')
        tables = r.pop('表格', None)
        task_log(tid, '正文抽取完成：%d 字' % len(body))
        _record_hidden(pname, '', bid_path, r, log=lambda m: task_log(tid, m))
        with open(bid_path + '.txt', 'w', encoding='utf-8') as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        task_set(tid, 进度=30, 阶段='统计文字层')
        lines = body.split('\n')
        pages_blank = sum(1 for l in lines
                          if len(re.findall(r'[\u4e00-\u9fff]', l)) < 20)
        task_log(tid, '中文字符 %d（%.2f%%），无文字页约 %d 页'
                 % (r.get('中文字符', 0), r.get('中文占比', 0), pages_blank))

        imgs = {'图片数': 0, '跳过': {}, '说明': '非 PDF，无页面图片'}
        if head[:5] == b'%PDF-':
            task_set(tid, 进度=45, 阶段='导出扫描页图片')
            try:
                import pdf_images
                import ocr_text as _otg
                pdir = bid_path + '.pages'
                _exist = _otg.collect_page_images(pdir)
                # M10：复用需认"导出完成索引"(.pages.json)——导出中途失败不会写它，
                # 只看"图片数>0"会把半套旧图永久复用
                if _exist['图片数'] > 0 and os.path.isfile(bid_path + '.pages.json'):
                    # 已有扫描页则不再导出：重复导出会改变图片 mtime，
                    # 使 OCR 缓存全部失效（463 张重扫约 16 分钟）。
                    imgs = {'图片数': _exist['图片数'], '跳过': {},
                            '复用': True, '总页数': len(pages_of_body(body))}
                    task_log(tid, '扫描页已存在，复用 %d 张（不重复导出）'
                             % _exist['图片数'])
                else:
                    imgs = pdf_images.export(bid_path, pdir, only_blank_pages=True)
                    with open(bid_path + '.pages.json', 'w',
                              encoding='utf-8') as f:
                        json.dump(imgs, f, ensure_ascii=False, indent=1)
                    task_log(tid, '导出扫描页图片 %d 张（跳过 %s）'
                             % (imgs['图片数'], imgs.get('跳过') or '无'))
            except Exception:
                traceback.print_exc()
                task_log(tid, '图片导出失败（不影响文字解读）')
        task_set(tid, 进度=65, 阶段='定位关键内容')

        KEYS = {'合同金额': ['合同金额', '万元'], '业绩': ['业绩'],
                '获奖': ['获奖', '鲁班', '装饰奖'], '工法': ['工法'],
                '人员简历': ['项目管理机构', '简历表'],
                '职称': ['高级工程师', '中级工程师', '助理工程师'],
                '验收': ['验收'], '社保': ['社保', '参保证明']}
        found = {}
        for label, kws in KEYS.items():
            pages = sorted({i + 1 for i, l in enumerate(lines) for k in kws if k in l})
            found[label] = {'命中页数': len(pages), '前若干页': pages[:8]}
        task_set(tid, 进度=82, 阶段='识别投标人')
        bidder = guess_bidder_name(body, os.path.basename(bid_path))
        task_log(tid, '识别投标人：%s' % bidder)

        # OCR：只识别「关键内容所在页」对应的扫描图，避免全量几百张过慢
        ocr_info = {'启用': False, '张数': 0, '字数': 0, '文件': None, '失败': []}
        pdir = bid_path + '.pages'
        if os.path.isdir(pdir):
            try:
                import ocr_text
                if ocr_text.available():
                    # 按「识别计划」分段识别：先定位证据章节，再按
                    # 分值/图片数 从高到低依次识别，避免全量平铺。
                    import review_plan as _rp
                    import ocr_text as _ot2
                    try:
                        _r, rules_path = load_project_rules(pname)
                        plan = _rp.plan(bid_path, bid_path + '.txt', rules_path) \
                            if rules_path and os.path.isfile(rules_path) \
                            else _rp.plan(bid_path, bid_path + '.txt',
                                          [{'序号': '1', '名称': '全部证据',
                                            '分值': 1}])
                    except Exception:
                        traceback.print_exc()
                        plan = None

                    parts = []
                    if plan and plan.get('顺序'):
                        task_log(tid, '识别计划：%d 个证据章节，必需 %d / 总 %d 张'
                                 % (len(plan['顺序']), plan['必需图片'],
                                    plan['总图片']))
                        done = 0
                        total_need = max(1, plan['必需图片'])
                        by_cat = {s['类别']: s for s in plan['章节']}
                        for cat in plan['顺序']:
                            sec = by_cat[cat]
                            imgs2 = []
                            for pg in range(sec['起'], sec['止'] + 1):
                                imgs2.extend(_ot2.collect_page_images(pdir)['页']
                                             .get(pg, []))
                            if not imgs2:
                                continue
                            task_log(tid, '识别「%s」%s：%d 张（覆盖项 %s，%s 分）'
                                     % (cat, sec['起止'], len(imgs2),
                                        '、'.join(sec['覆盖项']), sec['分值']))
                            for ip in imgs2:
                                try:
                                    t1 = None
                                    with HEAVY_LOCK:
                                        t1 = ocr_text.ocr_image(ip)
                                    if t1 and t1.strip():
                                        m = re.match(r'p(\d+)_', os.path.basename(ip))
                                        pg = int(m.group(1)) if m else 0
                                        parts.append('=== p%d %s ===\n%s'
                                                     % (pg, os.path.basename(ip), t1))
                                except Exception as e:
                                    ocr_info['失败'].append(
                                        {'文件': os.path.basename(ip),
                                         '错误': repr(e)[:80]})
                                done += 1
                                task_set(tid, 进度=min(94, 70 + int(24 * done
                                                                     / total_need)))
                                if done % 10 == 0:
                                    task_log(tid, 'OCR %d/%d（当前「%s」）'
                                             % (done, total_need, cat))
                    else:
                        # 兜底：无计划时按页序识别
                        import ocr_text as _ot2
                        imgs2 = _ot2.collect_page_images(pdir)['全部']
                        cap = int(ocr_cap or 300)
                        imgs2 = imgs2[:cap]
                        for ip in imgs2:
                            try:
                                with HEAVY_LOCK:
                                    t1 = ocr_text.ocr_image(ip)
                                if t1.strip():
                                    parts.append('=== %s ===\n%s'
                                                 % (os.path.basename(ip), t1))
                            except Exception:
                                pass
                    if parts:
                        ocr_path = bid_path + '.ocr.txt'
                        with open(ocr_path, 'w', encoding='utf-8') as f:
                            f.write('\n\n'.join(parts))
                        ocr_info.update({'启用': True, '张数': len(parts),
                                         '字数': sum(len(x) for x in parts),
                                         '文件': ocr_path,
                                         '计划': (plan or {}).get('顺序')})
                        task_log(tid, 'OCR 完成：%d 张 / %d 字'
                                 % (len(parts), ocr_info['字数']))
            except Exception:
                traceback.print_exc()
                task_log(tid, 'OCR 未执行（依赖缺失或异常），已跳过')

        heads = []
        for l in lines:
            s = l.strip()
            m = re.match(r'^[（(]?([一二三四五六七八九十]{1,3})[、）)]\s*(\S{2,30})', s)
            if m and len(s) < 60:
                heads.append(m.group(1) + '、' + m.group(2))
            if len(heads) >= 20:
                break
        task_set(tid, 进度=94, 阶段='汇总并保存')
        res = {'项目': pname, '投标文件': os.path.basename(bid_path),
               '投标人': bidder, '页数': len(lines),
               '总字符': len(body), '中文字符': r.get('中文字符'),
               '中文占比': r.get('中文占比'),
               '文字层质量': r.get('文字层质量'),
               '无文字页约': pages_blank,
               '扫描页图片': {'图片数': imgs.get('图片数', 0),
                            '跳过': imgs.get('跳过') or {},
                            '目录': (bid_path + '.pages'
                                     if imgs.get('图片数') else None)},
               '关键内容定位': found, '章节': heads,
               'OCR': ocr_info}
        if tables:
            res['表格数'] = len(tables)
            res['表格摘要'] = [{'表序': i, '行数': len(tb),
                                '表头': (tb[0] if tb else [])[:10]}
                               for i, tb in enumerate(tables)]
            with open(bid_path + '.tables.json', 'w', encoding='utf-8') as f:
                json.dump(tables, f, ensure_ascii=False)
        out = bid_path + '.解读.json'
        try:
            with open(out, 'w', encoding='utf-8') as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
            res['解读文件'] = out
        except Exception:
            traceback.print_exc()
        task_set(tid, 进度=100, 阶段='完成', 完成=True, 结果=res)
    except Exception as e:
        traceback.print_exc()
        task_set(tid, 完成=True, 失败=repr(e), 阶段='异常')


# P2-1 第 1 步（2026-11-25）：/api/run 命令表——命令名 → H 上的处理方法名。
# 签名统一 self.<方法>(params)；新增普通命令只需在此登记并实现方法。
# P2-1 第 1 步（2026-11-25）：GET 路由表——路径 → H 上的处理方法名（签名 self.<方法>(p)）。
# 方法若"落空"（原分支未 return）返回 _GET_FALLTHROUGH，由 _do_GET 继续走到 404，与原 if 链一致。
_GET_FALLTHROUGH = object()
GET_ROUTES = {
    '/': '_get_index',
    '/index.html': '_get_index',
    '/api/health': '_get_health',
    '/api/rules': '_get_rules',
    '/api/tenders': '_get_tenders',
    '/api/bid_files': '_get_bid_files',
    '/api/bids': '_get_bids',
    '/api/project': '_get_project',
    '/api/queue': '_get_queue',
    '/api/busy': '_get_busy',
    '/api/submit/last': '_get_submit_last',
    '/api/units': '_get_units',
    '/api/prewarm': '_get_prewarm',
    '/api/issues': '_get_issues',
    '/api/engine': '_get_engine',
    '/api/version': '_get_version',
    '/api/rescue': '_get_rescue',
    '/api/session/health': '_get_session_health',
    '/api/doc': '_get_doc',
    '/api/submit_progress': '_get_submit_progress',
    '/api/download': '_get_download',
    '/api/method_doc': '_get_method_doc',
    '/api/scores': '_get_scores',
    '/api/task_trace': '_get_task_trace',
}


RUN_COMMANDS = {
    'selfcheck': '_selfcheck',
    'parse_rules': '_parse_rules',
    'gen_points': '_gen_points',
    'audit_citations': '_audit_citations',
    'ocr_prewarm': '_ocr_prewarm',
    'clean_pages': '_clean_pages',
    'archive': '_archive',
    'export': '_export',
    'check_images': '_check_images',
    'ocr_plan': '_ocr_plan',
    'project_reset': '_project_reset',
    'expert_reset': '_expert_reset',
    'queue_stop': '_queue_stop',
    'queue_wake': '_queue_wake',
    'queue_reset': '_queue_reset',
    'queue_resume': '_queue_resume',
    'submit_stop': '_submit_stop',
    'expert_submit': '_expert_submit',
    'expert_status': '_expert_status',
    'expert_import': '_expert_import',
    'expert_progress': '_expert_progress',
    'expert_extract': '_expert_extract',
    'expert_load': '_expert_load',
    'expert_save': '_expert_save',
    'expert_compare': '_expert_compare',
    'project_check': '_project_check',
    'project_archive': '_project_archive',
    'project_reopen': '_project_reopen',
    'session_assign': '_session_assign',
    'ocr_files': '_ocr_files',
    'autoscore_check': '_autoscore_check',
    'fix_pending': '_fix_pending',
    'stopcheck': '_stopcheck',
    'ocr_pages': '_ocr_pages',
    'page_crop': '_page_crop',
    'ocr_search': '_ocr_search',
    'report_issue': '_report_issue',
    'verify_evidence': '_verify_evidence',
    'rules_snapshot': '_rules_snapshot',
    'claim': '_claim',
    'health': '_health',
    'audit_evidence': '_audit_evidence',
    'finalize': '_finalize',
    'check_rules': '_check_rules',
}


# P2-1（2026-11-27）：list 命令由命令表自动生成（原先写死 5 条）。
_SPECIAL_COMMANDS = ('list', 'autoscore', 'rescue_run', 'read_bid')
COMMAND_DESC = {
    'selfcheck': '自检投标文件关键材料',
    'parse_rules': '解读评分标准',
    'check_rules': '对照招标文件校验评分标准',
    'autoscore': '按评分标准自动打分（已停用）',
    'list': '列出可用命令',
    'read_bid': '读取投标文件正文（后台任务）',
    'rescue_run': '看门狗巡检一次（可唤醒）',
    'claim': '认领任务',
    'stopcheck': '查任务是否已停止',
    'finalize': '结单（校验 + 写回 + 更新队列）',
    'health': '投标文件解析体检',
    'rules_snapshot': '一次取全规则原文与指纹',
    'verify_evidence': '结单前证据强校验',
    'audit_evidence': '证据清单齐备性审计',
    'audit_citations': '出处格式审计（可修正）',
    'autoscore_check': '复核分与规则算术核对',
    'fix_pending': '生成待核原因初稿',
    'gen_points': '生成项目要点',
    'archive': '生成汇总',
    'export': '导出报告',
    'project_check': '项目归档前检查',
    'project_archive': '归档项目',
    'project_reopen': '解档项目',
    'project_reset': '重置项目',
    'ocr_files': '按勾选文件 OCR',
    'ocr_pages': '指定页 OCR',
    'ocr_plan': 'OCR 计划',
    'ocr_prewarm': 'OCR 预热',
    'ocr_search': '扫描页全文检索',
    'page_crop': '页面截图',
    'clean_pages': '清理页图',
    'check_images': '图片解码检查',
    'session_assign': '分配复核会话',
    'queue_stop': '停止任务',
    'queue_wake': '重发唤醒',
    'queue_reset': '重置任务',
    'queue_resume': '恢复任务',
    'submit_stop': '停止提交',
    'report_issue': '上报问题',
    'expert_compare': '专家分比对',
    'expert_extract': '解析评委打分表',
    'expert_import': '导入评委打分并比对',
    'expert_load': '读取评委打分录入',
    'expert_progress': '评委打分解析进度',
    'expert_reset': '重置评委打分',
    'expert_save': '保存评委打分录入',
    'expert_status': '评委打分状态',
    'expert_submit': '提交评委打分解析',
}


def command_list():
    names = sorted(set(RUN_COMMANDS) | set(_SPECIAL_COMMANDS))
    return [{'名称': n, '说明': COMMAND_DESC.get(n, '')} for n in names]


# P2-1（2026-11-27）：POST / DELETE 路由表——路径 → H 上的处理方法名（无参数）。
POST_ROUTES = {
    '/api/tender': '_upload_tender',
    '/api/bid': '_upload_bid',
    '/api/expert': '_upload_expert',
    '/api/project': '_save_project',
    '/api/request': '_submit_request',
    '/api/run': '_run_command',
    '/api/frontlog': '_frontlog',
    '/api/rules': '_post_rules',
}
DELETE_ROUTES = {
    '/api/project': '_delete_project',
    '/api/unit': '_delete_unit',
    '/api/queue': '_delete_queue',
}



def _send_reply(h, r):
    """P2-1（2026-11-27）：业务模块返回 (code, body[, ctype]) → 用 h._send 发送；
    其它返回值（如 _GET_FALLTHROUGH、None）原样返回。写成模块函数，只要求 h 有 _send，
    测试里的简易替身对象也能用。"""
    if isinstance(r, tuple):
        return h._send(*r)
    return r

class H(http.server.BaseHTTPRequestHandler):
    server_version = 'review/0.1'
    # M-8：读写超时，防止声明长度大于实际发送时线程被永久挂起（大文件上传留足余量）
    timeout = 300

    def log_message(self, fmt, *a):
        """HTTP 访问日志（2026-11-25）：写 log\\access_YYYYMMDD.log，与服务日志分开；
        前端轮询（GET queue/busy/units/health/session/health/submit_progress/prewarm）
        成功（2xx/304）时不记，避免刷屏；失败、写操作、/api/run 照常记。"""
        try:
            ip = self.client_address[0] if self.client_address else '-'
        except Exception:
            ip = '-'
        line = '[%s] %s %s\n' % (now(), ip, fmt % a)
        try:
            code = int(a[1]) if len(a) > 1 and str(a[1]).isdigit() else 0
        except Exception:
            code = 0
        path = (self.path or '').split('?')[0]
        if (self.command == 'GET' and path in QUIET_POLL_PATHS
                and (200 <= code < 300 or code == 304)):
            return
        if ACCESS_LOG[0] is not None:
            ACCESS_LOG[0].write(line)
        else:
            sys.stderr.write(line)

    # ---------- 基础输出 ----------
    def _send(self, code, body, ctype='application/json; charset=utf-8'):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, indent=1)
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        # P1-3：限制外联，降低 XSS 后果（本前端是内联脚本，需允许 unsafe-inline）
        self.send_header('Content-Security-Policy',
                         "default-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data: blob:; connect-src 'self'")
        ck = self._auth_cookie_header()
        if ck:
            self.send_header(*ck)
        self.end_headers()
        self.wfile.write(body)

    def _err(self, code, msg):
        # P2-1：错误消息里的绝对路径脱敏为相对占位
        try:
            msg = re.sub(r'[A-Za-z]:\\[^\s\'"]*', '.', str(msg))
        except Exception:
            pass
        return self._send(code, {'ok': False, 'error': msg})


    def _auth_cookie_header(self):
        if getattr(self, '_set_auth_cookie', False) and API_TOKEN:
            return ('Set-Cookie', 'bdr_token=%s; Path=/api/; HttpOnly; SameSite=Strict'
                    % API_TOKEN)
        return None

    def _check_token(self):
        """校验访问口令：/api/* 需要，首页等静态资源免。未配置口令则不校验。"""
        self._set_auth_cookie = False
        if not API_TOKEN:
            return True
        p = urllib.parse.urlparse(self.path).path
        if not p.startswith('/api/'):
            return True
        # M-1：不再接受 URL 查询参数里的口令（会进浏览器历史 / 日志 / Referer）。
        # 只认请求头 X-API-Token，或请求头校验通过后下发的 HttpOnly + SameSite=Strict Cookie
        # （供 <a href="/api/download?..."> 这类无法加请求头的下载链接使用）。
        tk = self.headers.get('X-API-Token') or ''
        from_header = bool(tk)
        if not tk:
            tk = _cookie_token(self.headers.get('Cookie') or '')
        ip = self.client_address[0] if self.client_address else '?'
        exempt = AUTH_EXEMPT_LOOPBACK and _is_loopback(ip)
        if not exempt and auth_blocked(ip):
            return False
        if not tk:
            return False   # 未带口令（首次打开页面）不计入失败次数
        # M-2：常量时间比对，防时序侧信道
        ok = secrets.compare_digest(tk.encode('utf-8'), API_TOKEN.encode('utf-8'))
        if ok:
            auth_ok(ip)
            # 只有「请求头口令校验通过」才下发 Cookie；口令错误绝不下发
            self._set_auth_cookie = from_header
        elif exempt:
            sys.stderr.write('[%s] 口令校验失败 ip=%s（本机，不计入封禁）%s\n'
                             % (now(), ip, self.path.split('?')[0]))
        else:
            k = auth_fail(ip)
            sys.stderr.write('[%s] 口令校验失败 ip=%s 次数=%d %s\n'
                             % (now(), ip, k, self.path.split('?')[0]))
        return ok

    def _body(self):
        # M-8：Content-Length 非数字 / 负数一律拒绝
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except (TypeError, ValueError):
            raise BadRequest('Content-Length 非法')
        if n < 0:
            raise BadRequest('Content-Length 非法')
        # L4：上传体积上限——投标 PDF 一般几十 MB；设 200 MB 防超大文件把内存峰值顶到 ×2
        if n > 200 * 1024 * 1024:
            raise BadRequest('请求体 %.1f MB 超过 200 MB 上限，已拒绝'
                             % (n / 1048576.0))
        return self.rfile.read(n) if n else b''

    # ---------- GET ----------
    def do_GET(self):
        try:
            self._do_GET()
        except BadRequest as e:
            # 客户端错误：400，日志只记一行，不打 Traceback
            sys.stderr.write('[%s] 请求被拒绝（400）：%s %s\n'
                             % (now(), e, self.path.split('?')[0]))
            try:
                self._err(400, str(e))
            except Exception:
                pass
        except Exception:
            traceback.print_exc()
            try:
                # M-6：不向前端回传异常细节，只给可对照日志的错误编号
                self._err(500, '服务端处理 GET %s 时出错（错误编号 %s，详见 %s）'
                          % (self.path.split('?')[0], _err_ref(), today_log_hint()))
            except Exception:
                pass

    def _do_GET(self):
        if not self._check_token():
            return self._err(401, '访问口令缺失或不正确（见服务启动窗口的「口令」）')
        p = urllib.parse.urlparse(self.path).path
        # P2-1 第 1 步（2026-11-25）：GET 查表分发（GET_ROUTES）；分支体原样搬到 _get_* 方法。
        _meth = GET_ROUTES.get(p)
        if _meth:
            _r = getattr(self, _meth)(p)
            if _r is not _GET_FALLTHROUGH:
                return _r
        return self._err(404, 'unknown api: %s' % p)

    def _get_index(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_index。"""
        return _send_reply(self, routes_get.get_index(p))

    def _get_health(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_health。"""
        return _send_reply(self, routes_get.get_health(p))

    def _get_rules(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_rules。"""
        return _send_reply(self, routes_get.get_rules(self.path, p))

    def _get_tenders(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_tenders。"""
        return _send_reply(self, routes_get.get_tenders(self.path, p))

    def _get_bid_files(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_bid_files。"""
        return _send_reply(self, routes_get.get_bid_files(self.path, p))

    def _get_bids(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_bids。"""
        return _send_reply(self, routes_get.get_bids(self.path, p))

    def _get_project(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_project。"""
        return _send_reply(self, routes_get.get_project(p))

    def _get_queue(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_queue。"""
        return _send_reply(self, routes_get.get_queue(self.path, p))

    def _get_busy(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_busy。"""
        return _send_reply(self, routes_get.get_busy(self.path, p))

    def _get_submit_last(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_submit_last。"""
        return _send_reply(self, routes_get.get_submit_last(self.path, p))

    def _get_units(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_units。"""
        return _send_reply(self, routes_get.get_units(self.path, p))

    def _get_prewarm(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_prewarm。"""
        return _send_reply(self, routes_get.get_prewarm(p))

    def _get_issues(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_issues。"""
        return _send_reply(self, routes_get.get_issues(self.path, p))

    def _get_engine(self, p):
        """GET /api/engine（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
        return self._engine_info()
        return _GET_FALLTHROUGH

    def _get_version(self, p):
        """GET /api/version（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
        return self._version_info()
        return _GET_FALLTHROUGH

    def _get_rescue(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_rescue。"""
        return _send_reply(self, routes_get.get_rescue(self.path, p))

    def _get_session_health(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_session_health。"""
        return _send_reply(self, routes_get.get_session_health(self.path, p))

    def _get_doc(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_doc。"""
        return _send_reply(self, routes_get.get_doc(self.path, p))

    def _get_submit_progress(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_submit_progress。"""
        return _send_reply(self, routes_get.get_submit_progress(self.path, p))

    def _get_download(self, p):
        """GET /api/download（P2-1 第 1 步：自 _do_GET 原样抽出）。"""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        pname = (qs.get('project') or [''])[0].strip()
        fn = (qs.get('file') or [''])[0].strip()
        disp = (qs.get('name') or [fn])[0].strip()
        ALLOW = ('复核结果汇总.pdf', '复核结果汇总.docx', '复核结果汇总.md',
                 '项目要点.pdf', '项目要点.docx', '项目要点.md')
        if fn not in ALLOW:
            return self._err(400, '不允许下载该文件：%s' % fn)
        pd = project_dir_for(pname) if pname else None
        if not pd or not os.path.isdir(pd):
            return self._err(404, '项目不存在：%s' % pname)
        fp = os.path.join(pd, fn)
        if not os.path.isfile(fp):
            return self._err(404, '文件不存在：%s（请先点「生成汇总」或「导出」）' % fn)
        try:
            with open(fp, 'rb') as f:
                data = f.read()
        except Exception as e:
            return self._err(500, '读取失败：%r' % e)
        ext = os.path.splitext(fn)[1].lower()
        ctype = {'.pdf': 'application/pdf',
                 '.docx': 'application/vnd.openxmlformats-officedocument.'
                          'wordprocessingml.document',
                 '.md': 'text/markdown; charset=utf-8'}.get(ext, 'application/octet-stream')
        try:
            quoted = urllib.parse.quote(disp, safe='')
        except Exception:
            quoted = 'download' + ext
        # filename= 只能 ASCII（latin-1）；中文名走 RFC 5987 的 filename*
        ascii_name = ''.join(c if 32 <= ord(c) < 127 and c not in '"\\'
                             else '_' for c in fn) or ('download' + ext)
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Content-Disposition',
                         "attachment; filename=\"%s\"; filename*=UTF-8''%s"
                         % (ascii_name, quoted))
        self.send_header('Cache-Control', 'no-store')
        ck = self._auth_cookie_header()
        if ck:
            self.send_header(*ck)
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass
        return None
        return _GET_FALLTHROUGH

    def _get_task_trace(self, p):
        """GET /api/task_trace?id=<任务id>：该任务的执行轨迹 + 失败预算状态（2026-12-01）。"""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        tid = (qs.get('id') or [''])[0].strip()
        if not tid or not task_path(tid):
            return self._err(400, '缺少或非法的 id 参数')
        return self._send(200, {'ok': True, 'id': tid,
                                '轨迹': trace_log.read_trace(tid),
                                '预算状态': trace_log.budget_state(tid),
                                '阈值': {'最大失败次数': trace_log.MAX_FAILS,
                                        '最长处理分钟': trace_log.MAX_MINUTES}})

    def _get_method_doc(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_method_doc。"""
        return _send_reply(self, routes_get.get_method_doc(p))

    def _get_scores(self, p):
        """P2-1 拆分（2026-11-27）：主体在 routes_get.get_scores。"""
        return _send_reply(self, routes_get.get_scores(self.path, p))


    # ---------- POST ----------
    def do_POST(self):
        try:
            self._do_POST()
        except BadRequest as e:
            # 客户端错误：400，日志只记一行，不打 Traceback
            sys.stderr.write('[%s] 请求被拒绝（400）：%s %s\n'
                             % (now(), e, self.path.split('?')[0]))
            try:
                self._err(400, str(e))
            except Exception:
                pass
        except Exception:
            traceback.print_exc()
            try:
                # M-6：不向前端回传异常细节，只给可对照日志的错误编号
                self._err(500, '服务端处理 POST %s 时出错（错误编号 %s，详见 %s）'
                          % (self.path.split('?')[0], _err_ref(), today_log_hint()))
            except Exception:
                pass

    def _do_POST(self):
        if not self._check_token():
            return self._err(401, '访问口令缺失或不正确（见服务启动窗口的「口令」）')
        p = urllib.parse.urlparse(self.path).path
        # P2-1：POST 查表分发（POST_ROUTES）
        _meth = POST_ROUTES.get(p)
        if _meth:
            return getattr(self, _meth)()
        return self._err(404, 'unknown api: %s' % p)

    def _post_rules(self):
        """P2-1 拆分 A：主体在 project_ops.post_rules（读请求体时机不变）。"""
        return self._send(*project_ops.post_rules(self._body))

    def _frontlog(self):
        """接收前端上报的运行/错误日志，追加到 log\\front_YYYYMMDD.log（文本，一行一条）。"""
        raw = self._body()
        try:
            d = json.loads(raw.decode('utf-8'))
        except Exception as e:
            return self._err(400, 'JSON 解析失败：%s' % e)
        if not isinstance(d, dict):
            return self._err(400, '需要 JSON 对象')
        lvl = str(d.get('级别') or 'info')[:20]
        msg = str(d.get('消息') or '')[:2000]
        extra = d.get('上下文')
        kw = {}
        if isinstance(extra, dict):
            kw['上下文'] = extra
        elif extra not in (None, ''):
            kw['上下文'] = str(extra)[:2000]
        front_log_add(lvl, msg, **kw)
        return self._send(200, {'ok': True})

    # ---------- DELETE ----------
    def do_DELETE(self):
        if not self._check_token():
            return self._err(401, '访问口令缺失或不正确（见服务启动窗口的「口令」）')
        p = urllib.parse.urlparse(self.path).path
        # P2-1：DELETE 查表分发（DELETE_ROUTES）
        _meth = DELETE_ROUTES.get(p)
        if _meth:
            return getattr(self, _meth)()
        return self._err(404, 'unknown api: %s' % p)

    def _delete_queue(self):
        """DELETE /api/queue：删除一个队列任务（P2-1：自 do_DELETE 原样抽出）。"""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        tid = (qs.get('id') or [''])[0]
        if not tid:
            return self._err(400, '缺少 id 参数')
        fp = task_path(tid)
        if not fp:
            return self._err(400, '非法任务 id：%s' % tid[:64])
        if not os.path.isfile(fp):
            return self._err(404, '任务不存在：%s' % tid)
        try:
            os.remove(fp)
        except Exception as e:
            return self._err(500, '删除失败：%r' % e)
        return self._send(200, {'ok': True, '已删除': tid})

    # ---------- 删除投标单位 ----------
    def _delete_project(self):
        """P2-1 拆分 A：主体在 project_ops.delete_project。"""
        return self._send(*project_ops.delete_project(self.path))

    def _delete_unit(self):
        """P2-1 拆分 A：主体在 project_ops.delete_unit。"""
        return self._send(*project_ops.delete_unit(self.path))

    # ---------- 项目信息 ----------
    def _save_project(self):
        """P2-1 拆分 A：主体在 project_ops.save_project（读请求体时机不变）。"""
        return self._send(*project_ops.save_project(self._body))

    # ---------- 招标文件上传 ----------
    def _upload_tender(self):
        """P2-1 拆分（2026-11-27）：主体在 upload_ops.upload_tender。"""
        return _send_reply(self, upload_ops.upload_tender(self.path, self._body))

    # ---------- 投标文件保存（只落盘） ----------
    def _upload_bid(self):
        """P2-1 拆分（2026-11-27）：主体在 upload_ops.upload_bid。"""
        return _send_reply(self, upload_ops.upload_bid(self.path, self._body))

    # ---------- 提交复核任务（按单位，提交后唤醒 agent） ----------

    # ---------- 提交后台工作线程（抽取正文 / 导出扫描页 / 预热 OCR） ----------
    def _submit_worker(self, bid, pname, units, rpath, req, rdir):
        total_units = max(1, len(units))
        created, skipped = [], []
        woke, winfo = False, None
        try:
            for ui, unit in enumerate(sorted(units)):
                with SUBMIT_LOCK:
                    _st = SUBMIT_STATE.get(bid) or {}
                    _cancel = bool(_st.get('停止请求'))
                if _cancel:
                    submit_set(bid, 阶段='已停止', 已停止=True)
                    steps_stop = '收到停止请求，中断后续单位'
                    skipped.append(steps_stop)
                    break
                base = 100.0 * ui / total_units
                span = 100.0 / total_units
                submit_set(bid, 当前单位=unit, 阶段='抽取正文')
                _bpaths = units[unit] if isinstance(units[unit], (list, tuple)) \
                    else [units[unit]]
                submit_unit(bid, unit, 阶段='抽取正文', 进度=2,
                            说明='读取 %d 个文件：%s'
                             % (len(_bpaths),
                                '、'.join(os.path.basename(x) for x in _bpaths)))

                def setp(frac, stage, note=''):
                    submit_set(bid, 进度=round(base + span * frac, 1), 阶段=stage)
                    submit_unit(bid, unit, 阶段=stage, 进度=round(frac * 100),
                                说明=note)

                bid_paths = units[unit]
                if not isinstance(bid_paths, (list, tuple)):
                    bid_paths = [bid_paths]
                steps = []
                _vols = []   # [(册名, 文件路径, txt, pdir)]
                for _bp in bid_paths:
                    _vol = os.path.splitext(os.path.basename(_bp))[0]
                    bid_path = _bp
                    txt = bid_path + '.txt'
                    steps.append('—— 册「%s」——' % _vol)
                    if not os.path.isfile(txt):
                        try:
                            with open(bid_path, 'rb') as fh:
                                head = fh.read(8)
                            if head[:4] == b'PK\x03\x04':
                                import docx_text as m
                            elif head[:5] == b'%PDF-':
                                import pdf_text as m
                            else:
                                import doc_text as m
                            r = m.extract(bid_path)
                            body = r.pop('正文', '')
                            _sus = _record_hidden(pname, unit, bid_path, r)
                            if _sus:
                                steps.append('⚠ 隐藏文字已排除，可疑页 %s（见问题反馈）'
                                             % '、'.join('p%d' % x for x in _sus[:10]))
                            with open(txt, 'w', encoding='utf-8') as fh:
                                fh.write(body)
                                fh.flush()
                                os.fsync(fh.fileno())
                            if r.get('表格'):
                                with open(bid_path + '.tables.json', 'w',
                                          encoding='utf-8') as fh:
                                    json.dump(r['表格'], fh, ensure_ascii=False)
                            steps.append('抽取正文 %d 字' % len(body))
                        except Exception as e:
                            traceback.print_exc()
                            steps.append('抽取正文失败：%r' % e)
                    else:
                        steps.append('正文已存在，跳过')
                    setp(0.35, '抽取正文完成')

                    pdir = bid_path + '.pages'
                    # M10：复用需认 .pages.json 索引，否则半套旧图被永久复用
                    if bid_path.lower().endswith('.pdf') and \
                            not (os.path.isdir(pdir)
                                 and os.path.isfile(bid_path + '.pages.json')):
                        try:
                            import pdf_images
                            _t0 = time.time()

                            def _prog(done, total, saved):
                                # 导出期间也刷新「前台忙」心跳：导出与后台预热同抢 CPU，
                                # 用户在等导出进度，优先让导出跑完。
                                try:
                                    import ocr_text as _otp
                                    _otp.mark_foreground()
                                except Exception:
                                    pass
                                # 导出占本单位的 35%→92%
                                frac = 0.35 + 0.57 * (float(done) / max(1, total))
                                el = time.time() - _t0
                                if done <= 1:
                                    submit_set(bid, 页开始时间=time.time(),
                                               页进度={'已处理': done, '总页数': total})
                                else:
                                    submit_set(bid,
                                               页进度={'已处理': done, '总页数': total})
                                st0 = (submit_snapshot(bid) or {}).get('页开始时间')
                                note = '已处理 %d/%d 页，导出 %d 张，用时 %.0f 秒' % (
                                    done, total, saved, el)
                                if st0 and done > 1:
                                    rate = done / max(0.001, time.time() - st0)
                                    note += '（%.1f 页/秒，预计还需 %.0f 秒）' % (
                                        rate, (total - done) / rate)
                                setp(frac, '导出扫描页图片', note)

                            idx = pdf_images.export(bid_path, pdir,
                                                    only_blank_pages=True,
                                                    on_progress=_prog)
                            with open(bid_path + '.pages.json', 'w',
                                      encoding='utf-8') as fh:
                                json.dump(idx, fh, ensure_ascii=False, indent=1)
                            steps.append('导出扫描页 %d 张 / 共 %d 页'
                                         % (idx['图片数'], idx.get('总页数') or 0))
                        except Exception as e:
                            traceback.print_exc()
                            steps.append('导出扫描页失败：%r' % e)
                    elif os.path.isdir(pdir):
                        steps.append('扫描页已存在，跳过')
                    _vols.append((_vol, bid_path,
                                  txt if os.path.isfile(txt) else None,
                                  pdir if os.path.isdir(pdir) else None))
                setp(0.94, '导出完成')

                tid = 'Q' + datetime.datetime.now().strftime('%Y%m%d_%H%M%S%f') \
                      + '_' + str(len(created) + 1)
                task = {'id': tid, '类型': '复核', '项目': pname, '投标人': unit,
                        '投标文件': bid_paths[0],
                        '文件清单': [os.path.basename(x) for x in bid_paths],
                        '册详情': [{'册名': v, '文件': os.path.basename(bp),
                                  '正文': t, '扫描页': p}
                                  for v, bp, t, p in _vols],
                        '投标正文': _vols[0][2],
                        '评分标准': rpath,
                        '扫描页目录': _vols[0][3],
                        '提交时间': now(), '状态': '待处理',
                        '预处理': steps, '说明': req.get('说明') or '',
                        '判分后端': (req.get('判分后端') or os.environ.get('AGENT_BACKEND') or 'dsh').strip().lower(),
                        '结果文件': None, '错误': None}
                project_guard.stamp_task(task, project_dir_for(pname))   # 项目守卫：记项目ID
                atomic_write_json(task_path(tid), task)
                pre_n = 0
                for _v, _bp, _t, _pd in _vols:
                    try:
                        pre_n += start_prewarm(
                            tid + '-' + _v, unit,
                            _t if _t and os.path.isfile(_t) else None,
                            _pd if _pd and os.path.isdir(_pd) else None)
                    except Exception:
                        traceback.print_exc()
                if pre_n:
                    steps.append('后台预热 OCR %d 页' % pre_n)
                created.append({'id': tid, '投标单位': unit,
                                '预处理': steps, '预热页数': pre_n})
                submit_log_add(pname, unit, '已提交',
                               '预处理完成，任务 %s' % tid, tid)
                submit_set(bid, 已完成单位=ui + 1, 进度=round(base + span, 1))
                submit_unit(bid, unit, 阶段='已完成', 进度=100,
                            说明='任务 %s 已创建' % tid)

            if created:
                tids = [c['id'] for c in created]
                try:
                    wait_s = float(os.environ.get('WAKE_WAIT_PREWARM') or 0)
                except Exception:
                    wait_s = 0.0
                waited = wait_prewarm(tids, wait_s) if wait_s > 0 else 0.0
                try:
                    _backend = (req.get('判分后端') or os.environ.get('AGENT_BACKEND') or 'dsh').strip().lower()
                    # ③ 自动建会话（仅 DSH 后端；Hermes 等后端无 DSH 会话概念）
                    auto_info = ''
                    if _backend == 'dsh':
                        import wake as wake_mod
                        if wake_mod.auto_session_enabled():
                            try:
                                sid0, why0, made = wake_mod.ensure_project_session(pname)
                                if sid0 and made:
                                    auto_info = '已新建项目专属会话 %s' % sid0
                                elif sid0:
                                    auto_info = '沿用项目专属会话 %s' % sid0
                                else:
                                    auto_info = '自动建会话失败（%s），回落默认会话' % why0
                            except Exception as e2:
                                auto_info = '自动建会话异常：%r（回落默认会话）' % e2
                    names = '、'.join(x['投标单位'] for x in created)
                    pre_txt = prewarm_summary(tids)
                    if waited:
                        pre_txt = '（已等预热 %.0f 秒）%s' % (waited, pre_txt)
                    woke, winfo, _sid = _dispatch_wake(
                        '【自动唤醒·前端提交】项目「%s」新增复核任务：%s。'
                        '【会话】%s'
                        '【预热】%s'
                        '【册清单】一家可能有多个投标文件（分册）。任务 JSON 的「册详情」'
                        '列出每册的文件/正文/扫描页路径；复核时逐册都看，'
                        '出处必须写「册名+p页码」，如「技术册p45（OCR）」'
                        '（册名＝文件名去扩展名）；只有一册时也要带册名，保持统一。'
                        '【第一步必做】调接口 POST /api/run '
                        '{"任务":"stopcheck","参数":{"id":"<任务id>"}}，'
                        '返回 "已停止": true 就立刻停手，不得做任何工作、不得写复核结果。'
                        '请立即读取 work/queue 下状态为「待处理」的任务并逐项复核，'
                        '结果写入 项目\\%s\\复核报告\\。'
                        % (pname, names, auto_info or '使用默认会话',
                           pre_txt, pname), pname, _backend)
                except Exception as e:
                    traceback.print_exc()
                    winfo = '唤醒调用异常：%r' % e
                try:
                    if _sid:
                        for _c in created:
                            task_patch(_c['id'], hermes_session=_sid)
                except Exception:
                    pass
                submit_set(bid, 已唤醒=woke, 唤醒说明=winfo, 预热等待秒=waited,
                           会话=(auto_info or ''))
        except Exception as e:
            traceback.print_exc()
            submit_set(bid, 失败=repr(e))
            try:
                submit_log_add(pname, '', '失败', repr(e)[:200])
            except Exception:
                pass
        finally:
            for _u in list(units):
                try:
                    submit_inflight_end(pname, _u)
                except Exception:
                    pass
            with SUBMIT_LOCK:
                _st2 = SUBMIT_STATE.get(bid) or {}
                _stopped = bool(_st2.get('已停止'))
            submit_set(bid,
                       完成=True,
                       进度=(_st2.get('进度') or 0) if _stopped else 100,
                       阶段='已停止' if _stopped else '完成',
                       已停止=_stopped,
                       已提交=created, 已完成单位=len(created))

    # ---------- 停止 ----------
    def _queue_stop(self, params):
        """停止复核任务：状态改为「已停止」，不删除任务与结果"""
        tid = (params.get('id') or '').strip()
        pname = (params.get('项目') or '').strip()
        reason = (params.get('原因') or '用户在前端停止').strip()
        if not tid and not pname:
            return self._err(400, '需要 id 或 项目 参数')
        targets = []
        if tid:
            fp = task_path(tid)
            if not fp:
                return self._err(400, '非法任务 id：%s' % tid[:64])
            if not os.path.isfile(fp):
                return self._err(404, '任务不存在：%s' % tid)
            targets = [fp]
        else:
            # 项目守卫（2026-11-27）：按项目停止时，项目必须存在；任务按项目ID匹配
            _pd = project_guard.existing_project_dir(pname)
            if not _pd:
                return self._err(404, '项目不存在：%s（如需停止某个任务，请按任务 id 停止）'
                                 % pname)
            targets = [fp for fp, _t in project_guard.active_tasks(
                pname, project_guard.project_id(_pd, create=False))]
        stopped = []
        for fp in targets:
            try:
                with open(fp, encoding='utf-8') as fh:
                    t = json.load(fh)
            except Exception:
                continue
            if t.get('状态') not in ('待处理', '处理中'):
                continue
            t['状态'] = '已停止'
            t['停止时间'] = now()
            t['停止原因'] = reason
            if atomic_write_json(fp, t):
                stopped.append(t.get('id'))
        # Hermes 后端：kill 当前 Hermes 判分进程，实现「点停止立即停」（单次查询中途不查 stopcheck）
        _killed = False
        with _HERMES_PROC_LOCK:
            _p = _HERMES_CUR_PROC
        if _p is not None and _p.poll() is None:
            try:
                _p.kill()
                _killed = True
            except Exception:
                pass
        return self._send(200, {'ok': True, '已停止': stopped,
                                '数量': len(stopped),
                                '已终止进程': _killed,
                                '说明': '任务状态已置为「已停止」，agent 不会继续处理；'
                                        '任务记录与已产生的复核结果均保留'})

    def _queue_wake(self, params):
        """重发唤醒（U5）：只补一条唤醒消息，不改任务状态。

        场景：任务在「待处理」但上次唤醒失败（会话被删/离线/改过绑定），
        界面上看不出原因，任务就一直躺着。这里给一个"再喊一次"的按钮。
        """
        tid = (params.get('id') or '').strip()
        if not tid:
            return self._err(400, '缺少 id 参数')
        fp = task_path(tid)
        if not fp:
            return self._err(400, '非法任务 id：%s' % tid[:64])
        if not os.path.isfile(fp):
            return self._err(404, '任务不存在：%s' % tid)
        try:
            with open(fp, encoding='utf-8') as fh:
                t = json.load(fh)
        except Exception as e:
            return self._err(500, '读取任务失败：%r' % e)
        st = t.get('状态') or ''
        if st != '待处理':
            return self._err(400, '任务当前状态为「%s」，只有「待处理」需要重发唤醒'
                             '（处理中先点「重置」，已完成要重做请点「重置并重审」）' % st)
        _tries = int(t.get('唤醒次数') or 0)
        if _tries >= WAKE_MAX_TRIES:
            return self._err(429, '这个任务已经唤醒 %d 次仍没人接手，继续重发多半无效。\n'
                                  '建议二选一：\n'
                                  '① 换会话：桌面端新建一个会话，发一句话让它可唤醒，'
                                  '再在本项目点「分配会话」；\n'
                                  '② 点「重置」，让任务回到待处理后再试。'
                             % _tries)
        try:
            woke, winfo, _sid = _dispatch_wake(
                '【重新唤醒】项目「%s」的任务 %s（%s）一直在待处理，'
                '可能上次唤醒没送到。'
                '【第一步必做】调接口 POST /api/run '
                '{"任务":"stopcheck","参数":{"id":"%s"}}，返回 "已停止": true 就停手。'
                '请读取该任务并复核，结果写入 项目\\%s\\复核报告\\。'
                % (t.get('项目') or '', tid, t.get('投标人') or '', tid,
                   t.get('项目') or ''), t.get('项目') or '', t.get('判分后端'),
                t.get('hermes_session'))
        except Exception as e:
            traceback.print_exc()
            return self._err(500, '唤醒调用异常：%r' % e)
        t['重发唤醒时间'] = now()
        t['重发唤醒次数'] = int(t.get('重发唤醒次数') or 0) + 1
        t['唤醒次数'] = int(t.get('唤醒次数') or 0) + 1
        if woke:
            t['唤醒时间'] = now()
        if _sid:
            t['hermes_session'] = _sid
        try:
            with open(fp, 'w', encoding='utf-8') as fh:
                json.dump(t, fh, ensure_ascii=False, indent=1)
        except Exception:
            pass
        return self._send(200, {'ok': True, 'id': tid, '已唤醒': woke,
                                '唤醒说明': winfo, '次数': t['重发唤醒次数']})

    def _queue_reset(self, params):
        """一键重置（G3）：把卡住的「处理中/待处理」任务直接置为「待处理」并重新唤醒。

        用途：agent 崩了/会话被删，任务永远停在「处理中」，而闸门会因此拒绝一切新提交。
        期望是用户点一次就恢复，不必自己"先停止再恢复"两步。
        """
        tid = (params.get('id') or '').strip()
        if not tid:
            return self._err(400, '缺少 id 参数')
        fp = task_path(tid)
        if not fp:
            return self._err(400, '非法任务 id：%s' % tid[:64])
        if not os.path.isfile(fp):
            return self._err(404, '任务不存在：%s' % tid)
        try:
            with open(fp, encoding='utf-8') as fh:
                t = json.load(fh)
        except Exception as e:
            return self._err(500, '读取任务失败：%r' % e)
        st = t.get('状态') or ''
        if st == '待处理':
            return self._err(400, '任务当前就是「待处理」，不需要重置；'
                                  '若一直没人接手，点「重发唤醒」或检查会话是否在线')
        if st in ('已完成',):
            # 已完成要重做：必须显式确认，且先把旧结果归档，避免误覆盖
            if not params.get('确认覆盖'):
                return self._err(400, '任务「%s」已完成。重置它会重新进入复核队列，'
                                      '并把现有结果覆盖。\n确认重做请传 确认覆盖=true'
                                 % tid)
            _archived = []
            try:
                _rd = os.path.join(project_dir_for(t.get('项目') or '') or '',
                                   '复核报告')
                _unit = t.get('投标人') or ''
                _fp = os.path.join(_rd, _unit + '_复核结果.json')
                if os.path.isfile(_fp):
                    _his = os.path.join(_rd, '_历史')
                    os.makedirs(_his, exist_ok=True)
                    _dst = os.path.join(_his, '%s_复核结果_%s.json'
                                        % (_unit, datetime.datetime.now()
                                           .strftime('%Y%m%d_%H%M%S')))
                    shutil.copy2(_fp, _dst)
                    _archived.append(os.path.basename(_dst))
            except Exception:
                traceback.print_exc()
            t['重置前归档'] = _archived
        hist = t.get('状态历史') or []
        hist.append({'状态': st, '时间': now(),
                     '原因': ('人工重置（已完成→重做）' if st == '已完成'
                             else '人工重置（疑似僵死）')})
        t['状态历史'] = hist
        t['状态'] = '待处理'
        t['重置时间'] = now()
        t['重置次数'] = int(t.get('重置次数') or 0) + 1
        t['唤醒次数'] = 0        # 重置后重新计数，允许再重发
        t.pop('开始时间', None)
        t.pop('最后活动', None)
        t.pop('完成时间', None)
        if not atomic_write_json(fp, t):
            return self._err(500, '写回任务失败')

        woke, winfo = False, None
        if params.get('唤醒', True):
            try:
                _fp_txt = ''
                try:
                    _fp = rules_fingerprint(t.get('项目') or '')
                    if _fp:
                        _fp_txt = '；'.join('%s %s' % (k, v.get('mtime') or '')
                                            for k, v in _fp.items())
                except Exception:
                    pass
                woke, winfo, _sid = _dispatch_wake(
                    '【自动唤醒·重置后继续】项目「%s」的任务 %s（%s）已由用户重置为待处理。'
                    '【第一步必做】调接口 POST /api/run '
                    '{"任务":"stopcheck","参数":{"id":"%s"}}，返回 "已停止": true 就停手。'
                    '【口径】当前规则版本：%s。重做前请调 rules_snapshot 重读规则原文，'
                    '不要沿用上次判分的旧口径。'
                    '请从上次中断处继续复核（已 OCR 的页有缓存），完成后写入 '
                    '项目\\%s\\复核报告\\。'
                    % (t.get('项目') or '', tid, t.get('投标人') or '', tid,
                       (_fp_txt or '取不到'), t.get('项目') or ''),
                    t.get('项目') or '', t.get('判分后端'),
                    t.get('hermes_session'))
            except Exception as e:
                traceback.print_exc()
                winfo = '唤醒调用异常：%r' % e
        try:
            _p = {'唤醒次数': int(t.get('唤醒次数') or 0) + (1 if woke else 0)}
            if woke:
                _p['唤醒时间'] = now()
            if _sid:
                _p['hermes_session'] = _sid
            task_patch(tid, **_p)
        except Exception:
            pass
        if st == '已完成' and t.get('重置前归档'):
            winfo = (winfo or '') + '（旧结果已归档到 _历史：%s）' % '、'.join(t['重置前归档'])
        return self._send(200, {'ok': True, 'id': tid, '状态': '待处理',
                                '重置次数': t['重置次数'], '已唤醒': woke,
                                '旧结果已归档': t.get('重置前归档') or [],
                                '唤醒说明': winfo})

    def _queue_resume(self, params):
        """继续任务：把「已停止/已取消/失败」的复核任务恢复为「待处理」，并可唤醒 agent"""
        tid = (params.get('id') or '').strip()
        if not tid:
            return self._err(400, '缺少 id 参数')
        fp = task_path(tid)
        if not fp:
            return self._err(400, '非法任务 id：%s' % tid[:64])
        if not os.path.isfile(fp):
            return self._err(404, '任务不存在：%s' % tid)
        try:
            with open(fp, encoding='utf-8') as fh:
                t = json.load(fh)
        except Exception as e:
            return self._err(500, '读取任务失败：%r' % e)

        st = t.get('状态') or ''
        if st not in ('已停止', '已取消', '失败'):
            return self._err(400, '任务当前状态为「%s」，无需继续（只有已停止/已取消/失败 可以继续）'
                             % st)

        hist = t.get('状态历史') or []
        hist.append({'状态': st, '时间': t.get('停止时间') or t.get('完成时间') or now(),
                     '原因': t.get('停止原因') or ''})
        t['状态历史'] = hist
        t['状态'] = '待处理'
        t['恢复时间'] = now()
        t['恢复次数'] = int(t.get('恢复次数') or 0) + 1
        t.pop('停止时间', None)
        t.pop('停止原因', None)
        t.pop('完成时间', None)
        t.pop('失败原因', None)
        if not atomic_write_json(fp, t):
            return self._err(500, '写回任务失败')

        woke, winfo = False, None
        if params.get('唤醒', True):
            try:
                woke, winfo, _sid = _dispatch_wake(
                    '【自动唤醒·继续任务】项目「%s」的复核任务已由用户恢复：%s（任务 %s）。'
                    '【第一步必做】调接口 POST /api/run '
                    '{"任务":"stopcheck","参数":{"id":"%s"}}，返回 "已停止": true 就停手。'
                    '请从上次中断处继续复核（已 OCR 的页有缓存，不必重跑），'
                    '完成后把结果写入 项目\\%s\\复核报告\\。'
                    % (t.get('项目') or '', t.get('投标人') or '', tid, tid,
                       t.get('项目') or ''), t.get('项目') or '', t.get('判分后端'),
                    t.get('hermes_session'))
            except Exception as e:
                traceback.print_exc()
                winfo = '唤醒调用异常：%r' % e
            try:
                if _sid:
                    task_patch(tid, hermes_session=_sid)
            except Exception:
                pass

        return self._send(200, {'ok': True, 'id': tid, '状态': '待处理',
                                '恢复次数': t['恢复次数'], '已唤醒': woke,
                                '唤醒说明': winfo,
                                '说明': '任务已恢复为「待处理」'
                                        + ('，已唤醒 agent 继续处理' if woke
                                           else '，但唤醒未成功，需在对话里发一句话唤醒')})

    def _submit_stop(self, params):
        """中止正在运行的复核抽取批次"""
        bid = (params.get('批次') or '').strip()
        if not bid:
            return self._err(400, '缺少批次参数')
        with SUBMIT_LOCK:
            st = SUBMIT_STATE.get(bid)
            if not st:
                return self._err(404, '批次不存在或已过期：%s' % bid)
            if st.get('完成'):
                return self._send(200, {'ok': True, '已完成': True,
                                        '说明': '该批次已结束，无需停止'})
            st['停止请求'] = True
            st['停止请求时间'] = now()
        return self._send(200, {'ok': True, '批次': bid,
                                '说明': '已发送停止请求，正在中断当前单位处理'})

    def _submit_request(self):
        raw = self._body()
        try:
            req = json.loads(raw.decode('utf-8')) if raw else {}
        except Exception as e:
            return self._err(400, 'JSON 解析失败：%s' % e)
        pname = (req.get('项目') or '').strip()
        if not pname:
            return self._err(400, '缺少「项目」参数')
        pd = project_dir_for(pname)
        if not pd or not os.path.isdir(pd):
            return self._err(404, '项目「%s」不存在' % pname)
        rules, rpath = load_project_rules(pname)
        if rules is None:
            return self._err(404, '项目「%s」尚未保存评分标准' % pname)

        bdir = os.path.join(pd, '投标文件')
        units = {}
        if os.path.isdir(bdir):
            for d in sorted(os.listdir(bdir)):
                dp = os.path.join(bdir, d)
                if not os.path.isdir(dp) or d.endswith('.pages'):
                    continue
                fs = pick_bid_files(dp)
                if fs:
                    units[d] = fs   # 多文件：整个列表；单文件仍是列表（长度 1）
        want = (req.get('投标单位') or '').strip()
        redo = bool(req.get('重新复核'))
        rdir = os.path.join(pd, '复核报告')
        if want:
            units = {k: v for k, v in units.items() if k == want}
            if not units:
                return self._err(404, '未找到投标单位「%s」的投标文件' % want)
        if not units:
            return self._err(400, '项目「%s」下尚无投标文件，请先上传' % pname)

        # ---- 闸门（2026-11-02）：一次只复核一家 / 同一家不重复 / 不许两家并行 ----
        # M1：闸门检查 + inflight 占位包成临界区，防两次并发 POST 同时通过
        with SUBMIT_GATE_LOCK:
            _code, _msg, _want = submit_gate(pname, units, rdir, want, redo)
            if _code:
                return self._err(_code, _msg)
            want = _want
            units = {want: units[want]}

            os.makedirs(QUEUE, exist_ok=True)
            # 单家提交时无需再算「跳过」（前面已拦掉有结果的单位）
            _skip_pre = []
            _bid = submit_new(pname, list(units))
            for _u in list(units):
                submit_inflight_begin(pname, _u, _bid)   # G2：预处理期间占位
        _thr = threading.Thread(
            target=self._submit_worker,
            args=(_bid, pname, dict(units), rpath, dict(req), rdir),
            daemon=True)
        _thr.start()
        return self._send(200, {
            'ok': True, '异步': True, '批次': _bid, '单位数': len(units),
            '跳过': [{'投标单位': u, '原因': '已有复核结果'} for u in _skip_pre],
            '提示': '已开始抽取投标文件，可在界面查看进度'})

    # ---------- 核对「出处」标注是否与实际来源一致 ----------
    def _audit_citations(self, params):
        """P2-1 第 4 步：主体在 review_cmds.audit_citations(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.audit_citations(params))

    # ---------- 当前 OCR 后端（界面徽标用） ----------
    def _engine_info(self):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.engine_info。"""
        return _send_reply(self, ocr_cmds.engine_info())

    # ---------- 服务端版本 ----------
    def _version_info(self):
        """版本 + 两套构建标识 + 契约号 + 进程信息。

        回答三个问题：
          1) 跑的是哪一版（版本 / 构建）
          2) 磁盘上的服务端代码是否比进程新（服务端需重启？）
          3) 界面需要的接口契约与当前服务端是否匹配
        """
        out = {'ok': True, '服务': '评分复核服务（pipeline/server.py）',
               '端口': self.server.server_address[1] if getattr(self, 'server', None) else None,
               '进程': os.getpid(), 'Python': sys.version.split()[0]}
        out.update(self._service_version())
        # 内存水位（2026-11-02）：0xc0000142 的根因是提交内存见底，
        # 把水位暴露出来，出问题时能直接看出是不是它。
        try:
            import ocr_text as _ot
            ch = _ot.commit_headroom_mb()
            out['提交可用MB'] = ch
            out['本进程提交MB'] = _ot.own_commit_mb()
            if ch is not None and ch < 900:
                out['内存告警'] = ('提交内存只剩 %d MB，新的 python 进程可能无法启动'
                                   '（0xc0000142）。请关闭大程序或重启服务端。' % ch)
        except Exception:
            pass
        boot = globals().get('_BOOT_TS')
        if boot:
            out['进程启动'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(boot))
            out['进程启动时间戳'] = round(boot, 0)
            out['已运行秒'] = round(time.time() - boot, 1)
            # 磁盘上的服务端代码比进程新 → 改了没重启
            m = out.get('服务端修改时刻')
            out['服务端需重启'] = bool(m and boot and m > boot + 1)
            if out['服务端需重启']:
                out['服务端提示'] = ('服务端代码已更新（%s），但进程是 %s 启动的；'
                                     '请运行 stop_server.cmd → start_server.cmd'
                                     % (out.get('服务端构建'),
                                        out.get('进程启动')))
        return self._send(200, out)

    @staticmethod
    def _service_version():
        try:
            import version as _ver
            return _ver.info(HERE)
        except Exception as e:
            return {'版本': None, '构建': None, '错误': repr(e)}

    # ---------- 手动触发 OCR 预热 ----------
    def _ocr_files(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.ocr_files。"""
        return _send_reply(self, ocr_cmds.ocr_files(params))

    def _ocr_prewarm(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.ocr_prewarm。"""
        return _send_reply(self, ocr_cmds.ocr_prewarm(params))

    # ---------- 清理扫描页图片 ----------
    def _clean_pages(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.clean_pages。"""
        return _send_reply(self, ocr_cmds.clean_pages(params))

    # ---------- 生成项目要点骨架 ----------
    def _gen_points(self, params):
        """P2-1 第 4 步：主体在 review_cmds.gen_points(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.gen_points(params))

    # ---------- 归档：生成项目复核汇总 ----------
    def _archive(self, params):
        """P2-1 第 2 步：主体已搬到 archive.archive(params)，此处只负责发送响应。"""
        code, body = archive.archive(params)
        return self._send(code, body)



    # ---------- 专家打分表上传 ----------
    def _upload_expert(self):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.upload_expert。"""
        return _send_reply(self, expert_ops.upload_expert(self.path, self._body))

    # ---------- 项目数据重置 ----------
    def _project_reset(self, params):
        """P2-1 拆分 A：主体在 project_ops.project_reset，此处只负责发送响应。"""
        return self._send(*project_ops.project_reset(params))

    # ---------- 专家打分 ----------
    def _expert_dir(self, pname, create=False):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_dir。"""
        return expert_ops.expert_dir(pname, create)

    def _expert_extract(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_extract。"""
        return _send_reply(self, expert_ops.expert_extract(params))

    def _expert_load(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_load。"""
        return _send_reply(self, expert_ops.expert_load(params))

    def _expert_save(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_save。"""
        return _send_reply(self, expert_ops.expert_save(params))

    def _expert_submit(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_submit。"""
        return _send_reply(self, expert_ops.expert_submit(params))

    def _expert_status(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_status。"""
        return _send_reply(self, expert_ops.expert_status(params))

    def _expert_reset(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_reset。"""
        return _send_reply(self, expert_ops.expert_reset(params))

    def _expert_import(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_import。"""
        return _send_reply(self, expert_ops.expert_import(params))

    def _expert_progress(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_progress。"""
        return _send_reply(self, expert_ops.expert_progress(params))

    def _expert_compare(self, params):
        """P2-1 拆分（2026-11-27）：主体在 expert_ops.expert_compare。"""
        return _send_reply(self, expert_ops.expert_compare(params))

    # ---------- 项目归档 ----------
    def _project_facts(self, pname):
        """P2-1 拆分 A：主体在 project_ops.project_facts（返回数据，不发响应）。"""
        return project_ops.project_facts(pname)

    def _project_check_data(self, pname):
        """P2-1 拆分 A：主体在 project_ops.project_check_data（返回数据，不发响应）。"""
        return project_ops.project_check_data(pname)

    def _project_check(self, params):
        """P2-1 拆分 A：主体在 project_ops.project_check，此处只负责发送响应。"""
        return self._send(*project_ops.project_check(params))

    def _project_archive(self, params):
        """P2-1 拆分 A：主体在 project_ops.project_archive，此处只负责发送响应。"""
        return self._send(*project_ops.project_archive(params))

    def _project_reopen(self, params):
        """P2-1 拆分 A：主体在 project_ops.project_reopen，此处只负责发送响应。"""
        return self._send(*project_ops.project_reopen(params))

    # ---------- 给项目分配专属会话（v1.5.4） ----------
    def _session_assign(self, params):
        """给某个项目创建/指定专属会话，并登记到工作区、置顶。

        场景：历史项目（v1.3.0 之前建的任务）没有会话映射，界面只能显示"未分配"；
        点一次「分配会话」即可为其建一个新会话，之后的唤醒都投给它。
        """
        pname = (params.get('项目') or '').strip()
        if not pname:
            return self._err(400, '缺少「项目」参数')
        pd = project_dir_for(pname)
        if not pd or not os.path.isdir(pd):
            return self._err(404, '项目不存在：%s' % pname)
        # 已归档的项目不再接受分配（归档意味着不再复核）；先解档再加会话
        try:
            with open(os.path.join(pd, '项目信息.json'), encoding='utf-8') as f:
                _st = (json.load(f) or {}).get('状态') or ''
        except Exception:
            _st = ''
        if _st == '已归档':
            return self._err(409, '项目「%s」已归档，请先点「归档」解档，再分配会话。'
                             % pname)
        try:
            import wake as _wake
        except Exception as e:
            return self._err(500, '唤醒模块不可用：%r' % e)
        sid, why, made = _wake.ensure_project_session(pname)
        if not sid:
            return self._err(500, '分配失败：%s' % why)
        # 让 health 立刻反映新状态
        info = session_health(pname)
        return self._send(200, {'ok': True, '项目': pname, '会话': sid,
                                '是否新建': made, '说明': why,
                                '会话状态': info.get('状态'),
                                '上下文占比': info.get('上下文占比')})

    # ---------- 队列状态实时同步（agent 认领任务） ----------
    def _fix_pending(self, params):
        """P2-1 第 4 步：主体在 review_cmds.fix_pending(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.fix_pending(params))

    def _parse_rules(self, params):
        """P2-1 第 4 步：主体在 review_cmds.parse_rules(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.parse_rules(params))

    def _autoscore_check(self, params):
        """P2-1 第 4 步：主体在 review_cmds.autoscore_check(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.autoscore_check(params))

    def _stopcheck(self, params):
        """查任务是否已被停止（替代 agent 侧 `python stopcheck.py`）。

        返回 已停止=True 时，agent 必须立刻停手、不得写复核结果。
        """
        tid = (params.get('id') or params.get('任务id') or '').strip()
        if not tid:
            return self._err(400, '缺少 id 参数')
        fp = task_path(tid)
        if not fp:
            return self._err(400, '非法任务 id：%s' % tid[:64])
        if not os.path.isfile(fp):
            return self._send(200, {'ok': True, 'id': tid, '状态': None,
                                    '已停止': True,
                                    '说明': '任务不存在（可能已被删除），不要继续'})
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception as e:
            return self._err(500, '读取任务失败：%r' % e)
        st = t.get('状态') or ''
        allow = ('待处理', '处理中', '复核未完成')
        stop = st not in allow
        return self._send(200, {
            'ok': True, 'id': tid, '状态': st, '已停止': stop,
            '投标人': t.get('投标人') or '', '项目': t.get('项目') or '',
            '说明': ('可以继续复核' if not stop else
                     '不要继续：任务状态为「%s」' % (st or '未知'))})

    def _ocr_pages(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.ocr_pages。"""
        return _send_reply(self, ocr_cmds.ocr_pages(params))

    def _page_crop(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.page_crop。"""
        return _send_reply(self, ocr_cmds.page_crop(params))

    def _ocr_search(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.ocr_search。"""
        return _send_reply(self, ocr_cmds.ocr_search(params))

    def _report_issue(self, params):
        """复核问题反馈：agent 判分中发现口径/识别/证据/规则问题，分类上报。

        参数：项目、投标单位、类别（口径|识别|证据|规则）、现象（必填）、
              涉及评分项、涉及页、建议。
        落盘 work\\review_issues.json，前端「问题反馈」清单可见。
        """
        pname = (params.get('项目') or '').strip()
        unit = (params.get('投标单位') or '').strip()
        cat = (params.get('类别') or '').strip() or '其他'
        note = (params.get('现象') or '').strip()
        if not note:
            return self._err(400, '缺少「现象」参数')
        issue_add(pname, unit, cat, note,
                  涉及评分项=(params.get('涉及评分项') or '').strip(),
                  涉及页=(params.get('涉及页') or '').strip(),
                  建议=(params.get('建议') or '').strip())
        return self._send(200, {'ok': True, '任务': 'report_issue',
                                '已记录': note[:80]})

    def _verify_evidence(self, params):
        """P2-1 第 4 步：主体在 review_cmds.verify_evidence(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.verify_evidence(params))

    def _rules_snapshot(self, params):
        """P2-1 第 4 步：主体在 review_cmds.rules_snapshot(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.rules_snapshot(params))

    def _check_rules(self, params):
        """P2-1 第 4 步：主体在 review_cmds.check_rules(params)。"""
        return self._send(*review_cmds.check_rules(params))

    def _claim(self, params):
        """把某单位的「待处理」任务标记为「处理中」，并记录开始时间。

        agent 开始复核时调用，前端「任务总览」即可实时反映在跑状态。
        """
        pname = (params.get('项目') or '').strip()
        unit = (params.get('投标单位') or '').strip()
        if not pname:
            return self._err(400, '缺少「项目」参数')
        # 项目守卫（2026-11-27）：任务按项目ID匹配（项目不存在时退回名称）
        _pid = project_guard.project_id_by_name(pname, create=False)
        hit = []
        for fp in glob.glob(os.path.join(QUEUE, '*.json')):
            try:
                with open(fp, encoding='utf-8') as f:
                    t = json.load(f)
            except Exception:
                continue
            if not project_guard.task_belongs(t, pname, _pid):
                continue
            if unit and t.get('投标人') != unit:
                continue
            if t.get('状态') not in ('待处理', '处理中'):
                continue
            t['状态'] = '处理中'
            if not t.get('开始时间'):
                t['开始时间'] = now()
            t['更新时间'] = now()
            with open(fp, 'w', encoding='utf-8') as f:
                json.dump(t, f, ensure_ascii=False, indent=1)
            hit.append({'id': t.get('id'), '投标人': t.get('投标人'),
                        '开始时间': t.get('开始时间')})
        return self._send(200, {'ok': True, '已认领': hit,
                                '数量': len(hit),
                                '提示': ('已标记 %d 个任务为处理中' % len(hit))
                                        if hit else '没有可认领的待处理任务'})

    # ---------- 解析体检（发现静默丢数据） ----------
    def _health(self, params):
        """P2-1 第 4 步：主体在 review_cmds.health(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.health(params))

    # ---------- 证据齐备性校验 / 结单闸门 ----------
    def _audit_evidence(self, params):
        """P2-1 第 4 步：主体在 review_cmds.audit_evidence(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.audit_evidence(params))

    def _finalize(self, params):
        """P2-1 第 2 步：主体已搬到 archive.finalize(params)，此处只负责发送响应。"""
        code, body = archive.finalize(params)
        return self._send(code, body)

    # ---------- 识别计划（定位 → 按分值优先） ----------
    def _ocr_plan(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.ocr_plan。"""
        return _send_reply(self, ocr_cmds.ocr_plan(params))

    # ---------- 扫描页完整性审计 ----------
    def _check_images(self, params):
        """P2-1 拆分（2026-11-27）：主体在 ocr_cmds.check_images。"""
        return _send_reply(self, ocr_cmds.check_images(params))

    # ---------- 汇总导出 ----------
    def _export(self, params):
        pname = (params.get('项目') or '').strip()
        if not pname:
            return self._err(400, '缺少「项目」参数')
        fmt = (params.get('格式') or 'pdf').strip().lower().lstrip('.')
        if fmt not in ('pdf', 'docx', 'md'):
            return self._err(400, '不支持的格式：%s（可选 pdf / docx / md）' % fmt)
        pd = project_dir_for(pname)
        if not pd or not os.path.isdir(pd):
            return self._err(404, '项目「%s」不存在' % pname)
        md_path = os.path.join(pd, '复核结果汇总.md')
        if fmt == 'md':
            if not os.path.isfile(md_path):
                return self._err(400, '尚未生成汇总，请先点「生成汇总」')
            return self._send(200, {'ok': True, '任务': 'export', '项目': pname,
                                    '格式': 'md', '文件': md_path,
                                    '字节': os.path.getsize(md_path)})
        if not os.path.isfile(md_path):
            return self._err(400, '尚未生成汇总，请先点「生成汇总」')
        out = os.path.join(pd, '复核结果汇总.' + fmt)
        try:
            import export_docs
            with open(md_path, encoding='utf-8') as f:
                md = f.read()
            export_docs.convert(md, out, fmt, pname)
        except Exception as e:
            return self._err(500, '导出失败：%r' % e)
        return self._send(200, {'ok': True, '任务': 'export', '项目': pname,
                                '格式': fmt, '文件': out,
                                '字节': os.path.getsize(out)})

    # ---------- 命令分发 ----------
    def _run_command(self):
        raw = self._body()
        try:
            d = json.loads(raw.decode('utf-8')) if raw else {}
        except Exception as e:
            return self._err(400, 'JSON 解析失败：%s' % e)
        task = (d.get('任务') or d.get('task') or '').strip()
        params = d.get('参数') or {}
        # 心跳（v1.8.3）：agent 每次带 id 调接口都算"还活着"，僵死判定据此判断。
        try:
            _tid0 = (params.get('id') or '').strip() if isinstance(params, dict) else ''
            if _tid0:
                task_touch(_tid0)
        except Exception:
            pass
        if not task:
            return self._err(400, '缺少「任务」参数')
        # P2-1 第 1 步（2026-11-25）：普通命令查表分发（RUN_COMMANDS），
        # 特殊命令（list/autoscore/check_rules/rescue_run/read_bid）仍在下方内联。
        _meth = RUN_COMMANDS.get(task)
        if _meth:
            # 轨迹 + 失败预算（2026-12-01）：临时接管 _send/_err 以记一条该任务的执行事件，
            # 不改变任何命令的返回方式（它们各自仍调用 self._send / self._err）。
            _tid1 = (params.get('id') or '').strip() if isinstance(params, dict) else ''
            _orig_send, _orig_err = self._send, self._err
            _outcome = {}

            def _send1(code, body, ctype=None):
                _outcome['code'], _outcome['body'] = code, body
                return (_orig_send(code, body, ctype) if ctype is not None
                        else _orig_send(code, body))

            def _err1(code, msg):
                _outcome['code'], _outcome['body'] = code, {'ok': False, 'error': msg}
                return _orig_err(code, msg)
            self._send, self._err = _send1, _err1
            try:
                result = getattr(self, _meth)(params)
            finally:
                self._send, self._err = _orig_send, _orig_err
            try:
                _body = _outcome.get('body')
                _ok = bool(isinstance(_body, dict) and _body.get('ok'))
                _err2 = '' if _ok else ((isinstance(_body, dict) and _body.get('error')) or '')
                trace_log.record(_tid1, task, trace_log.classify(task, _ok, _err2), _err2)
            except Exception:
                pass
            return result


        if task == 'list':
            # P2-1：由命令表自动生成，新增命令不会再漏列
            return self._send(200, {'ok': True, '任务': command_list()})

        if task == 'autoscore':
            return self._err(400, '「自动打分」已停用，请使用「自检」或「开始解读」')

        if task == 'rescue_run':
            acted = rescue_once(do_wake=bool(params.get('唤醒', True)))
            return self._send(200, {'ok': True, '本次处置': acted,
                                    '自动兜底': '开' if AUTO_RESCUE else '关'})

        if task == 'read_bid':
            pname = (params.get('项目') or '').strip()
            if not pname:
                return self._err(400, '缺少「项目」参数')
            files = project_bid_files(pname)
            if not files:
                return self._err(400, '项目「%s」的投标文件目录下没有文件，'
                                      '请先上传投标文件' % pname)
            bid = params.get('投标文件') or files[0]
            # M6：路径白名单——只允许本项目投标文件目录下的文件，
            # 防止在任意路径旁写 .txt/.pages/解读.json
            _bid = os.path.abspath(str(bid))
            _allowed = [f for f in files if os.path.abspath(f) == _bid]
            if not _allowed:
                _base = os.path.basename(str(bid))
                _allowed = [f for f in files if os.path.basename(f) == _base]
                if len(_allowed) != 1:
                    return self._err(400, '「%s」不是项目「%s」的唯一投标文件'
                                     % (bid, pname))
            bid = _allowed[0]
            tid = task_new()
            threading.Thread(target=_read_bid_job,
                             args=(tid, bid, pname, params.get('OCR上限') or 60),
                             daemon=True).start()
            return self._send(200, {'ok': True, '任务': 'read_bid', 'id': tid,
                                    '投标文件': os.path.basename(bid)})

        return self._err(400, '未知任务：%s（发 {"任务": "list"} 查看全部可用命令）' % task)

    # ---------- 自检 ----------
    def _selfcheck(self, params):
        """P2-1 第 4 步：主体在 review_cmds.selfcheck(params)，此处只负责发送响应。"""
        return self._send(*review_cmds.selfcheck(params))


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True


def _lan_ips():
    """列出本机可用于局域网访问的 IPv4 地址"""
    ips = []
    try:
        import socket as _sk
        host = _sk.gethostname()
        for info in _sk.getaddrinfo(host, None, _sk.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith('127.'):
                ips.append(ip)
        # 兜底：连一个外部地址看出口网卡 IP（不实际发包）
        try:
            s = _sk.socket(_sk.AF_INET, _sk.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
            s.close()
            if ip not in ips and not ip.startswith('127.'):
                ips.append(ip)
        except Exception:
            pass
    except Exception:
        pass
    return ips


# P2-1 第 2 步（2026-11-25）：结项/结单逻辑在 archive.py；把 server 里的依赖名注入过去。
import archive  # noqa: E402
archive.bind(sys.modules[__name__])
# 轨迹 + 失败预算（2026-12-01）：记每次 /api/run 调用、算累计失败/耗时预算。
import trace_log  # noqa: E402
trace_log.bind(sys.modules[__name__])
# P2-1 第 4 步（2026-11-27）：复核核心命令在 review_cmds.py。
import review_cmds  # noqa: E402
review_cmds.bind(sys.modules[__name__])
# P2-1 拆分 A（2026-11-27）：项目操作在 project_ops.py（依赖经 _S 实时读取）。
import project_ops  # noqa: E402
project_ops.bind(sys.modules[__name__])
# 项目守卫（2026-11-27）：项目ID / 目录存在性 / 任务归属的统一入口。
import project_guard  # noqa: E402
project_guard.bind(sys.modules[__name__])
# P2-1 拆分 C–F（2026-11-27）：OCR / 评委打分 / GET 接口体 / 上传 搬出 H（依赖经 _S 实时读取）。
import ocr_cmds  # noqa: E402
ocr_cmds.bind(sys.modules[__name__])
import expert_ops  # noqa: E402
expert_ops.bind(sys.modules[__name__])
import routes_get  # noqa: E402
routes_get.bind(sys.modules[__name__])
import upload_ops  # noqa: E402
upload_ops.bind(sys.modules[__name__])


def main():
    port = 8767
    host = '127.0.0.1'
    log_dir = ''
    for i, a in enumerate(sys.argv):
        if a == '--port' and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])
        if a == '--host' and i + 1 < len(sys.argv):
            host = sys.argv[i + 1].strip()
        if a == '--log-dir' and i + 1 < len(sys.argv):
            log_dir = sys.argv[i + 1].strip()
    if log_dir:
        # 日志按日期分文件：之后所有 print / 访问日志 / Traceback 都写到 log\\server_YYYYMMDD.log
        try:
            _ld = log_dir if os.path.isabs(log_dir) else os.path.join(HERE, log_dir)
            _dl = DailyLog(_ld)
            sys.stdout = sys.stderr = _dl
            ACCESS_LOG[0] = DailyLog(_ld, prefix='access', redirect_fd=False)
        except Exception as e:
            # 日志开不了不影响服务启动：继续写到启动脚本重定向的控制台文件
            print('  注意   按日期写日志失败，改写控制台日志：%r' % (e,))
    try:
        srv = Server((host, port), H)
    except OSError as e:
        print('端口 %d 无法绑定到 %s：%s' % (port, host, e))
        print('换端口：python server.py --port 8770')
        print('仅本机：python server.py            （默认 127.0.0.1）')
        print('局域网：python server.py --host 0.0.0.0')
        return 1
    try:
        _orph = project_guard.orphan_tasks()
        if _orph:
            print('  注意   %d 个未完成任务的项目目录缺失（只提示，未处理；见任务列表「项目目录缺失」）：%s'
                  % (len(_orph), '、'.join('%s/%s' % (o['项目'], o['投标人'] or o['id'])
                                          for o in _orph[:3])))
    except Exception:
        pass
    try:
        _left = submit_inflight_load()
        if _left:
            print('  注意   上次有 %d 个提交未完成（预处理被打断）：%s'
                  % (len(_left), '、'.join(str(x.get('投标单位')) for x in _left)))
    except Exception:
        pass
    # P0-3：访问口令——优先复用上次口令（跨重启不变，前端不用每次重输）
    import secrets as _sec
    global API_TOKEN
    _token_file = os.path.join(WORK, 'api_token.txt')
    API_TOKEN = ''
    if os.path.isfile(_token_file):
        try:
            with open(_token_file, encoding='utf-8') as _f:
                API_TOKEN = _f.read().strip()
        except Exception:
            API_TOKEN = ''
    if not API_TOKEN:
        API_TOKEN = _sec.token_urlsafe(16)
        try:
            os.makedirs(WORK, exist_ok=True)
            with open(_token_file, 'w', encoding='utf-8') as _f:
                _f.write(API_TOKEN)
        except Exception:
            pass
    print('评分复核服务已启动')
    try:
        import version as _ver
        _vi = _ver.info(HERE)
        print('  版本   v%s（构建 %s）' % (_vi['版本'], _vi['构建']))
    except Exception:
        pass
    # 唤醒目标：没有绑定文件时，等于本进程启动时的 DSH_SESSION_ID
    try:
        import wake as _wake
        _sid, _src, _title = _wake.resolve_session()
        print('  唤醒   %s（来源：%s%s）'
              % (_sid or '无', _src, ('，' + _title) if _title else ''))
    except Exception as e:
        print('  唤醒   目标解析失败：%r' % (e,))
    print('  绑定   %s:%d' % (host, port))
    # PR-9：不把口令明文写进日志，只提示位置
    print('  口令   已就绪（跨重启复用；见 work\\api_token.txt）')
    print('  本机   http://127.0.0.1:%d/' % port)
    if host in ('0.0.0.0', ''):
        ips = _lan_ips()
        if ips:
            for ip in ips:
                print('  局域网 http://%s:%d/' % (ip, port))
        else:
            print('  局域网 http://<本机IP>:%d/（未能自动获取 IP）' % port)
        print('  注意   已对局域网开放：凭访问口令使用，口令勿外传，请只在可信网络使用；'
              '连续 %d 次口令错误的 IP 将被临时封禁 %d 秒' % (AUTH_FAIL_MAX, AUTH_FAIL_WINDOW))
    else:
        print('  说明   仅本机可访问；要让局域网其他电脑打开，用 --host 0.0.0.0 启动')
    print('  数据   %s' % RULES)
    if AUTO_RESCUE:
        print('  兜底   已启动看门狗：每 %d 秒巡检一次；唤醒 %d 分钟没人认领就重发（最多 %d 次）'
              % (RESCUE_TICK, WAKE_GRACE_MIN, WAKE_MAX_TRIES))
    try:
        start_rescue()
    except Exception:
        traceback.print_exc()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止')
    return 0


if __name__ == '__main__':
    sys.exit(main())
