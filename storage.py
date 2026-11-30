# -*- coding: utf-8 -*-
"""storage.py —— 存储层：原子写 + 备份 + 日志/反馈落盘，便于单测。

从 server.py 拆出（P2-1 第三步）：backup_once / atomic_write_json /
rescue_log_add / front_log_add / issue_add / issue_list，以及它们依赖的路径常量。
"""
import datetime
import json
import os
import shutil
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(HERE, 'work')
TMP_DIR = os.path.join(WORK, 'tmp')   # 临时文件统一放这里，不散落在 work 根目录
# 2026-11-25 改名：这是看门狗的运行状态（重发次数统计、/api/rescue 读取），不是日志
RESCUE_LOG = os.path.join(WORK, 'rescue_state.json')
_OLD_RESCUE = os.path.join(WORK, 'rescue_log.json')
if not os.path.exists(RESCUE_LOG) and os.path.isfile(_OLD_RESCUE):
    try:
        os.replace(_OLD_RESCUE, RESCUE_LOG)   # 首次启动自动迁移旧文件，历史不丢
    except Exception:
        pass
# 2026-11-25：前端日志改为文本，按天写 log\\front_YYYYMMDD.log（一行一条，保留 30 天）
LOG_DIR = os.path.join(HERE, 'log')
FRONT_LOG = os.path.join(WORK, 'front_log.json')   # 旧 JSON（只读归档，不再写入）
FRONT_KEEP_DAYS = int(os.environ.get('LOG_KEEP_DAYS') or 30)
# agent 复核中发现的问题反馈（最多 500 条）；2026-11-25 由「复核问题反馈.json」改为英文名
ISSUE_LOG = os.path.join(WORK, 'review_issues.json')
_OLD_ISSUE = os.path.join(WORK, '复核问题反馈.json')
if not os.path.exists(ISSUE_LOG) and os.path.isfile(_OLD_ISSUE):
    try:
        os.replace(_OLD_ISSUE, ISSUE_LOG)   # 首次启动自动迁移旧文件，历史不丢
    except Exception:
        pass
OCR_STATS = os.path.join(WORK, 'ocr_stats.json')   # 最近一次预热的吞吐落盘


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def backup_once(path):
    """保存前备份一份 .bak（只保留最近一次）"""
    try:
        if os.path.isfile(path):
            b = path + '.bak'
            if os.path.isfile(b):
                os.remove(b)
            shutil.copy2(path, b)
    except Exception:
        traceback.print_exc()


def atomic_write_json(path, obj, backup=False):
    """M3（2026-11-12）：原子写 JSON——tmp + os.replace，失败不留半截、不截断旧件。

    backup=True 时先调用 backup_once 备份 .bak（用于复核结果这类关键文件）。
    返回是否成功。
    """
    tmp = path + '.tmp.' + str(os.getpid())
    try:
        if backup and os.path.isfile(path):
            backup_once(path)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except Exception:
        traceback.print_exc()
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def rescue_log_add(kind, tid, msg, **kw):
    """记一条兜底日志（最多留 300 条）。"""
    try:
        items = []
        if os.path.isfile(RESCUE_LOG):
            try:
                with open(RESCUE_LOG, encoding='utf-8') as f:
                    items = json.load(f) or []
            except Exception:
                items = []
        entry = {'时间': now(), '类型': kind, '任务': tid, '说明': msg}
        entry.update(kw)
        items.append(entry)
        items = items[-300:]
        os.makedirs(WORK, exist_ok=True)
        with open(RESCUE_LOG, 'w', encoding='utf-8') as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
    except Exception:
        traceback.print_exc()


def _front_purge():
    if FRONT_KEEP_DAYS <= 0:
        return
    cutoff = (datetime.datetime.now()
              - datetime.timedelta(days=FRONT_KEEP_DAYS)).strftime('%Y%m%d')
    try:
        for nm in os.listdir(LOG_DIR):
            if (nm.startswith('front_') and nm.endswith('.log')
                    and nm[6:14].isdigit() and nm[6:14] < cutoff):
                try:
                    os.remove(os.path.join(LOG_DIR, nm))
                except Exception:
                    pass
    except Exception:
        pass


_FRONT_DAY = [None]


def front_log_add(level, msg, **kw):
    """记一条前端上报日志，追加到 log\\front_YYYYMMDD.log（一行一条）。

    格式：[时间] [级别] 消息  | 上下文={...}
    换行等控制字符替换为空格，保证一条记录只占一行。"""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        day = datetime.datetime.now().strftime('%Y%m%d')
        if _FRONT_DAY[0] != day:
            _FRONT_DAY[0] = day
            _front_purge()

        def _one(s):
            return ' '.join(str(s).split())

        line = '[%s] [%s] %s' % (now(), _one(level)[:20] or 'info', _one(msg))
        if kw:
            try:
                extra = json.dumps(kw, ensure_ascii=False, separators=(',', ':'))
            except Exception:
                extra = repr(kw)
            line += '  | ' + _one(extra)[:2000]
        with open(os.path.join(LOG_DIR, 'front_%s.log' % day), 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        traceback.print_exc()


def issue_add(pname, unit, category, note, **kw):
    """记一条复核问题反馈（最多留 500 条），落盘 work\\review_issues.json。"""
    try:
        items = []
        if os.path.isfile(ISSUE_LOG):
            try:
                with open(ISSUE_LOG, encoding='utf-8') as f:
                    items = json.load(f) or []
            except Exception:
                items = []
        entry = {'时间': now(), '项目': pname, '投标单位': unit,
                 '类别': category, '现象': note}
        entry.update(kw)
        items.append(entry)
        items = items[-500:]
        os.makedirs(WORK, exist_ok=True)
        with open(ISSUE_LOG, 'w', encoding='utf-8') as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
    except Exception:
        traceback.print_exc()


def issue_list(pname=''):
    """读复核问题反馈（可按项目过滤），最新的在前。"""
    items = []
    if os.path.isfile(ISSUE_LOG):
        try:
            with open(ISSUE_LOG, encoding='utf-8') as f:
                items = json.load(f) or []
        except Exception:
            items = []
    if pname:
        items = [x for x in items if (x.get('项目') or '') == pname]
    items.reverse()
    return items
