# -*- coding: utf-8 -*-
"""project_guard.py —— 项目身份与任务归属的统一入口（2026-11-27）。

背景（隐患）：
  1. project_dir_for() 只按名称拼路径、不判存在；
  2. 队列任务只按「项目名」字符串归属项目；
  3. 改名 / 手工改文件夹后，旧名字上的破坏性操作会误伤同名任务，
     或者对不存在的项目返回「成功」。

本模块提供三样东西：
  · existing_project_dir(name)  —— 只有目录真实存在才返回路径，否则 None；
  · project_id(pd)              —— 读（必要时生成并落盘）项目的固定 ID；
  · task_belongs(t, pname, pid) —— 任务归属判断：两边都有 ID 时**只认 ID**，
                                    否则退回名称比较（兼容迁移前的旧任务）。
另有 orphan_tasks()：扫描「项目目录已不存在」的未完成任务，只用于提示，绝不自动处理。

规则：所有会**删除、取消任务、改状态**的操作，必须先用 existing_project_dir()
取目录，再用 task_belongs() 匹配任务（release_check 里有自动检查）。
"""
import json
import os
import re
import uuid

_S = None            # server 模块，bind() 注入；所有依赖经 _S 实时读取
PID_KEY = '项目ID'


def bind(server_module):
    global _S
    _S = server_module


def existing_project_dir(name):
    """项目目录真实存在才返回路径；名称非法 / 不存在一律 None。"""
    pd = _S.project_dir_for(name or '', create=False)
    if not pd or not os.path.isdir(pd):
        return None
    return pd


def _info_path(pd):
    return os.path.join(pd, '项目信息.json')


def read_info(pd):
    fp = _info_path(pd)
    if not os.path.isfile(fp):
        return {}
    try:
        with open(fp, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def new_project_id():
    return 'P' + uuid.uuid4().hex[:12]


def project_id(pd, create=True):
    """读项目 ID；没有且 create=True 时生成并写回 项目信息.json（原子写、先备份）。"""
    if not pd or not os.path.isdir(pd):
        return None
    info = read_info(pd)
    pid = info.get(PID_KEY)
    if pid or not create:
        return pid or None
    pid = new_project_id()
    info[PID_KEY] = pid
    if not info.get('项目名称'):
        info['项目名称'] = os.path.basename(pd)
    try:
        _S.atomic_write_json(_info_path(pd), info, backup=True)
    except Exception:
        return None
    return pid


def project_id_by_name(name, create=True):
    pd = existing_project_dir(name)
    return project_id(pd, create=create) if pd else None


def task_belongs(t, pname, pid=None):
    """任务是否属于该项目。

    两边都有项目 ID → 只比 ID（改名、同名残留都不会误判）；
    否则 → 比名称（迁移前的旧任务）。
    """
    if not isinstance(t, dict):
        return False
    tid = t.get(PID_KEY)
    if pid and tid:
        return tid == pid
    return (t.get('项目') or '') == (pname or '')


def active_tasks(pname, pid=None, kinds=None):
    """该项目下「待处理 / 处理中」的任务：[(文件路径, 任务 dict)]。"""
    out = []
    q = _S.QUEUE
    if not os.path.isdir(q):
        return out
    for fn in os.listdir(q):
        if not fn.endswith('.json'):
            continue
        fp = os.path.join(q, fn)
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception:
            continue
        if t.get('状态') not in ('待处理', '处理中'):
            continue
        if kinds and t.get('类型') not in kinds:
            continue
        if task_belongs(t, pname, pid):
            out.append((fp, t))
    return out


def orphan_tasks(tasks=None):
    """未完成、但所属项目目录已不存在（或 ID 对不上任何项目）的任务——只提示，不处理。

    返回 [{'id','项目','投标人','状态','原因'}]。
    """
    if tasks is None:
        tasks = []
        q = _S.QUEUE
        for fn in (os.listdir(q) if os.path.isdir(q) else []):
            if fn.endswith('.json'):
                try:
                    with open(os.path.join(q, fn), encoding='utf-8') as f:
                        tasks.append(json.load(f))
                except Exception:
                    continue
    ids = {}
    proj = _S.PROJ
    for d in (os.listdir(proj) if os.path.isdir(proj) else []):
        pd = os.path.join(proj, d)
        if os.path.isdir(pd):
            pid = read_info(pd).get(PID_KEY)
            if pid:
                ids[pid] = d
    out = []
    for t in tasks:
        if not isinstance(t, dict) or t.get('状态') not in ('待处理', '处理中'):
            continue
        name = t.get('项目') or ''
        tpid = t.get(PID_KEY)
        why = None
        if tpid and ids and tpid not in ids:
            why = '项目ID 对应的项目已不存在（可能被删除）'
        elif tpid and tpid in ids and ids[tpid] != name:
            why = '项目已改名为「%s」，任务仍记旧名' % ids[tpid]
        elif not existing_project_dir(name):
            why = '项目目录不存在（可能被手工改名 / 移走）'
        if why:
            out.append({'id': t.get('id'), '项目': name, '投标人': t.get('投标人'),
                        '状态': t.get('状态'), '原因': why})
    return out


def stamp_task(task, pd):
    """新建任务时写入项目 ID（取不到就不写，不阻断）。"""
    try:
        pid = project_id(pd, create=True)
        if pid:
            task[PID_KEY] = pid
    except Exception:
        pass
    return task


# ---------------------------------------------------------------- 迁移
def migrate(dry_run=True):
    """给现有项目补 项目ID、给能对上名字的未完成 / 历史任务补 项目ID。可重复执行。

    返回 {'项目补ID': [...], '任务补ID': n, '对不上的任务': [...]}。dry_run 时不写盘。
    """
    rep = {'项目补ID': [], '任务补ID': 0, '对不上的任务': []}
    name2pid = {}
    proj = _S.PROJ
    for d in sorted(os.listdir(proj) if os.path.isdir(proj) else []):
        pd = os.path.join(proj, d)
        if not os.path.isdir(pd):
            continue
        pid = read_info(pd).get(PID_KEY)
        if not pid:
            rep['项目补ID'].append(d)
            pid = new_project_id() if dry_run else project_id(pd, create=True)
        name2pid[d] = pid
    q = _S.QUEUE
    for fn in sorted(os.listdir(q) if os.path.isdir(q) else []):
        if not fn.endswith('.json'):
            continue
        fp = os.path.join(q, fn)
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception:
            continue
        if t.get(PID_KEY):
            continue
        pid = name2pid.get(t.get('项目') or '')
        if not pid:
            if t.get('状态') in ('待处理', '处理中'):
                rep['对不上的任务'].append({'id': t.get('id'), '项目': t.get('项目')})
            continue
        rep['任务补ID'] += 1
        if not dry_run:
            t[PID_KEY] = pid
            _S.atomic_write_json(fp, t)
    return rep


# ---------------------------------------------------------------- 静态守卫（release_check 用）
DESTRUCTIVE = re.compile(r"\[.状态.\]\s*=\s*'(已取消|已停止)'|shutil\.(rmtree|move)|os\.remove\(")


def lint_sources(paths):
    """查：含破坏性操作的函数里，不得用 project_dir_for 取目录后不判存在、
    也不得用 t.get('项目') ==/!= 直接比名称匹配任务。返回问题列表。"""
    import ast
    probs = []
    for path in paths:
        try:
            src = open(path, encoding='utf-8-sig').read()
        except Exception:
            continue
        lines = src.split('\n')
        for fn in ast.walk(ast.parse(src)):
            if not isinstance(fn, ast.FunctionDef):
                continue
            seg = '\n'.join(lines[fn.lineno - 1:fn.end_lineno])
            if not DESTRUCTIVE.search(seg):
                continue
            if re.search(r"t\.get\('项目'\)\s*(==|!=)", seg):
                probs.append('%s:%s 用项目名直接匹配任务（应改用 project_guard.task_belongs）'
                             % (os.path.basename(path), fn.name))
            if 'project_dir_for(' in seg and 'existing_project_dir' not in seg \
                    and not re.search(r'isdir\(\s*(pd|pdir|d)\s*\)', seg):
                probs.append('%s:%s 用 project_dir_for 取目录后未判存在（应改用 existing_project_dir）'
                             % (os.path.basename(path), fn.name))
    return probs


if __name__ == '__main__':
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    sys.path.insert(0, os.path.join(here, 'vendor'))
    if len(sys.argv) > 1 and sys.argv[1] == 'lint':
        files = [os.path.join(here, f) for f in os.listdir(here) if f.endswith('.py')]
        p = lint_sources(files)
        for x in p:
            print('  ' + x)
        print('项目守卫检查：%s' % ('通过' if not p else '发现 %d 处' % len(p)))
        sys.exit(1 if p else 0)
    if len(sys.argv) > 1 and sys.argv[1] == 'migrate':
        import server
        bind(server)
        dry = '--apply' not in sys.argv
        r = migrate(dry_run=dry)
        print(('【试运行，未写盘】' if dry else '【已写盘】')
              + ' 项目补ID %d 个，任务补ID %d 个，对不上的未完成任务 %d 个'
              % (len(r['项目补ID']), r['任务补ID'], len(r['对不上的任务'])))
        for x in r['项目补ID']:
            print('  项目：' + x)
        for x in r['对不上的任务']:
            print('  ⚠ 任务 %s 记的项目「%s」不存在' % (x['id'], x['项目']))
        if dry:
            print('确认无误后执行：python project_guard.py migrate --apply')
        sys.exit(0)
    print(__doc__)
