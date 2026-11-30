# -*- coding: utf-8 -*-
"""project_ops.py —— 项目操作：保存 / 改名、删除项目与投标单位、体检、归档、解档、重置、保存评分标准。

P2-1 拆分 A（2026-11-27）：自 server.H 原样搬出，去掉对 HTTP 处理对象的依赖：
  `return self._send(code, body)` → `return (code, body)`
  `return self._err(code, msg)`   → `return (code, {'ok': False, 'error': msg})`（与 H._err 等价）
  `self.path` → 参数 `req_path`；`self._body()` → 参数 `read_body()`（调用时机不变）
  `self._project_facts / _project_check_data` → 本模块同名函数
server.H 上保留同名薄包装，接口、命令名、参数与返回结构均不变。

依赖 server.py 的名字一律经 `_S.<名字>` **实时**读取（server 导入完成后调用 bind() 设置 _S），
所以测试里改 server.PROJ / server.QUEUE / server.TRASH 对本模块立即生效（不像按值注入的常量）。
"""
import datetime
import glob
import json
import os
import re
import shutil
import traceback
import urllib.parse

_S = None


def bind(server_module):
    """由 server.py 在模块末尾调用。"""
    global _S
    _S = server_module


def _po_reply(code, body):
    return (code, body)


def _po_reply_err(code, msg):
    return (code, {'ok': False, 'error': msg})


def project_archive(params):
    pname = (params.get('项目') or '').strip()
    allow = bool(params.get('允许未决'))
    note = (params.get('备注') or '').strip()
    if not pname:
        return _po_reply_err(400, '缺少「项目」参数')
    data = project_check_data(pname)
    if data is None:
        return _po_reply_err(404, '项目不存在：%s' % pname)
    if not data['可归档']:
        return _po_reply_err(400, '尚不满足归档条件：' + '；'.join(data['缺口']))
    if data['未决项'] and not allow:
        return _po_reply_err(400, '有未决项：%s。如确认带未决项归档，'
                              '请传「允许未决」为 true'
                        % '、'.join(data['未决项']))

    facts = data['事实']
    pd = facts['目录']
    now_s = _S.now()
    info = facts['信息']
    info['状态'] = '已归档'
    info['归档时间'] = now_s
    info['归档备注'] = note
    info['归档清单'] = '归档清单.json'
    with open(os.path.join(pd, '项目信息.json'), 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=1)

    files = []
    for name in ('复核结果汇总.md', '复核结果汇总.docx', '复核结果汇总.pdf'):
        for cand in (os.path.join(pd, name),
                     os.path.join(pd, '复核报告', name)):
            if os.path.isfile(cand):
                files.append({'文件': name,
                              '路径': cand,
                              '字节': os.path.getsize(cand)})
                break
    for u in facts['单位']:
        p = os.path.join(pd, '复核报告', u['投标单位'] + '_复核结果.json')
        if os.path.isfile(p):
            files.append({'文件': u['投标单位'] + '_复核结果.json',
                          '字节': os.path.getsize(p)})

    archive = {'项目': pname, '项目编号': info.get('项目编号'),
               '归档时间': now_s, '归档备注': note,
               '单位数': data['单位数'], '已复核': data['已复核'],
               '得分': data['得分'], '未决项': data['未决项'],
               '任务': facts['任务'], '交付文件': files}
    ap = os.path.join(pd, '归档清单.json')
    with open(ap, 'w', encoding='utf-8') as f:
        json.dump(archive, f, ensure_ascii=False, indent=1)

    md = ['# 归档清单', '',
          '- 项目：%s' % pname,
          '- 项目编号：%s' % (info.get('项目编号') or '—'),
          '- 归档时间：%s' % now_s,
          '- 单位数：%s，已复核：%s' % (data['单位数'], data['已复核'])]
    if note:
        md.append('- 归档备注：%s' % note)
    _ar_rules, _ar_path = _S.load_project_rules(pname)
    _ar_won = bool(_ar_rules and _ar_rules.get('权重折算'))
    # S13-5：归档校验口径——结果口径版本 != 当前口径 → 列需复查
    _cur_fp = _S.rules_fingerprint(pname)
    _recheck = []
    for _u in facts['单位']:
        _rf = os.path.join(pd, '复核报告', _u['投标单位'] + '_复核结果.json')
        if not os.path.isfile(_rf):
            continue
        try:
            with open(_rf, encoding='utf-8') as f:
                _rd = json.load(f)
        except Exception:
            continue
        _old = _rd.get('口径版本') or {}
        _diff = [k for k in _cur_fp
                 if ((_old.get(k) or {}).get('sha1')
                     != (_cur_fp[k] or {}).get('sha1'))]
        if _diff:
            _recheck.append({'投标单位': _u['投标单位'],
                             '口径差异': '、'.join(_diff)})
    md += ['', '## 各家得分', '', '| 投标单位 | 得分 | 满分 |', '|---|---|---|']
    for s in data['得分']:
        md.append('| %s | %s | %s |' % (s['投标单位'], s['得分'], s['满分']))
    if _ar_won:
        _ar_g = [g for g in (_ar_rules.get('分组') or [])
                 if g.get('参与折算') is not False and g.get('权重')]
        md += ['', '> 计分口径：上表为**客观项原始分**；计入总分时需折算——'
               + '；'.join('%s × %s%%' % (g.get('名称') or '', g.get('权重'))
                           for g in _ar_g)
               + '。主观方案分与价格分不在本系统复核范围。']
    if data['未决项']:
        md += ['', '## 未决项（已确认带未决归档）', '']
        for k, v in data['未决项'].items():
            md.append('- %s：项 %s' % (k, '、'.join(str(x) for x in v)))
    if _recheck:
        md += ['', '## 口径需复查（结果按旧口径判的）', '',
               '| 投标单位 | 口径差异 |', '|---|---|']
        for r in _recheck:
            md.append('| %s | %s |' % (r['投标单位'], r['口径差异']))
    md += ['', '## 交付文件', '', '| 文件 | 字节 |', '|---|---|']
    for f2 in files:
        md.append('| %s | %s |' % (f2['文件'], f2['字节']))
    with open(os.path.join(pd, '归档清单.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(md) + '\n')
    # S13-5：把口径需复查写进归档清单.json
    if _recheck:
        archive['口径需复查'] = _recheck
        try:
            with open(ap, 'w', encoding='utf-8') as f:
                json.dump(archive, f, ensure_ascii=False, indent=1)
        except Exception:
            traceback.print_exc()

    # 项目结项 = 会话轮换的硬边界：把该项目专属会话标记失效，
    # 下次该项目再复核会回落到默认会话（界面上会提示"项目已结项"）。
    retired = None
    auto_sess = False
    try:
        import wake as _wake
        retired = _wake.retire_project(pname)
        auto_sess = _wake.auto_session_enabled()
    except Exception:
        pass

    # 给界面一句能直接显示的话：说清「有没有专属会话」「下次复核落到哪」，
    # 不要再说成"用新会话"——自动建会话关着时，实际是回落默认会话。
    if retired:
        sess_note = ('专属会话已退出映射，下次复核会新建专属会话'
                     if auto_sess else '专属会话已退出映射，下次复核回落默认会话')
    else:
        sess_note = ('本项目原无专属会话，下次复核会新建专属会话'
                     if auto_sess else '本项目没有专属会话，复核一直用默认会话')

    return _po_reply(200, {'ok': True, '项目': pname, '状态': '已归档',
                            '归档时间': now_s, '清单': ap,
                            '单位数': data['单位数'],
                            '文件数': len(files),
                            '会话已结项': retired or '',
                            '会话说明': sess_note,
                            '自动建会话': auto_sess})


def project_reset(params):
    """按项目重置数据：先备份，再删除；须提交项目名确认"""
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _po_reply_err(400, '缺少「项目」参数')
    # 项目守卫（2026-11-27）：目录必须真实存在，否则 404、不动任何任务
    pd = _S.project_guard.existing_project_dir(pname)
    if not pd:
        return _po_reply_err(404, '项目不存在：%s' % pname)
    _pid = _S.project_guard.project_id(pd, create=False)
    conf = (params.get('确认') or '').strip()
    if conf != pname:
        return _po_reply_err(400, '确认名称与项目名不一致，已取消')

    ALL = ['评分标准', '投标文件', '复核报告', '评委打分', '队列任务']
    scope = params.get('范围') or ALL
    scope = [x for x in scope if x in ALL]
    if not scope:
        return _po_reply_err(400, '未选择任何重置范围')

    # 名称 → 路径
    targets = {
        '评分标准': [os.path.join(pd, '评分标准.json'),
                 os.path.join(pd, '评分标准_校验.json'),
                 os.path.join(pd, '评分标准_解读.json')],
        '投标文件': [os.path.join(pd, '投标文件')],
        '复核报告': [os.path.join(pd, '复核报告')] +
                glob.glob(os.path.join(pd, '复核结果汇总.*')) +
                [os.path.join(pd, '项目要点.md'),
                 os.path.join(pd, '项目要点.md.bak')],
        '评委打分': [os.path.join(pd, '评委打分')],
    }
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    bk = os.path.join(pd, '_重置备份_' + ts)

    # ① 先备份
    backed = []
    try:
        for name in scope:
            for p in targets.get(name) or []:
                if not os.path.exists(p):
                    continue
                os.makedirs(bk, exist_ok=True)
                dst = os.path.join(bk, os.path.basename(p))
                if os.path.isdir(p):
                    shutil.copytree(p, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(p, dst)
                if name not in backed:
                    backed.append(name)
    except Exception as e:
        traceback.print_exc()
        return _po_reply_err(500, '备份失败，未执行删除：%r' % e)

    # ② 再删除
    removed, rm_cnt = {}, {}
    for name in scope:
        for p in targets.get(name) or []:
            if not os.path.exists(p):
                continue
            try:
                if os.path.isdir(p):
                    n = sum(len(f) for _, _, f in os.walk(p))
                    shutil.rmtree(p, ignore_errors=True)
                    rm_cnt[name] = rm_cnt.get(name, 0) + n
                else:
                    os.remove(p)
                    rm_cnt[name] = rm_cnt.get(name, 0) + 1
            except Exception as e:
                traceback.print_exc()
                removed[name] = '删除失败 %r' % e
    for k, v in rm_cnt.items():
        removed.setdefault(k, '%d 个文件' % v)

    # ③ 队列任务
    cancelled = []
    if '队列任务' in scope:
        for qf, t in _S.project_guard.active_tasks(pname, _pid):
            t['状态'] = '已取消'
            t['完成时间'] = _S.now()
            with open(qf, 'w', encoding='utf-8') as fh:
                json.dump(t, fh, ensure_ascii=False, indent=1)
            cancelled.append(t.get('id'))
        removed['队列任务'] = '取消 %d 个未完成任务' % len(cancelled)

    # ④ 项目状态回到进行中
    state_note = None
    ip = os.path.join(pd, '项目信息.json')
    if os.path.isfile(ip):
        try:
            with open(ip, encoding='utf-8') as fh:
                pj = json.load(fh) or {}
            if pj.get('状态') in ('已归档', '归档中'):
                pj['状态'] = '进行中'
                for k in ('归档时间', '归档备注', '归档清单'):
                    pj.pop(k, None)
                _S.backup_once(ip)
                with open(ip, 'w', encoding='utf-8') as fh:
                    json.dump(pj, fh, ensure_ascii=False, indent=1)
                state_note = '项目状态已由「已归档」恢复为「进行中」'
        except Exception:
            traceback.print_exc()

    return _po_reply(200, {
        'ok': True, '项目': pname, '范围': scope,
        '已删除': removed, '已取消任务': cancelled,
        '备份目录': bk if backed else None,
        '状态说明': state_note,
        '提示': '原数据已备份到「_重置备份_%s」，如误删可从该目录取回' % ts})


def project_check_data(pname):
    """返回体检结果 dict（不发送响应），供 check 与 archive 复用"""
    facts = project_facts(pname)
    if facts is None:
        return None
    units = facts['单位']
    done = [u for u in units if u['已复核']]
    pending = [u['投标单位'] for u in units if not u['已复核']]
    open_tasks = [t for t in facts['任务']
                  if t['状态'] in ('待处理', '处理中')]
    bad = [u['投标单位'] for u in units if u.get('数据异常')]

    blocked = {}
    bad_sum = []
    try:
        import evidence_spec as es
        spec = es.load_spec(facts['目录'])
        for u in done:
            rf = os.path.join(facts['目录'], '复核报告',
                              u['投标单位'] + '_复核结果.json')
            try:
                with open(rf, encoding='utf-8') as f:
                    d2 = json.load(f)
            except Exception:
                continue
            # M8：归档前复算数字自洽，拦住被手工改过（小计/满分对不上）的结果
            _bs = _S.total_consistency_errors(d2)
            if _bs:
                bad_sum.append(u['投标单位'] + '（' + '；'.join(_bs) + '）')
            if spec:
                try:
                    chk = es.check_result(d2, spec)
                    if not chk['通过']:
                        blocked[u['投标单位']] = chk['阻断']
                except Exception:
                    pass
    except Exception:
        pass

    gaps = []
    if not units:
        gaps.append('项目下没有投标单位')
    if pending:
        gaps.append('未复核 %d 家：%s'
                    % (len(pending), '、'.join(pending[:3])))
    if open_tasks:
        gaps.append('有 %d 个任务未完成（待处理/处理中）' % len(open_tasks))
    if blocked:
        gaps.append('齐备性校验未通过 %d 家：%s'
                    % (len(blocked), '、'.join(list(blocked)[:3])))
    if bad_sum:
        gaps.append('数字不自洽 %d 家：%s'
                    % (len(bad_sum), '、'.join(bad_sum[:3])))
    if not facts['汇总']:
        gaps.append('尚未生成复核结果汇总')
    else:
        # S2（v1.7.9）：汇总必须比所有结果文件都新，否则是"过期汇总"
        _pdir = facts.get('目录') or ''
        _rdir = os.path.join(_pdir, '复核报告')
        _sum_fp = os.path.join(_pdir, '复核结果汇总.md')
        try:
            _sum_t = os.path.getmtime(_sum_fp)
        except Exception:
            _sum_t = None
        if _sum_t:
            _changed = []
            for _fn in (sorted(os.listdir(_rdir)) if os.path.isdir(_rdir) else []):
                if not _fn.endswith('_复核结果.json'):
                    continue
                try:
                    if os.path.getmtime(os.path.join(_rdir, _fn)) > _sum_t + 1:
                        _changed.append(_fn.replace('_复核结果.json', ''))
                except Exception:
                    pass
            if _changed:
                gaps.append('汇总已过期：%d 家结果在汇总之后改过（%s），'
                            '请重新生成汇总'
                            % (len(_changed), '、'.join(_changed[:3])))
    if bad:
        gaps.append('结果文件异常 %d 家：%s' % (len(bad), '、'.join(bad[:3])))

    undecided = {u['投标单位']: u['未决项'] for u in done if u['未决项']}
    return {
        '项目': pname, '状态': facts['信息'].get('状态') or '进行中',
        '可归档': not gaps, '缺口': gaps,
        '单位数': len(units), '已复核': len(done),
        '未决项': undecided,
        '任务数': len(facts['任务']), '未完成任务': len(open_tasks),
        '汇总字节': (facts['汇总'] or {}).get('字节'),
        '得分': [{'投标单位': u['投标单位'], '得分': u['得分'],
                  '满分': u['满分']} for u in done],
        '事实': facts,
    }


def project_check(params):
    pname = (params.get('项目') or '').strip()
    if not pname:
        return _po_reply_err(400, '缺少「项目」参数')
    data = project_check_data(pname)
    if data is None:
        return _po_reply_err(404, '项目不存在：%s' % pname)
    data.pop('事实', None)
    data['ok'] = True
    data['说明'] = ('「可归档」为真时才能归档；未决项不阻断，'
                    '但归档时须显式传「允许未决」')
    return _po_reply(200, data)


def delete_unit(req_path):
    """删除某投标单位：投标文件目录、复核结果、未处理任务。

    只删本项目下的东西；bidder 会做去路径分隔符处理，杜绝越界。
    """
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    pname = (qs.get('project') or [''])[0].strip()
    bidder = (qs.get('bidder') or [''])[0].strip()
    if not pname:
        return _po_reply_err(400, '缺少 project 参数')
    if not bidder:
        return _po_reply_err(400, '缺少 bidder 参数')
    if re.search(r'[\\/:*?"<>|]', bidder) or bidder in ('.', '..'):
        return _po_reply_err(400, '投标单位名称非法：%s' % bidder)
    pd = _S.project_guard.existing_project_dir(pname)
    if not pd:
        return _po_reply_err(404, '项目不存在：%s' % pname)
    _pid = _S.project_guard.project_id(pd, create=False)

    bdir = os.path.join(pd, '投标文件')
    up = os.path.join(bdir, bidder)
    # 越界校验：真实路径必须仍在 投标文件 目录下
    if os.path.commonpath([os.path.abspath(up), os.path.abspath(bdir)]) \
            != os.path.abspath(bdir):
        return _po_reply_err(400, '目标路径越界，拒绝删除')

    done, missing = [], []
    if os.path.isdir(up):
        try:
            shutil.rmtree(up)
            done.append('投标文件目录')
        except Exception as e:
            return _po_reply_err(500, '删除投标文件目录失败：%r' % e)
    else:
        missing.append('投标文件目录')

    rf = os.path.join(pd, '复核报告', bidder + '_复核结果.json')
    if os.path.isfile(rf):
        try:
            os.remove(rf)
            done.append('复核结果')
        except Exception as e:
            return _po_reply_err(500, '删除复核结果失败：%r' % e)
    else:
        missing.append('复核结果')

    killed = []
    for fp in glob.glob(os.path.join(_S.QUEUE, '*.json')):
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception:
            continue
        if _S.project_guard.task_belongs(t, pname, _pid) and t.get('投标人') == bidder:
            try:
                os.remove(fp)
                killed.append(t.get('id') or os.path.basename(fp))
            except Exception:
                pass
    if killed:
        done.append('任务 %d 个' % len(killed))

    if not done:
        return _po_reply_err(404, '未找到「%s」的投标文件或复核结果' % bidder)
    return _po_reply(200, {'ok': True, '项目': pname, '投标单位': bidder,
                            '已删除': done, '未找到': missing,
                            '已删任务': killed})


def save_project(read_body):
    raw = read_body()
    try:
        d = json.loads(raw.decode('utf-8')) if raw else {}
    except Exception as e:
        return _po_reply_err(400, 'JSON 解析失败：%s' % e)
    _e = _S.check_name((d.get('项目名称') or '').strip(), '项目名称')
    if _e:
        return _po_reply_err(400, _e)
    name = _S.safe_name(d.get('项目名称') or '', '')
    no = (d.get('项目编号') or '').strip()
    if not name:
        return _po_reply_err(400, '项目名称不能为空')
    old_name = (d.get('旧名称') or '').strip()
    pdir = os.path.join(_S.PROJ, name)

    # 改名迁移：旧名称 != 新名称时，把整个旧目录重命名过来，评分标准等数据不丢
    if old_name and old_name != name:
        old_dir = os.path.join(_S.PROJ, _S.safe_name(old_name, ''))
        # 项目守卫（2026-11-27）：有未完成任务时禁止改名——任务记的是旧名，
        # agent 结单 / 停止 / 重置都会对不上（第三层）
        _od = _S.project_guard.existing_project_dir(old_name)
        if _od:
            _busy = _S.project_guard.active_tasks(
                old_name, _S.project_guard.project_id(_od, create=False))
            if _busy:
                return _po_reply_err(409, '项目「%s」还有 %d 个未完成的任务（%s），不能改名；'
                                     '请等复核完成或先停止任务后再改名。'
                                     % (old_name, len(_busy), '、'.join(
                                         str(t.get('投标人') or t.get('id')) for _, t in _busy[:3])))
        if os.path.isdir(old_dir) and os.path.isdir(pdir):
            return _po_reply_err(409, '项目「%s」已存在，无法把「%s」改名成它'
                             % (name, old_name))
        if os.path.isdir(old_dir):
            try:
                os.rename(old_dir, pdir)
            except Exception as e:
                return _po_reply_err(500, '改名失败：%r' % e)
            # 同步唤醒映射（项目→会话、已结项记录）里的旧名称 key
            try:
                import wake as _wk
                _wk.rename_project(old_name, name)
            except Exception:
                traceback.print_exc()

    subs = ['投标文件', '招标文件', '评委打分', '复核报告']
    created = []
    try:
        os.makedirs(pdir, exist_ok=True)
        for s in subs:
            sp = os.path.join(pdir, s)
            if not os.path.isdir(sp):
                os.makedirs(sp, exist_ok=True)
                created.append(s)
    except Exception as e:
        return _po_reply_err(500, '建目录失败：%r' % e)
    fp = os.path.join(pdir, '项目信息.json')
    old = {}
    if os.path.isfile(fp):
        try:
            with open(fp, encoding='utf-8') as f:
                old = json.load(f) or {}
        except Exception:
            old = {}
        _S.backup_once(fp)
    info = {'项目名称': name, '项目编号': no, '目录': pdir,
            '子目录': subs,
            '创建时间': old.get('创建时间') or _S.now(),
            '状态': old.get('状态') or '进行中',
            # 项目守卫（2026-11-27）：固定项目ID，改名不变；任务按它归属项目
            _S.project_guard.PID_KEY: (old.get(_S.project_guard.PID_KEY)
                                       or _S.project_guard.new_project_id())}
    with open(fp, 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    return _po_reply(200, {'ok': True, '项目名称': name, '项目编号': no,
                            '目录': pdir, '子目录': subs,
                            '本次新建': created, '文件': fp})


def project_facts(pname):
    """收集归档所需的项目事实"""
    pd = _S.project_guard.existing_project_dir(pname)
    if not pd:
        return None
    _pid = _S.project_guard.project_id(pd, create=False)
    rdir = os.path.join(pd, '复核报告')
    bdir = os.path.join(pd, '投标文件')
    units = []
    if os.path.isdir(bdir):
        for d in sorted(os.listdir(bdir)):
            dp = os.path.join(bdir, d)
            if not os.path.isdir(dp) or d.endswith('.pages'):
                continue
            fs = [x for x in os.listdir(dp)
                  if not x.endswith(('.txt', '.json'))
                  and os.path.isfile(os.path.join(dp, x))]
            if not fs:
                continue
            rec = {'投标单位': d, '已复核': False, '得分': None,
                   '满分': None, '未决项': []}
            rf = os.path.join(rdir, d + '_复核结果.json')
            if os.path.isfile(rf):
                try:
                    with open(rf, encoding='utf-8') as f:
                        d2 = json.load(f)
                    rec['已复核'] = True
                    rec['得分'] = d2.get('小计')
                    rec['满分'] = d2.get('满分')
                    rec['未决项'] = d2.get('未决项') or []
                    rec['复核时间'] = d2.get('复核时间')
                except Exception:
                    rec['数据异常'] = True
            units.append(rec)
    tasks = []
    for fp in glob.glob(os.path.join(_S.QUEUE, '*.json')):
        try:
            with open(fp, encoding='utf-8') as f:
                t = json.load(f)
        except Exception:
            continue
        if not _S.project_guard.task_belongs(t, pname, _pid):
            continue
        tasks.append({'id': t.get('id'), '投标人': t.get('投标人'),
                      '状态': t.get('状态'), '提交时间': t.get('提交时间'),
                      '完成时间': t.get('完成时间')})
    summary = None
    for cand in (os.path.join(pd, '复核结果汇总.md'),
                 os.path.join(rdir, '复核结果汇总.md')):
        if os.path.isfile(cand):
            summary = {'文件': cand, '字节': os.path.getsize(cand)}
            break
    info = {}
    ip = os.path.join(pd, '项目信息.json')
    if os.path.isfile(ip):
        try:
            with open(ip, encoding='utf-8') as f:
                info = json.load(f)
        except Exception:
            info = {}
    return {'目录': pd, '单位': units, '任务': tasks,
            '汇总': summary, '信息': info}


def delete_project(req_path):
    """删除项目：整体移入回收站（不直接销毁），并取消未完成任务"""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(req_path).query)
    name = (qs.get('name') or [''])[0].strip()
    confirm = (qs.get('confirm') or [''])[0].strip()
    if not name:
        return _po_reply_err(400, '缺少 name 参数')
    # 项目守卫（2026-11-27）：目录必须真实存在；任务按项目ID匹配（旧任务退回名称）
    pd = _S.project_guard.existing_project_dir(name)
    if not pd:
        return _po_reply_err(404, '项目不存在：%s' % name)
    if confirm != name:
        return _po_reply_err(400, '确认名称与项目名不一致，已取消')
    _pid = _S.project_guard.project_id(pd, create=False)

    # 取消该项目未完成的队列任务
    cancelled = []
    for qf, t in _S.project_guard.active_tasks(name, _pid):
        t['状态'] = '已取消'
        t['完成时间'] = _S.now()
        with open(qf, 'w', encoding='utf-8') as fh:
            json.dump(t, fh, ensure_ascii=False, indent=1)
        cancelled.append(t.get('id'))

    # 整体移入回收站
    os.makedirs(_S.TRASH, exist_ok=True)
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    safe = re.sub(r'[\\/:*?"<>|]', '_', name)
    dst = os.path.join(_S.TRASH, '%s_%s' % (safe, ts))
    try:
        shutil.move(pd, dst)
    except Exception as e:
        traceback.print_exc()
        return _po_reply_err(500, '移入回收站失败（项目未删除）：%r' % e)

    n_files = 0
    try:
        n_files = sum(len(f) for _, _, f in os.walk(dst))
    except Exception:
        pass
    return _po_reply(200, {
        'ok': True, '项目': name, '已移入回收站': dst,
        '文件数': n_files, '已取消任务': cancelled,
        '提示': '项目已移入回收站，不会出现在下拉列表；'
                '如需恢复，把该目录移回 项目\\ 即可'})


def project_reopen(params):
    pname = (params.get('项目') or '').strip()
    why = (params.get('原因') or '').strip()
    pd = _S.project_guard.existing_project_dir(pname)
    if not pd:
        return _po_reply_err(404, '项目不存在：%s' % pname)
    fp = os.path.join(pd, '项目信息.json')
    info = {}
    if os.path.isfile(fp):
        try:
            with open(fp, encoding='utf-8') as f:
                info = json.load(f)
        except Exception:
            info = {}
    info['状态'] = '进行中'
    info['解档时间'] = _S.now()
    info['解档原因'] = why
    with open(fp, 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    # 解档后取消"项目已结项"标记，否则唤醒会一直回落默认会话
    try:
        import wake as _wake
        _wake.set_project_session(pname, '')
    except Exception:
        pass
    return _po_reply(200, {'ok': True, '项目': pname, '状态': '进行中',
                            '解档原因': why})


def post_rules(read_body):
    """POST /api/rules：保存评分标准（P2-1：自 _do_POST 原样抽出）。"""
    raw = read_body()
    try:
        d = json.loads(raw.decode('utf-8'))
    except Exception as e:
        return _po_reply_err(400, 'JSON 解析失败：%s' % e)
    if not isinstance(d, dict) or not isinstance(d.get('分组'), list):
        return _po_reply_err(400, '数据结构不符：需要含「分组」数组的对象')
    saved = _S.save_rules(d)
    n = sum(len(g.get('项') or []) for g in saved['分组'])
    pname = ((d.get('项目') or {}).get('名称') or '').strip()
    pf = None
    if pname:
        _nerr = _S.check_name(pname, '项目名称')
        if _nerr:
            return _po_reply_err(400, _nerr)
        pd = _S.project_dir_for(pname, create=True)
        if pd:
            pf = os.path.join(pd, '评分标准.json')
            try:
                _S.atomic_write_json(pf, saved, backup=True)
            except Exception:
                traceback.print_exc()
    return _po_reply(200, {'ok': True, '保存时间': saved['更新时间'],
                            '分组数': len(saved['分组']),
                            '评分项数': n, '路径': _S._rel(_S.RULES),
                            '项目': pname, '项目文件': _S._rel(pf) if pf else None})
