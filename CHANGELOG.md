# 变更记录

> 记录系统每一次功能性改动：改了什么、为什么改、动了哪些文件。
> 新记录写在最前（时间倒序）。
> 相关文档：`复核方法.md`（方法层）、`通用口径.md`（跨项目判断）、各项目的 `项目要点.md`。

## v1.13.0 · 2026-11-27　P2-1 拆分主体完成 + 项目守卫 + 日志分文件 + 安全加固

发布说明见 `版本记录\v1.13.0.md`。本版要点：拆出 8 个业务模块（`archive`/`project_ops`/`review_cmds`/`ocr_cmds`/`expert_ops`/`routes_get`/`upload_ops`/`project_guard`），`server.py` 7149→约 3505 行；新增项目守卫、日志按日期分文件、访问口令跨重启复用；修掉未决项显示、归档 TypeError、改名丢评分标准、导出口令、agent 调接口 401 等一批缺陷。

## 2026-11-27 · P2-1 拆分 C–F：OCR / 评委打分 / GET 接口体 / 上传 搬出 H——已验证（15:07）

- **新增 4 个模块**（做法同 project_ops：原样搬出，依赖经 `_S.<名字>` 实时读取，H 留 3 行薄包装）：
  - `ocr_cmds.py`（9 个）：ocr_pages、ocr_files、page_crop、engine_info、ocr_search、clean_pages、ocr_prewarm、ocr_plan、check_images；
  - `expert_ops.py`（11 个）：upload_expert、expert_reset / submit / import / status / load / extract / save / compare / progress、expert_dir；
  - `routes_get.py`（19 个 GET 接口体）：除 `/api/download`（直接写流式响应头，留在 H）、`/api/engine`、`/api/version`（一行转发）外全部搬出；
  - `upload_ops.py`（2 个）：upload_tender、upload_bid。
- 新增模块级 `_send_reply(h, r)`：业务函数返回 `(code, body[, ctype])` 时用 `h._send` 发送，其余（`_GET_FALLTHROUGH` 等）原样返回；`_send` 支持第三个参数（首页 text/html）。
- **自动化搬迁校验**（每个函数）：无裸 `self`、`self.*` 只有 _send/_err/path/_body/同组互调/H 静态方法；所有返回值均为 `self._send/_err`、同组调用或哨兵；无 global；保留名无遮蔽；按同样替换后 AST 与原方法逐一一致；模块内无未定义名；四张路由表全部指向存在的方法；按源码字符串检查的旧验收脚本、`getsource` 引用均不受影响；`project_guard lint` 0 处。
- **规模**：`server.py` 4936 → 3505 行；H 类 2845 → **1396 行**（目标 < 1000，剩 B 组队列 / 提交约 670 行 + 框架）。
- **顺带修 1 个原有缺陷（测试发现）**：`expert_dir(create=True)` 经 `project_dir_for(create=True)` 会**凭空建出项目目录**——上传评委打分表 / 读取录入 / 保存录入时项目名写错，就多出一个幽灵项目（随后出现在项目下拉里）。改为 `project_guard.existing_project_dir`，不存在返回 404，只在已有项目下建「评委打分」子目录。
- 顺修：`download_ov.py` 文档字符串无效转义告警（加 r 前缀）；全部 .py 现无 SyntaxWarning。
- 顺修：`expert_scores.py` 5 处 `io.open(...)` 未关闭文件句柄（测试 ResourceWarning 暴露；Windows 下会短暂锁文件、写入可能未及时落盘），改为 `_read_json` / `_write_text`（with 语句）。
- **新增 `tests\test_split_cdef.py`（26 项）**：接线 6（四模块绑定、路由全解析、_send_reply、无遮蔽、不 import server、H < 1500 行）、OCR 3（22 个参数 / 不存在分支、engine_info、包装）、评委打分 7（不存在 404、不建幽灵项目、expert_dir、录入保存→读取→比对往返、无打分表、上传校验、重置清录入）、GET 7（health / 首页 ctype、评分标准不借用别项目、队列过滤与非法 id、文档白名单、单位不存在、其余接口结构、经 H 分发）、上传 3（招标 / 投标校验、按单位落盘且返回相对路径）。unittest 155 → **181**。
- sha256 前 16 位：server `3d9441a354f7c2da`、ocr_cmds `c42f366fdebfe937`、expert_ops `5f2c116056652f75`、routes_get `ec3610dd3869a190`、upload_ops `23fa55773249ccf8`。
- 验收（15:07）：release_check ALL PASSED——项目守卫 lint 0 处、快照一致、unittest **181 项 OK**（首轮 1 项为测试替身缺 `_engine_info`）、run_verify_all 通过 52 / 失败 0。**服务待重启生效**。
- 回滚：`copy /y _patch_backup\20261127_splitCDEF\server.py server.py`，删除 4 个新模块与 `tests\test_split_cdef.py`，`download_ov.py` 同目录取回。

## 2026-11-27 · 项目守卫：杜绝「不存在 / 改名的项目上做破坏性操作误伤任务」——已验证、已迁移

**隐患**：`project_dir_for()` 只拼路径不判存在；队列任务只按项目名归属。项目文件夹被手工改名 / 旧页面 / 脚本带旧名时，删除 / 重置 / 重置评委打分会取消同名的进行中任务，甚至返回「成功」。

- **第一层 统一入口**：新增 `project_guard.py`——`existing_project_dir()`（目录真实存在才返回）、`active_tasks()`、`task_belongs()`。改用它的破坏性操作：删除项目、删除单位、重置项目、重置评委打分（`_expert_reset`，今天新发现的同类入口）、按项目停止（`_queue_stop`）、解档、生成项目要点（`gen_points` 会写/删文件）；读路径：`project_facts`、`claim`、`finalize`。不存在一律 404、不动任何任务；按任务 id 停止不受影响（处理孤儿任务的出口）。
- **第二层 项目ID**：`项目信息.json` 增加固定 `项目ID`（`P`+12 位，改名不变）；新建复核 / 评委打分解析任务时写入；`task_belongs` 两边都有 ID 时**只认 ID**，否则退回名称（兼容旧任务）。迁移：`python project_guard.py migrate`（试运行）→ `--apply`（写盘，原子写 + 备份，可重复执行）。
- **第三层 可见**：前端改名时项目有未完成任务 → 409 拒绝；`queue_list` 给项目目录缺失的未完成任务标 `项目目录缺失`（前端红字「⚠ 项目目录缺失」+ 处理说明）；看门狗每个孤儿任务只记一次日志、不重发唤醒、不处理；启动横幅提示孤儿数。
- **静态守卫**：`project_guard.py lint` 检查「含取消/停止/删除的函数里不得用项目名直接匹配任务、不得用 project_dir_for 取目录后不判存在」，已加入 `ops\release_check.cmd` 第 0 步；当前代码 0 处。
- **测试**：新增 `tests\test_project_guard.py`（14 项）：用户举例场景（手工改名后对旧名字做 6 种破坏性操作 → 全 404、3 类任务原样）、孤儿任务仍可按 id 停止、ID 生成与改名不变、ID 优先匹配、删后重建同名项目不误伤旧任务、finalize 只完成本项目ID 的任务、新任务带 ID、迁移试运行不写盘 / 写盘 / 重复执行无变化、有未完成任务禁止改名（完成后可改）、孤儿只标注不处理且只记一次、lint 当前干净且能抓到坏写法。unittest 141 → **155**。
- **文档**：运维手册新增「项目改名红线」与常见问题；`目录说明.md`、`操作教程.md` 补红线。
- sha256 前 16 位：server `9b6958e270812044`、project_guard `a6a41e0520de3d5b`、project_ops `24bcc089c9bf5a9b`、archive `bfccf9929fe5278c`、review_cmds `bd2545f10c15c381`。
- 验收：release_check ALL PASSED（155 项 unittest；首轮 1 项为测试断言顺序问题）。迁移 14:50 已执行：8 个项目补 项目ID（唯一，均有 .bak），19 个任务补 ID 且与所属项目一致；22 个已删除项目的历史任务不补；当前无未完成任务、无孤儿。
- 备份：`_patch_backup\20261127_guard\`（server / project_ops / archive / review_cmds / main.html / release_check 及 6 份文档）。

## 2026-11-27 · P2-1 拆分 A：project_ops.py（项目操作）——已验证

- **新增 `project_ops.py`（710 行，10 个函数）**：自 `server.H` 原样搬出——`save_project`（保存/改名）、`delete_project`（移入回收站 + 取消任务）、`delete_unit`、`project_facts`、`project_check_data`、`project_check`、`project_archive`、`project_reopen`、`project_reset`、`post_rules`（保存评分标准）。H 上保留同名薄包装，接口与返回不变。
- **与前两次不同的做法**：依赖 server 的 15 个名字一律改写为 `_S.<名字>` 实时读取（`bind()` 只保存 server 模块引用），不再按值注入——避免 review_cmds 那次「常量 HERE 被拷贝、测试改不到」的问题；测试改 `server.PROJ/QUEUE/TRASH/RULES` 即对本模块生效。`self.path` → 参数 `req_path`，`self._body()` → 参数 `read_body()`（读请求体时机不变），H 内部互调（`_project_facts`/`_project_check_data`）→ 本模块同名函数。
- **搬迁校验**：10 个函数体与「对原方法做同样替换后」的 AST 逐一一致；无 global/nonlocal；保留名（`_S`、`_po_reply*`、`req_path`、`read_body`）无局部遮蔽；模块内无未定义名；四张路由表全部指向存在的方法。按源码字符串检查的旧验收脚本不受影响；`_verify_s234.py` 经 H 方法接口调用 `_project_check_data`，签名未变。
- **规模**：`server.py` 5521 → 4902 行；H 类 3469 → 2847 行。
- **新增 `tests\test_project_ops.py`（28 项，临时目录 + wake 桩，不改真实会话映射）**：接线 3、保存/改名 5（建目录、坏 JSON/空名/指令词、改名数据随迁并同步唤醒映射、重名 409、创建时间保留）、删除 6（移入回收站只取消本项目未完成任务、确认名不符、删单位只删本单位、路径穿越 6 种拒绝、不存在 404）、体检/归档/解档 9（缺口、数字不自洽、汇总过期、可归档、条件不满足拒绝、未决项需显式允许、归档写清单并结项会话、解档恢复并解除结项）、重置 3（确认、先备份再删且只删所选范围、队列范围只取消本项目 + 已归档恢复进行中）、保存评分标准 2。unittest 112 → **140**。
- **首轮 release_check 发现 2 个原有缺陷（搬迁前就存在，测试首次覆盖）并修复**：`project_dir_for` 只拼路径不判存在——①删除不存在的项目：先把同名未完成任务改「已取消」，再 `shutil.move` 失败返回 500；②重置不存在的项目：返回 200「重置成功」，范围含队列时同样会取消同名任务。两处改为先判目录存在，不存在返回 404、不动任何任务。另 1 项为测试自身问题（`bind()` 本就要设置 `_S`，遮蔽检查应排除它）。新增 1 项回归（不存在的项目不取消任务）。
- sha256 前 16 位：server `32dc7ab27517ddd1`（project_ops 修复后已变，以文件为准）、project_ops `7d9a2ff7bff732bb`。
- 回滚：`copy /y _patch_backup\20261127_splitA\server.py server.py`，删除 `project_ops.py`、`tests\test_project_ops.py`。

## 2026-11-27 · 删除 work\ 下 21 个临时脚本

- `work\_render\` 6 个（11-04 西洲北路：生成复核结果、加密 PDF 渲染/OCR、证据清单）、`work\tmp\` 15 个（11-23 地理所 / 城市更新院 / 湾区规划院：生成结果 JSON、查数字、截图、修时间/合同等）。均为复核 agent 当时写的一次性脚本，程序、启动脚本、前端均无引用，服务运行不加载。
- 删除前打包备份：`_patch_backup\20261127_work_scripts\work_py_deleted.zip`（21 个，已校验）。
- `work\` 下运行数据与这些脚本当时的输出（`_render\` 6 个、`tmp\` 26 个 json/txt/png）未动；`work\` 下已无 `.py`。

## 2026-11-27 · P2-1 拆分第 4 步核心：review_cmds.py + 小尾巴——已验证（11:20）

- **新增 `review_cmds.py`（1152 行，11 个函数）**：把复核判断的核心命令从 `server.H` 原样搬出，不再依赖 HTTP 处理对象——`autoscore_check`、`audit_citations`、`fix_pending`、`verify_evidence`、`audit_evidence`、`gen_points`、`selfcheck`、`parse_rules`、`health`、`rules_snapshot`，以及原先内联在 `_run_command` 里 110 行的 `check_rules`。`self._send`/`self._err` 改为返回 `(code, body)`；H 上保留 3 行薄包装；依赖 server 的 22 个名字由 `review_cmds.bind()` 注入（同 archive.py）。辅助函数取名 `_rc_reply`/`_rc_reply_err`，已检查无局部变量遮蔽（吸取第 2 步 `_resp` 教训）。
- **搬迁校验**：10 个方法体与原 H 方法 AST 逐一一致（仅 `self._send/_err` → 辅助函数、docstring 缩进）；`check_rules` 与原内联分支一致（仅 `'任务': task` → `'任务': 'check_rules'`，在该分支内二者恒等）。
- **小尾巴**：
  - `list` 命令改为由命令表自动生成（`command_list()` + `COMMAND_DESC`）：原先写死 5 条，实际 48 条，agent 用 `list` 查命令会漏掉 43 条。
  - 未知任务提示改为「发 {"任务": "list"} 查看全部可用命令」（原提示只列 6 个命令）。
  - POST / DELETE 改为查表（`POST_ROUTES` 8 条、`DELETE_ROUTES` 3 条）；`/api/rules` 保存、`/api/queue` 删除分支原样抽为 `_post_rules`、`_delete_queue`（AST 一致）。
- **规模**：`server.py` 6514 → 5521 行；H 类 4543 → 3469 行；`_run_command` 180 → 64 行（只剩 list / autoscore / rescue_run / read_bid 4 个特殊命令）。
- **快照基线**：`RUN list`、`RUN no_such_task` 两条按上面的有意改动更新；其余 48 条不变。
- **新增 `tests\test_review_cmds.py`（24 项，临时目录）**：接线 4（注入对象一致、无遮蔽、四张路由表全部指向存在的方法、11 个包装都把模块结果交给 _send）、list 2、规则 5（rules_snapshot / parse_rules / check_rules / gen_points）、待核原因 5（干跑不写、写入后能过 S3 校验、已有人工说明不覆盖、单位精确匹配）、证据 5（verify_evidence 页码缺失并写回、audit_citations 识别标注错误）、核对 3（autoscore_check 结构与超分检出、selfcheck / health 参数）。unittest 88 → **112**。
- 已核对：旧验收脚本中按源码字符串检查的项、`getsource` 引用均不受影响；`ui/main.html`、`复核方法.md`、`_review_call.py` 不依赖旧 list 输出与旧报错文字。
- sha256 前 16 位：server `5e5deec8b1b02722`、review_cmds `deea097a851b359f`。
- 验收（本机 11:20，`ops\release_check.cmd` 首次实跑）：快照一致、unittest **112 项 OK**、run_verify_all 通过 52 / 失败 0 → ALL PASSED。首轮 1 项失败为测试自身问题：`HERE` 是常量，bind 时按值拷入 review_cmds，测试只改了 `server.HERE`，读到了真实《通用口径.md》（只读，未改动）；已改为两边同时替换。其余 21 个注入名为函数/模块，不受影响。**服务尚未重启**。
- 回滚：`copy /y _patch_backup\20261127_split4\server.py server.py`，删除 `review_cmds.py`、`tests\test_review_cmds.py`，把 `_patch_backup\20261127_split4\api_snapshot.json` 拷回 `tests\snapshots\`。

## 2026-11-27 · 生产端到端验收通过 + 补 3 处漏导入

- **端到端验收（用户，11-27）**：拆分第 1+2 步后重启服务（构建 2026-11-25 17:26），全流程跑通无问题：上传投标文件（`/api/bid` 200）→ 提交复核（`/api/request` 200，OCR 预热 156 页 331 秒 / 68 页 9 秒）→ agent 认领 / 查停止 / 结单 → 生成汇总；当天 `log\server_20261127.log` 无 Traceback。补丁后「补充验收」（上传 / 提交复核）与拆分第 2 步（archive / finalize）真实链路均确认。
- **修 3 处漏导入**（静态检查发现，原有缺陷，非拆分引入）：
  - `server.py` 未 `import io`：`_expert_status` 兜底判断、`_expert_reset` 取消相关队列任务时 NameError 被 except 吞掉——重置专家打分不会取消任务、无提示。
  - `server.py` 未从 prewarm 导入 `_PREWARM_DEFAULT_CAP`：`ocr_prewarm` 不传「上限」时 500。
  - `ocr_text.py` 未 `import traceback`：手写补识出错时 except 分支再抛 NameError。
- 全部根目录 `.py` 未定义名检查为空（`archive.py` 的 8 个名字由 `bind()` 运行时注入，属设计）。sha256 前 16 位：server `78d56ef993fe3043`、ocr_text `c635f728a16042d7`。
- 重启前验证（10:50）：快照一致、unittest 88 OK、run_verify_all 通过 52 / 失败 0。**待下次重启生效**。
- 新增 `ops\release_check.cmd`（一键：快照 → unittest → 验收脚本 → 基线比对，末行 ALL PASSED）、`ops\check_verify_baseline.py`（读最新报告，通过 <52 或失败 >0 退出 1）、`上线与运维手册.md`（上线检查 / 启停 / 冒烟 / 日常检查 / 备份回滚 / 安全边界 / 常见问题）。
- 备份：`_patch_backup\20261127_imports\`。
- 快照工具：`内容`/`字节` 字段（`/api/method_doc` 返回《复核方法.md》全文）改为只比结构，基线同步屏蔽。原因：11-25 17:36 编辑《复核方法.md》（问题反馈文件名更新 + 临时文件写 `work\tmp\` 约定），晚于快照基线 17:05，导致 2 处误报；属文档变更，非代码回归。

## 2026-11-25 · P2-1 拆分第 2 步（archive.py）——已验证（17:34）

- 新增 `archive.py`（704 行）：`H._archive`（499 行）、`H._finalize`（164 行）原样搬为 `archive(params)` / `finalize(params)`；12 处 `self._send(...)`/`self._err(...)` 改为返回 `(code, body)`（_err 等价 `(code, {'ok': False, 'error': msg})`）。H 上保留 4 行薄包装。依赖 server 的 8 个名字由 `archive.bind(sys.modules[__name__])` 注入（server 以 __main__ 启动，不能 import server）。
- 自查：搬出函数无残留 self；未定义名检查为空；8 个依赖在 server 中均存在；无被 global 重绑的名字。`server.py` 7163 → 6513 行，H 类 4543 行。sha256 前 16 位：server `28a799bcd1c8fcbd`、archive `272d195ea3912f69`。
- 首轮验证发现**真 bug**：辅助函数名 `_resp` 被 `_archive` 原有局部变量 `_resp`（汇总返回 dict）遮蔽，「生成汇总」TypeError（5 个验收脚本失败）。已改名 `_archive_reply` / `_archive_reply_err`（替换数核对 3+9），并补"模块名不被局部变量遮蔽"检查；`_verify_batch3.py` G4 源码检查改为同时读 archive.py。
- 新增 `tests\test_archive.py`（17 项，临时目录）：接线 4、archive 6（含正常生成汇总、未复核单位、权重折算）、finalize 7（参数、G1 精确匹配、不自洽不改队列、待核原因、正常结单只改本单位队列 + 口径指纹写回、折算写回、全满分告警）。
- 验收（本机 17:33–17:34）：快照与基线一致（200×35/400×12/404×3）；unittest **88 项 OK**；run_verify_all 通过 52 / 失败 0 / 缺数据 13 / 跳过 28。**服务尚未重启**，端到端待真实复核确认。
- 回滚：仅第 2 步 → `copy /y _patch_backup\20261125_split2\server.py server.py` 并删除 `archive.py`；第 1+2 步 → `_patch_backup\20261125_split1\server.py`。
- 第 3 步评估：`_submit_worker` 不用 self，`submit_gate`/`_read_bid_job`/`rescue_*` 已是模块级、已可测；搬 `submit.py` 涉及共享状态与锁，可测性收益小，建议验证后再定。

## 2026-11-25 · P2-1 拆分第 1 步后半（GET 查表）——第 1 步完成

- `server.py` 新增模块级 `GET_ROUTES`（23 个路径 → 22 个 `_get_*` 方法）与哨兵 `_GET_FALLTHROUGH`；`_do_GET` 483 → 11 行（鉴权 → 解析路径 → 查表 → 404）。各分支体**原样**搬为 `_get_xxx(self, p)`，搬迁前后 AST 逐一比对 22 个方法体完全一致；原分支"未 return 落空"时返回哨兵、继续走到 404，与原 if 链等价。sha256 前 16 位 `4417a492e8d2c174`。
- `tests\snapshot_api.py`：易变字段补「时刻」「MB」（`/api/version` 的服务端/界面修改时刻、提交可用MB、本进程提交MB），基线同步屏蔽 4 处，其余不变。
- 验收脚本适配：`_verify_multifile.py` 删除原本从未执行的占位调用 `server.H._get_bid_files(h)`（方法新出现后误触发 TypeError）；`_verify_batch4.py` 路由检查改查 `GET_ROUTES`。
- 验收（本机）：快照与基线一致；unittest 71 项 OK；run_verify_all 通过 52 / 失败 0 / 缺数据 13 / 跳过 28。**服务尚未重启**。
- 第 1 步合计：`_run_command` 303→180、`_do_GET` 483→11 行；H 类分发逻辑全部查表（`/api/run` 余 5 个特殊命令内联）。
- 备份：`_patch_backup\20261125_split1b\`。

## 2026-11-25 · P2-1 拆分第 0 步 + 第 1 步前半（/api/run 查表）

- **第 0 步**：新增 `tests\snapshot_api.py` 接口快照（沙箱 + 样例项目，进程内驱动 `server.H`，不占端口、不碰真实数据、不唤醒）：27 个 GET + 23 个 `/api/run` 只读命令，屏蔽时间/耗时/构建号/sha1/路径等易变字段。基线 `tests\snapshots\api_snapshot.json`（200×35、400×12、404×3），连跑两次一致。
- **第 1 步前半**：`server.py` 新增模块级 `RUN_COMMANDS`（43 个普通命令 → H 方法名），`_run_command` 先查表再分发，303 → 180 行；`list`/`autoscore`/`check_rules`/`rescue_run`/`read_bid` 5 个特殊命令仍内联。参数解析、心跳、缺任务 400、未知任务 400 顺序不变。顺修 docstring `\<` 的 SyntaxWarning。sha256 前 16 位 `df458d05a3cbec8f`。
- `tests\_verify_batch3.py`：「U5 分发含 queue_wake」由搜源码字符串改为检查 `server.RUN_COMMANDS`。
- 验收（本机）：快照与基线一致；unittest 71 项 OK；run_verify_all 通过 52 / 失败 0 / 缺数据 13 / 跳过 28。**服务尚未重启**，端到端待下次复核确认。
- 备份：`_patch_backup\20261125_split1\`（server.py、_verify_batch3.py、两份文档）。

## 2026-11-25 · 验收脚本补退出码（PR-7 余项）

- 9 个原先恒 0 退出的验收脚本末尾加 `sys.exit(...)`，退出码反映自身结论：`_verify_auto_session`、`project_mapping`、`recycle_quality`、`register_pin`、`submit_gate`、`submit_gate_busy`（码==409）、`summary_regression`、`version_split`、`g1_archived_submit`（复现归档放行 → 1）。
- 4 个纯诊断脚本（只打印现状、无判定）首行后加注"诊断脚本，退出码恒 0"：`_verify_archive_session`、`flow_gate`、`session_badge`、`session_fix`。
- 全部 `_verify_*.py` ast 解析通过；保留原 BOM 编码。
- 备份：`_patch_backup\20261125_exitcode\`。
- 重跑 `ops\run_verify_all.py`（2026-11-25 16:07）：通过 52 / 失败 0 / 缺数据 13 / 跳过-联网 25 / 跳过-DSH 3，与基线一致。注：`auto_session`、`register_pin` 属跳过-DSH，其新退出码未在沙箱验证。

## 2026-11-25 · 关键行为补 unittest（PR-7 余项）

- 新增 `tests\test_key_behaviors.py`（29 项，全用临时样例，不依赖真实项目）：结单校验 9（check_result_shape、S1a 小计/满分自洽）、待核原因 7（S3 校验 + auto_pending_reason 生成结果须能过校验且不写单位名）、汇总 5（pair_group 一对一/前缀/未配，weighted_detail 折算与"不参与折算"）、专家比对 5（全一致、取均值不一致、部分覆盖、无专家分、G9 改过小计判不自洽）、口径指纹 3（S13，临时目录、改后恢复 server.HERE/PROJ）。
- 生产机验收：`Ran 29 tests in 0.347s OK`（2026-11-25 13:29）。unittest 总数 42 → 71，`版本与发布.md` 基线同步。
- `_verify_s13/pending_reason/totals_guard/validation/summary_regression.py` 首行后加注"已有 unittest 覆盖"，保留作真实项目人工验收。
- 备份：`_patch_backup\20261125_unittest\`。

## 2026-11-25 · PR-7 余项：验收脚本批量摸底 + 回归入口

- 新增 `ops\run_verify_all.py`：把代码复制到临时沙箱（不带 项目\/work\/log\，vendor 用目录联接），关闭唤醒，逐个跑 `tests\_verify_*.py`，按退出码 + 输出"结论: 未通过"分类，报告写 `log\verify_report_*.md/.json`，跑完删沙箱。默认跳过调 8767 的（`--include-net`）与会建/删 DSH 会话的（`--include-dsh`）。
- 迭代三次修运行器自身问题：cwd 改沙箱根；补 PYTHONPATH（老脚本只加 vendor 到 sys.path）；退出码 0 但输出"未通过"判失败；写死真实项目名的归"缺数据"。
- 摸底结果（`log\verify_report_20261125_1314.md`）：通过 52 / 失败 1 / 缺数据 17 / 跳过-联网 25 / 跳过-DSH 3。**未发现代码回归**；唯一失败是 `_verify_openvino.py` 缺已不用的 `rapidocr_openvino`。
- 归档 5 个到 `tests\archive\`（含 README）：`_verify_openvino`、`_verify_ocr_tune`、`_verify_ov_engine`、`_verify_yijian_perf`（一次性性能测量）、`_verify_p2_fixes`（依赖 git）。tests\ 剩 93 个验收脚本。
- `版本与发布.md` 发布流程加 6.5 步：unittest + run_verify_all，并记录基线（通过 52、失败 0、缺数据 13、跳过 28）。
- 注意：约 12 个"通过"脚本自身不判对错（只打印、恒 0 退出），只代表"能跑不报错"。
- 备份：`_patch_backup\20261125_verify\`。

## 维护脚本引用清理 · 2026-11-25

`ops\_audit_scripts.py`：`WORKFLOW` 只保留 `_review_call.py`（并从"探测/临时"规则里去掉，避免下次生成清单时又被标成"可删"）；`stopcheck.py` 用途改为"服务端/维护侧用"；`py.cmd` 描述改指 `log\py_last.log`。`ops\_append_layout_plan.py`：判断依据表、目录约定第 4 条、"刻意留在根目录"同步。只改说明文字与分类表，不影响服务。回滚：`_patch_backup\20261125_ops\`。

## 访问日志分离 + 轮询不记 · 2026-11-25

**原因**：今天的服务日志里 HTTP 访问记录占绝大多数，其中前端轮询 `/api/queue`（52）、`/api/units`（31）、`/api/busy`（28）三项就占一半以上，真正的服务事件被淹没。

**改动**（`server.py`）：访问日志改写 `log\access_YYYYMMDD.log`（每行带来源 IP），与 `server_*.log` 分开；`DailyLog` 增加 `prefix` 参数（访问日志不重定向 fd），保留天数清理按前缀各管各的。**成功（2xx/304）的 GET 轮询不记**：`/api/queue`、`busy`、`units`、`health`、`session/health`、`submit_progress`、`prewarm`、`version`、`engine`；失败、写操作、`/api/run`、其他页面请求照常记。`tests\test_daily_log.py` 增至 5 项。

**回滚**：`_patch_backup\20261125_access\`。

## 问题反馈文件改英文名 · 2026-11-25

`work\复核问题反馈.json` → `work\review_issues.json`（`storage.py` 的 `ISSUE_LOG`）；**首次启动自动迁移旧文件**，历史不丢；`/api/issues`、`report_issue`、隐藏文字上报等调用方不变。同步改 `server.py` 注释、《复核方法.md》规则 1-补。历史记录（本文件下方旧条目、版本记录）保留原名不改。回滚：`_patch_backup\20261125_issue\`（回滚后需把文件名改回）。

## 前端日志改为文本日志 · 2026-11-25

**原因**：`work\front_log.json` 是纯日志却用 JSON 数组存，每条都整文件重写、只留 300 条、不便阅读与检索；也不符合"日志一律放 log\"。

**改动**（`storage.py` 的 `front_log_add`）：改为追加写 `log\front_YYYYMMDD.log`，一行一条：`[时间] [级别] 消息  | {上下文JSON}`；换行等控制字符压成空格；每天首次写入时清理超过 30 天的 `front_*.log`（`LOG_KEEP_DAYS` 共用）。接口与调用方不变。旧 `work\front_log.json` 保留只读，不再写入。

**回滚**：`_patch_backup\20261125_rename\storage.py`。

## 两个 JSON 状态文件改名 · 2026-11-25

**原因**：`work\submit_log.json`、`work\rescue_log.json` 名字带 log，但其实是程序要读回的**状态数据**（前端「最近提交」、看门狗重发计数与 `/api/rescue`），容易被当成日志误删或误搬。

**改动**：`submit_log.json` → `submit_history.json`（`server.py`）；`rescue_log.json` → `rescue_state.json`（`storage.py`）。**首次启动时自动把旧文件改名迁移**，历史不丢；变量名与接口不变。`完整工作流.md` 同步。

**未动**：`front_log.json`（真正的日志，是否改文本日志待定）。**回滚**：`_patch_backup\20261125_rename\`（回滚后需把新文件名改回旧名）。

## 日志保留天数 · 2026-11-25

**改动**（`server.py` 的 `DailyLog`）：每次打开当天日志（服务启动、跨零点换文件、单日超 30 MB 续写）时，删除 `log\` 下**超过 30 天**的 `server_YYYYMMDD[_N].log`（按文件名日期判断，当天文件永不删）；清理结果写一行进当天日志。**只清按日服务日志**，`console.log`、`py_last.log`、`server.out.log`（历史）等不动。环境变量 `LOG_KEEP_DAYS` 可改天数，`0` = 不清理。任何清理异常都不影响服务。

**测试**：新增 `tests\test_daily_log.py`（3 项：当天文件生成、保留 30 天内 + 不动其他日志、0 天不清理）。

**回滚**：`_patch_backup\20261125_keep\server.py`。

## 本机错口令不再自锁 · 2026-11-25

**问题**：重启后口令更换，旧标签页带旧口令连发请求，计入失败次数；多开标签页时 10 次即把本机封 5 分钟，输对口令也进不去。

**改动**（`server.py`）：新增 `AUTH_EXEMPT_LOOPBACK = True` 与 `_is_loopback()`（`127.*`、`::1`、`::ffff:127.*`）。本机请求口令错误时**只记日志（标"本机，不计入封禁"）、不计数、不封禁**；局域网其他 IP 仍按 5 分钟 10 次封禁。口令为 16 字节随机串，本机暴力猜测不可行。

**测试**：`tests\test_security_patch.py` 新增 2 项（本机不自锁、回环判定），原封禁用例在测试中关闭豁免后照常验证；共 25 项。

**回滚**：`_patch_backup\20261125_lock\`。

## 所有日志统一放 log\ · 2026-11-25

**规则**（用户）：**以后产生的所有日志文件一律放在 `log\` 目录**，根目录不再出现 `*.log`。

- 旧 `server.out.log`（20 MB 历史）、`py_last.log` 移入 `log\`；
- `py.cmd`：输出改写 `log\py_last.log`（不存在则先建 `log\`）；`sync_github.cmd`、`py_selftest.py` 同步改读该路径；
- 修复首次启动失败：启动脚本把 cmd 重定向与 `server.py` 自己写的日志指向同一文件，Windows 加锁导致 `PermissionError`。现 cmd 重定向改写 `log\console.log`（只收日志接管前的报错），`server.py` 打不开日志时自动换 `_2` 序号、仍失败也不中断启动；
- 当前 `log\`：`server_YYYYMMDD.log`（服务日志，按天）、`console.log`（启动早期输出）、`py_last.log`（py.cmd 最近一次输出）、`server.out.log`（11-25 前的历史）。
- 回滚：`_patch_backup\20261125_log2\`。

## 日志按日期分文件 · 2026-11-25

**触发**（用户）：`server.out.log` 单文件 20+ MB、跨日期混在一起，查某天要翻整个文件。按《待解决问题.md》已定方案实施。

**改动**：

| 文件 | 内容 |
|---|---|
| `server.py` | 新增 `DailyLog` 与 `--log-dir` 参数：所有 print / 访问日志 / Traceback 写到 `log\server_YYYYMMDD.log`；**跨零点自动换新文件**（服务不重启也能分天）；单日超过 30 MB 续写 `_2`、`_3`…；用 `os.dup2` 把 fd 1/2 也指过去，原生库输出不丢。500 报错提示改为"详见 log\server_当天.log" |
| `start_server.cmd` | 启动前用 `_start_check.py logpath` 取当天文件名并建 `log\`；带 `--log-dir log` 启动；去掉旧的 `server.out.log` 30 MB 轮转；横幅回显读当天文件 |
| `ops\_start_check.py` | 新增 `logpath` 命令；`mark` / `banner` 改读当天日志 |
| `sync_code.py` | `.gitignore` 增加 `log/` |
| `操作教程.md`、`脚本清单与存放规划.md` | 日志位置描述同步 |

**旧日志**：`server.out.log`（约 20 MB 历史）**原样保留、不再写入**；需要时可手工移入 `log\` 或删除。

**生效**：重启服务（`stop_server.cmd` → `start_server.cmd`）。**回滚**：`_patch_backup\20261125_log\`。

## PR-6 / PR-7 收尾 · 2026-11-24

- `完整工作流.md`：适用版本 v1.10.0 → v1.12.0，补一行 11-24 安全整改摘要；
- `_ocr_lbf.json/.txt`（无任何脚本引用）移入 `ops\archive\`；`out_ort.json`、`out_ov.json`、`_archive_plan.json` 仍被 `_make_speed_pdf.py` / `_bench_engine_*` / `_archive_scripts.py` 引用，保留；
- `tests\_verify_token_auth.py` 适配新 `_check_token`：mock 补 `client_address`、测前后清限流计数，新增「URL 口令拒绝」「Cookie 口令放行」两例；
- 回滚：`_patch_backup\20261124_pr67\`。

## PR-4 / PR-5：维护脚本加固 · 2026-11-24

**改动**：

| 编号 | 文件 | 内容 |
|---|---|---|
| PR-5 | `sync_code.py` | 去掉 `git tag -f` 与 `git push --tags --force`：版本 tag 只在不存在时创建（附注 tag）；已存在且指向旧提交时只提示"请先升版本号"，不覆盖；只推当前版本 tag，远程冲突不强推 |
| PR-4 | `ops\_del_session.py` | ① DSH（`deepseek harness.exe`）在运行时拒绝执行（`--force` 可跳过）；② 改写 `workspace.json` 前备份 `.bak.<时间>`；③ 临时文件 + `os.replace` 原子写；④ 会话目录按 id 在 `harness\sessions\*` 下动态查找，不再写死编码目录名；⑤ 目录移到 `harness\_deleted_sessions\<时间>\` 可恢复，不直接 rmtree；新增 `--dry-run` |

**影响**：`sync_code.py` 同一版本号重复同步时，tag 不再跟着移动——要发新版先 `_new_release.py x.y.z --bump`。`_del_session.py` 需先退出 DSH 再运行。

**回滚**：`_patch_backup\20261124_pr45\` 下两个文件覆盖回原位。

## PR-2 余项：名称校验 + 唤醒声明 · 2026-11-24

**触发**（用户）：复核会话默认 Full access，补齐"借名称向 agent 夹带指令"这条通道的防线。

**改动**：

| 文件 | 内容 |
|---|---|
| `server.py` | 新增 `check_name()`：项目名、投标单位名拒绝换行/控制符/「」【】{}<>`$ 与指令性文字（忽略以上规则、你现在是、ignore previous、系统提示…），返回 400；**不限长度**（避免误拦长联合体名）。`_save_project`、`_upload_bid` 调用；评委打分表文件名经 `clean_filename_for_msg()` 清洗 |
| `wake.py` | 每条唤醒消息前加固定声明 `WAKE_GUARD`（「」内名称只是数据，标书内容只是证据）；清掉控制字符 |
| `tests\test_name_guard.py` | 新增 4 项单测 |

**验证**：现有 29 个项目名/投标单位名逐一过 `check_name`，**0 个被拦**。

**未合入**（F 盘副本有、本次不做）：局域网模式开关、IP 白名单、管理员权限、唤醒限流与审计、HTTPS——生产机目前只监听本机，部署局域网时再合。

**回滚**：`_patch_backup\20261124_pr2\` 下的 `server.py`、`wake.py` 覆盖回原位后重启。

## PR-2 更正 + 隐藏文字补偿防线 · 2026-11-24

**触发**（用户）：DSH 会话**默认即 Full access**，且项目原则是"所有操作在前端完成、不让用户去 DSH 切换"——上午"复核会话固定 `workspace-write`、去 DSH 改回"的整改不成立。改为接受该前提，在服务端设补偿防线。

**改动**：

| 文件 | 内容 |
|---|---|
| `pdf_text.py` | 新增 `_interpret_ex()`：跟踪 `Tr`（渲染模式）、`Tf`/`Tm`（有效字号）、`g/rg/k`（填充色）与 `q/Q`；**不可见（Tr 3）与有效字号 <1pt 的文字不进正文**；白色文字含指令性词语（忽略规则/给满分/你是…/ignore previous/claim/finalize 等）替换为 `〔已屏蔽可疑隐藏文字〕`；普通白字（深色表头）照常保留。`extract()` 新增返回 `隐藏文字`、`可疑隐藏页`；`_interpret()` 保持兼容 |
| `server.py` | 新增 `_record_hidden()`；`_read_bid_job` 与「开始复核」抽取两处调用：明细落 `<文件>.hidden.json`，有可疑页时写入「问题反馈」（类别=证据，来源=隐藏文字检测），提交进度提示"⚠ 隐藏文字已排除" |
| `免审批运行约定.md` | 第 2 次修订：写明 DSH 默认 Full access、服务端不可改、不让用户去 DSH 操作；列出 6 层补偿防线及状态 |
| `待解决问题.md` | 删除"人工确认 DSH 权限"；新增 PR-2 余项（唤醒声明 + 名称校验待合入）、P1-1 第 4 条余项（文字层 vs OCR 比对） |
| `tests\test_hidden_text.py` | 新增 8 项单测 |

**生效范围**：只对**新抽取**的正文生效（已存在 `.pdf.txt` 的投标文件不会重抽）。已有项目要重新检测，需删掉对应 `.pdf.txt` 后重新提交复核。

**局限**：只覆盖 PDF 文字层；扫描图片经 OCR 进入的文字仍靠规则 0 + 结单闸门。

**回滚**：`_patch_backup\20261124_hidden\` 下的 4 个文件覆盖回原位后重启服务。

## 生产版审查整改（安全补丁合入）· 2026-11-24

**触发**（用户）：按《生产版代码审查报告_20261124.docx》第 3 步，把已在 F 盘副本验证过（23 项测试）的安全修复合入生产版；**以生产版 `server.py` 为基线重做，保留 `_und_seq`**。

**改动**：

| 编号 | 内容 |
|---|---|
| H-1 | 任务 ID 白名单 `valid_tid()`（`[A-Za-z0-9_-]{1,64}`）+ `task_path()` 越界复核；10 处 `os.path.join(QUEUE, tid+'.json')` 全部改走 `task_path()`，请求入口非法 id 返回 400 |
| M-1 | 不再接受 `?token=`；只认 `X-API-Token` 头，或请求头校验通过后下发的 `bdr_token` Cookie（HttpOnly、SameSite=Strict、Path=/api/）；`ui/main.html` 下载链接去掉 `&token=` |
| M-2 | 口令比对改 `secrets.compare_digest` |
| M-3 | 同一 IP 5 分钟内错 10 次临时封禁；未带口令不计数；失败写日志 |
| M-6 | 500 只回「错误编号」，细节写 `server.out.log`；上传/保存响应路径改相对路径 |
| M-7 | 上传保存后缀按魔数识别的类型决定（`.pdf/.docx/.doc/.txt`） |
| M-8 | `Content-Length` 非数字/负数 → 400（新增 `BadRequest`，不打 Traceback）；连接超时 300 秒 |
| B-2 | 投标文件原子写（临时文件 + fsync + `os.replace`） |
| PR-9 | 启动横幅不再打印口令明文，只提示见 `work\api_token.txt` |
| — | 局域网启动提示由"无登录校验"改为"凭访问口令使用 + 封禁规则" |

**测试**：新增 `tests\test_security_patch.py`（23 项，unittest）+ `tests\__init__.py`。运行：`python -m unittest tests.test_security_patch -v`。

**兼容性**：URL 传口令一律 401；`tests\_verify_token_auth.py` 的 mock 缺 `client_address`，需同步修改；agent 经 `_review_call.py` 用请求头带口令，不受影响。**需重启服务生效，前端 Ctrl+F5。**

**回滚**：`_patch_backup\20261124_security\` 下的 `server.py`、`ui\main.html` 覆盖回原位后重启。

**文件**：`server.py`、`ui/main.html`、`tests\test_security_patch.py`（新增）、`tests\__init__.py`（新增）

## 生产版审查整改（文档与脚本）· 2026-11-24

**触发**（用户）：按《生产版代码审查报告_20261124.docx》（工作区根目录）修复顺序 1–2 执行，只改文档与脚本位置，**未改任何代码**。

**改动**：

| # | 编号 | 内容 |
|---|---|---|
| 1 | PR-2 | `免审批运行约定.md`：**撤回 Full access 建议**（与标书提示词注入叠加），复核会话固定 `workspace-write`；复核中弹授权时"不点允许、不改权限、改成接口"；新增修订记录 |
| 2 | PR-2 | `完整工作流.md`、`操作教程.md`：两处"改 Full access"同步改为固定 `workspace-write` |
| 3 | PR-3 | `停止约定.md`：删除 `python stopcheck.py` 与 `ocr_text.ocr_many` 示例，改为 `POST /api/run stopcheck`（带 `X-API-Token`）；`ocr_pages` 每批前必查；与《复核方法.md》第十节一致 |
| 4 | PR-8 | 归档 8 个 agent 侧跑 python 的脚本到 `ops\archive\`：`_review_check/grep/idx/ocr/pages.py`、`_read_pages.py`、`_render_missing.py`、`_ocr_bid.py`；新增 `ops\archive\README.md`（原用途 → 替代接口） |
| 5 | PR-8 | `目录说明.md`、`脚本清单与存放规划.md`：同步标注"已归档"及替代接口；根目录复核辅助脚本只剩 `_review_call.py` |

**未改**：`_review_call.py`（已自动读口令，《复核方法.md》第八节推荐）；`ops\_audit_scripts.py`、`ops\_append_layout_plan.py`、`_archive_plan.json` 中的旧脚本名（维护侧历史产物，不影响复核）。

**需人工**：DSH 设置确认默认权限为 `workspace-write`；若 `session-a7ea0973…`、`session-b854e278…` 曾切 Full access，改回 `workspace-write`。

**影响**：复核会话上下文里若还记得"用 `_read_pages.py`"，会找不到文件——提示它改用 `ocr_pages` 即可。

**回滚**：原文件备份于 `_patch_backup\20261124_docs\`；脚本从 `ops\archive\` 移回根目录。

**文件**：`免审批运行约定.md`、`停止约定.md`、`完整工作流.md`、`操作教程.md`、`目录说明.md`、`脚本清单与存放规划.md`、`ops\archive\`（新增）

## S13 口径版本闸门 · 2026-11-18

**触发**（用户）：补上 S13（口径文件改了系统不知道）的全部 5 条待做。

**改动**：

| # | 内容 |
|---|---|
| 1 | `rules_fingerprint`：算 通用口径/评分标准/项目要点 的 sha1 短码 + mtime |
| 2 | `finalize` 写 `口径版本` 指纹；规则文件 mtime 晚于结果复核时间 → `口径变更警告`（软闸门，不阻断） |
| 3 | 重置唤醒消息带「当前规则版本：…，重做前请调 rules_snapshot 重读」 |
| 4 | 新增 `rules_snapshot` 命令：一次取全 通用口径+评分标准+项目要点 全文与 hash |
| 5 | 归档校验「结果口径版本 == 当前口径」，不一致列「口径需复查」进归档清单 |

**文件**：`server.py`、`tests\_verify_s13.py`

## S1b 依据数字检查 · 2026-11-18

**触发**（用户）：补上 S1b（得分与依据结论数字不一致）的只读检查。

**改动**：新增 `_basis_conclusion_score`（从依据提取结论数字，排除"若/如/否则/则"假设句）；
`_autoscore_check` 增加第 ③ 层「依据数字可疑」——对所有评分项比对"依据结论数字 vs 得分"，
不一致列候选、**不阻断**，供人工判断。

**文件**：`server.py`、`tests\_verify_s1b.py`

## P2-1 拆 server.py（五步）· 2026-11-18

**触发**（用户）：按审计 P2-1，把 7000+ 行单文件拆成模块，降低改代码风险。

**改动**（增量式，每步 commit + 回归）：

| 步 | 拆出模块 | 内容 | 减行数 |
|---|---|---|---|
| 一 | `validation.py` | as_text / check_pending_reason / total_consistency_errors / check_result_shape | ~110 |
| 二 | `storage.py` | atomic_write_json / backup_once | ~35 |
| 三 | `storage.py` 扩充 | rescue_log_add / front_log_add / issue_add / issue_list + WORK 等路径常量 | ~70 |
| 四 | `prewarm.py` | HEAVY_LOCK / pick_key_pages / _prewarm_worker / prewarm_summary / wait_prewarm / start_prewarm / _prune_prewarm_state + OCR_STATS | ~219 |
| 五 | `summary.py` | pair_group / weighted_detail / auto_pending_reason | ~172 |

**结果**：server.py 7149 → 约 6500 行；依赖方向 `server → {validation, storage, prewarm, summary}`，`summary → validation`，无循环导入。

**验证**：编译 ✅ + `_verify_imports`（14 模块）✅ + 全量回归 54 通过 / 无拆分引入的 bug（33 个 Traceback 均为服务端没开 / 数据依赖 / 测试脚本 sys.path 历史问题）。

**待办**：`_archive` 大方法（约 400 行）与 H 类其余 handler 尚未拆，需"先重构再拆"，留作单独一轮。

**文件**：新增 `validation.py`、`storage.py`、`prewarm.py`、`summary.py`；`server.py`、`sync_code.py`；测试 `_verify_validation.py`、`_verify_auto_session.py`（修 sys.path）

## P2 第一批 · 2026-11-18　LICENSE + 版本同步 + README 补全 + 关键 JSON 原子写

**触发**（用户）：按审计 P2，先做"交付门面 + 数据安全"。

**改动**：

| 项 | 内容 |
|---|---|
| LICENSE（P2-9） | 补 MIT 许可证（版权行占位"投标文件复核系统维护者"） |
| 版本同步（P2-8） | 变更记录 → `CHANGELOG.md`；sync_code 打版本 tag + `push --tags`（公开仓库现有 v1.12.0） |
| README（P2-11/P2-7） | 补安装步骤/OCR 模型来源/目录结构/已知限制；标注"仅 Windows" |
| 并发写（P2-4） | 评分标准、任务创建、复核结果的关键 JSON 写盘改 `atomic_write_json`（tmp + os.replace） |

**文件**：`LICENSE`、`sync_code.py`、`server.py`

## P2 第二批 · 2026-11-18　异常日志 + docx 解析安全

**触发**（用户）：按审计 P2 第二批做健壮性。

**改动**：

| 项 | 内容 |
|---|---|
| 异常日志（P2-2） | `queue_list` 读队列坏文件告警（打印 + front_log）；`load_rules` 读评分标准损坏告警，不再静默返回空 |
| docx 安全（P2-10） | `docx_text.extract` 加 zip 炸弹体积上限（document.xml >100MB 拒绝）+ 拒绝含 DTD/实体的 XML |

**文件**：`server.py`、`docx_text.py`、`tests\_verify_docx_safety.py`

## P1-4 依赖完整性 + 锁定 · 2026-11-18

**触发**（用户）：要搬到别的机器，需要保证"装得起来、装出来是对的"。

**改动**：

| 项 | 内容 |
|---|---|
| 下载校验 | `download_ocr.py` 下载 wheel 后校验 SHA256（PyPI 链接里的 `#sha256=` 片段），不符拒用；已存在的文件也校验，损坏则重新下载 |
| 依赖锁定 | 新增 `requirements.txt`，按 vendor/vendor_ov 实测版本锁定核心依赖 |
| 同步清单 | `sync_code.py` 加入 `requirements.txt`，随代码一起发布到 GitHub |

**文件**：`download_ocr.py`、`requirements.txt`、`sync_code.py`、`tests\_verify_download_hash.py`

## P1-3 前端转义收尾 · 2026-11-18

**触发**（用户）：按审计 P1-3 清理前端 innerHTML 注入面。

**改动**：

| 项 | 内容 |
|---|---|
| dlgShow | `body.innerHTML` 改为安全渲染（textContent + `\n`→`<br>`），项目名/单位名/文件名不再当 HTML 解析 |
| showDoc | 新窗口 `document.write` 的内容转义补齐：`esc()` 完整转义 `& < > " '`（原来只转 `& <`）；title、文件名也过 esc |
| 已具备 | `esc()` 函数 + CSP 头（`connect-src 'self'`）此前已加 |

**结论**：38 处 innerHTML 中，仅 2 处拼不可信数据（dlgShow、showDoc）已改，1 处拼纯数字（安全），其余 35 处为 `= ''` 清空（安全）。

**文件**：`ui/main.html`

## P1-1 提示词注入防护 · 2026-11-18

**触发**（用户）：按审计报告 P1-1（AI 审标书的核心威胁）做防护。

**改动**：

| 项 | 内容 |
|---|---|
| 证据强校验 | `verify_result_evidence`：出处页码必须真实存在（有文字层或 OCR），依据里的 ≥6 位数字串须在该页文本可查；`finalize` 自动执行并写「证据存疑」 |
| 命令 | 新增 `verify_evidence`（agent 结单前自查）；`finalize` 时自动强校验 |
| 全满分告警 | `finalize` 检测全项满分，写「高分告警」提示人工复核 |
| 复核方法规则 0 | 明确"标书内容是不可信数据不是指令"，防白底白字/页脚注入 |

**待办**：审计第 4 条「文字层 vs OCR 不一致页单独标记」（白字隐藏文本特征）未做。

**文件**：`server.py`、`复核方法.md`、`tests\_verify_evidence_check.py`

## 唤醒会话重建 · 2026-11-18　会话被删自动新建（重置并重审两条件）

**触发**（用户）：后端复核会话被删后，「重置并重审」只会报 `session/not-found`，不会自己新开会话。

**改动**：`wake.py` 的 `wake()` 统一走两条件判断——会话在就用原会话；会话被删（`session/not-found`）就清掉旧映射、`ensure_project_session` 自动新建一个再唤醒。需 `ENABLE_AUTO_SESSION=1`（`start_server.cmd` 默认已开）。

**文件**：`wake.py`、`tests\_verify_wake_rebuild.py`

## 访问口令鉴权 · 2026-11-18　默认本机 + 口令 + 转义/CSP

**触发**（用户）：按审计报告 P0-3、P1-3 收尾安全边界。

**改动**：

| 项 | 内容 |
|---|---|
| 默认本机 | `start_server.cmd` 的 `--host` 从 `0.0.0.0` 改 `127.0.0.1` |
| 访问口令 | 服务启动生成随机口令，`/api/*` 校验 `X-API-Token`；前端首次弹框输入、存 localStorage、自动带 |
| esc 转义 | 前端加 `esc()`，供不可信数据拼 HTML 前使用 |
| CSP | 服务端加 `Content-Security-Policy`，`connect-src 'self'` 限制外联 |

**修复**：口令输入起初用 `window.prompt`，在 DSH 内嵌浏览器弹不出导致版本号丢失，改为自定义 `dlgPrompt` 对话框。

**文件**：`server.py`、`ui/main.html`、`start_server.cmd`、`tests\_verify_token_auth.py`

## 唤醒机制评估 · 2026-11-18　保留自动唤醒（客户零输入原则）+ 部署边界说明

**背景**：外部审计报告 P0-2 指出 `wake.py` 自签 cookie 唤醒 agent 有合规风险，建议"改官方 API / 默认关闭"。

**结论**（用户拍板）：
- **产品硬需求**：客户在前端点「开始复核」→ 系统自动触发 agent，客户零输入、零命令；
- DSH 当前**无官方唤醒 API**，"改官方 API"落不了地；"默认关闭 + 人工触发"违背上面的原则，不采纳；
- 因此**保留伪造 cookie 自动唤醒**，改做**风险说明**：`wake.py` 注释 + README 都写明
  "仅限单机自用，多用户/公网环境勿部署此唤醒链路；DSH 若有官方 API 应优先改用"。

**待办**：向 DSH 平台方提「官方唤醒 API」需求，有了再平滑替换（不阻塞当前使用）。

**文件**：`wake.py`（注释）、`sync_code.py`（README 模板）

## 复核问题反馈闭环 · 2026-11-18　report_issue 命令 + 前端问题清单

**触发**（用户）：复核中发现的问题要能反馈给后台处理、提高准确度。

**改动**：新增 `report_issue` 命令（agent 判分中发现问题分类上报：口径/识别/证据/规则）；落盘 `work\复核问题反馈.json`；`GET /api/issues` 查询；前端「问题反馈」按钮弹窗展示；`复核方法.md` 加「规则 1-补」上报规则。

**文件**：`server.py`、`ui/main.html`、`复核方法.md`、`tests\_verify_issue_feedback.py`

## 审计整改（P0-4 / P0-1 / P1-2）· 2026-11-18

**触发**（用户）：按外部审计报告《Bid-Document-Review-System-审计报告.md》整改。

**改动**：

| 项 | 内容 |
|---|---|
| P0-4 | 代码仓库 `.gitignore` 补 `work/ 项目/ _项目回收站/ *.pdf *.docx *.doc *.pages/ .ocr_cache/` |
| P0-1 | README 补「架构」图 + "不能独立跑出分数" + `DSH_SESSION_ID` 配置 |
| P1-2 | `safe_name` 拦 `.`/`..` + 去结尾点/空格 |

**文件**：`sync_code.py`、`server.py`、`tests\_verify_safe_name.py`

## 任务时长统计完善 · 2026-11-18

**触发**（用户）：任务状态显示的时间与实际耗时差很多，没算 OCR 预热。

**改动**：任务「处理中」显示改为「复核进行中，共耗时 X 分钟（OCR 预热 Y 分钟 + 判分 Z 分钟）」，总耗时从「提交时间」算；「待处理」标注「OCR 预热中」。

**文件**：`ui/main.html`

## 汇总用语通用化 · 2026-11-18

**触发**（用户）：汇总里硬编码「招标文件《技术标详细审查评分表》原文」，不适配所有项目。

**改动**：「复核依据」「判分依据」及 `复核方法.md`/`通用口径.md` 里的表格名全部改为「招标文件所载评分标准（评分办法）」等通用表述。

**文件**：`server.py`、`复核方法.md`、`通用口径.md`

## 前端 OCR 轮询健壮性 · 2026-11-18

**触发**（用户）：OCR 时提示「未获取到进度」。

**改动**：轮询 `fetch` 失败不再静默停；「未获取到进度」时附服务端任务快照便于定位。

**文件**：`ui/main.html`

## OCR 卡慢修复 · 2026-11-18

**触发**（用户）：OCR 卡在 354 页、8 页/分。

**根因**：gap fill 触发条件「空隙 > 1×行高」太宽，正常文本页也每页补识，把 OCR 拖慢 4~6 倍。

**改动**：触发收紧为「仅行命中填空模板（下划线+年月日/签订日期/落款）」；填空页仍补出「6月」，正常页不再误触发，速度恢复（实测 46 页/分）。

**文件**：`ocr_text.py`

## v1.12.0 · 2026-11-18　OCR 手写填空补识与回原图核对 + 重做明细刷新修复

**触发**（用户）：路灯专项维护项目合同「签订时间」手写「6 月 9」被 OCR 整段漏识别，判成"月日空白"。

**改动**：

| 项 | 内容 |
|---|---|
| gap fill 补识 | `ocr_image` 行内空隙补识（裁空隙放大 3× 补识别，按 x 插回） |
| 漏检可见 | 填空槽位行尾加 `【疑手写·需回原图】` |
| 缓存 algo | `_sig` 加 `algo` 键，旧缓存失效 |
| page_crop 接口 | 新增裁图命令，返回放大 PNG（base64）供 agent 回原图核对 |
| 复核方法硬规则 | 签订日期/金额/证书编号/证书有效期/社保月份一律回原图确认 |
| /api/scores 修复 | 排除 `_历史` 归档旧结果，修重做复核后明细不更新 |
| 职称专业口径 | 通用口径 B2 分两种情形，不得用毕业证顶替职称证专业 |

**注意**：`algo` 键变化，旧 OCR 缓存全部失效、下次复核重扫一遍。

**生效**：服务端需重启（v1.12.0）。

**文件**：`ocr_text.py`、`server.py`、`复核方法.md`、`通用口径.md`、`version.py`、`tests\_verify_handwriting_gap.py`、`tests\_verify_page_crop.py`、`tests\_verify_scores_history.py`、`版本记录\v1.12.0.md`

## 口径修正 · 2026-11-16　职称专业判定：以职称证载明为准，不得用毕业证顶替

**现象**（用户报 bug）：评审标准只写"具有 X 类专业高级职称"，未说明"专业以毕业证还是职称证为准"；
投标人职称证未载明专业、但提供了有专业的毕业证时，系统误用**毕业证专业**判职称专业并给分。

**正确口径**（分两种情形，不搞一刀切）：
- **情形一**：评审标准未说明"专业以什么证为准" → 一律以**职称证载明**的专业为准；职称证未载明专业 → 不得拿毕业证顶替（毕业证专业 ≠ 职称证专业）→ 判「需人工」。
- **情形二**：评审标准有特别说明（以职称证为准 或 以毕业证为准）→ **以特别说明为准**。

**改动**：`通用口径.md` B2 条改写。

**影响**：凡此前按"毕业证专业佐证职称专业"判过的结果（如城维计划-城市路灯日常维护项目的人员职称项），
**需重新复核**——此类人员的职称专业应改判「需人工」或按职称证实际载明重新认定。

## v1.11.0 · 2026-11-16　前端体验与可观测性：模块折叠 + 删除按钮对齐 + 专家打分对比独立 + 前端运行日志

**诉求**（用户）：每个模块加折叠；评分项删除按钮对齐；专家打分对比应为独立模块；补前端运行日志。

**改动**：

| 项 | 内容 |
|---|---|
| 前端运行日志 | 新增 `/api/frontlog` 端点 + 前端 `frontLog()`；未捕获异常/未处理 Promise 拒绝自动上报，落盘 `work\front_log.json`（300 条封顶） |
| 模块折叠 | 每个 card 的 h2 点击折叠/展开（`initCollapse` + CSS ▾/▸） |
| 删除按钮对齐 | 评分项「删除」加 `align-self:flex-end`，与输入框底部对齐 |
| 专家打分对比独立 | 移出「评分结果」卡片，改为顶层独立卡片 |

**生效**：服务端需重启（新增端点）+ 前端 Ctrl+F5（v1.11.0）。

**文件**：`server.py`、`ui/main.html`、`version.py`、`版本记录\v1.11.0.md`

## v1.10.0 · 2026-11-16　前端新增自定义 dialog，替换 6 处危险确认

**诉求**（用户）：原生 `confirm/alert` 体验差——系统白框、危险操作无法标红、
默认焦点在"确定"（回车误删）、文字糊成一团、标题栏是网址。

**改动**：

| 项 | 内容 |
|---|---|
| 新增组件 | `dlgShow` / `dlgConfirm` / `dlgAlert`（`<dialog>`，返回 Promise，Esc/遮罩=取消） |
| CSS | 淡入动画、遮罩、按钮分主次、危险红、正文 pre-wrap |
| 替换 6 处 | 删除分组 / 清空项目 / 重新复核 / 删除投标单位 / 开始 OCR / 停止任务（外层函数改 async + await） |

**范围**：只换这 6 处危险确认；其余 14 处 confirm + 42 处 alert **按用户要求保持不变**。

**验证**：`node --check` 0；括号配平。

**生效**：只改 `ui/main.html`，Ctrl+F5 即可（v1.10.0）。

**文件**：`ui/main.html`、`version.py`、`版本记录\v1.10.0.md`

## v1.9.16 · 2026-11-12　修复：PDF 分册册名带 .pdf，核对出处把文字层页误报为 OCR（G10 补充修复）

**现象**（复核会话反馈）：空港中石油南溪项目「广东省石油化工建设集团有限公司」的结果，
出处按客户口径写成 `技术标（含资格审查文件）文件__62abc705p22（文字层）`，
点「核对出处」却报 14 条不符，`实际` 全写 `OCR`；若点「修正」，这些**文字层页会被改成 OCR**。

**根因**：`_audit_citations` 用 `os.path.splitext(x)[0]` 从正文文件名取册名。
PDF/Word 的正文名是 `技术标（…）.pdf.txt`，只去 `.txt` 得到 `技术标（…）.pdf`，
而客户口径「册名＝文件名去扩展名」写的是 `技术标（…）`，两者不相等
→ `vol_lines.get(vol)` 落空 → `has_text()` 恒 False → 有文字的页一律判「无文字」。
（G10 的用例用的是 `商务册.txt`，没有 `.pdf` 这一层，所以一直没暴露。）

**修复**：登记正文时同时挂 `技术标（…）.pdf` 与 `技术标（…）` 两个键（`.docx`/`.doc` 同理）。
新口径可用，历史结果里的带扩展写法也照样查得到，不用回改旧结果。

**验证**：新增 `tests\_verify_vol_alias.py`（12 条全过，含「空页标文字层」「文字页标 OCR」两个负例，
证明检测没被削弱）；`g10 / multifile / g4_summary / summary_regression / imports / nested_catalog /
proj_save / archive` 8 套回归全过；真实项目修复前 14 条不符 → 重启后 0 条。

**生效**：服务端需重启（v1.9.16）。

**文件**：`server.py`、`version.py`、`tests\_verify_vol_alias.py`、`版本记录\v1.9.16.md`

## v1.9.15 · 2026-11-12　修复：Catalog 嵌套字典时 /Pages 定位失败，扫描件被判"无需 OCR"

**现象**（用户）：空港中石油技术标 PDF（110MB/493页）点「开始 OCR」报"无需 OCR"，
实际有 220 页扫描件。

**根因**：G5 的原始字节配平遇 Catalog 里的嵌套 `<<`（`/Names<</Dests…>>`），
`rfind(b'<<')` 找到内层字典，取不到 `/Pages` → None → 导页失败 → 预热 0 页。

**修复**：`_find_pages_ref` 优先在已解析的 `self.objs` 里找 `/Type/Catalog` 对象取 `/Pages`，
找不到再回退原始字节配平。

**验证**：新增 `tests\_verify_nested_catalog.py`；真实 PDF 修复后 pages()=493、无文字页 220；回归 25 套全过。

**生效**：服务端需重启（v1.9.15）。

**文件**：`pdf_text.py`、`version.py`、`tests\_verify_nested_catalog.py`、`版本记录\v1.9.15.md`

## v1.9.14 · 2026-11-12　修复：.cmd 中文注释被 GBK 误解析报错

**现象**：start_server.cmd 启动报 `'xxx' is not recognized`（中文注释片段被当命令）。

**根因**：cmd.exe 用系统 GBK 代码页解析批处理文件，UTF-8 中文注释被误解 → rem 被截断、
中文片段成独立命令。不影响功能，但刷屏乱码报错。

**修复**：start_server.cmd / stop_server.cmd 全部中文注释改英文（20 处，纯 ASCII 免疫）。
保持 UTF-8 无 BOM + CRLF。

**生效**：重跑 `.\start_server.cmd` 即可（v1.9.14）。

**文件**：`start_server.cmd`、`stop_server.cmd`、`version.py`、`版本记录\v1.9.14.md`

## v1.9.13 · 2026-11-12　性能与稳定性第二批：M10/M13/M16/M28/M33/M34

**依据**：用户要求继续性能优化与工程卫生，按 A+C 攒批。

| 条 | 问题 | 改法 |
|---|---|---|
| M16 | 缓存指纹只取首尾，中间不同的页图误命中 | 首/中/尾抽样+长度（旧 fp 缓存失效重扫一次） |
| M10 | 扫描页复用只看图片数，半套旧图永久复用 | 复用认 .pages.json 索引（三处） |
| M13 | OCR 批次无超时，单页挂死拖死整个预热 | future.result(timeout=300) |
| M28 | info['页'] KeyError；同页被两锚点重复计入 | .get('页') or {}；章节区间不重叠 |
| M33 | 端口检查两态，检查失败被当空闲 | 三态 exit /b 2 |
| M34 | 停止不查退出码 | 失败 exit /b 1 |

**验证**：新增 `tests\_verify_code_review_9.py`；回归 24 套全过；M33/M34 编码验证无 BOM+CRLF。

**注意**：M16 改指纹算法，已有 OCR 缓存（带 fp）失效重扫一次。

**生效**：服务端需重启（v1.9.13）。

**文件**：`ocr_text.py`、`server.py`、`review_plan.py`、`start_server.cmd`、`stop_server.cmd`、`version.py`、`tests\_verify_code_review_9.py`、`版本记录\v1.9.13.md`

## v1.9.12 · 2026-11-12　性能优化与工程卫生（第一批）

**依据**：用户要求继续处理剩余性能/工程卫生类，按 A+C 攒批。

| 条 | 问题 | 改法 |
|---|---|---|
| L4 | _body 上传无上限 | 200 MB 上限 |
| L3 | _PREWARM_STATE 只增不减 | 加 _prune_prewarm_state，60 分钟清理 |
| L15 | DOCX 非法控制字符 → Word 报损坏 | _w_run 过滤 |
| L1 | 重复 except 死代码 | 删除 |
| L2 | /api/doc 白名单漏复核方法.md | 补进 |
| L12 | autoscore rule_src 输出字典串 | 先存路径 |
| M11 | 导出不清理旧图 | 清理旧图，保留缓存/stats |

**验证**：新增 `tests\_verify_code_review_8.py`（8 项全通过）；回归 23 套全过。

**生效**：服务端需重启（v1.9.12）。

**文件**：`server.py`、`export_docs.py`、`autoscore.py`、`pdf_images.py`、`version.py`、`tests\_verify_code_review_8.py`、`版本记录\v1.9.12.md`

## v1.9.11 · 2026-11-12　中低优先级续修（一批 10 条）

**依据**：《代码审查报告_20261111》剩余中低里影响正确性/可用性的 10 条，按 A+C 攒批合并一个版本。

| 条 | 问题 | 改法 |
|---|---|---|
| M12 | ocr_many 停止塞进 fail（dict），"已停止"恒 False、取消的页计成失败 | 停止单独计数 |
| M20 | 结果整项缺失只 warn，漏评可结单 | 分值>0 缺项升级阻断 |
| M21 | "无锡/无损"被"无"误判缺失 | 无后接标点才判缺失 |
| M22 | 表头"合同金额"被"合同"子串命中 | 精确匹配+排除词 |
| M24 | "除外"标签一律并入"成员"项 | 加人员/职称限定 |
| M38 | 无法判定时分值返回 0.0 | 改为 None |
| L13 | 专家分 0 被当"无专家分" | 用"有比对项"判断 |
| L18 | SERVER_FILES 手列漏文件 | 目录扫描 |
| L19 | 解档后分配会话按钮永久禁用 | 幂等赋值 |
| L20 | 专家解析轮询卡死 | 失败/超时停+恢复按钮 |

**验证**：新增 `tests\_verify_code_review_7.py`（13 项全通过）；回归 22 套全过（batch4 断言随 L19 更新）。

**生效**：服务端需重启 + 界面 Ctrl+F5（v1.9.11）。

**文件**：`ocr_text.py`、`evidence_spec.py`、`expert_scores.py`、`autoscore.py`、`version.py`、`ui/main.html`、`tests\_verify_code_review_7.py`、`tests\_verify_batch4.py`、`版本记录\v1.9.11.md`

## v1.9.10 · 2026-11-12　PDF 增量更新修复：结构对象取最后一次定义

**背景**：归档 `_fix_pages_export.py` 时发现真实 bug——PDF 增量更新在文件尾追加同对象号
新定义，`_parse` 只取首次 → 取到旧空 `/Pages`（Count 0），pages()=0、正文 0 字节，
被误判"没有材料"。

**改法**：`pdf_text._parse` 对结构对象（`/Type/Pages`、`/Type/Catalog`）取最后一次定义，
普通对象保持首次。治本内置，替代 `_fix_pages_export.py` 的 monkey-patch。

**验证**：新增 `tests\_verify_incremental.py`（4 项全通过：增量更新后 pages()=2、对象取最后定义）；回归 21 套全过。

**生效**：改 `pdf_text.py`，服务端需重启（v1.9.10）。

**文件**：`pdf_text.py`、`version.py`、`tests\_verify_incremental.py`、`版本记录\v1.9.10.md`

## v1.9.9 · 2026-11-12　代码审查第六批修复：M2 / M3 / M4 / M9 / G16（高优先级全部清零）

**依据**：《代码审查报告_20261111》第六批，收尾 G16。

| 条 | 问题 | 改法 |
|---|---|---|
| **G16**（高） | start_server.cmd 忽略启动检查退出码、恒成功；等待只 3 秒 | banner 失败 `goto :fail` + `exit /b 1`；`ping -n 6`（约5秒） |
| **M2**（中） | 停止/重置/继续直接覆盖写任务，与心跳交叉把"已停止"覆盖回"待处理" | 三处写统一走原子写 |
| **M3**（中） | 状态文件直接覆盖写，断电留截断 JSON | 抽 `atomic_write_json`（tmp+replace，可备份 .bak），task_patch 等统一 |
| **M4**（中） | 招标上传固定临时名，双浏览器互截断 | 临时名带 pid+线程 id |
| **M9**（中） | ocr_pages 不走 HEAVY_LOCK，与预热并发重复识别 | ocr_image 外层取 HEAVY_LOCK |

**验证**：新增 `tests\_verify_code_review_6.py`（7 项全通过）；回归 20 套全过；G16 已验证无 BOM+CRLF。

**生效**：改 `server.py`+`start_server.cmd`，服务端需重启（v1.9.9）。

**文件**：`server.py`、`start_server.cmd`、`version.py`、`tests\_verify_code_review_6.py`、`版本记录\v1.9.9.md`

## v1.9.8 · 2026-11-12　代码审查第五批修复：G8 / G9 / M1 / M5 / M6

**依据**：《代码审查报告_20261111》第五批（结论正确性 + 并发/安全）。

| 条 | 问题 | 改法 |
|---|---|---|
| **G8**（高） | 导入打分表用全新字典覆盖 `_录入.json`，人工确认分数无提示丢失 | 先 `load_entries` 合并，专家并集、只填空缺键；已有录入先备份 `.bak` |
| **G9**（高） | compare 总分口径混用（系统全项/专家比对项/差异比对项）自相矛盾；绕过小计=Σ得分护栏 | `总分.系统` 改比对项口径；`全项系统分` 单列；加 `结果自洽`/`自洽问题` 校验 |
| **M1**（中） | 提交闸门与 inflight 占位之间无锁，并发 POST 双过闸门 | 加 `SUBMIT_GATE_LOCK` 包住闸门+建批次+占位 |
| **M5**（中） | 任务 id 秒级时间戳，同秒批次互相覆盖 | 加微秒 `%f` |
| **M6**（中） | read_bid 投标文件参数无白名单，可写任意路径旁文件 | 校验属于 `project_bid_files`（完整路径/唯一 basename）否则 400 |

**验证**：新增 `tests\_verify_code_review_5.py`（6 项全通过）；回归 19 套全过。

**生效**：改 `expert_scores.py`+`server.py`，服务端需重启（v1.9.8）。

**文件**：`expert_scores.py`、`server.py`、`version.py`、`tests\_verify_code_review_5.py`、`版本记录\v1.9.8.md`

## v1.9.7 · 2026-11-11　修复：OCR 下拉选择后被 5 秒轮询复位

**现象**：OCR 面板下拉选中投标单位后，过几秒自动跳回默认，文件勾选也重置。

**根因**：v1.9.1 在 `loadUnits()` 末尾挂了 `loadOcrUnits()`，而 `loadUnits` 被
`setInterval(loadUnits, 5000)` 每 5 秒轮询 → 下拉每 5 秒重建一次。

**修复**：移除 `loadUnits()` 末尾的 `loadOcrUnits()`；删除投标单位回调补 `loadOcrUnits()`。
刷新时机收敛为 applyProject / 上传成功 / 删除单位 三处。

**生效**：只改 `ui/main.html`，Ctrl+F5 即可（v1.9.7）。

**文件**：`ui/main.html`、`version.py`、`版本记录\v1.9.7.md`

## v1.9.6 · 2026-11-11　代码审查第四批修复：G4 图像流惰性解压 + G5 Catalog 配平解析

**依据**：《代码审查报告_20261111》第四批，两条 PDF 解析核心，单独一批配真实 PDF 回归。

| 条 | 问题 | 改法 |
|---|---|---|
| **G4**（高） | `_inflate` 解压全部 FlateDecode（含图像原始像素），常驻 self.streams → 0xc0000142 | 图像流（`/Subtype`+`/Image`）跳过 FlateDecode，保留压缩字节；`pdf_images._unwrap` 按需自行解压（原有容错逻辑） |
| **G5**（高） | `/Pages` 固定 600 字节窗口找、漏掉后按对象号推页序 → 证据页序整体错位 | 配平解析 Catalog 字典找 `/Pages`；找不到抛 `ValueError`，删退化路径 |

**风险提示**：G5 后结构异常/加密/损坏的 PDF 会明确报错（此前静默错页序），报「无法定位 /Pages」即该文件本身异常。

**验证**：新增 `tests\_verify_g4g5.py`（6 项全通过：页数2/文字可抽/图像导出1张/page_summary2页）；回归 18 套全过。

**生效**：只改 `pdf_text.py`，服务端需重启（v1.9.6），界面无需 Ctrl+F5。

**文件**：`pdf_text.py`、`version.py`、`tests\_verify_g4g5.py`、`版本记录\v1.9.6.md`

## v1.9.5 · 2026-11-11　代码审查第三批修复：G3 / G6 / G7 / L5 / L6 / G12 / G15

**依据**：《代码审查报告_20261111》第三批（G4/G5 涉及 pdf_text 核心，单独留下批）。

| 条 | 问题 | 改法 |
|---|---|---|
| **G3**（高） | OCR 缓存 tmp 名固定、`.boxes.json` 非原子 | tmp 带 pid+线程 id；boxes 走 tmp+replace |
| **G6**（高） | 加密/截断 PDF 抽出 0 字符，与扫描件同形 | `PDF.__init__` 查 `/Encrypt` 抛错；`_inflate` 记失败对象号；`extract` 返回 `解压失败数`+质量"读取失败"档 |
| **G7**（高） | engine 无锁、ocr_boxes 不计 active | `_ENG_GATE` 双检锁；ocr_boxes 增减 active |
| **L5**（中） | `only_unit in fn` 子串过滤改错文件 | 精确匹配 `unit+'_复核结果.json'`（两处） |
| **L6**（中） | `_health` 只查第一册 | 遍历全部文件，item 加「文件」字段 |
| **G12**（高，必现） | 重复导入打分表早退链 resolve undefined | 早退返回 `{ok:true,已完成:true}` 哨兵；外层跳过轮询 |
| **G15**（高） | 提交抽取轮询失败无限重试、批次不存在静默 | 失败 20 次停+提示；批次不存在明确提示 |

**验证**：新增 `tests\_verify_code_review_3.py`（6 项全通过）；回归 17 套全过；`node --check` 0。

**生效**：服务端需重启 + 界面 Ctrl+F5（v1.9.5）。

**文件**：`ocr_text.py`、`pdf_text.py`、`server.py`、`ui/main.html`、`version.py`、`tests\_verify_code_review_3.py`、`版本记录\v1.9.5.md`

## v1.9.4 · 2026-11-11　代码审查第二批修复：K2 / G2 / G13 / G11 / G14 / M8

**依据**：《代码审查报告_20261111》第二批。

| 条 | 问题 | 改法 |
|---|---|---|
| **K2**（阻断） | 打分表"每 n 数字一组"切行，`span_text` 算了没用 → 数字流错位、分数记错单位 | `span_text` 含换行/跨度异常就跳过该组、滑动重试，返回 `跳过组` |
| **G2**（高） | 明细表只有表头无数据行时齐备性放行 | `行` 空直接阻断 |
| **G13**（高） | stopcheck 读失败当"已停止"，瞬时读失败中止整单 | status 重试 3 次返回 `__parse_error__`；stopped 不当已停止；task_patch 原子写 |
| **G11**（高） | 导出直写目标，失败留半成品截断旧件 | docx/pdf 先写 `.tmp` 再 `os.replace`，失败删临时件 |
| **G14**（高，我 v1.9.2 引入） | OCR 轮询切项目不清 timer、服务重启后死循环 | timer 模块级变量；开始前/切项目清；加 60 次兜底 |
| **M8**（中） | 归档闸门不复算数字自洽，手工改过的结果可归档 | 抽 `total_consistency_errors` 公共函数，归档前对每家重算拦截 |

**验证**：新增 `tests\_verify_code_review_2.py`（14 项全通过）；回归 16 套全过。

**生效**：服务端需重启 + 界面 Ctrl+F5（v1.9.4）。

**文件**：`expert_scores.py`、`evidence_spec.py`、`stopcheck.py`、`export_docs.py`、`server.py`、`ui/main.html`、`version.py`、`tests\_verify_code_review_2.py`、`版本记录\v1.9.4.md`

## v1.9.3 · 2026-11-11　代码审查第一批修复：K1 空结果不固化 + G1 结单精确匹配 + G10 出处保留册名

**依据**：《代码审查报告_20261111》（用户让按报告改）。先改三条会流出错误结论的。

| 条 | 问题 | 改法 |
|---|---|---|
| **K1**（阻断） | `ocr_image` 解码失败返回 `''`，与"无字"同形；空结果写缓存被当命中 → "读不到"被写成"无依据" | 解码失败返回 `None`；只有非空结果才写缓存（加 `状态:ok`）；`_read_cache` 空文字视为未命中并删缓存；`server.py:1727` 兜 None |
| **G1**（阻断） | `_finalize` 用子串匹配挑结果文件，unit 空时取排序第一份 | unit 空→400；精确匹配 `unit+'_复核结果.json'`；匹配不到 404 列候选 |
| **G10**（高） | `audit_citations` 修正整串覆盖出处，丢掉 v1.9.0 的册名前缀 | 按册加载正文（`vol_lines`）；`has_text(pg,vol)`；修正只 `re.sub` 重写 `册名?pN（文字层/OCR）` 标签，册名与描述保留 |

**验证**：新增 `tests\_verify_k1.py`（损坏文件→None、空缓存删除、非空缓存命中）、
`tests\_verify_g1.py`（子串同名别家不误读、unit 空 400、精确匹配 200）、
`tests\_verify_g10.py`（册名「技术册」保留、标签改 OCR）；回归 13 套全过。

**生效**：改 `ocr_text.py`+`server.py`，需重启服务（v1.9.3）。

**文件**：`ocr_text.py`、`server.py`、`version.py`、`tests\_verify_k1/g1/g10.py`、`版本记录\v1.9.3.md`

## v1.9.2 · 2026-11-10　评分结果界面逻辑：单位表显示 OCR 状态 + OCR 面板实时进度

**诉求**：「开始复核」前看不出每家 OCR 识别到哪了，OCR 与复核的衔接不清楚。

**改动**

| 层 | 内容 |
|---|---|
| 后端 `/api/units` | 新增 `文件数 / 需OCR页 / 已OCR页 / 已导页 / OCR完成`；`文件大小MB` 改为所有文件之和 |
| 前端单位表 | 「状态」列下加 OCR 状态小字：`OCR 未导页 / OCR 256/433 页 / OCR 完成 / 无需 OCR` |
| 前端 OCR 面板 | 点「开始 OCR」后每 3 秒轮询 `/api/prewarm`，显示 `识别中 x/y 页（%）`；完成后自动刷新文件清单与单位表；全文字层时直接提示无需 OCR |

**实测**（白云项目）：文件数 2、13.5 MB、需 OCR 433 页、已 OCR 256 页（后台识别中）。

**验证**：回归 12 套全过。

**生效**：界面 Ctrl+F5；服务端需重启（v1.9.2）。

**文件**：`server.py`、`ui/main.html`、`version.py`、`版本记录\v1.9.2.md`

## v1.9.1 · 2026-11-10　修复：上传投标文件后「OCR 识别」下拉不刷新

**现象**：新建项目→保存→上传两个 PDF 后，OCR 面板下拉为空，选不到投标单位。

**根因**：`loadOcrUnits()` 只在 `applyProject()` 里触发；上传投标文件走的是
`loadBids + loadUnits`，没调 `loadOcrUnits()`。后端 `/api/units`、`/api/bid_files` 实测正常。

**修复**：① 上传成功回调补 `loadOcrUnits()`；② `loadUnits()` 末尾统一挂 `loadOcrUnits()`
（覆盖删除单位/数据重置等其它触发点）。

**验证**：`node --check` 0；后端实测该项目 1 家单位 / 2 个文件（技术投标文件 432 页、预计 15.1 分钟）。

**生效**：只改 `ui/main.html`，Ctrl+F5 即可，服务端无需重启。

**文件**：`ui/main.html`、`version.py`、`版本记录\v1.9.1.md`

## v1.9.0 · 2026-11-10　多文件 OCR：一家单位多份文件的分册勾选识别 + 册名出处

**问题**（用户）：一家单位上传多个文件（商务册/技术册…）时，OCR 如何处理？——查证结果是**只有排序第一个被处理，其余静默忽略**（中水珠江技术册漏审就是此因）。

**客户口径（定死三条）**：①册名＝文件名去扩展；②OCR 范围由客户勾选、默认全选、取消＝不识别；③未参与文件在界面与结果里加提醒。

**改动**

| 层 | 内容 |
|---|---|
| 后端工具 | `pick_bid_files(up)` 返回排序文件列表；`bid_file_info(fp)` 单文件详情（页数/无文字页/已OCR/预计分钟） |
| 接口 | 新增 `GET /api/bid_files?project=&unit=`；新增任务 `ocr_files`（对勾选文件逐个抽正文→导页→预热，未勾选不碰） |
| 提交 | `_submit_request` 的 `units[d]` 改为文件列表；`_submit_worker` 逐册抽正文+导页，任务 JSON 增 `文件清单`+`册详情`（`投标文件/正文/扫描页` 仍指第一册，向后兼容） |
| OCR | `_ocr_prewarm` 多文件；`ocr_pages` 增 `文件`/`册` 参数 |
| 唤醒 | 消息新增【册清单】：出处必须写「册名+p页码」 |
| 前端 | 评分结果模块新增「OCR 识别」面板：选单位→列出文件 checkbox（默认全选）→开始 OCR |
| 文档 | `复核方法.md` 规则 3-前：多册出处 `商务册p12（文字层）`，单册也带册名 |

**验证**：新增 `tests\_verify_multifile.py`（13 项全通过，含单文件回归"文件清单长度1、正文仍是字符串"）；回归 12 套全过。

**生效**：重启服务 + Ctrl+F5（v1.9.0）。

**文件**：`server.py`、`ui/main.html`、`复核方法.md`、`version.py`、`tests\_verify_multifile.py`、`版本记录\v1.9.0.md`

## 2026-11-05　归档旧文档《修改清单与工作思路》（不进版本号）

**问题**（用户）：工作区根目录的 `修改清单与工作思路.pdf` 还需要保留吗？

**核查结论：不必留在根目录，但也不删 —— 移到 `_归档\旧文档\` 留作物证。**

| 事实 | 数据 |
|---|---|
| 生成时间 | 2026-10-25（v1.0 时代，现 v1.8.4） |
| 页数 / 体积 | 4 页 / 280.7 KB |
| 文字层 | **无**（`pdf_text` 只抽出 3 个字符）→ 不可搜索、不可复制 |
| 内容是否被取代 | 五章全部有现行对应：工作思路→`完整工作流.md`；修改清单→`变更记录.md`；复核实务口径→`通用口径.md`/`复核方法.md`；文件清单→`目录说明.md`；遗留事项→`待解决问题.md` |

**执行**

| 动作 | 结果 |
|---|---|
| ① `修改清单与工作思路.pdf` | `git mv` → `pipeline\_归档\旧文档\` |
| ①′ 同源 `修改清单与工作思路.html` | 一并 `git mv` 归档（同一份文档的 HTML 版） |
| ② `ops\_make_pdf.py` | `git mv` → `_归档\旧文档\`，并在文件头加"已归档/内容去向/误跑会覆盖根目录旧 PDF"说明 |
| ③ `目录说明.md` | 目录表补 `_归档\旧文档\` 说明：只做物证、不再维护，新文档一律写进 `pipeline\` 根目录 |
| ④ `通用口径.md` | 旧文档里唯一没被覆盖的口径 **"金额是合同额还是结算额"** 并入新增 **D5**（金额口径 + 时间口径） |
| ⑤ `ops\_audit_scripts.py` | 删掉 `_make_pdf.py` 的映射（文件已归档），改为一行注释说明去向 |

**顺带纠正**：跑 `_audit_scripts.py` 会**重写** `脚本清单与存放规划.md`（183 行手工内容被覆盖），
本次已 `git checkout` 还原。以后要跑审计脚本前先备份这份文档，或只在归档提交前跑。

**未动**：工作区根目录里用户自己另存的 `数据安全的问题.pdf` / `.pptx`（是我上次交付的两份文件的重命名副本）。

## v1.8.4 · 2026-11-05　项目信息：保存后显示「保存成功」+「路径」；未选项目时回到初始态

**要求**（用户）：①状态栏保存后显示"保存成功"+"保存路径"；②右上角下拉停在「选择项目」时，
项目信息状态栏应是初始态，不该显示其他项目的保存信息。

**改动**（只改 `ui/main.html`）

| 位置 | 内容 |
|---|---|
| 新增 `saveMsg(box, r)` | 两行渲染：`保存成功` / `路径：<项目信息.json 全路径>`（服务端 `_save_project` 本来就返回 `文件`，直接用它）；长路径 `word-break` 折行 |
| 保存失败 | 先 `innerHTML=''` 再写红字，避免残留上一次成功时的两行 |
| 新增 `pjMsgReset()` | 清空 `#pmsg2` 的内容与颜色 |
| `applyProject()` | 切项目时 `pjMsgReset()` + `loadProjects()`——**切回「选择项目」也走这条路** |
| `loadProjects()` | 改为按当前项目渲染：未选项目→只有一句引导（不再列出各项目目录）；已选→只显示该项目 名称/编号/状态 + 路径；填了名未保存→提示"尚未保存到磁盘" |

**根因说明**：`#plist` 原来把**所有**已保存项目逐行列出（含 `目录：D:\…`），
在未选项目的默认页面上看起来就像"已经选了一个项目"，所以用户觉得状态栏在显示别人的保存信息。

**验证**：新增 `tests\_verify_projinfo_ui.py`（14 项静态断言全通过，含"旧写法已移除""未选项目不再拼目录"）；
回归 9 套全过；`node --check` 退出码 0。

**生效**：界面 Ctrl+F5（无需重启服务）。

**文件**：`ui/main.html`、`version.py`、`tests\_verify_projinfo_ui.py`、`版本记录\v1.8.4.md`

## 2026-11-04　给 py.cmd / stop_server.cmd 也加中文注释（含一次事故与回滚）

**要求**（用户）：`stop_server.cmd`、`py.cmd` 同样加中文注释。

**踩了一个坑（已回滚，值得记）**：第一版补丁是用 `py.cmd` 跑补丁脚本去改 `py.cmd` 自己——
`cmd.exe` 是**按字节偏移往下读批处理文件**的，边跑边改导致它读到错位内容，
控制台开始**无限刷** `'出码原样透传给调用方…' is not recognized` 碎片，看不出原因。
处置：`job_kill` 停掉 → 从 `_归档\20261103\py.cmd.bak_before_cn` 还原 → 用
**`python.exe` 直接跑**补丁脚本重做。教训写进 `目录说明.md` 维护约定第 7 条。

**改动**

| 文件 | 行数 | 内容 |
|---|---|---|
| `stop_server.cmd` | 19 → 23 | 端口参数说明、`ops\_stop_port.py` 按端口结束进程（不是杀所有 python）、只停服务不动数据 |
| `py.cmd` | 28 → 30 | 顶部补 `chcp 65001`（原来没有，中文注释没法安全放）；说明"为何要用 cmd 重定向而不是捕获 stdio"、`py_last.log` 读法、退出码透传；把原来的 `内存闸门（需 < 700 MB…）` 改写成不含 `<` 且补一句"内存见底返回 3" |

**验证**

| 检查 | 结果 |
|---|---|
| 编码 | 两个文件均 UTF-8 **无 BOM**、**裸 LF = 0** |
| 注释合规 | 中文注释全部在 `chcp` 之后、不含 `\| & > < %`（脚本内断言 + 事后 grep 双查） |
| **py.cmd 功能** | 造 `_t_pycmd.py`：写文件 + 打印中文 + `sys.exit(7)` → 退出码 **7** 原样透传、`py_last.log` 中文正常、marker 文件生成 ✅ |
| **stop_server.cmd 功能** | 实跑（8767 无人监听）→ 打印 `Stopping …`、`没有进程在监听 8767`、退出码 0 ✅ |
| `start_server.cmd` | 未再改动（4595 字节 / 91 行，此前的干跑结论仍有效） |

备份：`_归档\20261103\py.cmd.bak_before_cn`、`stop_server.cmd.bak_before_cn`。

## 2026-11-04　给 start_server.cmd 加中文注释（不改行为，不进版本号）

**要求**（用户）：给启动脚本加注释。注意：目录里**没有** `start_server.py`，
启动器是 `start_server.cmd`（Python 主程序是 `server.py`）。

**先做了两项实测**（因为 `.cmd` 里的中文一直是雷区）：

| 试验 | 结果 |
|---|---|
| 中文注释写在 `chcp 65001` **之前** | ❌ 崩：后面的 `goto` 被吃掉一个字符，报 `'oto' is not recognized`，退出码 255 |
| 中文注释写在 `chcp 65001` 之后、但含竖线 `\|` | ⚠ 脚本能跑完，但控制台冒出 `'，脚本继续执行' is not recognized` 碎片——`rem` 保护不了管道符 |
| 中文注释在 `chcp` 之后、不含 `\| & > < %` | ✅ 干净通过 |

**改动**：`start_server.cmd` 从 76 行扩到 91 行，新增中文注释块覆盖：
`ENABLE_WAKE` / `ENABLE_AUTO_SESSION` / `OCR_ENGINE` / `PYTHONIOENCODING` 四个开关的作用与改法、
唤醒目标检查、端口占用检查、日志轮转、`-u` 与 `--host 0.0.0.0` 的用意、为何用 `ping` 当 sleep。

**验证**

- 编码：UTF-8 **无 BOM** + CRLF，**裸 LF = 0**，非 ASCII 字节 1167；
- 注释自检：所有中文行都在 `chcp` 之后、且不含 `| & > < %`（脚本内断言）；
- 解析探针：用"原前缀 + 全部注释行 + echo PARSE_OK"跑一遍 → `PARSE_OK`，退出码 0，**无 stderr 碎片**；
- 逻辑干跑：把 `start "" /min …` 换成 echo 后整脚本跑通，唤醒目标解析、端口检查、日志轮转、
  banner 全部正常，退出码 0。

**文档**：`目录说明.md` 维护约定第 5 条后补第 6 条，把上面三条实测结论写死（含探针验证法）。
备份：`_归档\20261103\start_server.cmd.bak_before_cn`。

## v1.8.3 · 2026-11-04　唤醒后卡死的兜底（心跳 / 唤醒未响应 / 重发上限 / 已完成可重置重审 / 看门狗）

**背景**（用户）：唤醒会话之后模型卡死，后续工作逻辑要完善；另确认「继续」对已完成任务无效
（`queue_resume` 只接受 已停止/已取消/失败），要重做必须先重置。

**改动**

| # | 内容 |
|---|---|
| 1 | **任务心跳**：agent 每次带 `id` 调 `/api/run`，`task_touch()` 刷新任务 `最后活动` |
| 2 | **状态标注**（`queue_list`）：待处理超 `WAKE_GRACE_MIN`(8) 分钟 → `唤醒未响应`+`已等待分钟`；处理中无进展 ≥ max(15,宽限) → `无进展`；≥ `QUEUE_STALE_MIN`(120) → `疑似僵死` |
| 3 | **重发上限**：`queue_wake` 记 `唤醒次数`，达 `WAKE_MAX_TRIES`(3) → 429 并建议"换会话 / 重置"；界面按钮置灰「重发已达上限」 |
| 4 | **已完成可重置**：`queue_reset` 支持 `已完成`，须 `确认覆盖=true`；先把旧结果复制到 `复核报告\_历史\<单位>_复核结果_<时间>.json`，再置回待处理、唤醒次数清零 |
| 5 | **看门狗**：`rescue_loop` 每 `RESCUE_TICK`(120s) 巡检——待处理超时自动重发（每轮≤2 个、≤`WAKE_MAX_TRIES`）；处理中僵死**只记日志不改状态**；日志 `work\rescue_log.json`（≤300 条），`GET /api/rescue` 可查，`rescue_run` 可手动跑（`唤醒:false` 干跑） |
| 6 | 启动横幅新增"兜底"一行；`AUTO_RESCUE=0` 可关闭 |

**为什么僵死任务不自动重置**：一旦 agent 其实还活着，自动重置会让两家同时判分并互相覆盖结果。
自动兜底只做"重发唤醒"，状态变更留给人。

**验证**：新增 `tests\_verify_rescue.py`（23 项全通过，含"心跳刷新""两类标注""429 上限"
"确认覆盖后才归档旧结果""僵死任务状态不被自动改"）；回归 11 套全过。

**生效**：需重启服务（v1.8.3）。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_rescue.py`、`版本记录\v1.8.3.md`

## v1.8.2 · 2026-11-04　会话徽标显示该会话使用的模型（只读）

**背景**：复核会话默认模型是 DSH 的 `dsh-agent-default-model` 插件配的
（`deepseek-official / deepseek-flash`）；我们的 `session/create` 只传 workspaceId/cwd/title，
**程序里既不能指定也不能改**模型。所以改为**显示**出来，复核前一眼可确认。

**改动**

| 位置 | 内容 |
|---|---|
| `server.py` | 新增 `session_model(sid)`：只读 `%APPDATA%\dsh-desktop\harness\storages\session_projcache\sessions\<sid>.json` 的 `record.rows.modelSelection.val.lastUsed` |
| `session_health()` | 返回新增 `模型 / 推理强度 / 服务商 / 模型来源`（lastUsed 为空时说明"将使用 DSH 默认模型"） |
| `ui/main.html` | 徽标文案追加 `· deepseek-flash(high)`；悬停详情加"模型 / 来源 / 怎么改"三行；结项分支也显示默认会话模型 |

**实测**：西洲北路 → `session-a7ea0973…`，`deepseek-flash / high / deepseek-official`，
来源"该会话上次使用的模型"；不影响原有体检字段（状态、上下文占比 58.9%）。

**验证**：新增 `tests\_verify_model_badge.py`（13 项全通过，含"未知会话不报错""能读别的服务商"
"没写推理强度也不崩"）；回归 10 套全过。

**生效**：界面 Ctrl+F5；服务端需重启（v1.8.2）。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_model_badge.py`、`版本记录\v1.8.2.md`

## v1.8.1 · 2026-11-04　修复「生成汇总 → Failed to fetch」+ 折算同名项重复计入

**现象**（用户）：评分结果模块点「生成汇总」，提示「失败：Failed to fetch」。服务端日志无对应请求记录。

**根因**：服务端抛异常后直接断连接，浏览器拿不到响应 → `Failed to fetch`。堆栈：

```
server.py _archive: (it.get('出处') or '—').replace('|','/')
AttributeError: 'list' object has no attribute 'replace'
```

西洲北路「中交一航」结果的 `出处` 是**数组**（早期 agent 写法），按字符串处理即崩。

**修复**

| # | 内容 |
|---|---|
| 1 | 新增 `as_text()`：数组按「、」连接、None→''、dict→JSON |
| 2 | `_archive`、`check_cite`、`auto_pending_reason`、`项目要点` 共 6 处改用 `as_text()` |
| 3 | `do_GET`/`do_POST` 包 try/except，异常返回 **500 JSON**（含异常末行）——以后不会再只剩一句 Failed to fetch |
| 4 | `finalize` 把 `出处/依据/待核原因/名称/连带说明` 规整成文本再写回 |

**顺带修的折算错误**：折算满分原为 23.56（应 19.08）。两处原因：
①「工程研发能力」在商务 20 分、技术 4 分各一条，只按名称匹配把 20 分算进技术组（36→52）；
②结果里写「工程研发能力（施工）」、标准里写「工程研发能力」，匹配不上（少算一项）。
改法：新增 `pair_group()` 做一对一配对（名称+分值 → 前缀包含 → 仅名称 → 分值唯一），
`weighted_detail()`（结单）与 `_archive()`（汇总）统一使用。

**实测**（西洲北路）：折算满分 19.08 = 100×9% + 36×28%；三家 19.08 / 19.08 / 17.82；
汇总标题「客观分 19.08 分制」；汇总生成返回 200。

**验证**：新增 `tests\_verify_archive_fix.py`（10 项全通过）；回归 10 套（p2_fixes、s234、
weight_summary、g4_summary、totals_guard、pending_reason、parse_semantics、ocr_api、batch1、batch4）全过。

**生效**：需重启服务（v1.8.1）。

**文件**：`server.py`、`version.py`、`tests\_verify_archive_fix.py`、`版本记录\v1.8.1.md`

## v1.8.0 · 2026-11-04　P2 六条全清（S6～S11）

| 编号 | 改动 |
|---|---|
| S6 | `autoscore.find_rows` 支持**跨行匹配**（日期行 ±2 行内找金额行）、允许金额与日期之间夹 `万元/万/元`、加日期与金额**合理性过滤**；`cross=False` 可回旧行为。实测全库命中 158 → 206 行；西洲北路 `autoscore_check` 由「12/12 无法复算」变「4 差异 / 8 无法复算」，差异新增 `方向`（规则多＝复核可能漏算 / 规则少＝扫描件数不到） |
| S7 | 界面上传区提示 `.doc` 只能近似抽取、建议另存 `.docx`；`操作教程.md` §四 同步 |
| S8 | `/api/engine` 参考吞吐改为优先取 `work\ocr_stats.json` 的本机实测值，回落常量时新增 `参考页每分来源` 字段说明来源 |
| S9 | `pdf_images.export()` 返回 `统计.乱码页`（页码数组）并随 `.pages.json` 落盘；汇总新增「五之一、文字层乱码页」按单位列页码 |
| S10 | `完整工作流.md` §六 新增「删除一个会话（标准步骤）」，并说明 `ops\_del_session.py` 会清目录+索引+投影缓存 |
| S11 | 初始化 git 仓库：`git init -b main`、182 文件、commit `a98e551`、`tag v1.7.9`；`.gitignore` 扩到 `_归档/`、日志、页图目录。**禁止 push 远程**（涉密） |

**验证**：新增 `tests\_verify_p2_fixes.py`（17 项全通过）；回归 12 套全过（p2_fixes、s234、
totals_guard、pending_reason、parse_semantics、weight_summary、g4_summary、ocr_api、batch1～4、wake_msgs）。

**生效**：服务端需重启（v1.8.0）；界面 Ctrl+F5。

**文件**：`autoscore.py`、`server.py`、`pdf_images.py`、`ui/main.html`、`完整工作流.md`、
`操作教程.md`、`version.py`、`.gitignore`、`tests\_verify_p2_fixes.py`、`版本记录\v1.8.0.md`

## v1.7.9 · 2026-11-04　S2 汇总新鲜度 + S3 待核原因结构校验 + S4 折算落到结果与标题

**S2（归档闸门）**：原先只判"汇总文件存在"。现在 `_project_check_data` 要求
`复核结果汇总.md` 的 mtime 晚于所有 `_复核结果.json`（容差 1s），否则缺口里写
`汇总已过期：N 家结果在汇总之后改过（…），请重新生成汇总`；`/api/busy` 增 `汇总过期` 字段。

**S3（结单闸门）**：原先只判非空。新增 `check_pending_reason()`：必须三行
`要点：/出处：/疑问：`，且出处含页码（`p\d+`）、疑问 ≥ 12 字；不符 400 并逐项列出缺什么。
**兼容旧数据**：历史自由文本 ≥ 12 字放行——实测 38 个待核项全部通过（含 13 字的"卷内无任何人员获奖材料。"）。

**S4（折算落地）**：
- S4a：启用权重时汇总 H1 → `# 复核结果汇总（客观分 X 分制 · 不含主观与价格分）`，
  X 由评分标准的权重算出（无默认值）；导出 PDF/docx 沿用该 md，故导出件也带口径；
- S4b：`finalize` 按权重算一遍并写回结果 JSON（顶层 `折算得分/折算满分/折算[]`，逐项 `折算得分/折算权重`）。

**验证**：新增 `tests\_verify_s234.py`（13 项全通过）；回归 batch1/4、g4_summary、weight_summary、
ocr_api、parse_semantics、pending_reason、totals_guard 全过；真实项目 38 个待核项全通过 S3。

**生效**：需重启服务（v1.7.9）。

**文件**：`server.py`、`version.py`、`tests\_verify_s234.py`、`版本记录\v1.7.9.md`

## v1.7.8 · 2026-11-04　结单加「数字自洽」护栏：小计=Σ得分、满分=Σ分值（S1a）

**为什么加**：界面上的"总分"是 agent 自己写的 `小计`，界面→汇总→折算→归档清单→任务回填全部直接用、从不重算；
`评分[].得分` 只在明细表展示。写错一次没人能发现。体检显示目前 22/22 自洽，所以这是**护栏**，防"下一次"。

**改动**：`_finalize()` 在原有校验前加两条算术校验（容差 0.01）——

```
Σ 评分[].得分 == 小计
Σ 评分[].分值 == 满分
```

不通过 → 400，报出两个数与差值，**且不改队列状态**；改正后重调即可。

**验证**（新增 `tests\_verify_totals_guard.py`，6 项全通过）

- 小计 12 ≠ Σ得分 11 → 400，提示含两个数与差值；
- 满分 20 ≠ Σ分值 15 → 400；
- 自洽 → 200；
- **回归：真实项目 22 家逐家校验全部通过**（不误伤）。

另跑 pending_reason / parse_semantics / weight_summary / ocr_api / batch1 / batch4 全部通过。

**生效**：需重启服务（v1.7.8）。

**文件**：`server.py`、`version.py`、`tests\_verify_totals_guard.py`、`版本记录\v1.7.8.md`

## 2026-11-04　S1 体检后重新定级：P0 清零，拆成 S1a（护栏）/ S1b（依据数字）

**用户疑问**：S1「结单不校验小计 = Σ各项得分」具体指什么？每家复核都有总分出来。

**做了一次全量体检**（`_audit_totals.py`，只读）：

| 检查 | 结果 |
|---|---|
| 7 个项目 22 家：`小计 − Σ评分[].得分` | **22/22 全部为 0.00** —— 没有实例 |
| 项得分 vs 依据里写的数字 | **3 处命中**：中水珠江 序2（得分 2.0 / 依据末写 4.0）、华农 序2（0.0 / 2.0）为真矛盾；荔天 广西建工 序3（0.9 / "若…则得 0.3 分"）是条件句误报 |

**结论与文档调整**

- 解释清楚这两个数：`小计` 是 agent 自己写的合计，界面/汇总/折算/归档**全部直接用它，从不重算**；
  `评分[].得分` 只在明细表展示——所以"合计与逐项"是否一致，链路上没人验。
- 但实测全对 → 这条不是"正在发生的 bug"，是**缺一道护栏**。
  - **S1a**（`小计=Σ得分`、`Σ分值=满分`）→ 等级由 P0 降为 **P2**，零误伤、可随手加；
  - **S1b**（得分 vs 依据数字）→ 确实抓到 2 例真残留，定 **P1**，但规则必须排除"若/如/则得"条件句，
    先做成只读报告再考虑阻断。
- 总览随之改为：**P0 = 0**、P1 = 5、P2 = 7；建议处理顺序首项改为 S1b。

## 2026-11-04　文档去项目化：权重数字不再写死（只讲机制，数字由客户填）

**要求**（用户）：评分标准的权重每个项目都不一样、由客户填写，**不要把具体数字写死在《完整工作流》里**，容易产生误会。

**改动**

| 文件 | 改了什么 |
|---|---|
| `完整工作流.md` §四 | 删掉"商务 9% / 技术 28% / 折算满分 9.00 / 10.08 / 方案 21 分 / 价格 42 分"整张示例表；改为只讲机制（权重由客户按招标文件填、不要求合计 100、折算=得分×权重、不归一化），并把口径提醒写成"客观分 X 分制，X 由权重算出，不同项目不同" |
| `操作教程.md` §五 | 删掉"（如西洲北路：商务 9%、技术 28%）"与 `19.08 / 100`、`Σ项 36 × 28% = 10.08` 这类具体数；改为 `折算满分合计 A / 100`、`Σ项 N × 权重 W%` 的占位写法，并补一句"折算满分合计通常小于 100，差额是主观分与价格分，不是算错" |
| `评分标准权重设计建议.md` | 顶部加醒目声明：文中 9%/28%/10.08/37 分**只是西洲北路这一项目的算例**，实际权重由客户按各自招标文件填写，不得当通用值 |

**核对**：`完整工作流.md`、`操作教程.md` 里已无 `9%／28%／10.08／19.08／37 分／21 分／42 分／36 分` 等具体权重数字；
程序中也没有任何默认权重（`权重` 只从 `评分标准.json` 读，未填即不参与折算）。

## 2026-11-04　三份旧 PDF 改写为 markdown 并同步到 v1.7.7（不进版本号）

**要求**（用户）：把工作区根目录的「待解决问题」「操作教程 v1.0.0」「完整工作流 v1.0.0」三份 PDF
同步更新，改成 md 格式放到 `pipeline\`。

**做法**：三份 PDF 是 **ReportLab 生成、无文字层**（`pdf_text` 只抽出 1~3 字，`page_summary` 显示无图无字），
无法直接抽取。改用它们的**生成脚本**作源：`ops\_make_wf_pdfs.py`（完整工作流 + 待解决问题）
与 `ops\_make_tutorial_pdf.py`（操作教程），按当前实现重写为 md。

**产出**

| 文件 | 规模 | 主要更新 |
|---|---|---|
| `pipeline\完整工作流.md` | 164 行 | 十步流程加上"提交中登记""stopcheck"；新增「权重折算」「免外部调用约定」两节；可观测点补 `/api/busy`、`/api/session/health`、`/api/submit/last`；目录地图补 `tests\`、`ops\`、`_归档\` |
| `pipeline\操作教程.md` | 167 行 | 保存即解析（无"解析"按钮）、无"识别计划"按钮、新增「权重折算怎么填」；FAQ 补 `0xC0000142`、授权弹窗、提交中、疑似僵死、finalize 拦待核原因；配置项补 `OCR_MAX_COMMIT_MB`、`QUEUE_STALE_MIN`、`ENABLE_AUTO_SESSION` |
| `pipeline\待解决问题.md` | 101 行 | **按用户澄清重定义范围**：只收"系统/流程缺陷"，不含"某项目某家待核/判分异议"；用 S1~S11 编号，每条带影响/证据（代码行号）/建议/等级；新增"已知取舍（不算缺陷）"与"存量数据修正（与本清单无关）"两节 |

**范围澄清（用户第二次指示）**：`待解决问题` 指**系统流程本身的 bug**，不是投标文件的复核待办。
据此把原稿里的"华农结果矛盾"从 P0 缺陷降为**存量数据修正**（附在第六节），
真正的 P0 改为它暴露的系统缺口：**结单不校验"小计 = Σ各项得分"**。

| 编号 | 缺陷 | 等级 |
|---|---|---|
| S1 | 结单不校验"小计=Σ得分"，矛盾结论可归档 | P0 |
| S2 | 归档只判"汇总文件存在"，不判是否最新 | P1 |
| S3 | 待核原因只判非空，三行结构不校验 | P1 |
| S4 | 权重折算没落到结果 JSON 与导出标题 | P1 |
| S5 | 复核仍依赖人工切会话权限（违反"全在前端完成"） | P1 |
| S6~S11 | 规则复算失效／`.doc` 近似抽取／吞吐硬编码／乱码阈值／删会话靠脚本／无版本库 | P2 |

**顺带发现（已写进待解决问题 P1-3）**：v1.7.1 的版本说明里写"汇总标题改为客观分 37 分制"，
实际只加了"计分口径"行与折算列，**H1 标题仍是"复核结果汇总"**——还没做，列进待办。

**验证**：三份文档章节完整（10／12／7 节）；临时抽取脚本已归档到 `_归档\20261103\`；
根目录的三份旧 PDF 保持原样未删（如需清理由用户决定）。

## v1.7.7 · 2026-11-04　评分标准解析口径改正：规则可复算 / 需读文判定（agent）

**用户反馈**：保存评分标准显示「共 25 项；可自动 5 项 / 87 分，**需人工 49 分**」——
实际上 agent 完全能自主打分，不需要人工。

**定性**：原口径描述的是"autoscore 正则能不能算分"，却写成了"要不要人"。20 项职称/工龄/证书类
被判"需人工"，其实只是正则算不出，agent 读材料就能判。

**改动**

| 项 | 内容 |
|---|---|
| 口径 | 「可自动」→ **规则可复算**；「需人工」→ **需读文判定（agent）** |
| 每项新增 | `判定方式`（计数式/分级计数式/条件判定式/主观分档/缺文本）、`判定方`（规则可复算/agent读文）、`需读字段`（15 类通用关键词推断） |
| 保存提示 | 改为：`解析完成：N 项 / X 分 —— 规则可复算 A 项/B 分（复核后自动交叉校验）；需读文判定 C 项/D 分（读证书/工龄等材料，由复核 agent 判定，不需要人工）` |
| 新任务 | `autoscore_check`：①算术自检（不需正文，全部项目可跑）：得分>分值、计数式是否单项分整数倍或封顶、分级项能否由档位相加；②正文复算（能找到"金额+日期"行时才出结论） |
| 重构 | `parse_rules` 抽成 `_parse_rules` 方法（行为不变，便于测试） |
| 修复 | `READ_FIELD_HINTS` 一处正则括号不平衡（会抛 re.error） |

**通用性**：`tests\_verify_parse_semantics.py` 遍历**全部真实项目**的评分标准，逐项校验
`判定方式/判定方/需读字段` 均存在且类型正确。

**验证**（18 项全通过，另九套旧验收仍全过）

- 4 类项判定方正确；职称→需读"职称等级"、工龄→"工作年限"、业绩→"金额"；
- 报告含新字段且保留旧字段；判定方式里无"需人工"；
- 算术自检抓到"3 分不是 2 分的整数倍"；
- 界面无"可自动 N 项"，逐项显示"需读："。

**真实数据**：西洲北路 25 项/136 分 → 规则可复算 5 项/87 分、需读文 20 项/49 分；
`autoscore_check` 检查 12 项，算术可疑 0，无法复算 12（正文无"金额+日期"行，属正常）。

**生效**：界面刷新即可；服务端需重启（v1.7.7）。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_parse_semantics.py`、`版本记录\v1.7.7.md`

## v1.7.6 · 2026-11-04　移除「识别计划」按钮（展示内容 ≠ 实际识别内容）

**用户质疑**：既然按钮点出来的和"实际会识别哪些页"不是同一套，为什么还要保留？——同意，删掉。

**查证**（三条路径三套口径）

| 路径 | 取样逻辑 | 真识别？ |
|---|---|---|
| 按钮 → `ocr_plan` → `review_plan.plan()` | 章节「分值÷图片数」排序 | ❌ 只出计划，不落盘 |
| 提交复核自动预热 → `pick_key_pages()` | 正文锚点关键词 + 其后 N 页 + 结果引用页码 | ✅ 实际在跑 |
| `read_bid` → 内部 `review_plan` | 按优先级分段 | ✅ 真识别（唯一真实消费者） |

于是按钮：描述的不是将要发生的事、没有执行出口、每次重算不落盘。

**改动**

- 删 `ui/main.html` 的「识别计划」按钮（1 行）；
- 删其面板渲染 JS（`planPanel`，54 行）；
- **保留**服务端 `ocr_plan` 任务与 `review_plan.py`（`read_bid` 依赖）；
- `复核方法.md` §七 增加提示：**计划 ≠ 预热，两套口径别混用**；要确保某几页被识别，用 `ocr_pages` 明确指定。

**验证**：`btnOcrPlan`/`planPanel`/`ocr_plan` 残留引用 **0 处**；`node --check` 退出码 0；服务端未改逻辑、编译通过。

**生效**：刷新界面即可。

**文件**：`ui/main.html`、`复核方法.md`、`version.py`、`版本记录\v1.7.6.md`

## v1.7.5 · 2026-11-04　待核原因改为三行（要点 / 出处 / 疑问），去掉「自动生成」标记

**用户反馈**：v1.7.4 生成的五段式"① 谁 ② 材料（判分标准全文）③ 出处 ④ 置信度 ⑤ 卡点（依据末段…）"
太长、信噪比低，后面还挂了 `[自动生成（v1.7.4）]`；**以后只要把要点、出处、疑问写清楚就行，标记不要**。

**改动**

| 位置 | 内容 |
|---|---|
| `server.py:auto_pending_reason` | 改为固定三行：`要点：<项+分值+得分>——<一句话材料>` / `出处：<页码+文字层/OCR>` / `疑问：<要人判什么>` |
| 疑问生成优先级 | ①"按…注N/规定/口径"原文 → ②"见未决项 N" → ③未得满分 → ④满分但置信度中/低（需核原图）→ ⑤满分且高置信（确认材料齐备） |
| `_fix_pending` | 不再写 `待核原因_来源`；新增 `覆盖=true` 重写旧格式（以 `要点：`/`① 谁：` 开头者）并清历史标记；**人工写的内容不动** |
| `ui/main.html` | 去掉自动生成标记渲染；待核块 `white-space:pre-line` 显示换行；兜底文案也改成两行式 |
| `复核方法.md` | 规则 1 模板改为三行，明确"不写投标单位名、不抄判分标准全文、不加标签" |

**数据**：西洲北路 7 项全部按新格式重写，历史 `待核原因_来源` 清零。样例：

```
要点：设计负责人（职称）（3 分，得 3.0）——拟派设计负责人——李平
出处：p236-244（OCR）、p241（身份证/毕业证，OCR）
疑问：见未决项 4，需认定：职称证、社保（p241-244）均为「李平」
```

**验证**：`tests\_verify_pending_reason.py` 重写，15 项通过（含"恰好三行""命令顺序""覆盖模式重写旧格式但不动人工内容""不再写标记"）。

**生效**：界面刷新即可；服务端需重启（v1.7.5）。

**文件**：`server.py`、`ui/main.html`、`复核方法.md`、`version.py`、`tests\_verify_pending_reason.py`、`版本记录\v1.7.5.md`

## v1.7.4 · 2026-11-04　需人工项必须写清待核原因（谁 / 材料 / 要求）+ fix_pending

**现象**（用户）：西洲北路复核结果里出现
`⚠ 待核（需人工）：复核结果未写明具体待核原因（应由 agent 补：谁 / 哪份材料 / 卡在哪条要求）`。

**查证**：这句是前端兜底文案（`ui/main.html:3079` 一带）。三家结果共 **7 个 `需人工` 项没写 `待核原因`**
（中交一航 1、中建七局 2、中建新疆建工 4），前端只能拿空话顶上。

**改动**

| # | 内容 |
|---|---|
| 1 | 新增模块级 `auto_pending_reason(unit, it)`：按「①谁 ②材料（判分标准）③出处 ④置信度 ⑤卡点」生成初稿，卡点优先从依据里抓「按…规定/注N/口径」片段，抓不到就用依据末段 |
| 2 | `finalize` 强校验：`需人工:true` 且无 `待核原因/连带说明` → **400**，报出具体项并给出 `fix_pending` 补法 |
| 3 | 新增任务 `fix_pending`：批量补初稿，**默认干跑**，`写入:true` 才落盘；补的项标 `待核原因_来源="自动生成（v1.7.4）"` |
| 4 | 前端兜底改为列出已有「置信度/出处」并说明缺什么，不再输出"应由 agent 补"；有 `待核原因_来源` 时在徽标后追加显示 |
| 5 | `复核方法.md` 规则 1：待核原因改为必填，给三段式模板 + 例子 + `fix_pending` 用法 |

**数据修复**：对西洲北路跑 `fix_pending 写入` → 7 项全部补齐；复查三家"缺待核原因"均为 **0**。

**验证**（`tests\_verify_pending_reason.py`，14 项通过）

- 缺原因时 finalize 400，点出「序2 证书」并提示 fix_pending；
- 干跑不改文件；写入后含 ①谁/②材料/③出处/⑤卡点（引用了"附表3 注4"）且带自动生成标记；
- 补齐后 finalize 不再报待核原因。

**生效**：界面刷新即可；服务端需重启（v1.7.4）。

**文件**：`server.py`、`ui/main.html`、`复核方法.md`、`version.py`、`tests\_verify_pending_reason.py`、`版本记录\v1.7.4.md`

## v1.7.3 · 2026-11-04　P0：stopcheck / ocr_pages 接口替代 agent 侧 python（免沙箱授权）

**背景**：复核会话默认 `workspace-write / ask`，凡是"执行外部程序"都会被沙箱拦下并等人点授权，
而前端看不到弹窗 → 复核卡死。盘点发现只剩 3 类动作会触发，其中 **每一条唤醒消息都要求
`python stopcheck.py`**，等于每次复核必然触发一次。

**改动**

| 项 | 内容 |
|---|---|
| 新增 `stopcheck` 任务 | 读队列状态返回 `已停止`；放行 `待处理/处理中/复核未完成`，其余（含任务不存在）判"要停" |
| 新增 `ocr_pages` 任务 | 按页 OCR；`全部图` 默认 true；返回 `图数/读取图数/识别字数/来源/疑似空页` 与 `覆盖.缺失`；单次上限默认 20 页 |
| 唤醒文案 5 处 | `python stopcheck.py <id>` → 「调 stopcheck 接口，返回 `已停止:true` 就停手」 |
| `复核方法.md` | §二③ 改接口；§七 改 `ocr_plan`/`ocr_prewarm`/`ocr_pages`；§五 结单统一 `finalize`；新增第十节硬规则「不执行外部程序，只用接口」 |

**验收**（`tests\_verify_ocr_api.py`，18 项全过）

- stopcheck 四种状态 + 不存在 + 缺参 → 全部符合预期；
- 真实样本（佛山季华 / 中建二局，605 页 718 图）：第 1、12 页识别 123 / 426 字，覆盖无缺失；
- **多图页 17：图数=2、读取=2、识别 380 字**（证明不漏图）；
- 第二次调用来源=缓存且文本一致；`强制=true` 重识别后文本仍逐字一致；
- **与直接调 `ocr_text.ocr_image()` 逐字一致**（证明改造不影响准确率）；
- 60 页请求被拒并提示分批。

**效率**：模型从"每次 python 调用都加载"变成"服务进程只加载一次"；缓存命中直接返回。
不会更慢，通常更快。

**生效**：需重启服务（v1.7.3）。

**文件**：`server.py`、`复核方法.md`、`version.py`、`tests\_verify_ocr_api.py`、`版本记录\v1.7.3.md`

## v1.7.2 · 2026-11-04　「保存」与「解析」合并：保存即生成结构化数据

**要求**（用户）：把评分标准模块的保存和解析按钮合并，点保存时一并生成结构化数据。

**改动**

- 删除工具栏「解析」按钮（`btnRuleParse`），`parseRules(done)` 改为接受回调；
- `btnRuleSave` 成功回调里自动调用 `parseRules`：先显示「已保存…正在生成结构化数据…」，
  完成后显示「…结构化数据已生成：N 项（可自动 X 项 / Y 分，需人工 Z 分）」；
- 失败分支：保存失败不触发解析；解析失败保留"已保存"结论并提示见下方；
- 说明文字改为「点『保存』时系统会自动逐项拆解…并写入 `评分标准_解读.json`」；
- 服务端 `parse_rules` 补上 `可自动项数 / 可自动分 / 需人工分`
  （界面一直读这两个字段，但服务端从未返回，此前会显示 `undefined`）。

**为什么必须合并**：`parse_rules` 从磁盘读 `评分标准.json`，
分成两个按钮容易出现"改了没保存就点解析 → 解析的是旧内容"；合并后顺序由代码保证。

**验证**：`btnRuleParse` 已无引用；回调在成功/失败两条路径都会执行；
保存失败早退不解析。⚠️ `node --check` 与 `py_compile` 本次**未能执行**——
系统提交内存耗尽，新进程一律 `0xC0000142`，待内存恢复后补跑（命令见版本说明）。

**生效**：界面刷新即可；服务端解析字段需重启。

**文件**：`ui/main.html`、`server.py`、`version.py`、`版本记录\v1.7.2.md`

## v1.7.1 · 2026-11-04　汇总接入权重折算（第 2 步，服务端）

**做什么**：`_archive`（生成汇总）与 `_project_archive`（归档清单）读 `评分标准.json` 的权重，
把客观项得分折成在总分里的贡献。

| 位置 | 启用权重时 | 未启用时 |
|---|---|---|
| 汇总表头 | 新增 `计分口径` 行（各分部 ×权重%、折算满分合计） | 不出现 |
| 一、总排名 | 增「折算得分 / 折算满分」两列，名次按折算得分排，表下加说明 | 不变 |
| 新节 | `一之二、分部折算明细`（每家 × 每分部：客观得分/满分、折算得分/满分、匹配项数） | 不生成 |
| 返回值 | `权重折算`、`折算满分`、`折算[]` | 原字段不变 |
| 归档清单 | 各家得分表下加「计分口径」声明 | 不出现 |

**折算**：`分部客观得分 × 权重%`；分部内按**评分项名称**匹配复核结果（不能用序号：商务 1~17 与技术 1~8 重号）。

**验证**

- `tests\_verify_weight_summary.py`（造 2 家 × 2 分部临时项目）：甲家满分 → 45×9%+22×28% = **10.21/10.21**；
  乙家 → 30×9%+11×28% = **5.78**；md 含口径行/折算列/分部明细；关闭权重时 md 无"折算"字样、返回值无权重键；测完删除临时项目 ✅
- `tests\_verify_summary_regression.py`（真实项目 佛山季华，未启用权重）：重新生成 200，旧/新各 1315 行，
  除「生成时间」与 v1.6.6 起的 G4 文案行外**逐行一致**，返回值不含折算键 → 旧项目零影响 ✅

**工作流**：未改动。提交/预处理/唤醒/认领/判分/finalize/停止/恢复/归档检查一行未动；
权重只影响"生成汇总"的呈现。

**生效**：需重启服务（v1.7.1）。

**文件**：`server.py`、`version.py`、`tests\_verify_weight_summary.py`、`tests\_verify_summary_regression.py`、`版本记录\v1.7.1.md`

## v1.7.0 · 2026-11-03　评分标准「权重折算」设置（第 1 步，纯前端）

**背景**：西洲北路项目按评标办法，客观分只有两部分要折算——勘察设计商务文件 ×9%、
工程总承包实施方案技术部分（只算客观项）×28%；其余（方案文件 21 分、经济价格分 42 分）为主观/公式分，系统不复核。

**做了什么**

| 位置 | 新增 |
|---|---|
| 评分标准页顶部 | 复选框「启用权重折算」+ 实时折算合计（默认不勾） |
| 分组卡片头部 | 参与折算 ☑ / 权重(%) 输入 / `Σ项 36 × 28% = 折算满分 10.08` |
| 评分项卡片 | 只读「折算 X 分」，改分值或权重时实时更新（`_fzUpdaters` 登记刷新） |
| 合计行 | `折算满分合计 X / 100（客观分）`，超 100 标红 |
| 保存 | 启用时校验：勾了折算但权重未填/≤0/>100 → 阻断；折算合计 >100 → 二次确认 |

公式按用户定稿，**不做归一化**：`折算得分 = 客观项得分 × 权重%`，`折算满分 = Σ项分值 × 权重%`。

**旧项目零影响**：默认关闭；关闭时保存主动 `delete` 掉 `权重折算/参与折算/权重` 三个字段，
文件除 `更新时间` 外逐字节等价；页面不出现任何"权重/折算"字样。

**验证**：`node --check` 退出码 0；在线取页 124842 字节，含 `id="wMode"`、`function wBox`、`权重%`、`折算满分`、`_fzUpdaters`。

**注意**：本步**不改变任何分数**——权重只写进 `评分标准.json`，复核结果与汇总的折算要等第 2 步接线。

**文件**：`ui/main.html`、`version.py`、`版本记录\v1.7.0.md`、`评分标准权重设计建议.md`（第三版）

## v1.6.8 · 2026-11-03　启动输出清理：移除冗余的 DSH_SESSION_ID note

**现象**（用户）：启动时看到 `note: DSH_SESSION_ID not set; OK as long as work\wake_target.json exists.`，像告警。

**查证**：`DSH_SESSION_ID` 只是 `wake.resolve_session()` 的最后一个兜底
（优先级：显式 > 项目专属会话 > 默认会话(wake_target.json) > 环境变量）。
`work\wake_target.json` 里有 `default`，根本走不到环境变量；而下面一行
`Wake : session-… [来源: wake_target.json] / OK: 唤醒目标已解析` 已经是权威说明，
那句 note 是冗余 + 英文 `note:` 前缀易误读。

**改动**：删除 `start_server.cmd` 里那句 echo。

**验证**：`start_server.cmd` 裸 LF=0、非 ASCII=0；试运行（8767 被占用，不真正启动）
只显示 `Wake … OK` 与 `[STOP] 8767 is already in use`，note 已消失。

**生效**：只改启动打印，不影响运行逻辑；下次 `.\start_server.cmd` 即见干净输出；
界面徽标会显示「服务端待重启」（磁盘 v1.6.8 / 运行 v1.6.7），下次重启后一致。

**文件**：`start_server.cmd`、`version.py`、`版本记录\v1.6.8.md`

## v1.6.7 · 2026-11-03　审查第 4 批（收尾）：忙碌条（U6）+ 汇总导出校验（U7）+ 归档按钮（U8/U3）

**U6 全局忙碌条**：新增只读接口 `GET /api/busy?project=`，返回
`提交中 / 待处理 / 处理中 / 复核中单位 / 预热中 / 汇总 / 汇总时间 / 总单位数 / 未复核 / 完全可导出`；
顶栏新增 `#busyBar`，每 5 秒随队列刷新，显示形如
`· 提交中：X（预处理）· 复核中：Y · 排队 2 个 · 预热 1 项 · 未复核 3/6 家`，无事时显示 `· 空闲`。

**U7 汇总/导出前置校验**：`#btnViewSummary` 按 `汇总` 字段禁用并悬停说明"尚未生成汇总：先点生成汇总"；
已生成但缺单位时，点击先二次确认「汇总缺 N 家未复核……不能直接当完整报告交付」。

**U8 归档按钮文案**：`refreshProjState()` 里同步 `btnArchive2` 文案——已归档显示「解档」（悬停说明可解档），
进行中显示「归档」（说明会先查 6 项条件）。

**U3（补做）**：归档项目的「开始复核」「分配会话」「单位下拉」统一禁用，
`applyArchivedState()` 由 `window._projArchived` 驱动，不再"点了才报错"。

**验证**

- 实测 `/api/busy`（临时在 8771 跑新代码，不动 8767）：
  佛山季华 → `汇总=true / 汇总时间=2026-10-30 22:40 / 总单位数=6 / 未复核=[] / 完全可导出=true`；
  金融城 → `汇总=false / 总单位数=2 / 完全可导出=false`；不存在的项目 → `ok=true` 且空集合。
  测完停掉 8771，确认 8767 仍在（pid 15132）。
- `tests\_verify_batch4.py`：20 项全通过（U3/U6/U7/U8 界面元素 + `/api/busy` 源码字段 + `node --check`）。
- 五套验收连跑：batch1/2/3/4 + `_verify_g4_summary.py` 全部「通过」。

**一句话总结**：审查文档里的 4 个逻辑缺口（G1–G4）与 8 处交互问题（U1–U8）至此全部闭环。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_batch4.py`（新增）、
`工作流逻辑审查.md`（U3/U6/U7/U8 标注已修）、`版本记录\v1.6.7.md`

## v1.6.6 · 2026-11-03　审查第 3 批：汇总完整性（G4）+ 提交结果回显（U4）+ 重发唤醒（U5）

**G4 汇总不检查完整性**：5 家只核了 2 家也能生成"看起来很完整"的汇总并导出 PDF。

- `_archive` 先扫 `投标文件\` 得到 `_all_units`，与已有结果取差集得 `_missing`；
- 表头改为「已复核 X 家 / 共 Y 家（未复核：…）」；
- 有缺失时插入一节「## 五之零、未复核单位（不计入本汇总）」，明确写"不能直接当完整报告交付"；
- 返回值新增 `总单位数 / 未复核 / 完整`，界面提示里点名并警告。

**U4 提交结果不落盘**：

- 新增 `work\submit_log.json`（最近 30 条：已提交/失败+原因）与 `submit_log_add/list()`；
- worker 在每个单位预处理完成、以及整批失败时各记一条；
- 新增 `GET /api/submit/last?project=` 返回「遗留未完成」（来自 `submit_last.json`）与「最近」；
- 界面新增 `#submitLast` 回显条，只在当前项目有记录时显示（橙色）。

**U5 唤醒失败无补救**：

- 新增 `queue_wake` 任务：只补发唤醒消息、**不改任务状态**（仅允许「待处理」）；
- 待处理任务行新增蓝色「重发唤醒」按钮，回显是否成功与第几次。

**验证**

| 脚本 | 结果 |
|---|---|
| `tests\_verify_batch3.py`（离线） | 14 项全通过（日志读写/过滤、G4 字段与文案、queue_wake 定义与分发、界面元素、`node --check`） |
| `tests\_verify_g4_summary.py`（功能级） | 造"两家投标只核一家"的临时项目跑真实 `_archive`：`未复核=["乙家"]`、`完整=false`、表头「已复核 1 家 / 共 2 家」、汇总含「五之零」小节、临时项目已删除 ✅ |

**生效**：需重启服务（v1.6.6）；界面刷新可见。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_batch3.py`、
`tests\_verify_g4_summary.py`（新增）、`工作流逻辑审查.md`（G4/U4/U5 标注已修）、
`版本记录\v1.6.6.md`

## v1.6.5 · 2026-11-03　审查第 2 批：提交中占位（G2）+ 僵死任务一键重置（G3）

**G2：预处理期间没有占位任务** —— 实测危害：预处理要几十秒~几分钟，这期间队列里没有任务，
所以（a）连点两次「开始复核」两次都过闸门 → 同一家两条任务；（b）关页面/重启 → 预处理白做、
队列里什么都没留下。

做法（**不新增任务状态**，避免牵动归档检查与界面所有分支）：

- `_SUBMIT_INFLIGHT` 内存登记表 + `work\submit_inflight.json` 磁盘快照；
- `submit_inflight_begin/end()`：提交时登记、worker 的 `finally` 注销（异常也注销）；
- `submit_gate` 新增两条 409：同一家正在提交、另一家正在预处理（预处理独占）；
- `/api/units` 每家多 `提交中` 字段；
- `submit_inflight_load()`：服务启动时把遗留项写进 `work\submit_last.json`
  并在横幅打印「上次有 N 个提交未完成」。

**G3：处理中僵死阻塞一切** —— 闸门是"有 待处理/处理中 就拒绝新提交"，某任务 agent 崩了就永远卡住。

- `queue_list()` 对 `处理中` 计算 `已处理分钟` 与 `疑似僵死`（阈值 `QUEUE_STALE_MIN`，默认 120）；
- 新增 `queue_reset` 任务：写状态历史 → 置 `待处理` → 清 `开始时间` → 记 `重置次数` → 重新唤醒；
- 界面：疑似僵死的任务行出现橙色「重置」按钮（二次确认，悬停显示已处理分钟）。
- **只标注不自动重置**：大标书真跑两小时是正常的，自动重置会误伤。

**界面（G2 可见性）**：单位行在提交中显示蓝色「提交中（预处理）」并禁用「复核/删除」；
下拉里标注「（正在预处理，请稍候）」并置灰。

**验证**（`tests\_verify_batch2.py`，结论通过）

| 用例 | 结果 |
|---|---|
| 同一家提交中 → 409 | ✅ |
| 另一家也拒绝（预处理独占） | ✅ |
| `/api/units` 反映"提交中"、快照落盘、注销后恢复 | ✅ |
| 伪造快照 → 重启后识别"未完成提交"并写 `submit_last.json` | ✅ |
| 伪造 3 小时前处理中任务 → `疑似僵死=True`、`已处理分钟=180` | ✅ |
| 界面含 `queue_reset`/「重置」/「提交中（预处理）」/下拉置灰 | ✅ |
| 界面 `node --check` | 退出码 0 ✅ |

测试产生的 `submit_last.json`/`submit_inflight.json`/临时任务已清理。

**生效**：需重启服务（v1.6.5）；界面刷新可见。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_batch2.py`（新增）、
`工作流逻辑审查.md`（G2/G3 标注已修）、`版本记录\v1.6.5.md`

## v1.6.4 · 2026-11-03　审查第 1 批：归档禁提交（G1）+ 防连点（U1）+ 下拉标注状态（U2）

**三处改动**

| 编号 | 改动 | 位置 |
|---|---|---|
| G1 | 新增 `project_archived(pname)`；`submit_gate()` 开头拦截：归档项目返回 **409**「已归档，不能再提交复核；如确需重做请先解档」 | `server.py` |
| U1 | 新增 `setBtnBusy(btn, busy, text)`；`submitOne(unit, isRedo, btn)` 传入按钮并在**所有结束分支**恢复（含确认取消、失败、非异步完成）；异步路径把按钮交给 `watchSubmit`，抽取结束由 `stop()` 恢复；「开始复核」点击即禁用并显示「提交中…」 | `ui/main.html` |
| U2 | `loadQueue()` 维护 `window._unitTaskState`（单位→最近任务状态），状态变化后重绘下拉；`refreshReviewUnitSel()` 按下拉项状态标注「复核中，不能重复提交 / 排队中，等待复核会话接手 / 已停止，可在任务列表点「恢复」」，**处理中与待处理的家置灰不可选** | `ui/main.html` |

**验证**（`tests\_verify_batch1.py`，离线可跑，结果：结论通过）

| 用例 | 结果 |
|---|---|
| G1 归档项目提交：援藏 / 广州荔天 / 珠江三角洲 | 全部 **409** ✅ |
| 回归：进行中项目（佛山季华）仍放行 | 码 0 ✅ |
| U1 定义 `setBtnBusy`、点击即禁用、把按钮传给 `watchSubmit` | 存在 ✅ |
| U2 维护状态、标注文案、处理中置灰、状态变化后重绘 | 存在 ✅ |
| 界面内联脚本 `node --check` | 退出码 0 ✅ |

**说明**：G1 修前后对比——修前用 `tests\_verify_g1_archived_submit.py` 实测"3 个归档项目被放行"，
修后同一脚本输出「G1 是否复现：否」。

**生效**：G1 需重启服务；U1/U2 刷新界面即可。

**文件**：`server.py`、`ui/main.html`、`version.py`、`tests\_verify_batch1.py`（新增）、
`工作流逻辑审查.md`（已标注 G1/U1/U2 修复状态）、`版本记录\v1.6.4.md`

## 2026-11-03　工作流逻辑审查（新增《工作流逻辑审查.md》）+ 汇报两个已复现的逻辑缺口

**要求**（用户）：再检查一遍工作流逻辑，确保所有情形都考虑到，提高前端易用性，给建议。

**做法**：逐个入口读代码（`/api/request`、20 个 `/api/run` 任务、`/api/queue`、`/api/units`、
`/api/prewarm`、`/api/session/health`），把「正常路径 / 已覆盖异常 / 未覆盖异常」逐格列出，
产出 `工作流逻辑审查.md`：三个状态机（任务/项目/会话）+ 逐环节检查表 + 4 个逻辑缺口 + 8 处交互建议 + 分批实施顺序。

**两个已复现的关键缺口**

1. **G1 已归档项目仍可提交复核**（`_submit_request` 从不读 `项目信息.json` 的 `状态`）。
   实测 3 个归档项目全部被闸门放行：
   ```
   tests\_verify_g1_archived_submit.py
   → 援藏 / 广州荔天 / 珠江三角洲：项目状态=已归档，submit_gate 返回码 0（放行）
   ```
   后果：归档后又冒出"待处理"任务，与"归档=不再复核、会话已退出"的设计矛盾。
2. **G2 预处理期间没有占位任务**：任务在预处理之后才创建（400 页标书要几十秒~几分钟），
   这段窗口里连点两次「开始复核」两次都能通过闸门（队列里还没有任务）→ 同一家两条任务；
   关页面/重启服务则预处理白做、队列里什么都没留下。

**另外两个 P1**：G3 处理中任务僵死会全局阻塞提交（只能"停止→恢复"两步，且要自己发现）；
G4 "生成汇总"不比对投标单位清单，5 家只核了 2 家也能生成看似完整的汇总并导出。

**未改代码**：本次只做审查与取证，具体修复按审查文档的建议分批（第 1 批 = G1 + U1 + U2）。

**文件**：新增 `工作流逻辑审查.md`、`tests\_verify_g1_archived_submit.py`

## 2026-11-03　start_server.cmd 合并旧启动器的环境清理 + 两个启动脚本的差异说明

**起因**（用户）：问「启动复核服务.cmd」和「start_server.cmd」有什么区别。

**查证结论**

| 项 | `start_server.cmd`（日常用） | `启动复核服务.cmd`（旧） |
|---|---|---|
| 运行形态 | 后台最小化 + 写 `server.out.log` | **前台**，占住窗口，Ctrl+C 停 |
| 监听 | `--host 0.0.0.0`（局域网可访问） | 只给 `--port`，默认 `127.0.0.1`（仅本机） |
| 唤醒 | `ENABLE_WAKE=1` | **未设置 → 唤醒被禁用**（前端提交后不会自动派活） |
| 自动建会话 | `ENABLE_AUTO_SESSION=1` | 未设置 → 回落单会话 |
| 推理引擎 | 显式 `openvino` | 未设置 → 走代码默认（有 vendor_ov 才是 OV） |
| 环境清理 | 原来**没有** | 有（清 `PYTHONHOME/PYTHONPATH/PYTHONSTARTUP/PYTHONEXECUTABLE`） |
| 端口冲突 | 预检并拒绝 | 不预检，失败后才提示 |
| 启动反馈 | 回显横幅（版本/唤醒/绑定） | 直接看服务输出 |
| 0xc0000142 提示 | 由 `_memguard.py` 拦在启动前 | 有专门诊断段落 |

**本次改动**：把旧脚本唯一有价值的"清有害 Python 环境变量"合并进 `start_server.cmd`
（`PYTHONHOME/PATH` 配错正是 0xc0000142 的经典诱因之一），并顺手把该文件里的
非 ASCII 注释改成英文——`.cmd` 带非 ASCII 文本在不同代码页下会解析错乱（旧脚本头部注释就强调过这点）。
改完复核：**非 ASCII 字符数 0、裸 LF 0**；端口被占用时仍正确拒绝（退出码 1）。

**建议（未执行，等用户决定）**：把 `启动复核服务.cmd` 移到 `ops\` 并改名为
`start_server_foreground.cmd`，同时补上 `ENABLE_WAKE=1`/`ENABLE_AUTO_SESSION=1`/`--host 0.0.0.0`，
定位成"需要盯着日志排错时的前台版"，避免它被误当日常启动器（它不会自动唤醒）。

**已执行（同日，用户同意）**

- 新增 `ops\start_server_foreground.cmd`：前台运行、`--host 0.0.0.0`、
  `ENABLE_WAKE=1` / `ENABLE_AUTO_SESSION=1` / `OCR_ENGINE=openvino`（都尊重已有环境变量）、
  清 `PYTHONHOME` 等、启动前用 `ops\_start_check.py` 检查唤醒目标与端口、
  退出时对 0xc0000142 给出可操作提示；纯 ASCII + CRLF（复核：非 ASCII 0、裸 LF 0）。
- 旧的 `启动复核服务.cmd` 归档到 `_归档\20261103\old_launcher\`。
- 验证：8767 被占用时前台版正确拒绝（打印 `[STOP] 8767 is already in use`，退出码 1）。
- `目录说明.md` 相应更新：顶层命令入口 5 → 4，`ops\` 一行标注新增前台启动器；
  `脚本清单与存放规划.md` 已重新生成。

**文件**：`start_server.cmd`、新增 `ops\start_server_foreground.cmd`、
`_归档\20261103\old_launcher\启动复核服务.cmd`、`目录说明.md`、`脚本清单与存放规划.md`

## 2026-11-03　新增《目录说明.md》：每个子文件夹放什么、能不能删

**问题**（用户）：pipeline 子文件夹的功能说明有没有记录？

**查证**：只有零散提及——`脚本清单与存放规划.md` 的"目录结构"只给了单行注释，
`变更记录.md` 里的提及是历史叙述，`版本与发布.md` 只有 5 处顺带提到。**没有权威的目录说明**。

**新增 `目录说明.md`（8.5 KB，8 节）**

1. 顶层 37 个文件按四类（生产模块 18 / 命令入口 5 / 工作流辅助 3 / 文档 6 + 状态文件）；
2. **子文件夹总表**：`项目`、`work`、`ui`、`vendor`、`vendor_ov`、`版本记录`、`tests`、`ops`、
   `_归档`、`__pycache__` —— 每个写明"放什么 / 谁写入 / 能不能删 / 当前体积"；
3. `项目\` 内部结构（投标文件、招标文件、评委打分、复核报告、汇总、归档清单、证据清单、
   评分标准、项目要点、项目信息），并标明 `.pages\`、`.ocr_cache\` 是可重建缓存；
4. `work\` 内部 6 类运行时状态（queue、wake_target、rules/scores/tenders 镜像、ocr_stats、
   ov_meta_cache、`.ocr_fg` 心跳），逐项写"删了会怎样"；
5. **一次复核的数据流**：上传→抽取→导页→OCR→队列→结果→汇总→归档，每步产物落在哪；
6. 红线与清理规则（不可删 6 项；可重建项用 `ops\_clean_subdirs.py`；归档用 `ops\_archive_scripts.py`）；
7. 体积现状（2026-11-03 清理后）；
8. 维护约定（新增目录先写文档、脚本按前缀归类、子目录脚本的 `HERE` 写法、`.cmd` 必须 CRLF）。

**顺带**：把 `ui\` 里 22 个 `main.html.bak_before_*`（1.71 MB 历史备份）归档到
`_归档\20261103\ui_bak\`，`ui\` 现在只剩 `main.html` 一个文件；
在 `脚本清单与存放规划.md` 顶部加了交叉引用。

**文件**：新增 `目录说明.md`；`ui\*`（22 个备份已归档）；`脚本清单与存放规划.md`（加引用）

## 2026-11-03　子文件夹清理：释放 1.64 GB（删 5 项，逐项核过引用）

**盘点结果（pipeline 下的子文件夹）**

| 文件夹 | 体积 | 判定 |
|---|---|---|
| `项目\` | 2274.8 MB | **保留**（PDF、复核结果、报告；页图约 1.17 GB 可重建但不删） |
| `_重置前备份_20261025_203124\` | **1459.0 MB** | **删**（10-25 的整包备份，当前 6 个项目数据完好） |
| `vendor\` / `vendor_ov\` | 234.7 / 191 MB | 保留（依赖与 OpenVINO） |
| `work\bids\` | **179.2 MB** | **删**（旧版设计的遗留目录；全代码与文档检索均**零引用**） |
| `work\` 其余 | 0.1 MB | 保留（queue → 21 个任务、wake_target、rules、scores、tenders） |
| `_归档\` | 11.1 MB | 保留（A/B 阶段产出，含回滚用脚本） |
| `ui\` | 1.8 MB | 保留 |
| `__pycache__\` | 0.6 MB | **删**（自动重建） |
| `.ocr_cache\`（根） | 6.6 KB | **删**（测试残留 `_exp_test.boxes.json`） |
| `_项目回收站\` | 0 MB | **删**（空目录） |
| `版本记录\`、`tests\`、`ops\` | — | 保留 |

**执行**：`ops\_clean_subdirs.py --apply`（默认干跑，逐项打印体积与理由）。
合计释放 **1638.8 MB**；D 盘可用从约 163 GB 变为 164.6 GB。

**保留的可选项**（未做，需要时再说）：已归档项目的 `*.pages` 页图
（援藏 285.4 + 荔天 136.8 + 珠江 95.3 = **517.5 MB**）可删，PDF/结果/报告不动，
下次复核要重新导出页图。命令：`python ops\_clean_subdirs.py --prune-archived-pages --apply`。

**验证**：服务仍在跑（v1.6.3，pid 15132）；清理后子文件夹为
`_归档 / ops / tests / ui / vendor / vendor_ov / work / 版本记录 / 项目`，
`work` 从 562 个文件降到 26 个（只剩 queue 与几个 json/txt 状态文件）。

**文件**：新增 `ops\_clean_subdirs.py`

## 2026-11-03　脚本清理 B 阶段：tests\ / ops\ 目录分层

**目标**：把"验收/基准"和"运维工具"从根目录分出去，根目录只留生产模块、命令入口、文档、工作流辅助。

**做法**

- `tests\` ← 57 个（`_verify_*` 48 + `_bench_*` 9）
- `ops\` ← 19 个（`_memguard`、`_start_check`、`_stop_port`、`_probe_ports`、`_check_ui_js`、
  `_del_session`、`_del_blank_sessions`、`_audit_scripts`、`_archive_scripts`、`_archive_probes`、
  `_append_layout_plan`、`_selftest_after_cleanup`、`_verify_imports`、`_quantize_ov/int8`、`_make_*.py` 4 个）
- **刻意留在根目录**：`_new_release.py`（发版命令，文档里直接写 `python _new_release.py`）、
  `stopcheck.py`（复核会话按文件名调用）、`py_selftest.py`、`probe_pdf.py`、
  `_read_pages.py`、`_render_missing.py`、`_ocr_bid.py`（工作流辅助）

**路径修正（关键，只改一处就够）**：这些脚本都用
`HERE = dirname(abspath(__file__))` 定位 pipeline 根，所有相对路径（`vendor\`、`项目\`、
`work\`、`ui\`、`out_*.json`）都相对 `HERE` 拼。所以把 `HERE` 上跳一级即可，
**脚本内部一行不改**（38 个脚本命中该模式）。三个 `.cmd` 的引用同步改成 `ops\…`：
`py.cmd`（`_memguard`）、`start_server.cmd`（`_start_check` ×4）、`stop_server.cmd`（`_stop_port`），
并保持 CRLF。

**踩到的坑**：`_verify_imports.py` 同时命中 `_verify_*` 通配与 ops 清单，迁移脚本在第二轮
移动时报 `FileNotFoundError` 中断（此时 57+18 个已就位、`.cmd` 尚未修）。处置：补跑
`_fix_cmd_paths.py` 修好三个 `.cmd`，该文件留在 `tests\`（它本质是验收脚本，位置合理）。

**验证**

| 检查 | 结果 |
|---|---|
| `py.cmd -c "print('py.cmd ok')"` | ok（内存闸门走 `ops\_memguard.py`）✅ |
| `start_server.cmd` | 横幅显示 v1.6.3 + 唤醒目标 + 绑定地址，服务起来（pid 15132）✅ |
| `tests\_verify_imports.py` | 14 个模块导入成功、server 74 个路由方法 ✅ |
| `tests\_verify_project_mapping.py` | 结论：通过 ✅ |
| `tests\_bench_engine_cmp.py` | 正常读 `out_ov.json`/`out_ort.json` 并出对比 ✅ |
| `ops\_audit_scripts.py` + `ops\_append_layout_plan.py` | 正常重扫根目录、重建清单 ✅ |
| `ops\_stop_port.py 8799`（临时监听） | 已停止 pid 11612；8767 未受影响 ✅ |

**结果**：根目录 497（清理前）→ 108（A 阶段后）→ **37**（B 阶段后）；
`tests\` 57、`ops\` 18、`_归档\20261103\` 394 个（`dumps\` 86 + `probes\` 34 + 根层 274）。

**回滚**：把文件从 `tests\`/`ops\` 拖回根目录，并把三处 `.cmd` 里的 `ops\` 去掉即可。

**文件**：`tests\*`、`ops\*`、`py.cmd`、`start_server.cmd`、`stop_server.cmd`、
`脚本清单与存放规划.md`（新增 B 阶段执行记录）

## 2026-11-03　脚本清理 A 阶段：顶层 497 → 108，归档 391 个（11.1 MB）

**要求**（用户）：盘点顶层所有脚本的用途与去留、区分永久/临时，并给出存放规划。

**先盘点后动手**：新增 `_audit_scripts.py`（只读扫描 + 依赖核对），产出
`脚本清单与存放规划.md`（每文件一行，含类别/性质/建议/用途）与 `_archive_plan.json`；
清理执行器 `_archive_scripts.py` 默认**干跑**，加 `--apply` 才真动。

**分类结果（497 个顶层文件）**

| 类别 | 数量 | 性质 |
|---|---|---|
| 核心运行（被 import 的生产模块） | 18 | 永久 |
| 运维/发布工具（启动、PDF 生成、会话、内存闸门等） | 21 | 永久 |
| 工作流辅助（`_read_pages`/`_render_missing`/`_ocr_bid`） | 3 | 永久 |
| 文档 | 6 | 永久 |
| 验收脚本 / 基准脚本 | 47 / 9 | 半永久（保留） |
| 一次性改造 / 一次性分析 | 224 / 17 | 一次性 → 归档 |
| 探测/临时 | 34 | 一次性 → 归档 |
| 日志 / 备份 / 数据转储 / 垃圾 | 3 / 25 / 88 / 2 | 临时 → 归档 |

**执行结果**

```
执行前 497 → 执行后 108（.py 95 个，全部编译通过）
归档 391 个 / 11.1 MB → _归档\20261103\
  ├ 一次性脚本 241
  ├ 日志+备份   29（server.out.log 5MB、*.bak_before_* 1.4MB）
  ├ dumps\      86（_ocr_*.json、_*.txt 运行转储）
  └ probes\     34（_probe_*.py、front-end、轮转）
```

**安全措施**：执行前检查 `work/queue`，只要有「处理中/待处理」就跳过数据转储
（复核会话可能正在读 `_ocr_*.json`）——本次队列全部「已完成」，故转储一并归档。
`py_last.log` 因被 py.cmd 占用未移动（本就每次重建）。

**踩到并修正的一处**：`probe_pdf.py` 被 `probe_*.py` 通配误归档，已移回根目录。

**清理后自检**

```
剩余 .py 95 个，py_compile 全部通过
14 个生产模块 import 全部成功
server.py 导入成功（74 个路由方法）
版本 1.6.3，唤醒目标解析正常（wake_target.json → a7ea0973）
```

**回滚**：从 `_归档\20261103\` 把文件拖回根目录即可，文件名未改。

**文件**：新增 `_audit_scripts.py`、`_archive_scripts.py`、`_archive_probes.py`、
`_append_layout_plan.py`、`_selftest_after_cleanup.py`、`_verify_imports.py`、
`脚本清单与存放规划.md`、`_archive_plan.json`；`_归档\20261103\`（391 个文件）

## v1.6.3 · 2026-11-02　会话徽标「未分配」误报：请求没带项目名

**现象**（用户）：刷新后仍显示「会话 未分配」。

**决定性证据**（服务端访问日志，17:36:26 那次页面加载）：

```
"GET /api/session/health HTTP/1.1" 200 -        ← 徽标请求没有 ?project=
"GET /api/rules?project=%E9%87%91%E8%9E%8D…"    ← 其它请求都带了项目
```

**根因两层**

1. **时序**：页面初始化先调 `loadSessionHealth()`（此时还没选项目），
   之后 `applyProject()` 只重载评分标准/队列/投标文件，**没有重查徽标**，
   于是徽标永远停在那一次"没有项目"的结果上；
2. **渲染**：没有项目名时照样渲染「未分配」，把"未知"显示成了"未绑定"。

**改法**（只动 `ui/main.html`）

- `applyProject()` 末尾补 `loadSessionHealth()`——项目一旦确定就重查；
- `loadSessionHealth()` 在没有项目名时**直接清空徽标**（悬停提示"请先选择项目"），不再误报。

**验证**

| 检查 | 结果 |
|---|---|
| `node --check` 内联脚本 | 退出码 0 ✅ |
| `applyProject` 内是否重查徽标 | 是 ✅ |
| 无项目时是否清空 | 是 ✅ |
| 该项目后端实时数据（离线调 `session_health`） | 已映射=True、已结项=False、`session-b854e278…`、**21.2% / 0.6MB**、状态「良好」✅ |

**当时服务是停着的**（`server.out.log` 末尾 `^C`），所以需要先启动再刷新。

**生效**：界面刷新即生效；启动服务后版本号显示 v1.6.3。

**文件**：`ui/main.html`、`version.py`、`版本记录\v1.6.3.md`

## v1.6.2 · 2026-11-02　0xc0000142 根治：按提交内存回收引擎 + 启动内存闸门

**现象**（用户）：运行过程中弹 `python.exe 应用程序无法正常启动（0xc0000142）`，要求彻底解决。

**定位过程**（全部有实测数据，不是猜）

| 观测 | 数据 | 结论 |
|---|---|---|
| 同一进程连跑 25 张**不同**页图 | 提交 994 → **3338 MB**（≈+95 MB/页） | 识别会让提交内存单调上涨 |
| 同一张图跑 10 次 | +8 MB | 不是"每页都漏"，与"新图片"相关 |
| 只跑 OpenVINO 适配层 20 次 | **+0 MB** | 我们自己写的适配层不泄漏，问题在 RapidOCR 前后处理链路 |
| 服务端进程 | 提交 **5.6 GB**、工作集仅 111 MB | 长期跑几百页后的必然结果 |
| 系统提交水位 | 上限约 20.5 GB，可用一度 **0～1 GB** | 此时任何新 python 都会在 DLL 初始化阶段失败 → 0xc0000142 |

**四处改动**

1. `ocr_text.py`：每页识别后读**本进程提交内存**，超过 `OCR_MAX_COMMIT_MB`（默认 1800 MB）
   就 `recycle_engine()`（置空引擎 + gc，重建约 1.5 秒，线程忙碌时跳过）。
   实测 25 页提交峰值：**3338 → 1644 MB**，且不再单调上涨。
2. `server.py`：预热并发默认 **3 → 2**（`OCR_PREWARM_WORKERS` 可覆盖）。
3. `ocr_ov_engine.py`：识别字典改用磁盘缓存 `work/ov_meta_cache.json`，
   常规启动**不再 import onnxruntime**；OpenVINO 增设 `NUM_STREAMS=1`、
   `INFERENCE_NUM_THREADS=min(4,CPU)`（`OCR_OV_STREAMS`/`OCR_OV_THREADS` 可调）。
4. 新增 `_memguard.py` + 改造 `py.cmd`：起 python 前先探提交水位，低于 700 MB 直接
   打印中文原因并返回**退出码 3**，把"神秘弹窗"换成可读提示。
5. `/api/version` 增加 `提交可用MB`、`本进程提交MB`、`内存告警`。

**踩到的两个坑（已修）**

- `MEMORYSTATUSEX` 必须按 **64 字节**传入，否则 `GlobalMemoryStatusEx` 返回
  `ERROR_INVALID_PARAMETER(87)`，会被误读成"剩余 0 MB"；
- 字段顺序里「提交」对应 **TotalPageFile/AvailPageFile**，不是 Virtual——一开始读成
  Virtual 的 13 万 TB，已修正为 `commit_avail`。
- `py.cmd` 用 LF 换行会被 cmd 解析错乱（与 v1.5.1 同坑），已转 CRLF 并复核裸 LF=0。

**验证**

| 检查 | 结果 |
|---|---|
| 回收不改识别结果 | 同 3 页「每页回收」vs「不回收」逐页文本完全相同（88/136/442 字）✅ |
| 提交内存有界 | 25 页峰值 1644 MB（改前 3338 MB 且持续涨）✅ |
| `commit_headroom_mb()` | 3920 MB，与 PowerShell 交叉核对一致 ✅ |
| `_memguard.py --need 999999` | 正确拦截、退出码 3 ✅ |
| `py.cmd` 链路 | 闸门 + 脚本串行，输出进 `py_last.log` ✅ |
| `py_compile` | server/ocr_text/ocr_ov_engine 全通过 ✅ |

**生效**：需重启服务（v1.6.2）。重启后可用 `/api/version` 的 `本进程提交MB` 观察——
长期停在 1800 附近即说明回收在工作。

**文件**：`ocr_text.py`、`ocr_ov_engine.py`、`server.py`、`py.cmd`、`version.py`、
新增 `_memguard.py`、`_verify_recycle_quality.py`、`版本记录\v1.6.2.md`

## v1.6.1 · 2026-11-02　会话徽标刷新时机修复（数据对、界面不刷新）

**现象**（用户）：金融城项目**已在跑复核、也已建了对应会话**，徽标仍显示「会话 未分配」，
悬停是「默认会话 58.9% / 21.6M」。

**查证**：后端数据完全正确，是界面没刷新。对运行中的服务直接查：

```
版本 1.6.0 | pid 5308
GET /api/session/health?project=金融城东区车陂村…
  → 项目已映射: True
    目标会话: session-b854e278-73f8-4ab0-a3a8-8660b20a2de2
    来源: 项目映射（金融城东区车陂村集体物业复建项目超前钻技术服务）
    上下文占比: 12.0   transcriptMB: 0.3
```

而界面只在「加载 / 切项目 / 刷新结果 / 分配会话」时拉取徽标；**点「开始复核」后服务端才建会话，
界面没有任何一次重新拉取**，于是停在旧状态。

**改法**（只动 `ui/main.html`）

| 位置 | 补充 |
|---|---|
| `submitOne()` 异步受理后 | 立即 `loadSessionHealth()` |
| `watchSubmit()` 结束分支（完成 / 已停止） | 补 `loadSessionHealth()` |
| `loadQueue()` 的 15 秒轮询 | 顺带 `loadSessionHealth()`，复核进行中也能跟上 |

调用点由 6 处增至 10 处。

**验证**

| 检查 | 结果 |
|---|---|
| 内联脚本 `node --check` | 退出码 0 ✅ |
| 服务端返回的页面里 `loadSessionHealth()` | 10 处 ✅ |
| 「提交后刷新」注释与调用 | 存在 ✅ |
| 轮询里刷新 | `loadQueue(); loadSessionHealth();` 存在 ✅ |
| 该项目实时 health | 已映射 True、`b854e278…`、12.0% / 0.3MB ✅ |

**与另一会话改动的关系**：同日另一会话修复了「历史归档项目被误判成未分配」
（`server.py:session_health` 增加读 `项目信息.json` 的状态、新增 `项目已归档`/`结项来源`）。
两处改动**共存无损**：当前 `loadSessionHealth` 的三态结构（我）与按 `结项来源` 分支的文案（它）都在，
`node --check` 与 `py_compile` 均通过。版本号按"单一出口"原则由维护会话统一升为 **1.6.1**
（只覆盖本次界面刷新修复；对方那条改动按记录留档，未单独占版本号）。

**生效**：纯界面改动，**不用重启服务**，Ctrl+F5 即可。

**文件**：`ui/main.html`、`version.py`、`版本记录\v1.6.1.md`、新增 `_check_ui_js.py`

## 2026-11-02　修复：历史归档项目被误判成「会话 未分配」

**问题**（用户：佛山季华…「归档状态，为什么会话状态显示"会话未分配"，实际已有对应的会话」）

`session_health()` 的 `项目已结项` 只看 `work/wake_target.json` 的 `retired` 表。
而"结项退会话"是 11-02 才上线的，**10-28 归档的项目在 retired 里没有记录**，
于是落到徽标的 `未分配` 分支（橙色），看上去像把会话弄丢了。

实测（`_probe_archive_vs_retired.py`）：

| 项目 | 项目信息.状态 | retired 记录 |
|---|---|---|
| 珠江三角洲…淡水壳菜 | 已归档 | **无** ← 就是这个坑 |
| 广州荔天分楼 | 已归档 | 有 |
| 金融城东区车陂村 | 已归档 | 有 |
| 佛山季华A4 | 进行中（16:59:18 解档） | 无 |

**改法**

- `server.py` `session_health()`：`retired` 没命中时，再读一次 `项目信息.json` 的 `状态`；
  为 `已归档` 也算已结项。新增 `项目已归档`、`结项来源`（`wake_target.retired` / `项目信息.状态=已归档`）；
- `ui/main.html` 徽标悬停文案按 `结项来源` 分两种：历史归档项目说"从没绑定过专属会话"，
  真结项的说"专属会话已退出"。

**注意**：「未分配」只表示**没有绑定专属会话**，不表示没有会话。佛山季华的复核
是默认会话 `session-a7ea…`（标题《投标文件商务部分复核》）做的；per-project 映射 11-02 才引入，
历史项目自然没有映射。归档本身也会主动解除绑定（结项＝换会话的硬边界），解档不会自动接回。

**验证**（`_verify_archive_session.py`）

| 项目 | 已结项 | 结项来源 |
|---|---|---|
| 珠江三角洲…淡水壳菜 | True | 项目信息.状态=已归档 |
| 金融城东区车陂村 | True | wake_target.retired |
| 佛山季华A4（进行中） | False | —（仍显示未分配，符合语义） |

`python -m py_compile server.py` 通过；`ui/main.html` 标签闭合通过。
**生效**：`server.py` 需重启服务；界面刷新即可。

**文件**：`server.py`、`ui/main.html`、新增 `_verify_archive_session.py`、`_probe_archive_vs_retired.py`

## 2026-11-02　维护会话改名：`OCR 方案使用现状` → `维护·后端与工作流`

**用户问"会话名字能不能改、会不会影响项目"**：能改，且**不影响任何功能**——
DSH 的 `session/rename` 只覆盖 `title` 这一条投影（查过实现：不动 `sessionId`、
不动活动时间以外的元数据），而绑定、唤醒、脚本认的都是 id。

**已做**

- 调 `session/rename` 把 `session-25bf26fa…` 的标题改为 **`维护·后端与工作流`**
  （名字取「角色·职责」，与复核会话区分）；
- 同步文档：`长期使用与会话管理说明.md` 角色表（并注明原名，便于对照历史记录）、
  `_make_wf_pdfs.py` 里生成 PDF 用的同一行文字（顺带把 "UI" 从维护会话职责里去掉，
  与 〇.1 的单一写入者规则保持一致）；
- `变更记录.md` 里的**历史条目不改**（那是当时的事实）。

**验证**

| 检查 | 结果 |
|---|---|
| `session/rename` | HTTP 200，ok=true ✅ |
| `wake.py --list` 里的标题 | `维护·后端与工作流` ✅ |
| 唤醒目标 | 仍为 `session-a7ea0973…`（投标文件商务部分复核），绑定文件未受影响 ✅ |
| 代码/文档残留旧名 | 仅剩变更记录 2 处历史条目，以及角色表里"原名"的说明 ✅ |

**注意**：改名后 `wake.py --set <序号>` 的序号可能因排序变化而指向别的会话；
脚本与自动化一律用**完整 session id**（现有绑定文件存的就是 id，安全）。

**不升版本号**：纯改名与文档同步，无功能变更。

## 2026-11-02　文档：会话分工升级为「单一写入者 + 审阅而非并写」

**背景**：用户问"后端归维护会话、界面文案归另一个会话，这样分合适吗"。
实测结论：**按概念分会撞车**——今天就撞了一次，另一个会话修"归档提示括号"，
必须动 `server.py:_project_archive` 与 `wake.py:resolve_session`，也就是维护会话的地盘，
于是两个会话同时改了同一批文件（这次改的是不同函数，侥幸未覆盖）。

**落地**（写入 `长期使用与会话管理说明.md` 第〇节，新增 〇.1 / 〇.2）

- **按文件划单一写入者**：`server.py`/`ocr_*.py`/`pdf_*.py`/`wake.py`/`version.py`/
  `review_plan.py`/`*.cmd`/工具脚本 → 维护会话；`ui/main.html` → 界面会话（该文件内一切）；
  `变更记录.md` → 谁改谁在最前面追加；`版本记录\*.md` 与 `__version__` → 只有维护会话。
- **三条硬规则**：① 改共享文件前先看 `LastWriteTime`（10 分钟内被改过就停下问）；
  ② 界面会话不得改后端文件，需后端配合时在变更记录顶部写「需后端配合：…」然后停手；
  ③ 版本号只由维护会话统一升。
- **第二个会话改为审阅者**：读代码找问题、跑验收脚本、写文案草稿、做只读核查；
  确需动手时只改 `ui/main.html`。用"一个写、一个挑错"补上所有者无法亲自审代码的缺口。
- **最低交付标准**：说清改了哪些文件哪几处 + 一条可运行的验证与实际输出 + 变更记录一条；
  缺一视为未完成。

**顺带修正**：原角色表把 "UI" 写在维护会话职责里，与新规则矛盾，已改为"不含 `ui/main.html`"。

**文件**：`长期使用与会话管理说明.md`（〇.1、〇.2、角色表、更新日期）

## v1.6.0 · 2026-11-02　会话徽标按项目三态显示 + 新增「分配会话」

**现象**（用户）：「评分结果」会话徽标不对应——"金融城东区车陂村"也显示 `58.9% / 21.6MB`，
与其它项目完全相同。

**根因**：不是取错数，而是**取到的本来就是默认会话**。`wake_target.json` 的 `projects` 为空，
且这些项目都已被标记结项（`retired`），于是 `resolve_session(project)` 一律回落默认会话
`a7ea0973`（58.9% / 21.6MB）——四个项目显示的必然是同一份数字。
界面把"默认会话的占用"当成本项目展示，属**表达错误**。

核实：金融城 / 珠江 / 援藏 / 荔天 的 `项目信息.json` 状态**均为「已归档」**，`retired` 有对应时间戳。

**做法**

- 徽标三态（`ui/main.html:loadSessionHealth`）：
  - **已映射** → 本项目会话的 `xx% / xxMB`，颜色按阈值；
  - **未分配** → 灰橙「会话 未分配」，悬停说明"首次开始复核会自动建；此前走默认会话"；
  - **已结项** → 灰「会话 已结项」，悬停写明"默认会话 58.9%，**不是本项目的**"。
- 新增「分配会话」按钮 + `session_assign` 任务（`POST /api/run`）：为当前项目新建专属会话
  （`workspaceId` 建 → 登记工作区 → 置顶），成功后刷新徽标；**已归档项目返回 409**，
  提示先解档，避免给"不再复核"的项目白建会话。

**验证**（`_verify_session_badge.py`，离线）

| 项目 | 已映射 | 已结项 | 来源 | 占比 |
|---|---|---|---|---|
| 金融城东区车陂村 | 否 | 是 | 项目已结项，回落默认 | 58.9 |
| 珠江三角洲 | 否 | 是 | 项目已结项，回落默认 | 58.9 |
| 援藏档案 | 否 | 是 | 项目已结项，回落默认 | 58.9 |
| 广州荔天 | 否 | 是 | 项目已结项，回落默认 | 58.9 |

**并发改动提示**：本次编辑期间，另一会话已在同文件的「归档提示」处落了一条修复
（`会话说明` 字段、`resolve_session` 补默认会话标题）。已逐项核对：
`会话说明`、`session_assign`、`btnAssignSession`、`UI_REQUIRES_API` 等标记均共存，互未覆盖。
两个会话同时改 `server.py` / `ui/main.html` 风险较高，后续建议按会话分工约定执行。

**生效**：界面刷新即生效（三态所需字段早已存在）；「分配会话」需重启服务（新增任务类型）。

**文件**：`ui/main.html`、`server.py`、`version.py`、新增 `_verify_session_badge.py`、
`版本记录\v1.6.0.md`

## 2026-11-02　修复：归档后状态栏的「会话」提示（双层括号 + 承诺错误）

**问题**（用户：「评分结果模块的状态栏的会话状态显示异常」）

点「归档」后，`#amsg` 显示的是：

```
已归档：2026-11-02 16:01:21，清单 …；该项目会话已退出映射（（本项目无专属会话）），下次复核将用新会话
```

两处都不对：

1. **双层括号**——没有专属会话时，服务端 `'会话已结项'` 返回的就是「（本项目无专属会话）」这句话，
   界面又把它塞进 `（…）` 里，成了 `（（本项目无专属会话））`；
2. **结论错**——`ENABLE_AUTO_SESSION` 关着时，下次复核实际**回落到默认会话**
   （就是那个 21.6 MB 的膨胀会话），并不是"新会话"。

**改法**

- `server.py` `_project_archive`：`'会话已结项'` 只放真实 session id（没有就空串）；
  新增 `'会话说明'`（整句，按「有/无专属会话 × 自动建会话 开/关」四种写法）与 `'自动建会话'`；
- `ui/main.html`：优先显示 `会话说明`；遇到没有该字段的旧服务端，退回一句安全文案，不再拼括号；
- `wake.py` `resolve_session`：结项回落默认会话时补上默认会话标题
  （此前返回空串，徽标悬停会显示成「唤醒目标：（session-…）」缺标题）。

**验证**（`_verify_session_fix.py`，离线可跑）

| 检查 | 结果 |
|---|---|
| `resolve_session(已结项项目)` 的标题 | `投标文件商务部分复核`（修复前为空串） |
| 无专属会话时的提示 | 本项目没有专属会话，复核一直用默认会话 |
| 有专属会话时的提示 | 专属会话已退出映射，下次复核回落默认会话 |
| `python -m py_compile server.py wake.py` | 通过 |
| `ui/main.html` 标签成对闭合 | 通过 |

**顺带确认**（不是 bug）：徽标「会话 58.9% / 21.6MB」显示红色、判定「建议更换」是真的——
默认会话 transcript 21.6 MB（阈值 20 MB）、上下文 58.9%（50% 起提醒）、累计输出 307 万 token（200 万起提醒）。

**生效**：`server.py`/`wake.py` 需重启服务（当前服务处于停止状态，日志停在 16:09:47 的 `^C`）；
`ui/main.html` 刷新即可。

**文件**：`server.py`、`wake.py`、`ui/main.html`、新增 `_verify_session_fix.py`

## v1.5.3 · 2026-11-02　构建标识拆分：服务端/界面各自算 + 接口契约号

**用户问"要不要把前端和服务端版本号分开"**，建议是：**版本号不拆，构建标识拆**。
理由：前端不是独立客户端（`ui/main.html` 由服务端每次请求从磁盘读，无构建产物），
拆两个版本号只会让账目翻倍；真正的缺口是"看不出是哪一边旧了"。

**做法**

- `version.py`：
  - 新增 `API_VERSION = 1`（接口契约号，只在端点/字段**不兼容**时 +1）；
  - 文件清单拆成 `SERVER_FILES`（.py，改完要重启）与 `UI_FILES`（`ui/main.html`，改完刷新即可）；
  - `info()` 返回 `版本 / 接口契约 / 服务端构建 / 界面构建 / 服务端修改时刻 / 界面修改时刻`，
    并保留旧字段 `构建`（= 服务端构建）以兼容历史调用。
- `server.py` `/api/version`：新增
  `接口契约`、`服务端构建`、`界面构建`、`服务端需重启`（磁盘 mtime > 进程启动时间）、
  `服务端提示`（直接给出 stop→start 的指引）、`进程启动时间戳`。
- `ui/main.html`：新增 `UI_REQUIRES_API = 1`；顶部徽标按三态显示：
  正常绿 `v1.5.3`；待重启橙 `v1.5.3 服务端待重启`；契约不匹配红 `v1.5.3 界面/服务端不匹配`；
  悬停列出两套构建、契约号、进程、启动时间、已运行秒，以及修复建议。

**验证**（`_verify_version_split.py`，离线可跑）

| 检查 | 结果 |
|---|---|
| `info()` 字段齐全 | ✅（服务端构建 16:09+312521 / 界面构建 16:10+126112，两者已能区分） |
| 「待重启」判定：进程更旧 → True | ✅ |
| 「待重启」判定：进程更新 → False | ✅ |
| 界面含 `UI_REQUIRES_API`、两套构建、待重启、不匹配提示 | ✅ |

**生效**：`version.py`/`server.py` 需重启服务；`ui/main.html` 刷新即生效。

**文件**：`version.py`、`server.py`、`ui/main.html`、新增 `_verify_version_split.py`、
`版本记录\v1.5.3.md`

## 2026-11-02　新增《OpenVINO 与 ONNX Runtime 速度对比》PDF（2 页）

**要求**（用户）：把速度测试结果单独存一份对比文档。

**产物**：`D:\DSH\投标文件复核\20261102_OpenVINO与ONNXRuntime速度对比_v1.5.2.pdf`（2 页，141 KB）

内容：结论表（单页/并发/模型加载/文本一致性）、测试条件（12 页样本、禁缓存、模型加载独立计时、
3 线程 8 页）、串行逐页耗时明细（12 行 + 合计）、换算到真实标书（419 页 / 100 页）、
识别一致性（12/12 页相同、字符级 1.0000、4814 字）、与 v1.0.0 基线的差异解释、
复测与回退命令、原始数据出处（`out_ov.json` / `out_ort.json`）。

**核心数字**（v1.5.2 实测）：串行 5.51 → 1.47 秒/页（3.75×）；3 并发 17.1 → 99.8 页/分（5.84×）；
模型加载 14.9 → 5.35 秒；识别文本逐页完全相同。

**验证**：生成 2 页；渲染两页目视核对，表格不越界、中文正常、页脚页码正确；
PDF 内所有数字均由两个基准 JSON 计算得出（脚本 `_make_speed_pdf.py` 直接读 JSON，未手填）。

**文件**：新增 `_make_speed_pdf.py`；数据 `out_ov.json`、`out_ort.json`；脚本 `_bench_engine_ab.py`、`_bench_engine_cmp.py`

## v1.5.2 · 2026-11-02　自动建会话改用 workspaceId：修复"落在「未分组」"

**现象**（用户）：复核任务新建的会话仍显示在「工作区 → 未分组」，不在「投标文件复核」下。

**根因**（读 `dsh-api-session-controller` 源码定位）：`session/create` 的
**`workspaceId` 与 `cwd` 互斥**，只能给一个：

```
create(request):
  if (request.workspaceId !== undefined && request.cwd !== undefined)
      throw 'session.create accepts workspaceId or cwd, not both'
```

v1.3.0 起我们一直传 `cwd` → 建出来的会话只设了工作目录，**没有被记账（accounted）**到工作区。
而 UI 的分组键正是 `workspace.sessionIds.includes(sessionId)`
（`dsh-client-ui-workspace/lib/client.js` 的 `owningGroupKey`），不在任何工作区 → 归「未分组」。
同理 `workspace/insertSessionBefore` 对它也无效，报
`workspace/move-invalid: the session is not accounted`。

**做法**

- 新增 `workspace_id_for_path(path)`：从 `workspace.json` 的 `tables.workspaces`
  按路径查 `workspaceId`；
- `create_session(..., workspace_id=)`：有 workspaceId 就只传它（**不传 cwd**），
  会话直接落在该工作区且排在**位置 1**；
- 新增 `pin_session(sid)`：优先 `workspace/pinSession` RPC，失败再改文件；
- `ensure_project_session()` 改为"查 workspaceId → 用它建 → 置顶"，说明文案变成
  「已新建并绑定（已归属「投标文件复核」工作区；已置顶（RPC））」；
- `unpin_session()` 也改为优先 `workspace/unpinSession` RPC。

**验证**

| 检查 | 结果 |
|---|---|
| 新建 | 说明「已归属「投标文件复核」工作区；已置顶（RPC）」 ✅ |
| 在 sessionIds | 是，**位置 1**，总数 4→5 ✅ |
| 在 pinnedSessionIds | 是 ✅ |
| session/delete 清理 | ok ✅ |
| 旧会话补挂 | 文件方式把「复核任务：北京市勘察设计研究院有限公司」写进工作区并置顶，6 秒后仍在 ✅ |

**遗留**：已经被建成"未分组"的旧会话（未记账）无法用 RPC 迁移，只能改文件 + 重启 DSH
或在界面里移动；三个测试会话（1080d266/e0ba7dd2/f8352ffe）磁盘文件早已删除，
仅存活于桌面端内存列表，重启 DSH 即消失。

**文件**：`wake.py`、`version.py`、`版本记录\v1.5.2.md`

## v1.5.1 · 2026-11-02　启动脚本修复：`.cmd` 换行符 + 启动结果可读

**起因**：用户要求「检查 start_server」。检查中发现**真 bug**。

**① 换行符（根因）**：`start_server.cmd`、`stop_server.cmd`、`py.cmd`、`启动复核服务.cmd`
四个批处理文件是 **LF 换行**（`CRLF=0`，裸 `LF` 71/19/20/74）。`cmd.exe` 只认 CRLF，
`goto :label`、多行 `if (...)` 块会解析错乱——这就是"双击后窗口一闪、没有任何信息"
或报中文碎片的真实原因（此前误判为"输出被重定向"）。已全部转 CRLF，复核裸 LF = 0。
证据：用 LF 的 `_rot_check.cmd` 直接报 `'%~zA' is not recognized`，转 CRLF 后立刻正常。

**② 启动流程重写**：原来用三段内联 `python -c`（含 `\"` 多层转义）且 `2>nul` 吞错，
现改为调用 `_start_check.py`：

| 子命令 | 作用 |
|---|---|
| `wake` | 打印真实唤醒目标 + `OK/FAIL`，解析失败退出码 1 |
| `port` | 8767 是否已被监听（占用则拒绝启动） |
| `mark` | 记录启动前日志行数 |
| `banner N` | 只回显第 N 行之后的内容；出现 `Traceback`/`无法绑定` 即判"启动失败"并列出错误 |

另外加**日志轮转**：`server.out.log` > 30 MB 自动转 `server.out.log.1`
（此前只增不减，已 4.6 MB / 15,837 行，启动时全量读取）。

**③ 提示口径修正**：`DSH_SESSION_ID not set` 由 `[WARN]` 降级为备注——只要
`work/wake_target.json` 存在，从任何终端启动都能正常唤醒。

**验证**

| 检查 | 结果 |
|---|---|
| 4 个 .cmd 行尾 | 裸 LF 全为 0 ✅ |
| 轮转逻辑（14 字节、阈值 5） | 正确生成 `.1` 并移走原文件 ✅ |
| banner 正路径（追加假横幅） | 正确打印、退出码 0 ✅ |
| banner 负路径（偏移超 EOF） | 提示"服务可能没起来"、退出码 1 ✅ |
| port（8767 空闲） | 退出码 1 ✅ |
| 真实启动 | 回显 `版本 v1.5.0（构建 …）/唤醒 a7ea0973/绑定 0.0.0.0:8767`；随后 `/api/version` = 1.5.0 ✅ |

**环境限制**：那次真实启动的服务进程随所在后台任务被用户取消而一起结束
（`start` 子进程与任务同属一个 job）。在自己终端运行不受影响。

**文件**：`start_server.cmd`、`stop_server.cmd`、`py.cmd`、`启动复核服务.cmd`、
`version.py`、新增 `_start_check.py`、`版本记录\v1.5.1.md`

## v1.5.0 · 2026-11-02　自动建会话归到「投标文件复核」工作区并置顶

**用户补充要求**：点「开始复核」自动新建的会话，要放在「投标文件复核」下，并置顶。

**查明的现状**：v1.3.0 的 `session/create` 只建会话、带 `cwd`，但
**不会写进 `workspace.json`**——所以那个会话在 DSH 里既不归属「投标文件复核」工作区，
也不会出现在列表顶部，等于建了却不好找。

**做法**

- 新增 `register_in_workspace(sid, pin, path)`：读
  `harness\storages\workspace.json`，按**路径匹配**找到工作区
  （`D:\DSH\投标文件复核`），把会话 id 追加进 `sessionIds`；`pin=True` 时
  同时追加进 `global.pinnedSessionIds`（置顶）。
- 新增 `unpin_session(sid)`：只取消置顶、不动归属。
- `ensure_project_session()` 新建成功后自动登记，说明文案变成
  「已新建并已登记到「投标文件复核」并置顶」，会出现在 `/api/request` 的 `会话` 字段和唤醒消息里；
  登记失败不影响复核（只在说明里带原因）。
- `retire_project()` 升级：项目归档（结项）时**自动取消置顶**，避免顶部越堆越多。
- 顺手修 `_del_session.py` 的统计 bug：原来"移除"列表取的是补集（把没动的 id 也列出来），
  改成真正的 `before − after`。

**验证**（`_verify_register_pin.py`，测完自动清理）

| 检查 | 结果 |
|---|---|
| 新建 | `session-1080d266…`，「已新建并已登记到「投标文件复核」并置顶」 ✅ |
| 工作区命中 | 是（标题「投标文件复核」） ✅ |
| 在 sessionIds | 是 ✅ |
| 在 pinnedSessionIds | 是 ✅ |
| 可唤醒 | 是 ✅ |
| 清理 | retire 取消置顶 + 删除会话 ✅ |

清理后核对：该工作区仍是原来的 4 个会话，置顶只剩 `a7ea0973`（投标文件商务部分复核）。

**提醒**：DSH 桌面端在运行时会用自己的内存快照覆盖 `workspace.json`，
所以置顶/归属要**刷新或重启 DSH** 才稳定可见；若被覆盖，重启服务后再次自动建会话会重新写入。

**文件**：`wake.py`、`version.py`、`_del_session.py`、新增 `_verify_register_pin.py`、
`版本记录\v1.5.0.md`

## v1.4.0 · 2026-11-02　复核提交闸门（一次一家）+ 项目信息保存提示修复

**用户提的两件事**

1. 项目信息填完点「保存」，状态栏没任何提示，要求显示"保存成功"与项目路径；
2. 「开始复核」只允许每次复核一家；同一家不允许重复提交；不允许两家同时跑。

**① 保存提示为什么消失**：保存成功后会调 `applyProject()` 把界面切到新项目，
而它内部走 `clearAllPanels()`，把 `amsg/rmsg/tmsg/bmsg/pmsg2` 一并清空——所以
「保存成功」只闪了 60ms 就被抹掉。修法：`applyProject()` 之后**再写一次**状态栏，
并把文案改成「保存成功：<项目名>　目录：<绝对路径>」。

**② 提交闸门**

- 服务端新增模块级 `submit_gate(pname, units, rdir, want, redo)`，返回
  （HTTP 码, 错误信息, 选定单位），码 0 放行。三条规则：
  1. 全局（所有项目）同时只允许一家处于「待处理/处理中」→ 否则 409，并把占用的那家写进提示；
  2. 同一家有未完成任务 → 409「不允许重复提交」；
  3. 已有复核结果 → 409「现有得分 x/y，如需重做请用重新复核」（原来是静默跳过）。
  未指定单位时，只有"恰好一家可复核"才自动选中，否则 400 要求指定。
- 前端：「评分结果」新增单位下拉框 `#reviewUnitSel`（只列未复核单位，带预计分钟），
  「开始复核」改为"必须先选一家"，内部复用已有的 `submitOne()`（自带进度轮询与重做确认）；
  没有可复核单位时按钮自动禁用。

**验收**（`_verify_submit_gate.py`、`_verify_submit_gate_busy.py`，均不写业务文件）

| 用例 | 结果 |
|---|---|
| 已有复核结果（季华/中建二局，36.0/40） | 409「已有复核结果…」 ✅ |
| 同一家勾了重新复核 | 放行 ✅ |
| 未指定 + 3 家可复核 | 400「请指定一家…」 ✅ |
| 未指定 + 仅 1 家可复核 | 放行并自动选中 ✅ |
| 队列有「处理中」时提交另一家 | 409「同一时间只允许复核一家…」 ✅（临时任务验证后已删） |

**注意**：验收时 8767 已停止（15:12 后无监听，日志无异常，应为人工停服）；
`server.py` 的改动需重启生效，`ui/main.html` 刷新即生效。

**文件**：`server.py`、`ui/main.html`、`version.py`、新增 `_verify_submit_gate.py`、
`_verify_submit_gate_busy.py`、`版本记录\v1.4.0.md`

## v1.3.0 · 2026-11-02　按项目自动建会话：新项目首次复核即开专属会话

**要解决的问题**（P0-1 的第 ③ 步）：v1.2.0 有了「项目 → 会话」映射，但映射要人工填；
不填就仍落到默认（已膨胀的）会话。本版让服务端在项目首次提交复核时**自己建会话**。

**怎么做到的**：DSH 有 `session/create` RPC，参数 `request.cwd`（可选 `title`），
实测返回 `{'ok': True, 'value': {'sessionId': 'session-…', 'agentPreset': 'standard'}}`，
且新建会话 `agentAvailable=true`，**可立即唤醒**，不必先发一句"暖场"消息。

**做法**

- `wake.py` 新增 `create_session(cwd, title)`、`ensure_project_session(project)`
  （已映射则复用，否则新建 + 写映射）、`auto_session_enabled()`
  （读 `ENABLE_AUTO_SESSION`，仅 `'1'` 启用）。
- `server.py:_submit_worker` 在唤醒前调用 `ensure_project_session(pname)`，
  唤醒消息多一行「【会话】已新建项目专属会话 …／沿用 …／回落默认会话」，
  提交状态新增 `会话` 字段。
- CLI：`--create-session [标题]`、`--ensure-project <项目名>`。
- `start_server.cmd` 默认 `ENABLE_AUTO_SESSION=1`，并注明如何关闭。
- 新增 `_del_session.py`：按 id 彻底删除会话（目录 + `workspace.json` 索引 + 投影缓存）。

**验证**

| 检查 | 结果 |
|---|---|
| `session/create` 裸调用 | HTTP 200，返回 sessionId ✅ |
| `ensure_project_session` 首次 | 新建并绑定 `session-e0ba7dd2…` ✅ |
| 第二次调用 | 复用同一会话，未新建 ✅ |
| 新建会话可唤醒 | 是（agentAvailable=true），3 秒内响应，输出 4 token ✅ |
| 项目解析 | 来源 `项目映射（【测试】项目丙）` ✅ |

两个测试会话（f8352ffe / e0ba7dd2）已用 `_del_session.py` 删除，映射已解除。

**风险与取舍**：默认开启后，每个新项目会多一个 DSH 会话；归档时映射退出但会话本体保留在
列表里作为历史。不想累积就把 `ENABLE_AUTO_SESSION` 设为 `0`（回到单会话）。

**生效条件**：需重启服务。

**文件**：`wake.py`、`server.py`、`version.py`、`start_server.cmd`、
新增 `_del_session.py`、`_verify_auto_session.py`、`_probe_session_create.py`、
`_probe_created_session_wake.py`、`版本记录\v1.3.0.md`

## v1.2.0 · 2026-11-02　项目 → 会话映射：同一项目固定会话，结项自动退出

**要解决的问题**（P0-1 的第 ② 步）：绑定文件只有一个 sessionId，5 个项目 16 家单位全挤进
同一个复核会话，transcript 涨到 21.6 MB、上下文 58.9%；且没有"项目边界换会话"的机制。

**做法**

- 绑定文件升级为多项目结构（旧格式 `{"sessionId": …}` 读取时自动迁移）：
  ```json
  {"default": "session-…", "projects": {"<项目>": "session-…"},
   "retired": {"<项目>": "2026-11-02 12:00:00"}}
  ```
- `wake.resolve_session(explicit, project)` 优先级：
  **显式 > 项目映射 > 默认会话 > DSH_SESSION_ID**；项目已结项则回落默认并把来源写成
  「项目已结项，回落默认」，不静默失败。
- `wake.wake(..., project=)` 新增参数；三处调用全部带项目名：
  前端提交（`project=pname`）、恢复任务（`project=t['项目']`）、专家打分（`project=pname`）。
- CLI 新增 `--set-project / --unset-project / --retire-project`，`--target` 可带项目名，
  `--list` 额外列出默认会话与各项目专属会话（含结项标记）。
- `_project_archive` 成功后自动 `retire_project(pname)`，响应新增 `会话已结项`；
  `_project_reopen` 解档时清除结项标记。
- `/api/session/health?project=…`：返回本项目实际目标会话、是否已映射/已结项；
  界面切项目即重查，徽标悬停显示「已绑定专属会话 / 未绑定 / 已结项」。

**验证**（`_verify_project_mapping.py`，自动备份并还原绑定文件）

| 检查 | 结果 |
|---|---|
| 旧格式迁移 | default 存在 ✅ |
| 未映射项目 | 目标=默认，来源 `wake_target.json` ✅ |
| 绑定项目甲 | 甲→测试会话（来源 `项目映射（【测试】项目甲）`），乙仍为默认 ✅ |
| 结项标记 | 回落默认，来源 `项目已结项，回落默认` ✅ |
| 解除映射 | 回落默认 ✅ |

结论：通过。真实绑定文件已迁移为新格式（default = a7ea0973「投标文件商务部分复核」），
测试映射已清理，`--list` 显示「项目专属会话：未设置（所有项目都用默认会话）」。

**生效条件**：`wake.py` / `server.py` 的改动需重启服务；界面改动刷新即生效。

**文件**：`wake.py`、`server.py`、`ui/main.html`、`version.py`、
`work/wake_target.json`（迁移后）、新增 `_verify_project_mapping.py`、`版本记录\v1.2.0.md`

## v1.1.0 · 2026-11-02　会话体检：`/api/session/health` + 界面「会话」徽标

**补丁（同日）启动/停止脚本：双击后窗口不再"什么都没有"**

用户反馈：双击 `start_server.cmd` 后窗口打开、前端能开，但窗口没有任何信息。
查明是设计如此——服务输出被 `>> server.out.log` 全部重定向，可见窗口只是脚本本身，
打完几行就退出；真正跑服务的那个窗口是最小化的，同样没有输出。

改法：

- `start_server.cmd`：启动前先探测 8767 是否已在监听（在监听就拒绝启动并提示先跑
  `stop_server.cmd`）；启动后 `timeout /t 3` 再把 `server.out.log` 末尾 6 行（版本 /
  唤醒目标 / 绑定）回显到当前窗口；末尾 `pause`，窗口不再一闪而过；
  开头 `chcp 65001` + `PYTHONIOENCODING=utf-8`，避免中文乱码。
- 新增 `stop_server.cmd` + `_stop_port.py`：按端口找监听进程并 `TerminateProcess`，
  默认 8767，可带端口参数；没有监听时打印"没有进程在监听"并正常退出。
- 实测：对一个 8799 的临时监听执行停止，输出「已停止 pid 3084」；对正在运行的 8767
  执行 `start_server.cmd`，正确打印 `[STOP] 8767 is already in use` 并退出码 1。

**背景**：P0-1「复核会话膨胀、却没有换会话的触发点」。原来只有等 transcript 涨到 21.5 MB
才发现；需要一个"一眼能看到该换了"的东西。这一步只做**体检与提醒**，不做自动换会话——
同一项目内换会话会让判分口径漂移，换会话的时机必须是项目结项（前端「评分结果 → 归档」）。

**做法**

- `server.py` 新增模块级 `session_health()` 与 `_transcript_bytes()`，路由
  `GET /api/session/health`；
- 数据来源：DSH 的 `session/list`（上下文压力、上下文窗口、输出/输入 token）
  + 会话目录里的 `session.v*.jsonl.zstd` 字节数；
- 分级：上下文 ≥50%/≥70%、累计输出 ≥200 万/≥400 万、transcript ≥10MB/≥20MB，
  对应「注意 / 建议更换」，并给出可执行的下一步文案；
- `wake.py` 的 `list_sessions()` 补上上下文字段，供体检与脚本复用；
- 界面「评分结果」工具条加 `#sessBadge`：显示「会话 57.7% / 21.5MB」，
  绿/黄/红三色，悬停列出目标会话、来源、上下文、输出 token、transcript 与判定理由；
  页面初始化与点「刷新结果」时刷新。

**验证**（对真实的膨胀会话实测）

```
上下文 576804 / 1000000 = 57.7%
累计输出 3,060,154 token；累计输入 6,050,431
transcript 21,536,226 字节 = 21.5 MB
状态：建议更换
```

**生效条件**：需重启服务（`start_server.cmd`）加载新路由；启动横幅版本应显示 v1.1.0。

**兼容性**：纯新增只读接口；`/api/engine`、`/api/version`、队列与结果 JSON 均未变。

**文件**：`server.py`、`wake.py`、`ui/main.html`、`version.py`、`版本记录\v1.1.0.md`

## 2026-10-31　新增《投标文件复核系统操作教程》PDF（4 页）

**要求**（用户）：写一份投标文件复核系统的操作教程，存本地，
文件名 `{日期}{投标文件复核系统操作教程}{版本号}`，格式 PDF。

**产物**：`D:\DSH\投标文件复核\20261031_投标文件复核系统操作教程_v1.0.0.pdf`（4 页，262 KB）

章节安排（面向操作人员，不要求懂代码）：

| 章 | 内容 |
|---|---|
| 一 | 十分钟上手：启动服务 → 选项目 → 导入招标文件 → 录评分标准 → 上传投标文件 → 自检 → 开始复核 → 刷新结果 → 汇总/要点/归档 |
| 二 | 启动与停止服务：start_server.cmd 做了什么、三种验证方式、如何停、为什么必须人工启动 |
| 三 | 界面导览：顶部条 + 六个卡片各自看什么、用在哪；两个徽标（版本、引擎）怎么读 |
| 四 | 录入与上传四个要点（项目名即目录名、标准合计要对、单位用全称、先自检再复核） |
| 五 | 提交之后发生了什么（预处理→预热→唤醒→处理中→完成），每阶段操作者该做什么 |
| 六 | 怎么看懂结果：得分/依据/出处/置信度/需人工/未决项 逐字段解释，含“需人工≠0 分”原则 |
| 七 | 预热与「识别计划」怎么用，页/分怎么看，让路秒大是什么意思 |
| 八 | 常见问题 11 条：打不开、一直待处理、唤醒失败、读不出字、0 分怎么辨、重复提交、停止任务、重置、删项目、版本不符、重启后没人接单 |
| 九 | 六个环境变量默认值与作用 |
| 十 | 五条判分纪律 |
| 十一 | 版本、备份与交付物 |
| 十二 | 两张检查清单：每次复核前 / 每次交付前 |

**验证**：生成 4 页；渲染第 1、2 页目视核对——中文正常、表格不越界、页脚页码正确；
文件名符合 `{日期}{教程}{版本号}` 规则。

**文件**：`_make_tutorial_pdf.py`（新增，重新生成用）

## 2026-10-31　导出两份交付 PDF：完整工作流（带版本号）+ 现阶段待解决问题

**要求**（用户）：把当前完整工作流做成 PDF，文件名 `{日期}{工作流}{版本号}`；
现阶段待解决的问题另做一份 PDF，文件名 `{日期}`。

**产物**（保存在 `D:\DSH\投标文件复核\`）

| 文件 | 页数 | 内容 |
|---|---|---|
| `20261031_完整工作流_v1.0.0.pdf` | 3 | 角色与运行面、端到端 11 阶段（提交→抽取→导图→入队→预热→唤醒→认领→判分→finalize→汇总→归档）、关键细则（判分硬规则/读文件顺序/乱码页/让路/单飞/可观测点）、会话与唤醒、版本与发布、目录地图、一页速查 |
| `20261031_待解决问题.pdf` | 2 | 按 P0/P1/P2 分级 11 条：现象/根因/现状/建议/责任方，附总览表与建议处理顺序 |

**生成方式**：`_make_wf_pdfs.py`（reportlab + 微软雅黑，与项目既有 PDF 同一套样式；
页脚带标题与页码）。

**验证**

- 文件存在：221.7 KB / 210.3 KB；
- 用 `pdf_images.render_page_jpeg` 渲染首页逐页目视核对：中文显示正常、表格不越界、页脚正确；
- 注意：本项目自带的 `pdf_text` 抽不出 reportlab 生成的 CID 字体文字（旧的两份 PDF 也一样），
  **不能用“抽不出文字”判断文件损坏**，须渲染成图看。

**文件**：`_make_wf_pdfs.py`（新增，重新生成用）、`_verify_pdf_out.py`（页数自检）

## 2026-10-31　清理未命名空白会话（4 个，彻底删除）

**背景**：工作区里堆了未命名空白会话，占着会话列表，其中 3 个是 10-29 遗留的空壳
（`agentAvailable=否`），另 1 个是 10-31 16:14 新建但没发过消息的。

**删除范围**（用户确认「4 个全删」）

| 会话 id | 活动时间 | 说明 |
|---|---|---|
| `session-592d1757-5e42-4955-b02a-dbdbb455fa36` | 10-29 15:25 | 空壳 341 字节 |
| `session-6b902a17-62ec-4cdd-a4cb-851d3ac21a3e` | 10-29 15:25 | 空壳 342 字节 |
| `session-7a019d58-e356-4032-b3de-e23ca537c767` | 10-29 11:26 | 空壳 343 字节 |
| `session-e10cad8c-fbc4-4b4c-a038-c5c2eb90dd3d` | 10-31 16:14 | 新建未用，344 字节 |

**做了三件事**（只删目录不够，列表还会冒出来）

1. 删 `harness\sessions\--D-DSH-…--\session-<id>\` 目录（4 个，共约 1.4 KB）；
2. 从 `harness\storages\workspace.json` 的工作区 `5f1ae078…` 索引里摘掉这 4 个 id
   （`sessionIds` 由 8 条变 4 条）；
3. 删 `harness\storages\session_projcache\sessions\session-<id>*.json` 投影缓存。

索引改动前备份过 `workspace.json.bak-del-*`，确认无误后**备份也已删除**（彻底）。

**验证**

- `wake.py --list`：3 个旧空壳已消失；
- 第 4 个（e10cad8c）磁盘上已不存在，但**列表里仍显示**——桌面端把会话缓存在
  运行内存里，需刷新或重启 DSH 才会消失；重启后不会再出现（磁盘已无对应文件）。

**顺带改进**：`wake.py --list` 增加「可唤醒」列（`agentAvailable`）、
`--full` 打印完整 session-id、`--json` 供脚本解析。

**注意**：这类操作要写 DSH 自己的存储目录（在工作区之外），沙箱默认拒绝，
需要 `danger-full-access` 才能执行；本次两次写入均经用户授权。

**文件**：`_del_blank_sessions.py`（新增，一次性脚本）、`wake.py`（列表增强）

## 2026-10-31　版本说明文件制度：每个版本一份 `版本记录\vX.Y.Z.md`

**要求**（用户 2026-10-31 提出）：每次版本号变化，都要把该版本的更新摘要
（修改 / 新增 / 删除）记录成 md，**文件名跟版本号走**，存本地。

**落地**

- 目录 `pipeline\版本记录\`，命名严格 `v1.0.0.md`；
- 首个文件 `v1.0.0.md`：收拢 2026-10-30~31 的全部改动，按
  **新增（Add）/ 修改（Change）/ 删除（Remove）/ 修复（Fix）** 四类列表，
  另加「兼容性与影响面」「验收数据」「已知取舍」「关联文档」四段；
- 新增脚手架 `_new_release.py`：
  `python _new_release.py 1.1.0 "标题" --bump` 生成模板、自动填"上一版本"、
  可选把 `version.py` 的 `__version__` 一并改掉；同名存在时**拒绝覆盖**；
  `--list` 列出已有版本；
- `版本与发布.md` 的发布清单从 5 步扩到 7 步（第 2 步建说明、第 3 步填内容），
  并写清「版本记录」与「变更记录」的分工：前者是**发布快照**（相对上一版净变化），
  后者是**流水账**（按时间倒序，记过程与判断依据）。

**自检**：`_new_release.py --list` → `已有版本：v1.0.0`；
试建 9.9.9 模板内容正确（自动识别上一版本、下一步提示完整），已删除试建文件。

**文件**：新增 `版本记录\v1.0.0.md`、`_new_release.py`；改 `版本与发布.md`

## v1.0.0 · 2026-10-31　建立服务端版本号：单一改号点 + `/api/version` + 发布/回滚流程

**背景**：今天踩到过两次「跑的到底是哪一版」——重启前进程还是 12:04 的旧代码，
磁盘上的 `server.py` 已经改到 14:55，界面完全看不出来；回滚也全靠
`server.py.bak_before_*` 这类手工备份，分不清哪个备份对应哪个状态。

**做法**

- `pipeline/version.py`：**唯一改号点** `__version__ = '1.0.0'`；
  另给 `build_stamp()`：取核心文件（server/ocr_text/ocr_ov_engine/pdf_images/
  pdf_text/wake/ui）里最新的修改时间 + 总字节数，生成"构建号"，
  这样**版本号没改但代码动了**也能被发现。
- `server.py`：启动横幅多打一行 `版本 v1.0.0（构建 …）`；
  新增 `GET /api/version`（版本、构建、端口、PID、Python 版本、进程启动时刻、已运行秒）；
  `/api/engine` 增加 `服务端版本 / 服务端构建`；界面徽标悬停第一行即显示。
- `版本与发布.md`：三段式规则（MAJOR=接口/数据结构不兼容、MINOR=新增能力、
  PATCH=只修缺陷/性能）、五步发布清单（改号→写变更→重启→验证三处→打 tag）、
  git 回滚方案与 `.gitignore` 内容。
- 根目录放好 `.gitignore`：`work/`、`vendor*/`、`项目/`、日志与 `.bak_before_*` 全部排除，
  只对代码与文档做版本管理（项目目录 1.5 GB、vendor 235 MB，不能直接入库）。

**验证**

```
GET /api/version
{ "版本": "1.0.0", "构建": "2026-10-31 12:07+397884",
  "端口": 8767, "进程": 11016, "Python": "3.9.1",
  "进程启动": "2026-10-31 12:08:12", "已运行秒": 10.2 }

GET /api/engine → 服务端版本 1.0.0 | 构建 … | 引擎 OpenVINO | 并发 3 | 最近预热 50.0
GET / 页面 → 含「服务端 v」逻辑
```

**下一步（待用户决定）**：是否 `git init`。若做，按 `版本与发布.md` 第四节执行，
之后每次发布 `git tag -a v1.0.x`；**不要 push 到任何远程**（投标文件涉密）。

**文件**：新增 `version.py`、`版本与发布.md`、`.gitignore`；
改 `server.py`（启动横幅 + `/api/version` + engine 字段）、`ui/main.html`（徽标悬停）

## 2026-10-30　三项维护改进：乱码页自动导出 / 预热指标批次化+落盘 / int8 改走 NNCF

### ① 字体乱码页自动识别并强制导出（`pdf_images.py`）

**问题**：`export(only_blank_pages=True)` 的判据是"该页文字层字数 >30 就跳过"。
有些 PDF 把整段中文重映射成生僻码位（华农那份全部是 `䇴ḷ㍒…`），字数很多但一个可读字都没有，
结果 **23 页既没文字也没图**，复核时只能靠人肉发现。

**改法**：新增 `garbled_ratio(text)`——统计「正常字符之外」的占比，正常字符集为
ASCII、常用汉字 U+4E00–9FFF、中英文标点、全角符号；控制字符（`\u0011` 之类）算异常。
占比 > `GARBLED_MAX=0.5` 即判乱码页：当作"无文字页"处理，没有足够大的内嵌图时
直接 `render_page_jpeg()` 整页渲染。`page_summary()` 也带上 `乱码` 标记，
导出统计里新增 `乱码页数`。

**验证**

| 用例 | 结果 |
|---|---|
| 华农那份（96 页乱码，修前 73/96 有图） | **96/96 全覆盖**，其中 24 页走整页渲染，乱码页 81 |
| 反例：清华联合体（438 页正常文字层） | 有文字的 100 页**误判 0 页**，乱码率中位数 0.0 |

### ② 预热指标：让路次数按批次计、吞吐落盘供 `/api/engine` 显示

- `ocr_many` 的 `让路次数` 原来取 `_STAT`（进程累计），第二批会带着第一批的数；
  改成批次内差值。验证：先把进程计数置 5，跑一批 → 返回值 0（进程仍 5）。
- 预热完成后把真实吞吐写进 `work/ocr_stats.json`（只记 `有效秒≥1.0 且页数≥3` 的批次，
  整批命中缓存时页/分会虚高到几千，不写）。`/api/engine` 优先取本次进程**最新完成**的一次
  （按完成时间，不是取最大值），否则回落落盘记录，并新增
  `最近预热单位 / 最近预热时间 / 最近预热来源`；界面徽标悬停即显示。
- 端到端验证：挪走华农缓存→触发 4 页预热→`7 页 / 7.1 秒 / 59.2 页每分`，
  `/api/engine` 同步显示 `59.2（华南农业大学，22:17:25，本次进程）`，落盘文件内容一致；
  测试后缓存已还原。

### ③ int8 量化：改走 NNCF（OpenVINO 原生），依赖待装

原方案的 `_quantize_int8.py` 用 onnxruntime 的动态量化，产出 ONNX——但现在服务跑 OpenVINO，
量化完还得回 ORT 跑，等于把 2.8× 优势丢掉。新增 `_quantize_ov.py`：
用 `nncf.compress_weights()` 压 OpenVINO 模型权重、存 IR（`.xml`），
`ocr_ov_engine` 支持 `OCR_OV_MODELS=<目录>` 指向 IR，脚本自带 A/B（字级一致率 ≥0.995 且加速 ≥1.15）。

**卡在依赖**：本沙箱无外网，`nncf` 装不上（`pip` 报 SSL EOF）。需要在本机执行一次：

```
pip install --target vendor_ov nncf
cmd /c py.cmd _quantize_ov.py 16
```

脚本已确认在缺依赖时报错清晰、退出码 2；装上后即可跑完压缩 + 验收，
通过后设 `OCR_OV_MODELS=vendor\models_ov_int8` 启用，去掉变量即回滚 fp32。

**决定（2026-10-30，用户）：不做 int8。** 当前 OpenVINO fp32 的速度（单页约 1 秒、
3 并发约 60 页/分）与准确率已满足要求，不再为额外 1.3~1.8× 承担量化带来的
识别风险与依赖安装成本。`_quantize_ov.py` 与 `OCR_OV_MODELS` 仍留在代码里作为
可选工具，但**不排入计划**；除非将来页量级明显变大或换机器，否则不要再提。

**文件**：`pdf_images.py`（乱码判定 + 强制导出）、`ocr_text.py`（让路次数批次化）、
`server.py`（吞吐落盘 + `/api/engine` 字段）、`ocr_ov_engine.py`（`OCR_OV_MODELS`）、
`ui/main.html`（徽标悬停文案）、新增 `_quantize_ov.py` 与四个验收脚本

## 2026-10-30　会话分工落地：唤醒绑定到复核会话，维护会话专管后端与流程

**决定**：工作区分两个角色——`OCR 方案使用现状`（25bf26fa）负责后端与工作流维护，
`投标文件商务部分复核`（a7ea0973）负责接唤醒做复核。用户确认，从今天起生效。

**落地方式**（不靠记忆，靠磁盘）

- `pipeline\work\wake_target.json` 绑定 `session-a7ea0973-…`，
  唤醒优先级变为：显式参数 > 绑定文件 > 服务进程 `DSH_SESSION_ID`。
  已验证：`wake.py --target` 来源显示 `wake_target.json`，标题「投标文件商务部分复核」；
  `wake.py "【绑定验证】…"` 返回 True 并投递成功。
- 约定写进 `长期使用与会话管理说明.md` 第〇节「会话分工」，含：
  两个角色各自的职责、绑定/查看/切换命令、**服务必须由人在终端启动**（维护会话里起的
  后台实例活不过会话）、以及三方自检清单（绑定来源 / 8767 监听 / 界面引擎徽标）。

**为什么写进磁盘**：会话上下文会被自动压缩，"唤醒投给谁""谁改代码"这类约定最容易被
压没；绑定文件每次唤醒重读，不依赖任何会话的记忆。

**顺带确认的环境事实**

- 沙箱内 `Start-Process` / `cmd start` 拉起的服务会立即退出（实测两次，无输出、无监听），
  所以维护会话无法把服务"脱手"；长期运行必须由用户自己的终端执行 `start_server.cmd`。
- 会话可投递性看 `agentAvailable`，不看窗口是否打开：
  复核会话 `agentAvailable=true / running=false` → 可接；`前端维护`、3 个空会话为 false。

**文件**：`长期使用与会话管理说明.md`（新增第〇节）、`work\wake_target.json`（绑定文件）

## 2026-10-30　修复 OpenVINO 并发缺陷（InferRequest 不能跨线程）+ 复核华南农业大学 13.0/40

**一、OpenVINO 适配层的并发缺陷（严重，已修）**

`ocr_ov_engine.OVInferSession` 原来每个模型只建 **一个** `InferRequest` 并共享给所有线程。
OpenVINO 的 request 不允许并发使用，于是 `ocr_many(workers=3)` 时大量页面直接抛
`RuntimeError('Infer Request is busy')`——实测 **188 张图挂 111 张**，
而 `ocr_many` 把异常记进「失败」后继续，**页面文字就这样静默变成空串**，
复核会拿着空白页去判分（本次华农 96 页里 54 页一度为空）。

修法：`threading.local()` 每线程各建一个 request，编译好的模型共享。
修后同一批 188 张：**成功 188 / 失败 0**，耗时 35.9 秒（OpenVINO，3 并发）。

**这一条也解释了为什么之前"24 页预热 51.6 页/分"看起来正常**——那次页数少、
且部分命中缓存，没暴露出来。凡是「OCR 结果突然大面积空白」的现象，先查这个。

**二、字体乱码 PDF 的处理经验（华农那份）**

华农商务标 96 页，文字层是**字体编码重映射**（整段中文变成 `䇴ḷ㍒…` 一类字符，
不可读且无简单还原规则）。这带来两个坑：

1. 导出图片默认 `only_blank_pages=True`，判据是"该页文字层字数 >30 就不导出"，
   乱码页字数很多 → **23 页完全没有图**，等于这 23 页既读不了文字也没有图；
2. 只导出内嵌图片时，部分页只有小图标（<8KB）也会被跳过。

处置：对缺图页用 `pdf_images.render_page_jpeg()` 整页渲染补齐（23 页，全部成功），
再把 96 页全部 OCR 成 `*.ocr.txt`（按 `=== pN ===` 分段）供检索。

**待办（未做）**：`pdf_images.export` 应识别"文字层是乱码"并强制导出该页图。
识别办法：随机取该页文字，统计 U+2800–U+4FFF 区间字符占比，超过 60% 即视为乱码。

**三、华农复核结论（13.0 / 40）**

依据全部来自扫描页 OCR（文字层不可用）。逐项：

| 项 | 分值 | 得分 | 关键判断 |
|---|---|---|---|
| 1 淡水壳菜科研业绩 | 4 | 0.0 | 业绩表仅 2 项环北部湾广东工程的**结构数值计算专题**，与淡水壳菜无关 |
| 2 供水工程业绩 | 6 | 2.0 | 两项合同同属**同一个工程**，按注 1「相同项目不重复计分」只计 1 项；流量为 16.32 亿 m³/年**折算** 51.8 m³/s（非原文） |
| 3 获奖 | 10 | 1.0 | 中国水力发电工程学会（国家一级学会）三等奖 1 分；广东省水利学会一等奖属**省级学会**不计 |
| 4 企业信用 | 6 | 6.0 | 平台页显示「实时信用分数 100.0」（p96） |
| 5 项目负责人 | 2 | 0.0 | 张巍教授但**职称专业是土木工程**；社保 202601-202603 与要求 202512-202602 不符 |
| 6 组成员 | 2 | 0.0 | 李学副教授（土木工程、**职称证书未发**）、余长洪讲师，其余在读无职称 |
| 7 专家组 | 6 | 0.0 | 3 人中 1 讲师、1 无证书 → 既非"全部正高"也非"全部高工/副教授以上" |
| 8 服务承诺 | 4 | 4.0 | p92-93 含「完全响应」+「更加优质高效」两要件 |

未决项：2（同项目去重 + 折算出流量）、3（省级学会与一级学会边界）、5（"相关专业"边界）。
投标人自评 15（业绩 4 / 获奖 1 / 信用 6 / 成员 0 / 专家 0 / 承诺 4），
与复核差 2 分，差异全部落在项 2 的去重口径上。

**文件**：`ocr_ov_engine.py`（线程安全修复）、
`项目\…\复核报告\华南农业大学_复核结果.json`（新建）、
`_export_all_pages.py`、`_render_missing.py`、`_ocr_bid.py`（新增工具）

## 2026-10-30　界面显示当前 OCR 引擎：`/api/engine` + 工具条徽标

**背景**：引擎是进程级配置（启动时由 `OCR_ENGINE` 决定），但界面上看不到。
切了后端、或者缓存因为换了后端而重跑时，没人知道现在到底跑的是哪个。

**改法**

- 后端新增 `GET /api/engine`（与 `/api/prewarm` 分开：一个是进程配置，一个是某次任务的状态），
  返回：`引擎 / 显示 / 版本 / 设备 / 并发 / 最近预热页每分 / 参考页每分 / 说明`；
- 界面在「评分结果」工具条末尾（`归档` 按钮右侧、项目状态左侧）加 `<span id="engineBadge">`，
  显示成 `引擎：OpenVINO · CPU · 3 并发`；鼠标悬停看版本、吞吐、以及
  「切换引擎后缓存按引擎分开，旧缓存不命中会重跑一次」；
- 页面初始化与点「刷新结果」时都会刷一次徽标。

**验证**

```
GET /api/engine
{
 "ok": true, "引擎": "openvino", "显示": "OpenVINO",
 "版本": "2025.3.0-19807-44526285f24-releases/2025/3",
 "设备": "CPU", "并发": 3,
 "最近预热页每分": null, "参考页每分": 51.6,
 "说明": "切换引擎后缓存按引擎分开，旧缓存不会命中，会重跑一次"
}
```

- 服务重新拉起后 `GET /` 返回的 HTML 里 `engineBadge`、`loadEngine(` 都在；
- 监听 8767（PID 2592），`OCR_ENGINE=openvino`。

**发现的环境问题（未修，待决定）**

`start_server.cmd` 里的 `start "" /min cmd /c ...` 在本会话的沙箱里已经拉不起进程
（执行后无监听、无日志）。为让界面可用，本次服务改用「托管后台任务」启动
（`python -u server.py --host 0.0.0.0 --port 8767 >> server.out.log`），
代价是**这个会话结束/DSH 重启它会一起没**。长期跑请在自己终端里执行
`start_server.cmd`，或把它改成计划任务。

另：`start_server.cmd` 是 `--host 0.0.0.0`（局域网可访问、无鉴权）。
**2026-10-30 用户已决定：保持 0.0.0.0，不改回 127.0.0.1。**
前提是只在本机/内网使用，不得做端口映射或公网暴露；界面本身没有登录，
局域网内谁都能打开看投标文件与分数——这一条作为已知风险记录在案。

**文件**：`server.py`（`/api/engine` + `_engine_info`）、`ui/main.html`（徽标 + `loadEngine()`）

## 2026-10-30　后端由单一会话维护：合并两版预热指标、修掉负数、OpenVINO 上线验证

**背景**：16:00 前后有两个会话在并行修改 `server.py` / `ocr_text.py`：
一边是「认领即暂停预热 + 唤醒消息带进度」，另一边加了 `让路秒 / 有效耗时秒 /
页每分钟` 三个指标并把预热并发改回 3。用户决定后端代码改由本会话统一负责。

**发现的问题（不是猜测，是跑出来的）**

手动预热 2 页返回：`耗时秒 31.7 / 让路秒 54.4 / 有效耗时秒 -22.7` —— 让路时间比总耗时还长，
有效耗时是负数。根因两条：

1. `让路秒` 记在 `_STAT` 里，**是进程累计**，第二次预热会继承上一次的等待；
2. 让路时间按**线程相加**，3 个线程各等 10 秒被算成 30 秒，必然超过墙钟。

**改法**

- `ocr_text.py`：新增 `_hold_begin/_hold_end/_hold_wall_snapshot`，用「正在停手的线程数
  从 0 变 1 记起点、回到 0 累加」的方式统计**墙钟**让路时间；`ocr_many` 开跑前取快照、
  结束时取差值，返回 `让路秒`（本批次墙钟）、`有效秒 = max(0, 耗时 − 让路秒)`，
  另加本批次 `让路次数`。多线程并发停手只计一次。
- `server.py`：改用上面的返回值；`有效秒` 为 0 时用 0.1 兜底避免除零；预热注释补上
  OpenVINO 的实测数据（两种后端都是 3 并发最优）。

**并发实测（8 张重扫描页，页/分）**

| 并发 | ONNX Runtime | OpenVINO |
|---|---|---|
| 1 | 8.5 | 20.2 |
| 2 | 15.8 | 38.1 |
| 3 | 16.0 | **60.8** |
| 4 | 14.9 | 60.9 |

**上线验证（重启后的真实服务）**

- 服务 PID 6836，`OCR_ENGINE=openvino`（`start_server.cmd` 默认值），`/` 返回 200；
- 跑 24 页预热：**27.9 秒，51.6 页/分**（同条件 ONNX Runtime 约 16 页/分），
  指标自洽：`让路秒 0.0 / 有效耗时秒 27.9 / 页每分钟 51.6`；
- 2 页那次 0.1 秒完成，是因为该页已在缓存里（不是异常）。

**当前基线**

- 单页约 1.0 秒、3 并发约 60 页/分，比接入 OpenVINO 前的 8.7 秒/页快约 6 倍；
- 缓存按引擎分开：切到 OpenVINO 后旧缓存不命中，会重跑一次（现约 1 秒/页），之后正常命中。

**文件**：`ocr_text.py`（让路墙钟统计 + 返回值）、`server.py`（指标口径 + 注释）、
`_bench_ov_workers.py`（新增，OpenVINO 并发基准）、`_check_throughput.py`（新增，
对运行中的服务跑一次预热并读吞吐）

## 2026-10-30　接入 OpenVINO 后端：12 页实测 4.34 → 1.54 秒/页（2.82×），文字零差异

**背景**：需求是「准确率不变、速度提上去」。参数层面已证明没有免费午餐（见同日
「OCR 提速实测」条），OpenVINO 是剩下的两条路之一：模型不变、只换推理后端。

**关键决定：不装 `rapidocr_openvino`，自己写适配层**

`rapidocr_openvino` 是旧包（已不再维护），且在 OpenVINO 2025.3 上是否兼容未知。
实测发现更简单的路：`rapidocr_onnxruntime` 的三个子模块在构造时只用到
`OrtInferSession`，把这个名字换掉即可，模型 / 预处理 / 后处理 / 识别字典全不变。
新增 `ocr_ov_engine.py`：

- `OVInferSession`：`openvino.Core().read_model(onnx)` → `compile_model(device)`，
  `__call__(x)` 返回 `[输出数组]`，与 `OrtInferSession` 接口一致；
- 识别字典仍从 ONNX 的 custom metadata 读（用 onnxruntime 只读元数据、不推理），
  所以输出与 ONNX Runtime 同一口径，可以逐字比对；
- `patch()` 替换三处 `OrtInferSession`（幂等）；
- 设备可切：`OCR_OV_DEVICE=CPU`（默认）| `GPU`。

`ocr_text.engine()` 在 `OCR_ENGINE=openvino` 时调用 `patch()`；缓存签名带 `engine` 键，
两套引擎的缓存不混用。`start_server.cmd` 默认 `OCR_ENGINE=openvino`（可覆盖）。

**实测一：裸模型微基准**（毫秒/次，best of 3，随机输入）

| 模型 | ONNX Runtime CPU | OpenVINO CPU | OpenVINO GPU(iGPU) |
|---|---|---|---|
| det 1×3×736×1056 | 162.0 | **56.0** | 107.0 |
| rec 6×3×48×320 | 143.0 | **42.3** | 58.0 |
| cls 6×3×48×192 | 5.0 | **3.0** | 20.7 |

核显（Iris Plus）反而比 CPU 慢，所以默认走 CPU。

**实测二：整页端到端**（同一批页图，两个引擎各跑一遍，逐字比对）

| 页数 | ONNX Runtime | OpenVINO | 加速 | 字级一致率 |
|---|---|---|---|---|
| 3 页（冒烟） | 4.46 秒/页 | 0.93 秒/页 | 4.77× | 1.0000 |
| 12 页 | 4.34 秒/页 | 1.54 秒/页 | **2.82×** | **1.0000（5606 字，差异 0）** |

**启用 / 回滚**

```
启动脚本已默认：  start_server.cmd
手动启动：       set OCR_ENGINE=openvino
回滚：           set OCR_ENGINE=onnxruntime
验收：           cmd /c py.cmd _verify_ov_engine.py 12
```

注意：缓存按引擎分开，切换到 OpenVINO 后**已缓存的页会重跑一次**
（按 1.5 秒/页算，400 页约 10 分钟），之后照旧命中。

**并发风险（重要）**

本次开发期间检测到**另一个会话在同时改同一套代码**：`server.py` 被加入了
`让路秒 / 有效秒 / 页每分钟` 三个字段（16:22），预热并发又被改回 3（我这边是 2），
且 16:06 已由该会话完成望华那份复核（28.0/40）。同一份文件被两个会话同时编辑有
互相覆盖的风险，建议约定「只在一个会话里改代码」。

**文件**：`ocr_ov_engine.py`（新增）、`ocr_text.py`（engine 开关接 OpenVINO）、
`_verify_ov_engine.py`（新增，A/B 验收）、`_bench_ov_raw.py`（新增，裸模型基准）、
`start_server.cmd`（默认引擎）

## 2026-10-30　唤醒目标可绑定到指定会话（`wake.py --list / --set`）

**背景**：工作区下有多个会话，而唤醒只能投给「启动服务时所在的那个会话」
（环境变量 `DSH_SESSION_ID`），想指定某一个会话没有入口。

**可用的接口**（实测）：DSH Web 的 RPC `session/list`，参数是
`{"_request": {}}`，返回每个会话的 `sessionId / title / cwd / updatedAt /
running / blank`——也就是说标题、工作目录、是否在跑都拿得到，不用去解压
`session.v4.jsonl.zstd`。

**改法**：`wake.py` 增加目标解析与 CLI，唤醒目标的优先级为

```
显式参数 > pipeline\work\wake_target.json > 环境变量 DSH_SESSION_ID
```

```
python wake.py --list          # 列出会话（标题/目录/最近活动），* 标出当前绑定
python wake.py --set 3         # 按序号绑定，也可直接给 session-id
python wake.py --target        # 看当前绑定到谁、来自哪个来源
python wake.py --clear         # 清除绑定，回落到环境变量
python wake.py "自检"          # 立即发一条测试消息确认投递正确
```

**验证**（本机实跑）

- `--list` 列出 31 个会话（跨工作区）；本工作区 `D:\DSH\投标文件复核` 有 **7 个**，
  其中 4 个有标题：`OCR 方案使用现状`(25bf26fa)、`Python 应用启动错误`(6da59e87)、
  `投标文件商务部分复核`(a7ea0973)、`前端维护`(6c99b641)，另 3 个未命名；
- `--set 1` → 写入 `work\wake_target.json`（含标题、cwd、设定时间）；
- `--target` → `来源=wake_target.json`，标题正确；
- `--clear` → 文件删除，来源回落 `DSH_SESSION_ID`。

**注意**

- 绑定到别的会话后，**当前会话就收不到唤醒了**，复核消息会投到被绑定的那个；
  目标会话必须在线（`running`/`agentAvailable`），否则前端显示「唤醒失败」。
- `server.py` 里 `import wake` 都在函数内（延迟导入），所以改 `wake.py` 不必重启服务；
  只有改了 `server.py` 才重启。

**文件**：`wake.py`（重写目标解析 + CLI）、`start_server.cmd`（注释补充用法）

## 2026-10-30　新增 start_server.cmd：服务重启标准化（后台启动 + 日志 + 唤醒变量检查）

**背景**：重启 8767 每次要手打一条长命令，其中 `ENABLE_WAKE` 与 `DSH_SESSION_ID`
两个环境变量漏一个，唤醒就哑了，而且现场看不出来（任务只会停在「待处理」）。
这次重启就踩到了：`$env:ENABLE_WAKE` 一直是空的。

**改法**：新增 `pipeline/start_server.cmd`

- 自动 `cd` 到脚本所在目录，默认补 `ENABLE_WAKE=1`；
- 未设置 `DSH_SESSION_ID` 时打印警告，说明"前端会显示唤醒失败、需手动发一句话"；
- 用 `start "" /min cmd /c "python -u server.py --port 8767 >> server.out.log 2>&1"`
  后台启动，日志追加到 `server.out.log`，关掉最小化窗口即停服；
- 文件内注释与提示全部用 ASCII：控制台代码页是 GBK，UTF-8 中文会被 cmd 截断成乱码
  并导致语法错误（第一次写中文版就报了 `'ll' is not recognized`）。

**用法**

```
start_server.cmd          # 在带 DSH_SESSION_ID 的环境里执行（DSH 会话内）
```

**验证**

- 旧实例（PID 10620，12:04 启动的旧代码）已停止；新实例 PID 17800 监听 8767；
- `/api/prewarm` 由「望华 运行中」变为 `{}`，可确认内存状态来自新进程；
- 队列 5 条任务完好（望华 待处理、其余 4 家已完成分数不变）；
- `wake.py` 自检返回 `True 已唤醒会话 session-25bf26fa…`，唤醒通路正常；
- 期间误起过一个 8768 测试实例，已停止，现只有 8767 在监听。

**文件**：`start_server.cmd`（新增）、`_probe_ports.py`（新增，用 IP Helper API 查
端口归属 PID，`netstat`/`Get-NetTCPConnection` 在本沙箱拿不到结果时用它）

## 2026-10-30　流程优化（二）：复核认领即暂停预热 + 唤醒消息带预热进度

**背景**：上一条只做了「前台心跳让路」，只覆盖"正在识别"的那几秒。复核读文件、
看图的几分钟里心跳是冷的，后台预热会趁机恢复满速；等复核再发起识别，又得重新
抢一轮。所以要一个更硬的闸门：**只要队列里有「处理中」的复核任务，后台预热整段停手**。

**改法**

- `ocr_text.py`
  - `review_active()`：读 `work/queue/*.json`，只要有任务状态是「处理中」就返回 True
    （跨进程可用：复核进程 claim 之后，服务端预热立刻能看到），结果缓存 5 秒；
  - `background_hold()`：心跳新鲜 **或** 复核处理中 → 返回原因，后台据此停手；
  - 让路循环改为「整段等待」，单次上限 30 分钟（防止复核异常卡死后台永不恢复）。
- `server.py`
  - 预热进度：`_PREWARM_STATE` 增加 `总数 / 已完成 / 百分比`，由 `on_progress` 实时更新，
    `/api/prewarm` 直接可见；
  - 唤醒消息新增【预热】段，例如「甲公司 预热中 30/120 页（25%，并发 2）；
    乙公司 预热完成 88 页，312 秒。复核期间预热会自动停手（不再抢 CPU），
    不必等它；它会在你结单后自行补完。」；
  - 可选等待：`WAKE_WAIT_PREWARM=<秒>`，让唤醒先等本批次预热跑完（默认 0 = 不等）。

**为什么默认不等预热**

等预热跑完再唤醒，会把复核开始时间推迟 5~10 分钟；而预热的 120 页是启发式挑的，
未必是复核真正要用的页。认领即暂停已经能保证复核不被打扰，所以默认「立即唤醒 +
自动停手」，需要"先烘热再开工"时把 `WAKE_WAIT_PREWARM` 设成 300 之类即可。

**验证**（`_verify_flow_gate.py`，用临时目录冒充队列，不碰真实队列）

| 检查 | 结果 |
|---|---|
| 真实队列（无处理中） | `review_active()=False`，后台可跑 |
| 放假「处理中」任务 | `background_hold()='复核处理中'` |
| 闸门期内（6 秒）后台完成页数 | **0 页**，线程仍在等待 |
| 撤掉假任务后 | 立即恢复，2 页完成，耗时 19.3 秒 |
| 预热摘要文案 | 输出正确 |

`server.py` / `ocr_text.py` py_compile 通过。

**生效**：需重启 8767 服务（重启会把 wake 绑到当前会话，按《长期使用与会话管理说明》
在自己的会话里重启）。

**文件**：`ocr_text.py`、`server.py`、`_verify_flow_gate.py`（新增）

## 2026-10-30　流程优化：OCR 前后台让路 + 全进程单飞（复核不再被后台预热拖慢）

**背景**：中建二局那份 56 页 OCR 跑了 8.1 分钟（8.72 秒/页），同类页独占时只要
2.4~3.2 秒/页。原因是三路重活并行抢 8 个逻辑核：

1. 提交后的后台预热（第 3 条起一直是 3 线程）；
2. `read_bid` 的串行 OCR；
3. 复核会话自己的 OCR（另一个进程，服务端看不见）。

onnxruntime 每个会话默认开满 8 线程，三路并行就是 20+ 线程抢 8 核，单页 2.4 秒
劣化到 8.4 秒；同一页还可能被两路各算一遍（缓存要算完才生效）。

**改法**

- `ocr_text.py`
  - 前台心跳 `work/.ocr_fg`：前台每识别一页刷新一次（最多每秒写一次）；
  - `ocr_many()` 新增 `lock`（进程内单飞）与 `yield_to_foreground`（后台让路）：
    后台每页开跑前若发现前台在识别，**整段等待**（最多 90 秒）直到前台安静
    20 秒；只睡 1 秒没用——那一页仍会和前台抢同一批核心，实测收益只有 10%；
  - `mark_foreground()`：其它前台重活（导出扫描页）复用同一心跳；
  - 运行时统计新增「让路」计数。
- `server.py`
  - `HEAVY_LOCK`：预热与 `read_bid` 两路 OCR 共用，同一时刻只识别一页；
  - 预热并发 3 → 2（`OCR_PREWARM_WORKERS` 可调），预热状态新增「并发」「让路次数」；
  - 导出扫描页的进度回调刷新前台心跳：导出期间预热让路；
  - 预热线程 `yield_to_foreground=True`。

**实测**（同一批 4 页前台、每轮删缓存重算、引擎已预热；三轮交替排除顺序效应）

| 场景 | 前台 4 页耗时 | 相对独占 | 后台 8 页完成 |
|---|---|---|---|
| A 独占 | 17.0 / 17.2 秒 | 1.00 | — |
| B 并行·不让路 | 43.1 秒 | **2.5×** | 50.5 秒 |
| C 并行·让路 | 18.7 / 16.2 秒 | **0.95~1.09×** | 77.7 秒 |

结论：不让路时前台被拖慢 2.5 倍；让路后前台回到独占水平，代价是后台晚完成
（77.7 秒），符合「复核优先」。

**生效条件**：需重启 8767 服务。重启会把 `wake.py` 绑到当前会话，请按
《长期使用与会话管理说明》在自己的会话里重启，否则唤醒会投错会话。

**边界**

- 让路是整段等待，最长 90 秒；复核持续忙时预热被推迟，但不会永久卡死；
- 删掉 `work/.ocr_fg` 即恢复并行；
- 只影响后台预热，不改复核与 `read_bid` 的行为。

**文件**：`ocr_text.py`、`server.py`、`_bench_flow_yield.py`（新增，交替轮次对照实验）

## 2026-10-30　OCR 引擎可切换：新增 OpenVINO 试跑通道（默认仍 ONNX Runtime）

**背景**：换 OpenVINO 是上一条（参数调优全部否决）之后剩下的两条路之一：
模型不变、只换推理后端，理论上精度不该变，速度可能提升。

**做法**

- `ocr_text.py` 增加引擎开关：`OCR_ENGINE=openvino` 时用 `rapidocr_openvino`，
  否则仍用 `rapidocr_onnxruntime`（默认，行为不变）。两个包 API 相同、模型相同
  （PP-OCRv4 det/rec/cls），换的只是后端。
- 引擎装在**独立目录** `pipeline\vendor_ov`，不动现有 `vendor`；模块启动时把
  `vendor_ov` 追加到 `sys.path`（追加而非插入，现有依赖仍优先从 vendor 解析）。
- 缓存签名只在非默认引擎时多带一个 `engine` 键：默认档历史缓存继续有效，
  两套引擎的结果不会互相命中。

**安装（一次性）**

```
pip install --target vendor_ov openvino
pip install --target vendor_ov --no-deps rapidocr_openvino==1.4.4
```

**验收**

```
cmd /c py.cmd _verify_openvino.py 8
```

脚本逐页对比 ONNX Runtime 与 OpenVINO：耗时、字级一致率、进程 RSS 增长，
按「一致率 ≥0.995 且加速 ≥1.2 且内存增长 <500MB」给通过/不通过。
通过才在启动服务前设 `OCR_ENGINE=openvino`；不通过去掉变量即回滚。

**已知风险（官方文档明说）**

OpenVINO 推理完大图后内存不释放，8G 机器上连续跑极易 OOM。因此即使验收通过，
也建议：workers 压到 2、`max_side` 保持 1600、每 50~100 页回收重启 OCR 进程。
RapidOCR 官方也把 CPU 端首选仍留给 ONNX Runtime，OpenVINO 只是「更快但漏内存」。

**验证（本机已做）**

- `ocr_text.py` / `_verify_openvino.py` py_compile 通过
- 默认档：同页缓存命中 0.018s、103 字，签名仍为 size/mtime/max_side/fp（历史缓存有效）
- `OCR_ENGINE=openvino` 且未装包时：`available()` 返回 False 并给出安装提示，不抛栈

**未验证**：本沙箱无外网，装不了 openvino，速度/一致率/内存三项需你在本机跑一次
`_verify_openvino.py` 才有数。

**动了哪些文件**

- `pipeline/ocr_text.py`：引擎开关 + `vendor_ov` 路径 + 缓存签名 `engine` 键
- `pipeline/_verify_openvino.py`：新增，OpenVINO A/B 验收（含 RSS 监控）

## 2026-10-30　OCR 提速实测：参数层面没有「准确率不变」的免费提速，只剩 int8 一条路

**背景**：要求「准确率不变的前提下，把 OCR 速度提上去」。本机 i5-1035G4 / 8G /
Iris Plus / 无独显，ONNX Runtime 1.19.2（仅 CPU EP），RapidOCR 1.4.4 +
PP-OCRv4 mobile（det 4.7MB / rec 10.9MB / cls 0.6MB），页图 3306×4676
（解码后 46MB/张），长边缩到 1600 后识别。

**实测（8 页样本，同页逐字比对；测量时机器上正跑着中建二局 56 页的 OCR 任务，
绝对值偏慢，只看相对）**

| 改动 | 耗时 | 加速 | 字级一致率 | 结论 |
|---|---|---|---|---|
| 现状（rec 批 6 / intra 默认 / 3 线程） | 8.17 s/页 | 1.00 | 基准 | — |
| rec 批 6 → 1 | 7.90 s/页 | 1.05 | 0.999（8 页差 3 字） | 收益太小 |
| intra=2 + 4 线程 | 14.41 s/页 | 0.58 | 1.000 | **更慢**，8G 下并发解码抢内存 |
| 降采样解码 + 批1 + intra2 | 5.51 s/页 | 1.49 | **0.9827**（p0014 差 38 字） | 掉准确率，**否决** |
| det 长边 1600 → 2200 | 23.4 vs 19.5s（单页） | 0.83 | 1124 vs 1125 字 | 无精度收益，否决 |
| 关 cls | 少 0.04~0.1s | ~1.01 | 一致 | cls 不是优化点 |
| 行级缓存（24 页 744 行） | — | 0 | 重复率 0% | 无收益，否决 |

**根因（决定还有没有空间）**

- 时间大头在 rec：PP-OCRv4 mobile 固定 48px 高，一行按长宽比拉宽后送进网络，
  算力 ∝「行数 × 行宽/行高 × 48²」，即**与页面文字量成正比、与页图分辨率无关**。
  dense 页（p0012：39 行 / 1125 字）单 rec 段 4.7~13s，det 只有 0.9~2.3s。
- 所以提分辨率不掉字、也不省时；降分辨率只省 det，省不出多少。
- 8G 内存是并发硬上限：4 并发 × 46MB 原图解码会抢内存，实测反慢 1.7 倍。

**留给速度的唯一「非换模型」方案：int8 动态量化**

Ice Lake 有 AVX-512 VNNI，ONNX Runtime 的 int8 卷积核能吃到，社区常见 1.5~2×。
新增 `_quantize_int8.py`：把 vendor 里三个 onnx 量化到 `vendor/models_int8/`，
并立刻用同一批页图与 fp32 逐字比对，按「一致率 ≥0.995 且加速 ≥1.2」给出通过/不通过。
需先 `pip install onnx`（量化 API 依赖 onnx，onnxruntime 不带；本沙箱无外网，未实测）。

**其余可选路（按可行性）**

1. 硬件：16G 内存 + 更强 CPU 是唯一线性解法；Iris Plus 走 DirectML 需另装
   `onnxruntime-directml`，核显共享内存，收益不稳，须单页 A/B 验证。
2. 调度：OCR 与复核不要同时跑（实测同一份活从 2.4s/页劣化到 8.4s/页）；
   上传后立刻预热 OCR，别让复核等。
3. 云 OCR：对印章/影印/表格确实强，但投标文件涉密，只能脱敏抽样核对。

**已还原**：`ocr_text.py` 曾试做 `OCR_TUNE=1` 加速档（含降采样解码），验收不过，
已逐行还原，默认行为与改动前一致（py_compile 通过；同页 103 字、首行文本一致）。

**动了哪些文件**

- `pipeline/ocr_text.py`：加后再还原，净零改动
- `pipeline/_verify_ocr_tune.py`：新增，通用 A/B 验收（字级一致率 / 加速比 / 异常页）
- `pipeline/_quantize_int8.py`：新增，int8 量化 + 验收
- `pipeline/_bench_ocr_isolate.py`：新增，逐项隔离哪个开关会改文字

## 2026-10-29　复核结果：汇总改成一张表（投标人 / 评分项 / 置信度 / 合计）

**背景**：页面已回退成原来的单页设计（见下一条「回退」）。这次只在单页版上动「复核结果」这一处。

**改法**

- 原来 6 张单位大卡（左边 30px 巨号分数、右边三行小字、第三行还是 `结论` 截前 70 字）
  → **一张表，一行一个单位**；
- 字段四个：`投标人`、`评分项`（`12 项　已定 36　未定 0`）、
  `置信度`（`高 12　中 0　低 0`）、`合计`（`36 / 40 分`，绿字加粗）；
- `结论` 不再显示（数据仍在 `项目\<项目名>\复核报告\*.json`，`生成汇总` 照常用）；
- 汇总从 `<main>` 最顶上移到「评分结果」卡片里、紧跟明细之上 —— 原来它跟结果区隔着整页；
- 点任意一行 → 平滑滚到该单位的明细块并高亮 1.4 秒（`#detail-N` + `.flash`）；
- 明细表（每单位 12 项）保持原样，仍在汇总表下面。

**文件**：`ui/main.html` —— `loadScores()` 摘要段重写；`#summary` 容器下移；明细块加 `id="detail-N"`；样式加 `.flash` 动画。

**验证**：6 个单位取值 —— 中建二局 36 / 40、世纪达 39.5 / 40、广旗 20.1 / 40、
德勤 26.1 / 40、望华 28 / 40、金辉华（联合体）39.5 / 40；
页面标签成对闭合、`<style>`/`<script>` 括号配平；8767 取回 111042 字节已是新版，且仍无 `class="shell"`（没走回分页）。

## 2026-10-29　回退：界面恢复原来的单页设计（撤销左侧 7 步导航与汇总表）

**原因**

分页后的形态不是想要的：要的是原来那种一页到底、所有内容同屏的页面。

**做法**

用 `ui/main.html.bak_before_views` 整份覆盖回 `ui/main.html`，SHA-256 与备份逐字节一致（111786 字节）。
本次一并撤销：

- 左侧步骤栏、`#/project`…`#/expert` 七个视图、每页底部的「上一步 / 下一步」；
- 评分项分组折叠与「折叠全部」按钮；
- 「复核结果」顶部的汇总表 —— 6 张单位大卡、`结论` 截前 70 字的显示方式恢复原样。

**验证**：8767 取回 109403 字节（文本模式把 CRLF 归一成 LF，正是 111786 − 2383 行），
`class="shell"` 0 个、`id="v-review"` 0 个、旧顶栏 `<div class="top">` 1 个 —— 已回到旧版。

**留档**：`_restructure_views.py`、`_check_*.py` 与上面两条重构记录未删除，需要时随时可再套用。

> 随后又在上面的单页版上单独把「复核结果」改成了一张汇总表（见文件开头一条），其余仍是本条的旧版形态。

## 2026-10-29　复核结果顶部：6 张摘要大卡 → 1 张汇总表（点行跳明细）

**问题**

「复核结果」页每个投标单位顶部一张摘要大卡：左边 30px 巨型分数，右边三行小字，
第三行还是 `结论` 截前 70 字。而 `结论` 以
「合计 36.0 / 40 分。**单一主体投标（非联合体）。**①类似项目业绩（幕墙）8.0：…」开头，
截在中间两头不靠。本项目 6 个单位就是 6 张大卡，没看明细先滚掉一屏多。

**改法**

改成一张表，一行一个单位：

| # | 投标人 | 复核得分 | 评分项 | 置信度 |

- 「复核得分」绿字加粗：`36.0 / 40 分`；
- 「评分项」列：`12 项　已定 36.0　未定 0`；
- 「置信度」列：`高 12　中 0　低 0`；
- 点任意一行 → 平滑滚到该单位的明细块并高亮 1.4 秒（`#detail-N` + `.flash`）；
- `结论` 不再显示（数据仍在 `项目\<项目名>\复核报告\*.json`，`生成汇总` 照常用）。

**文件**：`ui/main.html` —— `loadScores()` 摘要段重写（约 +55 行），明细块加 `id="detail-N"`，
样式加 `.flash` 动画。

**验证**：6 个单位取值 —— 中建二局 36.0/40、世纪达 39.5/40、广旗 20.1/40、
德勤 26.1/40、望华 28.0/40、金辉华（联合体）39.5/40；
页面标签成对闭合、`<style>`/`<script>` 括号配平与改动前一致。

## 2026-10-29　界面重构：从「一页到底」拆成左侧 7 步导航

**问题**

`ui/main.html` 是单页 2383 行 / 111 KB，5 张卡片竖着排：
项目信息 → 评分标准 → 招标文件 → 投标文件 → 评分结果（专家对比还嵌在结果卡最底下）。
用起来的问题：

- 想看/操作「评分结果」，每次都得先滚过项目信息、几十个评分项、两个文件列表；
- 评分项一多（本项目 30+ 项），单是评分标准那张卡就超过两屏；
- 专家对比埋在结果卡尾部，几乎找不到；
- 刷新后回到顶部，得重新滚一遍。

**改法**（只动结构与样式，接口、业务逻辑、元素 id 一律不动）

| 原来 | 现在 |
|---|---|
| 顶部一条工具栏 + 5 张卡片竖排 | 左侧固定步骤栏（7 步）+ 一次只显示一个视图 |
| 「评分结果」卡里 9 个按钮混在一行 | 拆成「复核执行」（开始复核 / 自检 / 识别计划 / 生成要点）与「复核结果」（刷新 / 生成汇总 / 查看汇总 / 归档） |
| 专家对比是结果卡里的子卡 | 独立为第 7 步 |
| 分组全部展开 | 每个分组可单独折叠，工具条加「折叠全部」 |

- 地址栏用 hash：`#/project`、`#/rules`、`#/tender`、`#/bid`、`#/review`、`#/result`、`#/expert`；
  刷新、后退都停在原视图，并记住上次所在视图（localStorage `dsh_ui_view`）；
- 每个视图底部有「上一步 / 下一步」；
- 操作提示 `#amsg` 提到内容区顶部，任何视图都能看到「处理中 / 失败」；
- 窄屏（<860px）步骤栏自动变横向。

**动了哪些文件**

- `ui/main.html`：新增 shell / 侧栏 / 视图容器 / 视图切换（约 90 行）与分组折叠（约 15 行），
  其余 JS 与所有 `id` 原样保留；2383 → 2548 行。
- 备份：`ui/main.html.bak_before_views`（要回退，直接覆盖回去即可）。
- 留档：`_restructure_views.py`（改动脚本，逐条锚点断言，任一不匹配即整体放弃）；
  自检：`_check_views.py`、`_check_nesting.py`、`_check_brackets.py`。

**验证**

- 端口 8767 实取页面已含 `class="shell"` / `id="v-review"`，旧顶栏 `<div class="top">` 已为 0；
- 标签成对闭合（section 7 / div 63 / main 1 / aside 1），`<style>`、`<script>` 括号配平与改动前一致；
- `getElementById` 引用的 71 个 id 中，仅 `planPanel`、`submitProg` 不在静态 HTML 里——
  这两个本来由脚本动态创建，属正常。

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

---

## 2026-10-28　更正：长江勘测项2 由 4.0 改为 6.0（「包括」不是扣减项）

**问题**

复核长江勘测时，公明水库-清林径水库连通工程的批复写：

> 东江停水应急供水规模为 **347 万立方米/天（包括香港 10 立方米/秒）**

我读成「347 万 m³/天 里有 10 m³/s 是给香港的，扣除后约 30 m³/s」，
判定不达 40 m³/s 门槛，项2 只给 4.0 分并标「待核」。

**用户指正：包括的。** —— 括号是**构成说明**，说明这个总量里含香港那 10 m³/s；
香港供水本身就是东深供水工程的任务之一，属于该工程的引水规模，不应扣除。

```
347 万 m³/天 ÷ 86400 s = 40.16 m³/s > 40  ✓
```

**更正结果**

| 项 | 原得分 | 更正后 | 依据 |
|---|---|---|---|
| 2 | 4.0 | **6.0（封顶）** | 公明-清林径应急供水规模 40.16 m³/s 认定 |
| 合计 | 31.0 | **33.0** | |

三项业绩现已全部认定：滇中引水 135 m³/s（p50）、渝西 42.51 m³/s（p70）、
公明-清林径 40.16 m³/s（p35），3×2=6 分达封顶。
未决项由 3 项减为 2 项（仅剩项3 上海学会奖、项4 企业信用）。

**沉淀为规则**

`通用口径.md` M 节补 M9-M10：

- M9 括号里的「包括 / 含 / 其中」是**构成说明**，不是扣减项；
  只有明确写「扣除 / 不含 / 另有」时才扣减；
  判断某部分是否属于本工程规模，看该部分的供水任务是否属于本工程，
  而不是看它在不在括号里。
- M10 总量与分项的判别表（渠首流量=总量、分水口=分项、泵站=分项等）。

**这是同一类错误的第三次**

| 次 | 错误 | 后果 |
|---|---|---|
| 1 | 关键词检索漏命中（p150 审查意见） | 项2 少 2 分 |
| 2 | 把分项当总量（p189 的 9.59 vs p188 的 46.52） | 项2 少 4 分 |
| 3 | **把"包括"读成"可扣除"**（347 万 m³/天） | **项2 少 2 分** |

三次都发生在「读数字」这一步，都会低估得分。**读数字比找数字更容易出错。**

**动了哪些文件**

- `复核报告\长江勘测规划设计研究有限责任公司_复核结果.json`：项2 依据、明细、置信度
- `通用口径.md`：M 节补 M9-M10

---

## 2026-10-28　修复：内联字典被非贪婪正则截断（48 页证书导出 0 张图）

**现象**

复核长江勘测规划设计研究有限责任公司（珠江三角洲项目，125 页）时，
解析体检报：`无文字页 48 页，但只导出 0 张图`。

**根因**

该 PDF 的页字典把资源写成**内联嵌套字典**：

```
/Resources<</Font<</F5 20 0 R/F1 5 0 R>>/XObject<</Image180 180 0 R>>/ProcSet[...] >>
```

上一版 `_page_resources()` 用 `<<.*?>>` 非贪婪匹配取资源字典，
在 `Font` 子字典结尾的 `>>` 处就截断了，只拿到 `<</Font<<...>>`，
里面**没有 /XObject**，于是整本导出 0 张图。

**修法**

改为 `<< >>` **括号平衡扫描**：

- 新增 `_read_dict(buf, pos)`：从 `<<` 开始计数深度，配对到第 0 层才返回；
- 新增 `_value_after(buf, key)`：统一处理「键 + 内联字典」与「键 + 间接引用」两种写法；
- `_page_resources()` / `_collect_images()` 全部改用它，同时保留间接引用、
  父节点继承、Form XObject 递归。

**效果（长江勘测投标文件）**

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 导出图片 | **0** | **115** |
| 图片对象/成功 | 0 / 0 | **116 / 116** |
| 解码失败 | — | 0 |

**这是第五次「静默丢数据」**

| # | 缺陷 | 表现 |
|---|---|---|
| 1 | 字体码宽 | 数字被按 2 字节解码，金额日期乱码 |
| 2 | 证书页漏导出（文字长度规则） | 文字多的证书页被跳过 |
| 3 | 滤镜链 / JPXDecode | 1012 页仅导出 3 张 |
| 4 | ColorSpace 为数组/间接引用 | 4 个对象解码失败 |
| 5 | **内联字典被非贪婪正则截断** | **48 页证书导出 0 张** |

五次都是「不报错，但少了东西」，且五次都是**先由解析体检发现**的。
这验证了通用口径 L 节的价值：体检不是可选项。

**复核结果**

长江勘测 31.0/40：项1 淡水壳菜业绩 0、项2 勘察设计业绩 4.0
（滇中引水渠首设计流量 135 m³/s、渝西总设计流量 42.51 m³/s；
公明-清林径正常输水仅 21.4 m³/s 不计）、项3 获奖 7.0、
项4 信用 6.0（待开标现场）、项5 负责人 2.0、项6 成员 2.0、
项7 专家组 6.0、项8 承诺 4.0。

**发现的主体问题**：业绩表所列「巨型机组水电站建筑结构关键技术」
国家科技进步二等奖，证书（p77）获奖者为「长江水利委员会长江科学院」，
**不是投标人**，已剔除（−2.0）。

**动了哪些文件**

- `pipeline/pdf_images.py`：新增 `_read_dict()` / `_value_after()`，
  重写 `_page_resources()` / `_collect_images()`
- 备份：`pdf_images.py.bak_before_balance`

**验证**

```
长江勘测：图片对象 116/116 解码成功，导出 115 张
齐备性校验：不可结单 = 无（清华 2 提示、华农 4 提示、长江 1 提示）
结单：长江勘测 31.0/40 已完成
汇总：3 家 58 KB；导出 md 58 KB、docx 24 KB、pdf 538 KB
```

---

## 2026-10-28　更正条款解读：项2「的 A 或 B」是共同定语，B 属合法路径

**问题**

复核华南农业大学时，我把评标办法项2 读成「A 或 B」两个独立选项：

```
（引水流量>40 的长距离供水工程勘察设计工作） 或 （隧洞衬砌结构技术研究等工作）
   ↑ 带流量门槛                              ↑ 以为独立、不带门槛
```

于是把华农的两项结构研究业绩按「B 路径」认定，但标注「若评委认为定语修饰整句则为 0」——
把一个本来成立的事实判成了待核。

**用户指正**：这是「xx 的 A 或 B」，不是「xx 的 A，或 B」。

**正确读法**

```
（引水流量>40 m³/s 的长距离供水工程）的〔勘察设计工作 或 隧洞衬砌结构技术研究等工作〕
   ↑ 共同定语，同时约束 A 与 B        ↑ 「或」连接的是工作类型
```

即：**定语约束载体工程，或连接工作类型**。两个维度都要满足，
但投标人择一从事即可，不需要同时做勘察设计和结构研究。

**华农情况**

| 维度 | 要求 | 华农 |
|---|---|---|
| 载体工程 | 引水流量 >40 m³/s 的长距离供水工程 | 环北部湾广东水资源配置工程（设计流量 110 m³/s）✓ |
| 工作类型 | 勘察设计 **或** 结构技术研究等 | 输水建筑物结构数值分析 ✓（属 B） |

两维均满足 → **项2 = 4.0 认定**（原标「待核」改为「已核」，置信度高）。
总分不变（17.0），但未决项由 5 项减为 4 项。

**关于流量证明**

评分标准证据条款是「业绩证明材料须同时提供合同关键页……**若以上材料无法体现业绩**，
请提供业主证明或其他材料证明」。华农合同关键页已载明工程全称与工作内容，
足以体现业绩本身；引水流量为该工程客观属性，非投标人自证事项，
故不因未附流量证明而否定业绩。

**沉淀为规则**

新增 `通用口径.md` N 节「条款语法：先定修饰关系，再判类型」：

- N1 记录这次读错的条款与两种读法；
- N2 说明两种读法的差别（B 是否需要合格载体工程）；
- N3 判读步骤：先看「或」连接什么 → 再定定语辖域 → 按「的」字拆句还原 →
  注意「等工作」这类开放式并列；
- N4 要求结论里**显式还原条款**（补出括号并标出两个维度），
  便于评委与客户核对读法，而不是只给一个分数。

**动了哪些文件**

- `复核报告\华南农业大学_复核结果.json`：项2 的依据、明细表、置信度、未决项
- `通用口径.md`：新增 N 节

**验证**

```
齐备性校验：不可结单 = 无
重新结单：华南农业大学 17.0/40 已完成
未决项：3（学会奖档次）、4（企业信用）、5（社保明细）、6（成员职称证）
汇总/导出：2 家 41 KB；md 41 KB、docx 18 KB、pdf 472 KB
```

---

## 2026-10-28　修复两处「静默丢数据」：ICCBased 色彩空间、间接 Resources

**背景**

复核华南农业大学（珠江三角洲项目）时，先按新规则跑「解析体检」，结果两项告警：

```
有 4 个图片对象解码失败：filter:FlateDecode/bpc8/?
无文字页 14 页，但只导出 2 张图——可能有页面未导出
```

**缺陷一：/ColorSpace 为数组或间接引用时解码失败**

证书页图片的资源字典：

```
/ColorSpace[/ICCBased 530 0 R ]     ← 数组
/ColorSpace 509 0 R                 ← 间接引用
```

原解码器只认 `/ColorSpace /DeviceRGB` 这种具名写法，其余一律判为未知 → 返回 None。
修法：新增 `_colorspace_info()`，支持 ICCBased（读 `/N` 分量数）与间接引用；
仍未知时按「解压后字节数 ÷ (宽×高)」推断通道数（1=灰度、3=RGB、4=CMYK 并转 RGB）。

**缺陷二：/Resources 为间接对象时整页图片全漏**

```
页字典 <</Resources 100 0 R ...>>   →   obj100 <</XObject<</X44 289 0 R>>>>
```

原 `_page_xobjects()` 只在**页字典本身**里搜 `/XObject`，找不到就返回空。
而这份文件 96 页里绝大多数把 Resources 放成间接对象（部分是继承自父节点），
于是**整本只导出 2 张图**，其余 14 个证书页完全看不到。

修法：重写为 `_page_resources()` + `_collect_images()`：
- 解析 `/Resources` 的间接引用与内联字典；
- 缺 Resources 时沿 `/Parent` 向上继承；
- 对 `/Subtype /Form` 的 XObject 递归（限深 3）收集内嵌图片。

**修复效果（华农投标文件）**

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 解码失败对象 | 4 | 0 |
| 导出图片 | 2 | **163** |
| 图片对象/成功 | 6 / 2 | **193 / 193** |

**顺带发现的第三个问题：文字层乱码**

该文件文字层抽出的是「䇴ḷ㍒ᕅ㺘」（实为「评标索引表」），PDF 无可用的 ToUnicode 映射。
这种「有文字但不可信」的情况比无文字更危险，已写入通用口径 L9：
检出大量罕见汉字或常用词命中率极低时，必须整本转 OCR，不得用文字层判读。

**复核结果**

华南农业大学 17.0/40：项1 淡水壳菜业绩 0、项2 结构研究业绩 4.0、
项3 获奖 1.0、项4 信用 6.0（待开标现场）、项5 负责人 2.0、
项6 成员 0、项7 专家组 0、项8 承诺 4.0。

**动了哪些文件**

- `pipeline/pdf_images.py`：新增 `_colorspace_info()`、重写 `_page_resources()` /
  `_collect_images()` / `_page_xobjects()`
- `pipeline/通用口径.md`：新增 L9（文字层乱码）、L10（体检最小项目集）
- 备份：`pdf_images.py.bak_before_icc`、`pdf_images.py.bak_before_res`

**验证**

```
华农：图片对象 193/193 全部解码，导出 163 张
齐备性校验：不可结单 = 无（清华联合体 2 提示、华农 3 提示）
结单：华农 17.0/40 已完成
汇总：2 家 42 KB；导出 md 42 KB、docx 18 KB、pdf 470 KB
```

---

## 2026-10-28　二次更正：项2 由 4.0 改为 6.0（再漏两项流量证据，总分 40.0）

**第一轮更正（2.0 → 4.0）**

按用户提示复查，发现 p150 水利部水规总院审查意见载明「西江引水渠首断面
设计流量 80 立方米每秒」，补认珠江三角洲水资源配置工程。

**第二轮更正（4.0 → 6.0）**

用户再指出「韩江鹿湖隧洞引水 P188 页有指标」。复查：

- **p188**（省发改委复函 粤发改农经函[2018]2403 号）正文第二条：
  「**工程设计引水流量 46.52 立方米/秒**。其中，韩江榕江练江水系连通工程生态环境
  补水流量 30.0 立方米/秒；灌溉设计流量 5.29 立方米/秒；揭阳市区、揭东六镇城乡
  供水流量 9.59 立方米/秒。」
  → 46.52 > 40，**认定**。我此前看的是 p189 的 9.59（城乡供水**分项**），
  把分项当成了总量。
- **p157**（环北部湾 业主意见反馈表「项目简要」栏）：
  「工程为 I 等大（1）型工程，**输水干线西高段和高鹤段设计流量分别为 110 立方米/秒、
  70 立方米/秒**」→ 110 > 40，**认定**。

最终 4 项业绩达门槛：东江-深圳 100（p174）、珠三角配置 80（p150）、
环北部湾 110（p157）、韩江鹿湖 46.52（p188）。4×2=8 分 → 本项封顶 **6.0**。
第 5 项韩江榕江连江仅载下架泵站流量 9.8、未载工程引水流量，但已达封顶不影响得分。

**得分演进**

| 版本 | 项2 | 合计 | 说明 |
|---|---|---|---|
| 初评 | 2.0 | 36.0 | 只认东江-深圳 |
| 第一次更正 | 4.0 | 38.0 | 补认珠三角配置（p150） |
| **第二次更正** | **6.0** | **40.0** | 补认环北部湾（p157）、韩江鹿湖（p188） |

**两次错误的共同根因**

只做「关键词命中」式检索，不做「按材料种类逐页通读」。两次漏掉的都是**长段落里
的指标句**，且第二次是把**分项指标当成了总量**。

**规则补强（通用口径 M 节）**

新增 M5-M8：

- M5 分项指标 ≠ 总指标（附韩江鹿湖的完整原文对照）；
- M6 指标常出现在固定位置（批复正文第二三条、业主反馈表「项目简要」栏）；
- M7 对每个业绩整段通读附件页块，出现多个流量数字时先分辨总量与分项；
- M8 写「材料缺失」前必须能回答三问（查过哪几类材料 / 在哪几页 / 那些页有没有指标）。

**验证**

```
齐备性校验：不可结单 = 无（0 警告、2 提示）
重新结单：ok=True 状态=已完成 40.0/40
汇总/导出：md 24 KB、docx 12 KB、pdf 398 KB
```

---

## 2026-10-28　更正：珠江三角洲项目项2 由 2.0 改为 4.0（漏看审查意见）

**问题**

复核珠江三角洲水资源配置工程（清华联合体）时，项2 要求「引水流量 >40 m³/s 的
长距离供水工程勘察设计」。我按关键词 `流量`/`m3/s` 检索，只认定了东江-深圳
供水改造工程（100 m³/s），把珠三角配置工程判为「卷内未载明流量」，项2 只给 2.0 分。

**用户在复核意见中指出：投标人提供了其他证明材料。**

复查发现：投标文件 p149-152 是**水利部水利水电规划设计总院审查意见**
（水总设[2018]1458 号），p150 正文写着：

```
西江引水渠首断面设计流量为 80 立方米每秒，
深圳分干线、东莞分干线和南沙支线设计流量规模分别为
30 立方米每秒、15 立方米每秒、12 立方米每秒
```

80 > 40，且评分标准第③条明确认可「上级主管部门批文或审查意见」。
**这是我漏判，不是投标人缺陷。**

**为什么漏了**

该页文字是一整段长文，流量数字夹在「工程任务、规模和设计标准」段落中间，
单行正则 `流量|m3/s` 没有命中（原文写作「设计流量为 80 立方米每秒」，
`流量` 前后被别的字隔开，且量词是「立方米每秒」而非 `m3/s`）。

**更正结果**

| 项 | 原得分 | 更正后 | 依据 |
|---|---|---|---|
| 2 | 2.0 | **4.0** | 珠三角配置工程 80 m³/s（p150 审查意见） |
| 合计 | 36.0 | **38.0** | |

仍不计的：环北部湾（合同与业主评价均未载流量，p154-158）、
韩江榕江连江（批复 9.8 m³/s，p164）、韩江鹿湖隧洞（9.59 m³/s，p189）。

**改为通用规则**

在 `通用口径.md` 新增 M 节「「卷内未体现」不等于「没有提供」」：
证明材料的种类比关键词多（合同 / 批复 / 审查意见 / 业主证明），
搜关键词要同时搜「立方米每秒」「m2/s」「亿立方米」等替代写法，
且判定「材料缺失」前须逐页通读附件，并写明已核过哪几类材料。

**验证**

```
齐备性校验：不可结单 = 无（0 警告、2 提示）
重新结单：ok=True 状态=已完成 38.0/40
汇总/导出：md 25 KB、docx 12 KB、pdf 396 KB
```

---

## 2026-10-28　修复：切换或新建项目后，其他模块仍显示旧项目内容

**现象**

在「项目信息」里把右上角下拉切到「— 选择项目 —」，再填写新项目名称并保存，
其他模块（评分标准、投标文件、评分结果…）仍能看到上一个已完成项目的信息。

**四个原因（逐一确认后修复）**

| # | 原因 | 后果 |
|---|---|---|
| 1 | `loadBids()` 请求 `/api/bids` 没带 project | 服务端回退到全局「投标文件」目录，把所有项目的投标文件都返回 |
| 2 | 「保存项目信息」只刷新下拉列表，没有让各模块按新项目重载 | 各模块 DOM 里留的还是旧项目渲染结果 |
| 3 | 未选项目时 `boot()` 仍去读 `/api/rules`（不带 project） | 服务端回退到全局遗留的评分标准文件，评分标准模块把旧标准又渲染回来 |
| 4 | 后端 `/api/bids` 的「项目」字段取路径层级取错一层 | 「项目」显示成「投标文件」 |

**修法**

1. `loadBids()` 改为 `?project=` 并带空项目守卫，未选项目直接清空；
2. `btnProjSave` 保存成功后调用 `applyProject(新名称)`：清空各模块 → 重载 → 选中下拉 → 刷新归档徽章；
3. `boot()` 在无项目时不再请求后端，直接把评分标准置空并提示；
4. `/api/bids` 的项目归属改为 `dirname` 三次，正确显示项目名；
5. 附带收紧写入：未选项目时「保存评分标准」与拖动后的自动保存都直接中止，
   避免写到全局遗留文件（那是原因 3 的温床）。

**验证（后端契约）**

新建空项目 `ZZ切换验证临时项目`，逐接口查询：

```
招标文件       ✓ 条数=0
投标文件       ✓ 条数=0
评分结果单位   ✓ 条数=0
评分结果明细   ✓ 条数=0
复核任务       ✓ 条数=0
评分标准       ✓ 分组数=0，来源=(该项目尚无评分标准，请录入后保存)
旧项目佛山季华  ✓ 单位数=6（未受影响）
测试项目已删除
结论：全部符合预期
```

**动了哪些文件**

- `pipeline/ui/main.html`：`loadBids` / `boot` / `btnProjSave` / `applyProject` /
  `autoSaveOrder` / 保存按钮守卫（1726 → 1755 行）
- `pipeline/server.py`：`/api/bids` 项目归属层级
- 备份：`ui/main.html.bak_before_projswitch`

---

## 2026-10-28　评分标准模块支持拖动排序

**改了什么**

「评分标准」模块里，评分项与分组都可拖动调整顺序：

| 操作 | 效果 |
|---|---|
| 拖「⋮⋮」上下移动评分项 | 在同一分组内换位 |
| 把评分项拖进**另一个分组** | 直接移过去（前插/后插由落点上下半区决定） |
| 拖进**空分组**或分组空白处 | 追加到该分组末尾 |
| 拖分组标题左侧「⋮⋮」 | 调整分组顺序 |

拖完立即**自动保存**（防抖 600ms，复用 `/api/rules`），页面顶部显示「顺序已保存 HH:MM:SS」。

**几个设计决定**

1. **「序号」不随拖动重排**。序号是评分项的身份标识，复核结果里的
   `项1～项12`、未决项列表都按它引用；若拖动就改号，历史结果会对不上。
   拖动只改**显示与保存顺序**，不动序号。界面提示里已写明这一点。
2. **用原生 HTML5 拖放**，不引依赖。拖动把手单独设 `draggable`，
   评分项容器不设，避免输入框里选文字误触发拖动。
3. **落点提示**：鼠标在目标上半区 → 蓝线在顶部（前插），下半区 → 蓝线在底部（后插）；
   分组空白区显示虚线框。
4. **只重排数组顺序**，不重建数据结构，与既有「保存」完全兼容。

**索引算法验证**

拖动最容易错的是索引计算（尤其"同组往下拖"和"拖到自身"）。
用 Python 复刻同一套算法跑了 17 个用例，全部通过：

```
同组 0→before 2      ✓  [2,1,3,4]
同组 0→after 2       ✓  [2,3,1,4]
同组 3→before 1      ✓  [1,4,2,3]
同组 1→after 1（自身） ✓  不变
跨组 前插 / 后插 / 到空组 ✓
追加到另一组末尾 / 空组 / 同组末尾 ✓
分组 G1→G2后续 / G1→G3前 / G3→G1前 / G3→G1后 / 自身 ✓
```

**动了哪些文件**

- `pipeline/ui/main.html`：拖动样式、`DRAG` 状态、`moveItem` / `moveItemToEnd` /
  `moveGroup` / `autoSaveOrder`，`grpView` 与 `itemView` 增加把手与放置处理
  （1561 → 1726 行）
- 备份：`ui/main.html.bak_before_drag`

**验证**

```
node --check 通过
线上页面 72,025 字节，dhandle / moveItem / moveItemToEnd / moveGroup /
autoSaveOrder / drop-empty 均存在
索引仿真 17/17 通过
```

---

## 2026-10-28　新增「项目归档」：体检 → 归档 → 解档

**改了什么**

项目现在有真正的归档状态。新增三个任务：

| 任务 | 作用 |
|---|---|
| `project_check` | 体检：返回可归档与否 + 缺口列表 + 各家得分 + 未决项 |
| `project_archive` | 归档：写入状态、生成 `归档清单.json` 与 `归档清单.md` |
| `project_reopen` | 解档：状态回「进行中」，记录原因 |

前端：`评分结果` 模块新增「归档」按钮与状态徽章；
未归档显示「进行中 / 归档前还需完成 N 项」，点击先体检、再确认。

**归档前置条件（不满足返回 400 并列出缺口）**

```
① 至少 1 家投标单位
② 全部已复核
③ 齐备性校验无阻断
④ 无待处理/处理中任务
⑤ 已生成复核结果汇总
⑥ 结果文件无解析异常
```

未决项不阻断，但必须显式传 `允许未决: true`，且写入归档清单。

**为什么改**

用户问「一个项目复核完如何才能进入归档状态」。查代码发现：
`项目信息.json` 虽有 `状态` 字段、前端也预留了「✓已归档」显示，
但**没有任何代码会写这个状态**，项目永远停在「进行中」。
另外 `archive` 任务名容易被误解为归档，实际只是生成汇总。

**端到端验证（佛山季华）**

```
① 体检         HTTP 200  状态=进行中  可归档=True  缺口=无
               单位 6  已复核 6  汇总 130,741 字节
               未决项：中建二局、世纪达、德勤、望华
② 不带允许未决  HTTP 400  正确拒绝并列出四家未决项
③ 带允许未决    HTTP 200  已归档  2026-10-28 12:34:06  文件数 9
               清单 归档清单.json
④ 归档后        project_check 状态=已归档
               项目信息.json 状态=已归档
               归档清单.json 4,140 字节 / 归档清单.md 1,685 字节
⑤ 解档          HTTP 200  状态=进行中  原因已记录
```

测试结束后已解档，项目回到「进行中」，等你确认未决项后再归档。

**踩到的坑**

体检一度报「尚未生成复核结果汇总」——因为汇总文件写在**项目根目录**，
而代码只在 `复核报告` 子目录里找。改为两处都找后通过。

**动了哪些文件**

- `pipeline/server.py`：`_project_facts` / `_project_check_data` /
  `_project_check` / `_project_archive` / `_project_reopen`，注册三个任务
- `pipeline/ui/main.html`：归档按钮、状态徽章、归档/解档交互（1482 → 1562 行）
- `pipeline/复核方法.md`：新增第九节「项目归档」
- 备份：`server.py.bak_before_archive`、`ui/main.html.bak_before_archiveui`

---

## 2026-10-28　新增「认领(claim)」与「解析体检(health)」，并据此回补 6 家

**改了什么**

1. **队列状态实时同步**：新增 `claim` 任务。agent 开始复核时把队列任务由
   「待处理」改为「处理中」，写入 `开始时间`；
   前端「任务总览」显示蓝色「agent 处理中，已开始 X 分钟」+ 更新时间，
   并在有未完成任务时每 15 秒自动刷新队列。
2. **解析体检**：新增 `health` 任务 + `pdf_images.export` 写出
   `.export_stats.json`（页面数 / 图片对象 / 解码成功 / 解码失败原因 / 滤镜类型）。
   `health` 输出每家单位的页数、无文字页、已导出图片、解码结果，并给出告警。
3. **据此回补 6 家**：对已复核的 6 家重新导出并补识别新增页。

**为什么改**

用户指出：agent 已经在工作，前端状态仍显示「待处理」，看不到进展。
根因是服务端从未写入「处理中」——前端早就支持这个状态，只是没人写。

`health` 的直接动因是连续三次「静默丢数据」：
字体码宽、证书页漏导出、滤镜链（JPXDecode）。

**回补结果（关键）**

| 单位 | 原导出 | 回补后 | 说明 |
|---|---|---|---|
| 广东世纪达 | 463 | **751** | +288，主要是资格文件副本与协会登记 |
| 中建二局 | 723 | 715 | −8（导出规则收敛） |
| 深圳正玺联合体 | 592 | 592 | 已含滤镜链修复 |
| 深圳望华 | 403 | 403 | 不变 |
| 深圳德勤 | 312 | **346** | +34，为各业绩的**中标通知书**页 |
| 深圳广旗 | 203 | **260** | +57，为资格文件副本 |

**结论是否变化**：不变。

- 德勤三项业绩（凤凰鸿富/正奇/北京中医药）新增的是**中标通知书**，
  仍无质量验收资料，项1 维持 1.6；
- 世纪达新增页中没有李仕坚的高级职称证，项6 维持 0.5；
- 广旗新增页为证书副本，各项不变。

**但这不等于没问题**：结论没变是运气，不是方法保证。为此新增 L 节规则——
复核前先体检、修完必须回补。

**动了哪些文件**

- `pipeline/pdf_images.py`：`export()` 统计并写 `.export_stats.json`；补 `import time/json`
- `pipeline/server.py`：新增 `_claim`、`_health`，注册 `claim` / `health`
- `pipeline/ui/main.html`：处理中状态显示、总览提示分档、队列 15 秒自动刷新
- `pipeline/通用口径.md`：新增 L 节（解析体检）
- `pipeline/复核方法.md`：新增第八节（状态同步：开工先认领）

**验证**

```
claim：数量=0（当前无待处理任务）→ 接口正常
health：6 家全部「正常」；图片对象与解码成功数一致（失败 0）
       滤镜类型：DCTDecode / FlateDecode+DCTDecode / FlateDecode+JPXDecode 均可解码
main.html node --check 通过
```

---

## 2026-10-27　色值抽成 CSS 变量（--c-*）

**改了什么**

`ui/main.html` 里散落在各处的硬编码色值，统一收进 `:root` 的语义变量，
全文改用 `var(--c-*)` 引用。

| 变量 | 色值 | 语义 | 引用处 |
|---|---|---|---|
| `--c-est` | `#b4451f` | 预计：文字 | 16 |
| `--c-est-bar` | `#e08a3c` | 预计：进度条、边线 | 2 |
| `--c-est-bg` | `#fdf0e6` | 预计：浅底 | 3 |
| `--c-act` | `#1d7a4d` | 实际/已完成 | 20 |
| `--c-act-bg` | `#e6f4ec` | 实际：浅底 | 2 |
| `--c-info` | `#1554b0` | 信息主色 | 13 |
| `--c-info-bg` | `#eaf1fa` | 信息：表头浅蓝 | 1 |
| `--c-mute` | `#8b96a5` | 次要说明 | 10 |
| `--c-mute2` | `#5a6675` | 次要说明（深） | 22 |
| `--c-err` | `#c0392b` | 错误 | 22 |
| `--c-line` | `#eef2f7` | 分隔线、进度槽 | 9 |
| `--c-line2` | `#e2e8f0` | 边框 | 16 |

原来的旧 token（`--ink/--ink2/--line/--acc/--ok/--warn`）保留，但值改为引用语义色，
例如 `--acc:var(--c-info)`、`--ok:var(--c-act)`、`--warn:var(--c-est)`，
这样既有样式不变，又只保留一份色值来源。

**为什么改**

同一批色值在 JS 的 `el()` 内联样式里硬编码了 100 多处，改一次配色要全文替换，
容易漏改导致「预计」和「实际」色不一致。抽成变量后改一处即全局生效。

**踩到的坑**

页面原本就有一个 `:root{}`（含 `--ink/--line/--acc` 等旧 token）。
脚本先做色值替换、再判断「`:root{` 是否存在」→ 判定为已存在而跳过插入，
结果旧 token 的值被替换成 `var(--c-mute2)` 等**未定义变量**，
整页颜色会失效。改为直接重写原 `:root` 块（补 12 个 `--c-*` 定义 + 旧 token 改引用）后正常。

**验证**

```
变量定义 12 个；var 引用 12 个；未定义引用：无
旧 token（--ink/--ink2/--ink3/--line/--line2/--bg/--card/--acc/--ok/--warn）均有定义
字面色值残留（不含 :root 定义）：0
线上页面 61,729 字节，--c-est / --c-act / var 引用 / 旧 token 改引用 均存在
node --check 通过
```

**动了哪些文件**

- `pipeline/ui/main.html`：`:root` 重写 + 全文色值改引用（1435 → 1452 行）
- 备份：`ui/main.html.bak_before_cssvar`

---

## 2026-10-27　统一三处耗时显示的配色

**改了什么**

把「单位表耗时列 / 表头汇总 / 识别计划面板」三处用到同一套语义色，
并在识别计划面板顶部加一行说明：

```
配色：橙色＝预计耗时　绿色＝实际耗时　浅蓝表头＝分章节明细
```

| 语义 | 文字色 | 图形色 | 浅底色 | 出现位置 |
|---|---|---|---|---|
| 预计（未复核） | `#b4451f` 橙 | `#e08a3c` | `#fdf0e6` | 单位表耗时列、汇总「还有 N 家未复核」、识别计划 |
| 实际（已复核） | `#1d7a4d` 绿 | `#1d7a4d` | `#e6f4ec` | 单位表耗时列、汇总「累计用时」 |
| 明细 | `#eaf1fa` 浅蓝 | — | — | 识别计划的分章节表头 |
| 辅助 | `#8b96a5` 灰 | — | — | 张数/页数等补充信息 |

**具体改动**

1. 识别计划面板左边线 `#1d7a4d`（绿）→ `#e08a3c`（橙）——该面板全部是「预计」，
   原来用绿色会被误读成「已完成」；
2. 每家标题行由一整句拆成三段：单位名（黑）+ `预计识别 X 分钟`（橙加粗）+
   `（N 张扫描页，按 2.1 秒/张）只跑必需 …`（灰）；
3. 分章节明细的「预计分钟」列改为橙色加粗，与单位表呼应。

**验证**

```
线上页面 60,335 字节：配色说明 / 面板橙边线 / 预计分钟橙色加粗 均存在
旧的面板绿边线已不存在
色值使用次数：预计橙 #b4451f ×16、#e08a3c ×2；实际绿 #1d7a4d ×20
node --check 通过
```

**动了哪些文件**

- `pipeline/ui/main.html`：识别计划面板样式与文案（1428 → 1435 行）
- 备份：`ui/main.html.bak_before_color`

---

## 2026-10-27　统一「识别计划」与「单位表」的耗时口径

**改了什么**

原来两处各用一套算法，同一家给出两个数：

| 位置 | 原算法 | 中建二局 |
|---|---|---|
| 单位表（耗时列） | 图片数 × 2.1 秒 / 60 | 25.3 分钟 |
| 识别计划面板 | 图片数 × 2.7 秒 / 60（分别算全量/仅必需） | 全量 27.0、仅必需 25.6 |

数字接近但口径不同，容易被当成两回事。现统一为**一个常量、一个公式**：

```
预计识别分钟 = 扫描页数 × SEC_PER_IMG / 60
SEC_PER_IMG = 2.1 秒/张
（实测只识别「必需图片」约 3.5 秒/张，约占导出图片 60%，折算每张导出图片 ≈2.1 秒）
```

`SEC_PER_IMG` 定义在 `review_plan.py`，`server.OCR_PER_IMG` 与之保持一致，
两处注释互相指明，避免再次漂移。

**界面变化**

识别计划面板每家一行，改为：

```
中建二局装饰工程有限公司：预计识别 25.3 分钟（723 张扫描页，按 2.1 秒/张）；
只跑必需 404 张约 14.1 分钟
```

段落明细表新增「预计分钟」列（该段图片数 × 2.1 / 60），
与单位表的「预计识别」完全同源。

**验证**

```
计划面板：预计识别 25.3 分钟（723 张，按 2.1 秒/张）；只跑必需 404 张约 14.1 分钟
单位表　：预计识别 25.3 分钟（图片 723 张）
→ 两处一致
```

**动了哪些文件**

- `pipeline/review_plan.py`：新增 `SEC_PER_IMG = 2.1`；`estimate()` 默认值由 2.7 改 2.1，
  返回值补 `基准秒每张 / 总图片 / 必需图片`
- `pipeline/ui/main.html`：计划面板文案统一、段落表新增「预计分钟」列（1425 → 1428 行）
- 备份：`review_plan.py.bak_before_eta`、`main.html.bak_before_eta2`

**留意**

「只跑必需」是**下界**：按计划只识别必需图片时约 14.1 分钟，
但实际复核中常需额外识别证书、验收等页（中建二局实识 311 张、约 25 分钟），
所以单位表按「全部扫描页」估算更贴近实际。

---

## 2026-10-27　评分结果模块显示「预计 / 实际耗时」

**改了什么**

`评分结果` → `投标单位复核进度` 表在「复核时间」与「操作」之间新增**耗时列**：

| 状态 | 显示 |
|---|---|
| 未复核、已抽取扫描页 | 橙色「**预计识别 X.X 分钟**」+ 副行「N 张扫描页 · M 页」+ 相对占比条 |
| 未复核、尚未抽取 | 灰色「待抽取后估算」 |
| 已复核 | 绿色「**实际 X.X 分钟**」+ 副行「含识别与判断，N 张扫描页 · M 页」+ 相对占比条 |

表头汇总行同时显示：

- 未复核时：「还有 N 家未复核，**预计共需 X 分钟**（另有 K 家待抽取后估算）」
- 全部完成：「全部已复核，累计用时 X 分钟」

占比条以本表最长耗时为 100%，横向长短一眼可比，便于判断先做哪家。

**估算口径（用实测数据反推）**

实际只识别「必需图片」（约导出图片的 60%），实测约 3.5 秒/张：

```
预计分钟 = 图片数 × 0.6 × 3.5 / 60 ≈ 图片数 × 0.035
（服务端常量 OCR_PER_IMG = 2.1 秒/张导出图片）
```

校验（本项目 4 家）：

| 投标单位 | 扫描页 | 预计 | 实际识别耗时 |
|---|---|---|---|
| 深圳广旗 | 203 | 7.1 分 | 7.6 分 |
| 深圳德勤 | 312 | 10.9 分 | 约 11 分 |
| 广东世纪达 | 463 | 16.2 分 | 约 16 分 |
| 中建二局 | 723 | 25.3 分 | 约 25 分 |

「实际」取队列的 `提交时间 → 完成时间`，因此**包含排队与人工判断**，
比「预计识别」偏大（如中建二局 42.0 分 vs 预计 25.3 分）。
两者刻意用不同措辞区分：预计＝识别耗时，实际＝提交到结单耗时。

**接口变化**

`GET /api/units?project=` 每单位新增：

```
图片数     扫描页数量（数 .pages 目录）
页数       投标文件页数（读 .pdf.txt 行数；未抽取时缺省）
预计分钟   图片数 × OCR_PER_IMG / 60
实际分钟   队列 提交时间 → 完成时间（仅已复核且有队列记录时）
队列号     对应的任务 id
```

**动了哪些文件**

- `pipeline/server.py`
  - 常量 `OCR_PER_IMG = 2.1`
  - helper `_dt_parse()`（解析 `YYYY-MM-DD HH:MM:SS`）
  - `/api/units`：补上述 4 个字段
- `pipeline/ui/main.html`
  - 单位表新增「耗时」列（表头、行内单元格、占比条）
  - 表头汇总行补「预计共需 X 分钟」/「累计用时 X 分钟」
  - 行数 1357 → 1425

**验证**

```
/api/units 实测返回：
  中建二局  已复核  图片 723  页 1177  实际 42.0  预计 25.3
  世纪达    已复核  图片 463  页 1104  实际 44.7  预计 16.2
  广旗      已复核  图片 203  页  383  实际 30.1  预计  7.1
  德勤      已复核  图片 312  页  572  实际 33.7  预计 10.9

线上页面 59,742 字节：耗时列 / 预计识别 / 实际 / 相对耗时条 / 汇总预计 均存在
node --check 通过；server.py 编译通过
```

**踩到的坑**

写脚本时先插入了引用 `OCR_PER_IMG` 的代码，再判断「常量是否已存在」，
结果判断命中了自己刚写的引用，常量没被定义，运行时报 NameError。
改为按 `OCR_PER_IMG = `（带等号）判断后补上。

---

## 2026-10-27　修复两处底层缺陷：字体码宽解码 / 证书页漏导出

复核「中建二局装饰工程有限公司」时暴露的两个**影响所有投标人**的缺陷，
都会直接造成错判（少算或漏算），已在本次一并修复。

### 缺陷一：简单字体的数字被按双字节解码 → 金额、日期全乱码

**现象**

该单位业绩表在文字层里是这样的：

```
天马总部大厦幕墙工程 㔷㤲㈰㈳年ㄱ月ㄳ日 王金鑫
```

金额与日期全部变成 `㔷㤲㈰㈳` 一类怪字；获奖表的日期更只剩「年月」，
数字直接消失。

**原因**

同一页里混用了两种字体：

| 字体 | 类型 | 编码 | 用途 |
|---|---|---|---|
| SimSun | `/Type0` | 2 字节 | 中文 |
| Calibri | 简单 TrueType | **1 字节** | 数字、字母，且**无 ToUnicode** |

`pdf_text._str()` 一律按 2 字节配对取码，于是 ASCII 的 `"37 34"`
（即 `"74"`）被当成码点 `0x3537`，`chr(0x3537)` 就是「㔷」。
Calibri 无 ToUnicode 时连映射都没有，只能直译，于是彻底不可读。

**修法**

```python
# 新增 PDF.fonts(page) → {字体名: {'cmap': …, 'w': 1|2}}
#   /Subtype /Type0 → w=2；其余简单字体 → w=1
# _str(raw, cmap, w)：w==1 时按单字节取码
#   有 ToUnicode 用映射；无则 0x20~0x7E 直译 ASCII，≥0xA0 按 cp1252
```

**效果**

```
修复前：㔷㤲㈰㈳年ㄱ月ㄳ日
修复后：5792  2023年11月13日
```

回归验证：世纪达 p153 仍 1088 字、德勤 p38 仍 570 字、广旗 p146 仍 531 字，
纯 CJK 页面的解码路径未变。

### 缺陷二：文字较多的页面被跳过，导致整页证书扫描图未导出

**现象**

该单位 `p449-454` 六个获奖页、`p455` 起多个工法页，导出图片数为 **0**，
`collect_page_images` 认为这些页没有扫描件，证书无从识别。

**原因**

`pdf_images.export()` 的筛选规则是「页面文字 > 30 字就当作正文页跳过」。
但这批页面是「**一行标题（约 40~70 字）+ 整页证书扫描图**」，
文字刚好超过阈值，被当成正文而整页漏掉。

**修法**

文字多时再看图片体积，实测分离得很干净：

```
证书 / 扫描图        47 ~ 296 KB
正文页内的小图标      11 ~ 16 KB
```

以 **40 KB**（`CERT_MIN_BYTES`）为界：文字虽多但含 ≥40KB 的图，仍要导出。
同时把每页图片只解码一次，供过滤与写出复用，导出耗时未明显增加。

**效果**

```
修复前：600 张
修复后：723 张（补回 10 张获奖证书 + 工法证书页等 113 张）
导出耗时：24 秒
```

### 影响评估

| 缺陷 | 若不修复的后果 |
|---|---|
| 字体码宽 | 金额、日期、证书编号全部不可读，业绩与获奖无法核对，容易误判为「材料不全」 |
| 证书页漏导出 | 10 张获奖证书全部看不到 → 项3（12 分）会误判 0 分 |

两处都在「中建二局」这一家同时触发，若不修复，该单位总分会被算成约 **24 分**，
而不是实际的 **36 分**。

### 动了哪些文件

- `pipeline/pdf_text.py`
  - 新增 `PDF.fonts(page)`（同时返回 cmap 与码宽）
  - `page_text()` 改用 `fonts()`
  - `_interpret()` / `_str()` 增加码宽参数与单字节分支
  - 备份：`pdf_text.py.bak_before_fontw`
- `pipeline/pdf_images.py`
  - 新增 `CERT_MIN_BYTES = 40000`
  - `export()` 改为「文字多但含大图仍导出」，图片只解码一次
  - 备份：`pdf_images.py.bak_before_bigimage`

### 验证

```
编译                通过
中建二局 p34 业绩表   845 字，金额 5792/7206/12000 正常，日期 2023年11月13日 正常
中建二局 p496 人员表  1006 字，年龄 33岁/47岁 正常
中建二局 p449 获奖表  599 字，获奖时间 2023年1月 正常
三家已复核单位回归     世纪达 1088 字 / 德勤 570 字 / 广旗 531 字（均未变）
图片导出            600 → 723 张
```

---

## 2026-10-27　修复：单家「复核」按钮点下去报 `Cannot read properties of undefined`

**现象**

用户在「投标单位复核进度」里点某一家的「复核」，界面显示
`提交失败：Cannot read properties of undefined (reading '原因')`。

**根因**

`/api/request` 早已改成**异步**：成功时返回

```json
{"ok": true, "异步": true, "批次": "T…", "单位数": 1,
 "跳过": [], "提示": "已开始抽取投标文件…"}
```

**不再返回「已提交」数组**。而单家按钮 `submitOne()` 仍是同步时代的写法：

```js
var made = (r['已提交'] || []).length;          // → 0（字段不存在）
m.textContent = made ? … : (unit + '：' +
    (r['跳过'] || [{}])[0]['原因'] || '未提交'); // ← 崩在这一行
```

关键陷阱：**空数组是真值**。`r['跳过']` 是 `[]` 时，`[] || [{}]` 结果仍是
`[]`，于是 `[][0]` 为 `undefined`，再读 `.原因` 抛 TypeError，
被 `.catch` 接住后显示成「提交失败」——其实请求是成功的。

**对照**：顶部「开始复核」（全部提交）按钮走的是 `watchSubmit(r['批次'])`，
所以它一直正常；只有单家按钮漏了异步分支。

**修复**

`submitOne()` 改为按响应类型分流：

| 响应 | 处理 |
|---|---|
| `异步 && 批次` | 提示「已提交 X，正在抽取投标文件…」，交给 `watchSubmit()` 显示进度条 |
| `已提交` 非空 | 「已提交 X（提示）」 |
| `跳过` 非空 | 「X：跳过原因」 |
| 都没有 | 「X：未新建任务（提示）」——不再假设数组一定有元素 |

**验证**

```
node --check                通过
已复核单位再点复核（接口实测）：
  ok=True 异步=None 批次=None
  已提交=[] 跳过=[{投标单位:广东世纪达…, 原因:'已有复核结果'}]
  → 新逻辑 skip 长度=1，走「skip 分支」正常显示原因，不再崩
```

**动了哪些文件**

- `pipeline/ui/main.html`：`submitOne()` 的 then 分支重写（行数 1357 → 1373）

---

## 2026-10-27　新增「删除投标单位」（前端按钮 + 接口）

**改了什么**

`评分结果` → `投标单位复核进度` 表，操作列在「复核 / 重做」右侧新增红色「删除」按钮。

点击后弹二次确认，列出将删除的三类东西，确认后执行：

| 删除对象 | 路径 |
|---|---|
| 投标文件目录 | `项目\{项目}\投标文件\{单位}\`（含原始 PDF/DOC、抽取的 `.txt`、扫描页 `.pages` 及 OCR 缓存） |
| 复核结果 | `项目\{项目}\复核报告\{单位}_复核结果.json` |
| 未处理任务 | `work\queue\*.json` 中该项目该单位的待处理任务 |

删除后自动刷新文件列表、复核进度表与得分区，并在表头上方提示
「已删除「X」：投标文件目录、复核结果、任务 N 个」。

**接口**

```
DELETE /api/unit?project=<项目名>&bidder=<投标单位>
→ {ok, 项目, 投标单位, 已删除:[...], 未找到:[...], 已删任务:[...]}
```

**安全措施**

- `bidder` 中出现 `\ / : * ? " < > |` 或为 `.` / `..` 一律拒绝（400）；
- 目标目录经 `commonpath` 校验必须仍在 `投标文件` 下，杜绝路径穿越；
- 先删文件、再删结果、最后清任务，任一步失败即返回错误并说明；
- 三类对象都不存在时返回 404「未找到」，不会静默成功。

**验证**

```
正向（造数据 → 删除）：
  投标文件目录 + 复核结果 + 1 个待处理任务 全部存在
  → 删除返回 ok=True 已删除=['投标文件目录','复核结果','任务 1 个']
  → 三者均已消失；units 单位数 6 → 5

负向：
  bidder='..'            → HTTP 400 投标单位名称非法
  bidder='../../etc'     → HTTP 400 投标单位名称非法
  bidder='a/b'           → HTTP 400 投标单位名称非法
  bidder='不存在的单位XYZ' → HTTP 404 未找到

前端（线上页面）：deleteUnit 函数、删除按钮、/api/unit 调用、不可撤销确认文案 均存在
```

**踩到的两个坑（记录）**

1. 第一次插入路由时匹配到了 GET 处理器里的同名代码，`/api/unit` 落到 GET，
   DELETE 请求返回 `unknown api: /api/unit`。改为以 `def do_DELETE` 定位插入。
2. `_delete_unit` 用了 `glob.glob` 但模块顶部未导入 glob
   （此前只在 `_finalize` 里局部 `import glob as _glob`），导致 NameError
   把连接打断。已在顶部统一 `import glob`。

**动了哪些文件**

- `pipeline/server.py`：`do_DELETE` 增加 `/api/unit` 分支；新增 `_delete_unit()`；
  顶部补 `import glob`
- `pipeline/ui/main.html`：操作列加「删除」按钮；新增 `deleteUnit()` 函数
  （行数 1324 → 1357）

---

## 2026-10-27　批量导入已移除（实测不理想）

**改了什么**

`投标文件` 模块的批量导入功能整体撤除，恢复为原来的单文件流程
（填投标单位 → 选一个文件 → 保存）。撤除内容：

- 两个额外的 file input（`bdir` 选文件夹、`bfiles` 多选）
- 两个批量按钮（`btnUpDir`、`btnUpMulti`）
- `_batchSave()` 函数与进度提示区 `bmsg2`

**为什么撤**

用户实测后认为效果不理想，要求删掉。

推测原因（未逐条确认，供以后参考）：

- 浏览器对 `webkitdirectory` 的支持与行为不一致，选文件夹后
  拿到的 `webkitRelativePath` 层级不一定符合预期；
- 一次导入多家时只有一条滚动文字，看不清每家到底进了没进；
- 若文件名不能准确代表单位名，导入后还要回头逐个核对单位归属，
  省下的时间又被核对吃掉。

**回退方式**

- `ui/main.html` 还原自 `main.html.bak_before_batch`（63,636 字节 / 1,324 行）；
- 删除本功能的 3 个临时脚本与上述备份副本。

**验证**

```
批量相关标识：bdir / bfiles / btnUpDir / btnUpMulti / _batchSave / bmsg2 / 批量保存
              → 全部为「无」
其余功能保留：开始复核 / 查看汇总 / 详情页导出下拉（含 Markdown）
              → 全部为「有」；「备注」字段仍为已删除状态
node --check   通过
线上页面       批量控件均已消失
```

**结论**

单文件保存流程保留。批量导入若以后重启，需要先解决两个问题：
单位名如何可靠获得（建议由用户在一次导入时明确指定，而不是靠文件名猜）、
以及每家导入结果的可见反馈（逐行状态，而不是一行滚动文字）。

---

## 2026-10-27　投标文件模块支持批量导入（按文件夹名／文件名分单位）

**改了什么**

`投标文件` 模块在原有「单个保存」下方新增两条批量通道：

| 通道 | 选什么 | 投标单位怎么来 |
|---|---|---|
| 批量① | 一个总文件夹（`webkitdirectory`） | 每个**子文件夹名**＝一家投标单位 |
| 批量② | 多个文件（`multiple`） | **文件名去扩展名**＝投标单位；若「投标单位」输入框已填则统一用它 |

导入时逐条显示进度（第 i / N：单位 文件名），完成后汇总：
成功 N 个、失败 M 个、跳过 K 个非投标文件，并自动刷新文件列表与复核进度表。

**为什么改**

用户希望「先把所有投标人的文件一次性保存好，再在评分结果里逐一点击复核」。
原来只能一家一家填单位名＋选文件＋保存，三家还行，十几家就很繁琐。

逐一点击复核这条**本来就有**：`评分结果` → `投标单位复核进度` 表，
每家一行，行尾「复核 / 重做」按钮。

**实现要点**

- 复用现有接口 `POST /api/bid?name=&project=&bidder=`，一次一个文件，
  前端串行循环，不新增服务端接口；
- 文件夹模式下用 `webkitRelativePath` 取第一段作为单位名；
- 只接受 `.pdf/.doc/.docx`（接口本身会按文件头校验格式），其余计入「跳过」；
- 文件名沿用服务端规则：`原名__内容哈希8位.扩展名`，避免同名覆盖。

**验证**

```
页面 58,577 字节，含：
  批量① 选文件夹 / 批量② 选多个文件 / 两个批量按钮 / _batchSave
  原「保存」与「开始复核」均保留

接口实测：上传一个测试 PDF →
  ok=True  单位=批量导入测试单位
  落盘 项目\佛山季华A4…\投标文件\批量导入测试单位\批量测试__c687a6c3.pdf
  测试文件与空目录已清理

主脚本 node --check 通过
```

**动了哪些文件**

- `pipeline/ui/main.html`：新增两个 file input、两个按钮、`_batchSave()`；
  行数 1324 → 1401

---

## 2026-10-27　尝试「按坐标重建表格」，评估后回退

**做了什么**

尝试用 PDF 内容流里的坐标把一览表还原成结构化表格（不引入任何模型）：
给 `pdf_text` 增加 `page_runs()` / `page_cells()`，按文字块坐标与单元格裁剪
矩形（`re ... W* n`）切格重建。

**结论：不做，已回退。**

**踩到的三个坑（记录下来，避免以后重做时再踩）**

1. Word 导出时字号很大、Tm 带极小缩放：`/C2_0 240 Tf ... 0.05 0 0 0.05 x y Tm`
   ——有效字号 = 240 × 0.05 = 12pt。不乘缩放会把宽度算成 20 倍。
2. `Td` 的位移是**文本空间**单位，必须左乘 Tm：`2954.4 -372 Td` 实际只移动
   147.7 × 18.6 用户单位。直接加会飞出页面（实测 163 块中 58 块越界）。
3. 页面外层与每个单元格内部各套一次 `1 0 0 -1 0 841.9` 翻转，
   必须完整跟踪 `q/Q/cm` 的 CTM 栈，否则行 y 不一致。

**为什么回退**

- 用户明确：不需要转表格，只要不影响识别与语义理解的准确率；
- 坐标提表**不解决认字准不准**，只解决「这个数字属于哪一列」；
- 真正兜底的是三处交叉核对（业绩表金额 ↔ 合同签约价 ↔ 验收造价），
  这条已足够，且不依赖表格结构；
- 历史错误（漏验收资料、把更名当关联公司、佘/余 看错）都不是列错位造成的，
  分别由 I / H / K 三节规则处理；
- 多一套坐标解析就多一处未来可能出错的地方，维护成本不划算。

**回退动作**

- `pdf_text.py` 还原自 `pdf_text.py.bak_before_runs`（12,614 字节）；
- 删除 `pdf_tables.py` 及 5 个试验脚本；
- 回归：`page_text` 在 p77 / p153 / p295 仍分别取到 933 / 1088 / 1150 字，
  与试验前一致；页数 1104 正常。

---

## 2026-10-27　更正：证书姓名为「佘彬」，撤销项5 待核；新增 K 节

**改了什么**

- 深圳广旗项5（项目团队规模）撤销「待核」，置信度改为「高」，得分仍 3.0；
- 结果文件、明细表、结论中的「余彬」全部改为「**佘彬**」，共 6 处；
- `通用口径.md` 新增 K 节「OCR 结论的采信边界」，5 条；
- 项目未决项清零。

**为什么改**

复核时我依据 OCR 文本判断"配备表写佘彬、证书写余彬，姓名不一致"，
标为待核并提示"若为不同人则项5 归零（总分降至 17.1）"。
用户指出证书上写的就是「**佘**」，是我把形近字识别错了。

放大 p109 职称证书图像确认：`姓　名：佘彬`，与配备表、B 证、社保完全一致，
不存在任何不一致。

**性质与影响**

- 这不是投标材料的瑕疵，是**我的识别错误**；
- 后果评估：若按错误结论把项5 归零，总分将从 20.1 误判为 17.1，少 3 分；
- 这类错误在「全有或全无」评分项上尤其危险——一个字的识别错误即可抹掉整项得分。

**整改（K 节）**

- K1 姓名/编号/日期以原件图像或文字层为准；
- K2 发现姓名不一致先看图再下结论；
- K3 有文字层时以文字层为准，OCR 仅用于定位；
- K4 不得因 OCR 差异判定材料不合规；
- K5 同一材料前后 OCR 不同即说明该处不可靠。

**动了哪些文件**

- `深圳市广旗装饰设计工程有限公司_复核结果.json`：项5/项12/结论/复核说明
- `pipeline/通用口径.md`：新增 K 节

---

## 2026-10-27　齐备性校验接入结单闸门（分级模式）

**改了什么**

1. `evidence_spec.check_result()` 由「通过/不通过」改为**三级**：
   - **阻断**：无明细表、缺整列、整列一格未填 → 不许结单
   - **警告**：列存在但个别单元格漏填 → 允许结单，记录在案
   - **提示**：已注明「无/未提供/未找到」 → 事实性缺失，得分已体现
2. 服务端新增两个任务：
   - `audit_evidence`：按证据清单校验本项目全部单位，返回「不可结单」名单
   - `finalize`：结单闸门。有阻断则把队列状态置为 **「复核未完成」**、
     不写结果文件、不写完成时间；无阻断才置「已完成」并回填得分
3. 顺带修掉世纪达/一建/金辉华/广西四家明细表的缺列与表头：
   项7 补「合同页」「验收页」，项11/项12 改为「职称证书页 / 注册证书页」双列，
   项1 补「合同页」，项2/项3 补「协会登记截图」。

**为什么分级**

用户指出：如果我表格里某一格漏填就卡住整个任务，代价太大。
分级后——**缺整列是结构性问题（根本没按材料维度核）必须补；
个别空格填个「未提供」即可，不该阻断**。

**为什么「待补材料」改名「复核未完成」**

原名容易被误解为「等投标人补材料」。实际阻断指向的是
**复核人的证据表**，与投标人是否补交无关（且按 J 节，投标人不得补充）。
状态名改为「复核未完成」，含义是不允许以不完整的证据表结单。

**验证**

```
分级测试（构造用例，佛山季华/德勤）：
  原样           可结单=True   阻断0 警告0 提示3
  删除验收列      可结单=False  阻断1（缺「验收或建设单位证明」列）
  验收列全填「—」  可结单=False  阻断1（整列未填，5 行）
  单行漏填「—」    可结单=True   阻断0 警告1

全量（5 家）：
  广东世纪达   可结单 阻断0 警告0 提示0
  深圳德勤     可结单 阻断0 警告0 提示3
  广东省一建   可结单 阻断0 警告0 提示1
  广东金辉华   可结单 阻断0 警告0 提示1
  广西建工     可结单 阻断0 警告0 提示0
```

**动了哪些文件**

- `pipeline/evidence_spec.py`：`check_result` 改为分级；回退仅对 ≤4 列紧凑表生效
- `pipeline/server.py`：新增 `_audit_evidence`、`_finalize` 两个任务并注册分发
- 四家 `_复核结果.json`：明细表补列（项1 合同页、项2/3 协会登记、项7 验收页、项11/12 职称/注册页）
- `pipeline/通用口径.md`：I10 改为分级说明，新增 I11 紧凑表回退规则

---

## 2026-10-27　删除补救性表述：评审仅以现有投标文件为准

**改了什么**

- 深圳德勤项1 的待核说明删去「若投标人补充验收资料，本项最高可至 6.4 分」，
  改为「评审以投标文件现有内容为准，不因材料可补而计入」；
- `通用口径.md` 新增 J 节，明确「材料缺失即不得分、不作补救假设」，
  并区分「事实缺失」与「口径认定」两类情形的表述方式；
- 全量复查 5 家结果文件，补救性表述残留 0 处。

**为什么改**

用户指出：**不允许投标人补充资料**。原表述把「材料可以事后补交」写进了
评审结论，等于给缺失材料留了得分口子，与评标规则不符。

**表述规则（J3）**

| 情形 | 能否写「若…可得」 |
|---|---|
| 材料确实缺失 | 不可以 |
| 口径需认定（奖项级别、专业归属） | 可以，写成区间 |
| OCR 读数存疑 | 可以，说明核实后调整 |

一句话：**事实缺失不给假设，裁量分歧给区间。**

**动了哪些文件**

- 深圳德勤 `_复核结果.json`：项1 待核原因重写，结论去掉补救句
- `pipeline/通用口径.md`：新增 J 节（J1~J4）

---

## 2026-10-27　齐备性校验全部通过：补齐三家表格 + 校验器区分漏填/已记录缺失

**改了什么**

1. 校验器把「单元格状态」拆成两种：
   - **漏填**（空白、`—`、`/`）→ 记为「问题」，阻断结单
   - **已记录缺失**（写了「无 / 未提供 / 未找到」）→ 记为「提示」，
     属事实陈述，不阻断
2. 按首轮校验结果补齐广州荔天三家的明细表。

**补齐内容**

| 投标人 | 评分项 | 补了什么 |
|---|---|---|
| 广东省一建 | 项2 工程奖项 | 新增「协会登记截图」列（省级奖项填 p125，国家级标「不适用」）；第 8 行「—」改为「未提供证书（已达封顶，不影响得分）」 |
| 广东金辉华 | 项2 工程奖项 | 第 3、7 行「-（未找到证书）」改为「未找到证书（本项已达封顶，不影响得分）」 |
| 广东金辉华 | 项3 工程研发 | 新增「协会登记截图」列，填 p434 |
| 广东金辉华 | 项4 第三方评价 | 新增「名单公示页」列；「学会登记截图」列原只有首行有值，其余补 p434 |
| 广西建工 | 项3 工程研发 | 新增「协会登记截图」列，填 p322 |
| 广西建工 | 项4 第三方评价 | 新增「名单公示页」列；「学会登记截图」补 p322 |

**为什么改**

首轮校验跑出 7 条「问题」，全部是**表格结构没跟上核验内容**：
协会登记截图、名单公示页这些我在依据文字里核过，但没有做成表格列，
导致「核过」这件事在结果文件里不可见，别人无法复核。
另外有 3 行材料确实缺失（梅州医院、翠山湖、新会区人民医院），
原来用 `—` 占位，容易被误读为漏填，改为明确文字说明。

**校验结果（5 家全通过）**

```
佛山季华A4
  广东世纪达      通过  问题0  提示0
  深圳德勤        通过  问题0  提示3（项4 工法证书/成果鉴定/协会登记 整列缺失，该项 0 分）
广州荔天
  广东省一建      通过  问题0  提示1（项2 第8行未提供证书）
  广东金辉华      通过  问题0  提示1（项2 第3、7行未找到证书）
  广西建工        通过  问题0  提示0
```

**动了哪些文件**

- `pipeline/evidence_spec.py`：`_missing()` 拆分出 `_documented_missing()`；
  校验循环分别收集「漏填」与「已记录缺失」，后者进「提示」
- 三家 `复核报告\*_复核结果.json`：明细表加列与改值
- 两个项目的 `复核结果汇总.md` 重新生成（广州 54 KB / 佛山 46 KB）

---

## 2026-10-27　新增「项目证据清单」与齐备性校验闸门

**改了什么**

新增 `pipeline/evidence_spec.py` 与服务端对应能力，把「材料齐备性」从纸面规则
变成可执行的闸门：

1. **按项目抽取清单**：读本项目的 `评分标准.json`，对每个评分项的原文
   按类别（业绩/获奖/工法/人员）筛句，抽取候选材料，写入
   `项目\证据清单.json`；
2. **人工确认必核**：`confirm_spec()` 支持「任选其一」组，
   例如 `项1 = [['合同'], ['验收','建设单位证明']]`（组内或、组间且）；
3. **提交前校验**：`check_result()` 核对复核结果的明细表是否覆盖必核材料，
   缺列或列内空值即「问题」；整列缺失且该项得 0 分则降级为「提示」。

**为什么这么设计**

复核「深圳市德勤建工」时漏检了业绩的质量验收资料。原以为可以写一份
固定列清单来卡住，但用户指出：**每个项目要求的证明材料不同**，
固定列会误报也会漏报。因此改为清单从本项目评分标准原文抽取，
再由人确认，程序只负责"提醒 + 卡口"。

**动了哪些文件**

- **新增** `pipeline/evidence_spec.py`
  - `MATERIALS`：16 类材料及其识别关键词
  - `build_spec(rules)`：按类别筛句抽取候选
  - `confirm_spec(project_dir, mapping)`：写入必核组
  - `check_result(result, spec)`：校验并区分「问题 / 提示 / 未确认」
- 生成两份清单：`佛山季华A4…/证据清单.json`、`广州荔天…/证据清单.json`
- `pipeline/通用口径.md`：I 节补 I8~I10（按项目生成、工具流程、结果处理）

**抽取时踩到的两个坑**

1. 每个评分项的「评分标准」字段都附带全部通用注（注1~4），
   整段扫描会把业绩的「合同+验收」要求污染到人员项
   → 改为按评分项类别筛句；
2. 原文里「A 或 B」是任选、「A 以及 B」是并列，
   单纯罗列材料会把或当且，导致误报
   → 清单改为「组」结构，人工确认时显式表达或关系。

**校验效果（首轮）**

```
佛山季华：世纪达 通过；德勤 通过（项4 工法缺失为事实性提示）
广州荔天：
  广东省一建    项2 第8行无证书、缺协会登记列
  广东金辉华    项2 第3/7行无证书、项3 缺协会登记列、
                项4 缺名单公示列且协会登记整列空
  广西建工      项3 缺协会登记列、项4 缺名单公示列
```

这些是早前复核时**表格结构没跟上核验内容**造成的缺口，
材料本身在依据文字里已核过，需要把它们补成表格列。

---

## 2026-10-27　漏检「业绩质量验收资料」：根因分析与整改

**发生了什么**

复核「深圳市德勤建工集团有限公司」时，项1（幕墙业绩）初评 6.4 分
（4 项各 1.6 分）。用户要求复核其中两项（凤凰鸿富、正奇未来城）后发现：
**这两项业绩只有施工合同，没有任何质量验收资料或建设单位证明**，
另第三项（北京中医药大学）同样如此。按招标文件注 1（1）（6）
「须同时提供施工合同关键页与质量验收资料关键页或建设单位证明文件，
不符合的该项业绩不予认定」，应全部除外。

更正后：项1 由 6.4 → **1.6**（仅湛江628项目有子分部验收记录），
总分 30.9 → 26.1。

**根本原因（机械化定位）**

对比两家投标人的业绩明细表表头：

```
广东世纪达：序号｜项目名称｜金额｜竣工时间｜中标通知书页｜合同页｜验收页｜达标
深圳德勤  ：序号｜项目名称｜金额｜竣工   ｜—         ｜合同  ｜—     ｜认定
```

**「验收页」这一列在德勤的表里被我删掉了，替换成了「合同主体」列。**
表格结构决定了核验动作：列不存在 → 不会去查 → 结论里也不会缺。

之所以换列，是因为当时注意力全在「德勤装饰 vs 德勤建工」的主体问题上；
而主体问题解决后，我又用新的分数（6.4）覆盖旧分数，
**没有重跑材料齐备性检查**。

三个叠加失误：

1. **把业绩一览表的「竣工时间」当成了验收资料存在的证明**——
   表里有竣工时间 ≠ 卷内有验收记录；
2. **关键词扫描是"命中式"而非"覆盖式"**——三项业绩零命中，
   在我的输出里表现为"没出现"，而不是"缺失告警"；
3. **修正一个维度时丢了另一个维度**——注意力集中在主体名称上，
   把更基础的材料齐备性跳过了。

**整改**

- `通用口径.md` 新增 I 节「材料齐备性（表格列就是核验项，缺列即未核）」，
  7 条：I1 每个「须同时提供」都要变成一列；I2 业绩三件套固定列
  （合同 / 验收或建设单位证明 / 金额来源）；I3 获奖、工法、人员的固定列；
  I4 缺列＝未核；I5 零命中要显式报警；I6 改结论必须重跑齐备性检查；
  I7 同项目内表格结构应保持一致。
- 德勤业绩明细表已改为
  `序号｜项目名称｜金额｜合同｜质量验收资料｜认定｜依据页`。

---

## 2026-10-27　通用口径新增 H 节：主体一致性（名称不一致先查更名）

**改了什么**

`通用口径.md` 新增 H 节，6 条：

- H1 名称不一致时，先查营业执照 / 变更通知书 / 商事登记查询单，再判是否关联公司
- H2 判据是**统一社会信用代码**，不是企业名称
- H3 更名时间要与合同签订日、证书颁发日对照
- H4 只有不同法人（上级/子公司/分公司/控股）才不予认可
- H5 同一文件里出现两个高度相似公司名，大概率是更名
- H6 认定后须在依据中写明变更页码、核准日期、前后名称与代码

**为什么改**

在复核「深圳市德勤建工集团有限公司」时，把「深圳市德勤装饰工程有限公司」
直接判为关联公司并排除其业绩与获奖，导致初评 20.5 分。

用户指出投标文件 P20–P23 后核查发现：p21《变更（备案）通知书》载明
该企业于 **2022-10-28** 由「深圳市德勤装饰工程有限公司」更名为
「深圳市德勤建工集团有限公司」，统一社会信用代码 914403000807947866 未变
——两者是**同一法人主体**。

更正后：业绩（幕墙）4.8→6.4、业绩（装修）3.2→8.0、获奖 2.5→6.5，
**总分 20.5 → 30.9**。

**动了哪些文件**

- `pipeline/通用口径.md`：新增 H 节
- `pipeline/项目/佛山季华A4…/复核报告/深圳市德勤建工集团有限公司_复核结果.json`：
  更正项1、项2、项3 的得分、依据与明细表；明细中「合同载明主体」列统一标注「（曾用名）」

**教训**

原判断只做了「名称字符串比对」，缺了「主体身份核验」这一步。
名称是可变属性，代码才是身份标识；判关联关系前必须先确认是否同一主体。

---

## 2026-10-27　删除评分标准模块的「备注」文本框

**改了什么**

评分项的录入字段由 5 个减为 4 个：

```
改前：序号 / 评分项名称 / 分值 / 上限 / 评分标准（文本域） / 备注
改后：序号 / 评分项名称 / 分值 / 上限 / 评分标准（文本域）
```

**为什么改**

「备注」是可选自由文本，既不参与判分，也不进入项目要点，
实际录入中几乎不用，占据版面且容易与「评分标准」混淆。

**动了哪些文件**

- `pipeline/ui/main.html`
  - 删除 `fld('备注', '备注', { full: true, ph: '可选' })` 渲染行
  - 新建评分项模板去掉 `备注: ''` 键
  - 行数 1325 → 1324

**兼容性**

- 服务端未使用该字段（`server.py` 中出现的「备注」仅位于
  需求拆分正则的分隔词表里，与此字段无关）；
- 检查两个项目的 `评分标准.json`，含 `备注` 值的项均为 0，
  不存在历史数据丢失；
- 若旧数据里仍有 `备注` 键，保存时会被忽略、不报错。

**验证**

```
主脚本 node --check 通过
页面 55,534 字节，含「备注」= False，含评分标准文本域 = True
```

---

## 2026-10-27　导出下拉增加 Markdown 选项

**改了什么**

「查看汇总」详情页的导出下拉由 2 项增为 3 项：

```
选择格式
导出 PDF
导出 DOCX
导出 Markdown      ← 新增
```

**为什么改**

Markdown 是汇总的源格式，便于二次编辑、版本比对与入库；
此前只能导出 PDF/DOCX，需要文本版时得回到项目目录翻文件。

**动了哪些文件**

- `pipeline/ui/main.html`：注入的下拉中增加一行 `<option value="md">导出 Markdown</option>`

**服务端无需改动**

`export` 任务原本已支持 `格式=md`（直接返回已生成的
`复核结果汇总.md` 路径与字节数），`/api/download` 的白名单也已包含
`复核结果汇总.md`，MD 走同一套下载链路（`text/markdown; charset=utf-8`）。

**验证（三种格式端到端）**

```
md    导出ok=True   27 KB   下载 HTTP 200   27,295 字节
docx  导出ok=True   13 KB   下载 HTTP 200   13,185 字节
pdf   导出ok=True  381 KB   下载 HTTP 200  389,953 字节
```

---

## 2026-10-27　导出改为「查看汇总」详情页内的下拉菜单

**改了什么**

- 主按钮区删除「导出 PDF」「导出 DOCX」两个按钮；
- 「查看汇总」打开的详情页顶部新增一行工具栏：
  `导出：[选择格式 ▾]`，下拉可选 PDF / DOCX；
- 选择后自动调用 export 任务，并在同一行显示「已导出（N KB）：下载 …」链接。

**为什么改**

导出属于对汇总文档的二次操作，放在主操作区与复核流程混在一起；
放进详情页更符合「先看、再导出」的使用顺序，也减少主按钮数量。

**动了哪些文件**

- `pipeline/ui/main.html`
  - 删除 2 个导出按钮（2 行）
  - 删除 `_exportAs()` 函数及 2 处绑定（25 行）
  - `showDoc()` 中：当文档为 `复核结果汇总.md` 时，向弹窗注入导出下拉与处理脚本
  - 新增 `div.bar` / `select` 样式
  - 行数 1384 → 1325

**实现要点**

- 详情页是 `window.open` 的新窗口，无法直接调用主页函数，
  因此把导出逻辑（fetch `/api/run` → 拼 `/api/download` 链接）内联注入到弹窗；
- 注入脚本里 `j[字节]` 会被当成变量引用（ReferenceError），改为 `j["字节"]`；
- 请求体对象字面量的键统一加引号，避免非 ASCII 标识符歧义。

**验证**

```
页面（55,535 字节）：
  导出PDF按钮(应无)      无
  导出DOCX按钮(应无)     无
  查看汇总按钮(应有)      有
  详情页导出下拉(应有)    有

接口：导出 pdf ok=True 381 KB；导出 docx ok=True 13 KB
```

**当前按钮清单（8 个）**

```
开始复核 / 自检 / 刷新结果 / 生成汇总 / 生成要点
查看要点 / 查看汇总 / 识别计划
```

---

## 2026-10-27　界面精简：移除「查扫描页」「清理扫描页」按钮

**改了什么**

评分结果模块的按钮从 11 个减到 9 个，删除：

| 按钮 | 说明 |
|---|---|
| 查扫描页 | 原用于查看每页图片数、多图页警告 |
| 清理扫描页 | 原用于删除扫描页图片释放磁盘 |

**为什么改**

这两个按钮属于内部维护工具，与复核业务无关，放在主操作区干扰判断。

**动了哪些文件**

- `pipeline/ui/main.html`
  - 删除 2 个 `<button>` 元素
  - 删除 2 段 `onclick` 处理函数（共 63 行）
  - 行数 1384 → 1319

**保留项**

服务端任务 `check_images`、`clean_pages` 仍保留在 `server.py`，
可通过 `/api/run` 直接调用，需要时可把按钮加回前端。

**当前按钮清单（9 个）**

```
开始复核 / 自检 / 刷新结果 / 生成汇总 / 导出 PDF / 导出 DOCX
生成要点 / 查看要点 / 查看汇总 / 识别计划
```

---

## 2026-10-27　OCR 改为「先定位、按分值优先、范围内识别」

**改了什么**

原逻辑：一开始就把整份投标文件的所有扫描页全量识别。
新逻辑：先从文字层定位各评分项的证据页码范围，再按
「该章节覆盖分值 ÷ 图片数」从高到低，只识别必需范围。

**为什么改**

以佛山季华项目（1104 页、463 张扫描页）为例：

| 做法 | 识别量 | 耗时 |
|---|---|---|
| 全量 | 463 张 | 39.9 分钟 |
| 按计划仅必需 | 352 张 | 约 15.8 分钟 |
| 其中获奖段 | 21 张 | 0.9 分钟即出 12 分结论 |

各章节判分价值相差 28 倍（获奖 0.57 分/张 vs 工法 0.02 分/张），
全量平铺导致「5 分钟的判分等 40 分钟的识别」。

**动了哪些文件**

- **新增** `pipeline/review_plan.py`
  - `plan()`：解析文字层锚点（业绩/获奖/人员/工法一览表），切分章节，算优先级
  - `run()`：按顺序识别各章节
  - `estimate()`：按经验速度估算耗时
  - 锚点判据：表标题须在页首 140 字内 + 同页含「序号」+ 跳过前 10 页 + 同类候选取最长者
- `pipeline/server.py`
  - `_read_bid_job` 的 OCR 段改为按 `review_plan` 计划识别
  - 新增任务 `ocr_plan`：返回某单位的分值优先识别计划
- `pipeline/ui/main.html`
  - 新增「识别计划」按钮，表格展示顺序/页范围/图片数/覆盖分值/分每张
- `pipeline/通用口径.md`
  - 新增 G 节「识别范围与顺序」（G1~G6 六条）
- `pipeline/复核方法.md`
  - 新增第七节「OCR 识别范围（先定位、按分值优先）」

**配套经验数据（来自佛山季华项目）**

```
锚点：业绩 p153 / 获奖 p295 / 人员 p77 / 工法 p308 / 施工组织设计 p413
必需 352 张，非必需 111 张（资格审查 55 + 施工组织设计 56）
```

---

## 2026-10-27　修复 OCR 缓存被反复作废的问题

**改了什么**

1. `_read_bid_job` 导图片前先判断目录是否已有图片，已有则复用、不再重新导出；
2. OCR 缓存签名由 `{size, mtime, max_side}` 改为
   `{size, mtime, max_side, fp}`，`fp` 取首尾各 64KB 的 SHA1 指纹；
3. 命中规则：size + max_side 相同，且**内容指纹一致**即命中
   （旧缓存无指纹时仍按 mtime 兼容）。

**为什么改**

`read_bid` 每次都重新导出 463 张图片，导致所有图片 mtime 变化，
OCR 缓存签名全部失效——同一份文件反复被重扫 16 分钟。
这解释了「为什么 5.17 秒/张，而基准是 1.65 秒/张」。

**动了哪些文件**

- `pipeline/server.py`：`_read_bid_job` 导出守卫 + `pages_of_body()` 辅助函数
- `pipeline/ocr_text.py`：`_sig()` 加内容指纹、`_read_cache()` 改比对逻辑、补 `import hashlib`

**验证**

```
导出前：图片 463 张  .pages.json mtime=1793071338.68
日志：  "扫描页已存在，复用 463 张（不重复导出）"
导出后：图片 463 张  .pages.json mtime=1793071338.68（未变）

缓存签名：{size:198610, mtime:1793071329, max_side:1600, fp:'6b0211e66c9e33b8'}
第一次 0.003s（121 字）  第二次 0.000s（121 字）
```

---

## 2026-10-26　复核结果汇总支持导出 PDF / DOCX

**改了什么**

新增「导出 PDF」「导出 DOCX」两个按钮，与「生成汇总」并列。
三种格式同源：均由 `复核结果汇总.md` 转换。

**为什么改**

汇总需要交付给招标人/代理机构，Markdown 不便分发。

**动了哪些文件**

- **新增** `pipeline/export_docs.py`
  - `md_to_blocks()`：Markdown → 块模型（标题/表格/引用/列表/分隔线）
  - `blocks_to_docx()`：stdlib `zipfile` 直接写 WordprocessingML，无第三方依赖
  - `blocks_to_pdf()`：reportlab Platypus，A4 横向，微软雅黑，表头跨页重复
- `pipeline/server.py`：新增任务 `export`（格式 md/docx/pdf）、新增 GET `/api/download`
- `pipeline/ui/main.html`：两个按钮 + `_exportAs()` + 下载链接渲染

**产出对比（广州荔天项目）**

| 格式 | 大小 | 特点 |
|---|---|---|
| MD | 55 KB | 源文件，纯文本无 HTML 标签 |
| DOCX | 24 KB | 48 张表格，Word 可编辑 |
| PDF | 512 KB | 18 页，A4 横向，页眉页脚带页码 |

**遇到并修复的问题**

`Content-Disposition` 的 `filename=` 只允许 latin-1，中文文件名导致
`UnicodeEncodeError`。改为 `filename=` 用 ASCII 占位 + `filename*=UTF-8''` RFC 5987 编码。

---

## 2026-10-26　开始复核增加进度条与耗时显示

**改了什么**

「开始复核」由同步阻塞改为异步：立即返回批次号，前端轮询
`/api/submit_progress` 显示进度条、当前阶段、已用时间、预计剩余。

**为什么改**

原逻辑在 HTTP 请求里同步抽取正文与导出扫描页，大文件要等 30~90 秒
且界面无反馈，用户不知道是否卡住。

**动了哪些文件**

- `pipeline/pdf_images.py`：`export()` 增加 `on_progress(done, total, saved)` 回调
- `pipeline/server.py`
  - 新增 `SUBMIT_STATE` / `submit_new` / `submit_set` / `submit_snapshot`
  - `_submit_request` 改为建批次 + 起后台线程 `_submit_worker`，立即返回
  - 新增 GET `/api/submit_progress`
- `pipeline/ui/main.html`：进度条面板 + `watchSubmit()` 轮询渲染

**验证**

```
POST /api/request 用时 0.01 秒 → 批次 S20261026_160846_583
字段：进度 / 阶段 / 已用秒 / 预计剩余秒 / 当前单位 / 已完成单位 / 总单位 / 明细 / 页进度 / 页速率 / 完成
```

---

## 2026-10-26　汇总排版重做 + 逐项明细表

**改了什么**

汇总由「大段文字条目」改为六章固定结构，每个评分项下直接列
**已统计的原始数据表**（业绩逐条、奖项逐张、研发逐项、第三方逐年、人员逐岗）。

**为什么改**

原来只写「共 15 项业绩」，无法逐条核对；评审需要看到每一项的名称、
金额、页码。

**动了哪些文件**

- `pipeline/server.py`：重写 `_archive()`
  - 文档头信息表 + 阅读说明
  - 一、总排名（同分并列）
  - 二、逐项得分对照（矩阵 + 合计行）
  - 三、逐单位明细（每家四张表：得分构成 / 证据出处 / 计分依据明细 / 待核事项）
  - 四、横向差异（只列有差异的项）
  - 五、待核事项汇总（按类型分组）
  - 六、复核方法与说明
  - 支持 `明细` 字段渲染为表格
- 三家的 `_复核结果.json`：为每项补充结构化 `明细`（表头 + 行）

**同时修掉的问题**

- 汇总里残留 `<details>`、`<br>` 等 HTML 标签 → 改为纯 Markdown 引用块
- 排名未处理同分 → 改为并列名次

---

## 2026-10-26　通用口径独立成库，跨项目复用

**改了什么**

新增 `pipeline/通用口径.md`（全局共享），「生成要点」时自动嵌入
每个项目 `项目要点.md` 的第〇节。

**为什么改**

原先把所有经验都写在项目 `项目要点.md` 第三节，换项目就带不走；
但其中很多是通用判断（如「副高级或以上＝高级工程师满足」），
与具体项目无关。

**动了哪些文件**

- **新增** `pipeline/通用口径.md`：A 证据检索 / B 职称人员 / C 获奖评价 /
  D 计分口径 / E 输出标注 / F 逐家独立判定 / G 识别范围与顺序
- `pipeline/server.py`：`_gen_points` 读取该文件并降级嵌入第〇节
- 各项目 `项目要点.md` 结构变为：
  ```
  〇、通用口径（自动生成，跨项目复用）
  一、评分标准总览
  二、逐项口径与证据位置
  三、本项目特有的坑（手写，重新生成时保留）
  四、已复核结果
  ```

---

## 2026-10-26　修复「每页多图」漏读（系统性错误）

**改了什么**

1. `ocr_text.py` 新增 `collect_page_images()`：全系统唯一的取图入口，
   接受 `.jpg/.jpeg/.png/.bmp/.webp/.tif/.tiff` 七种扩展名，
   同一页的 `i0/i1/i2…` 全部返回；
2. 新增 `audit_images()`：报告页数、图片数、多图页、扩展名，
   并在「一页多图」「扩展名混用」时告警；
3. 所有取图点改为调用统一入口（`pick_key_pages`、`read_bid`、自检）。

**为什么改**

一个 PDF 页可能导出多张图（`p0178_i0.jpg`、`p0178_i1.jpg`），
早期脚本只读 `i0` 且只匹配 `*.jpg`，**系统性漏掉 165 张图**，
其中包含多份获奖证书——导致广东省一建被误判为 17.90 分（实为 20.0）。

**实测数据**

| 单位 | 页数 | 图片数 | 多图页 | 从未读取 |
|---|---|---|---|---|
| 广东省一建 | 182 | 230 | 42 | 48 张 |
| 广东金辉华 | 408 | 429 | 21 | 21 张 |
| 广西建工 | 381 | 477 | 86 | 96 张 |
| 合计 | 971 | 1136 | 149 | **165 张** |

**动了哪些文件**

- `pipeline/ocr_text.py`：新增 `collect_page_images`、`audit_images`、`IMG_EXTS`
- `pipeline/server.py`：`pick_key_pages`、`read_bid` 改用统一入口；
  自检增加多图页审计；新增任务 `check_images`
- `pipeline/通用口径.md` A1 条：每页必须读取全部图片

---

## 2026-10-26　「待核」与「出处」解耦

**改了什么**

- 出处只标位置（`p76（文字层）、p79（OCR）`），不再追加 `⚠待核`；
- 新增 `待核类型` 与 `待核原因` 两个字段，在依据列下方单独显示；
- 待核分四类：`材料缺失` / `口径认定` / `证据不足` / `OCR读数`。

**为什么改**

前端原逻辑是「任何需人工的项，都在出处后面硬加 ⚠待核」，
导致 `p78-80（OCR）⚠待核` 看起来像在说那几页 OCR 不可信，
实际问题是「其余 12 项没查」。一个字段承载了两种信息。

**动了哪些文件**

- `pipeline/ui/main.html`：移除出处追加逻辑，依据列下方渲染待核类型与原因
- 三家 `_复核结果.json`：补充 `待核类型` / `待核原因`

---

## 记录规范

新增一条记录时请包含：

1. **改了什么** —— 功能层面的变化
2. **为什么改** —— 触发原因（用户反馈 / 发现的缺陷 / 效率问题）
3. **动了哪些文件** —— 精确到文件与函数
4. **验证方式** —— 实测数据或命令输出
5. 若为缺陷修复，说明**根本原因**，不只是现象

---

## 2026-10-28　复核中水珠江规划勘测设计有限公司（24.0/40）

**结果**

| 项 | 分值 | 得分 | 说明 |
|---|---|---|---|
| 1 淡水壳菜科研业绩 | 4 | 0.0 | 未提供 |
| 2 勘察设计业绩 | 6 | 2.0 | 环北部湾广东折算 ≈51.8 m³/s 认定；广西 ≈25.1 m³/s 不计 |
| 3 获奖情况 | 10 | 2.0 | 詹天佑奖 + 大禹奖各 1.0；4 项省级协会奖不计 |
| 4 企业信用 | 6 | 6.0 | 平台无分值，以开标现场为准 |
| 5 项目负责人 | 2 | 2.0 | 李勇正高级工程师（水利水电工程） |
| 6 项目组成员 | 2 | 2.0 | 李媛媛、廖小龙、胡和平、王占海 4 人达高级，封顶 |
| 7 专家组成员 | 6 | 6.0 | 4 人全部正高/教授级 |
| 8 服务承诺 | 4 | 4.0 | 承诺书含「完全满足 + 更加优质高效」两项要件 |
| 合计 | 40 | **24.0** | |

**两项判例（已写入通用口径 O 节 O5-O6）**

1. **「协会」不等于「学会」**。8 项奖里 4 项由广东省工程勘察设计行业协会、
   广东省工程咨询协会颁发——注 1 第⑤类只列「国家一级**学会**」，协会不算，
   省级协会更不算。另有 1 项由国家一级**协会**（中国地理信息产业协会）
   颁发、1 项由水利部**派出机构**（珠江水利委员会）颁发，均属边界情形。
2. **同一项目多个奖项只计最高**。「多基无人智能系统」同时获大禹奖与
   广东省勘察设计行业协会奖，按注 1 取可计的最高者，不重复计分。

**项2 的折算问题（按 M3 标注）**

```
环北部湾广东：16.32 亿 m³/年 ÷ 31,536,000 s ≈ 51.8 m³/s  → 认定
环北部湾广西： 7.91 亿 m³/年 ÷ 31,536,000 s ≈ 25.1 m³/s  → 不达
```

两项批复均未直接载明 m³/s，结论里已注明「系折算而非原文载明」，
并说明严格口径下可能为 0。另：环北部湾广东工程本身设计引水流量为
110 m³/s，若允许引用工程公开参数则更明确。

**过程插曲：D 盘失联**

复核中途工作区突然不可访问（工具报 `ENOENT: realpath 'D:\DSH\投标文件复核'`）。
已完成的认领、体检、文字层解析未丢；D 盘恢复后从 OCR 断点续跑
（缓存命中 22 条），补跑 127 张、11.0 分钟完成。

**验证**

```
齐备性校验：不可结单 = 无（四家均可结单）
结单：中水珠江 24.0/40 已完成
汇总：4 家 74 KB；导出 md 74 KB、docx 30 KB、pdf 594 KB
```

**动了哪些文件**

- `复核报告\中水珠江规划勘测设计有限公司_复核结果.json`：新建
- `通用口径.md`：O 节补 O5（协会 vs 学会）、O6（同项目取最高奖）
