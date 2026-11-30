# 部署与上手指南（v1.13.0）

> 面向：**从未接触过本项目的接手人**。目标：① 从零把系统跑起来；② 知道从哪看文档、怎么改代码。
> 本指南只讲"部署 + 上手"，开发历程与经验教训见 `wiki\开发历程与经验教训.md`。

---

## 〇、30 秒了解这个系统

投标文件复核系统：**上传标书 → 抽正文/导扫描页 → OCR 识别 → AI 智能体逐项判分（每分留依据+出处）
→ 汇总排名 → 归档**。核心价值是把"人翻标书找证据判分"变成"AI 判分 + 人工确认"。

两个关键角色：

| 角色 | 是什么 | 干什么 |
|---|---|---|
| **服务端**（本仓库代码） | Python + 单文件前端 | 预处理、OCR、队列、汇总、归档、托管界面 |
| **判分执行器**（外部 AI 智能体） | 不在本仓库 | 读标书、逐项判分、通过 `/api/run` 接口回写 |

> ⚠️ **判分执行器不在本仓库里**——它是外部 AI 智能体（当前接 DSH 平台，靠 `wake.py` 唤醒）。
> 本仓库只是"服务端 + 界面 + OCR + 文档"，部署后若没有判分执行器，能传标书、能 OCR，但"开始复核"不会自动判分。

---

## 一、文档导航（先读这几份，按顺序）

接手人别一次读几十份文档，按这个顺序就够：

| 顺序 | 文档 | 读它干什么 |
|---|---|---|
| 1 | `README.md` | 项目是什么、架构一句话 |
| 2 | 本文件（DEPLOY.md） | 怎么跑起来 |
| 3 | `完整工作流.md` | 系统全景：流程、判分口径、关键细则（含流程图） |
| 4 | `目录说明与维护约定.md` | 文件放哪、改代码守哪些规矩、模块职责映射 |
| 5 | `复核方法.md` | 判分方法（agent 读的，接手人了解判分逻辑用） |
| 6 | `变更记录.md` + `版本记录\v1.13.0.md` | 最近改了什么、当前版本状态 |
| 7 | `待解决问题.md` | 已知缺陷与待办（大部分已暂缓） |

> 其余文档（`通用口径.md`、`停止约定.md` 等）是**给 agent 判分读的**，接手人按需查阅即可。

---

## 二、前置条件

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10 / 11（启动脚本是 `.cmd`，仅 Windows） |
| Python | **3.9**（必须，锁定的依赖是 cp39 wheel） |
| 内存 | 串行 OCR ≥ 8 GB；并行多项目 ≥ 16 GB |
| 网络 | 能访问 `pypi.tuna.tsinghua.edu.cn`（清华镜像） |
| git | 可选（从 GitHub 克隆时用） |

---

## 三、获取代码

```cmd
git clone https://github.com/Cupidzzz/Bid-Document-Review-System.git
cd Bid-Document-Review-System
```

> 克隆下来的仓库**没有** `vendor\`、`vendor_ov\` 两个目录（太大，未进 git），下面两步补齐。
> **如果你本机已经跑通过**（有 `vendor\`、`vendor_ov\`），直接整个复制到新机器，跳到第六节「启动」即可。
> **一键部署**：clone 后直接运行 `deploy.cmd`，自动完成第四、五节的依赖 + 引擎安装（交互式，会问是否装 OpenVINO）。手动分步走第四、五节也行，效果一样。

---

## 四、安装依赖（含 OCR 模型）

### 方式 A（推荐）：脚本从清华镜像下载并离线安装

```cmd
python download_ocr.py vendor
python -m pip install --no-deps --target vendor vendor\*.whl
```

### 方式 B：pip 配镜像直接装

```cmd
python -m pip install --target vendor -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> **为什么不用默认 pip 源**：直连 PyPI 会 TLS 握手超时，必须走清华镜像。

### 关于模型（重要，别去单独下模型）

**OCR 模型（PP-OCRv4 的 det/rec/cls）是 `rapidocr-onnxruntime` 包自带的**，
装完依赖自动出现在 `vendor\rapidocr_onnxruntime\models\` 下，**不需要单独下载**。

---

## 五、OpenVINO 引擎（可选，但强烈建议）

OpenVINO 是加速推理后端，比 onnxruntime 快 **5~20 倍**。不装也能跑（自动回退 onnxruntime），只是慢。

```cmd
python download_ov.py vendor_ov
python -m pip install --no-deps --target vendor_ov vendor_ov\*.whl
```

- 装好后服务端**自动**用 OpenVINO（检测到 `vendor_ov\` 即启用）；
- 强制指定后端：环境变量 `OCR_ENGINE=onnxruntime` 或 `OCR_ENGINE=openvino`。

---

## 六、启动 + 首次配置

```cmd
start_server.cmd
```

浏览器打开 <http://127.0.0.1:8767/>。

**首次会弹「访问口令」框**：口令在服务启动窗口的「口令」行，或 `work\api_token.txt`。
**口令跨重启复用**（不再每次重启换新的），前端记住后不用反复输。

> 界面是单页应用，改 `ui\main.html` 后**刷新即可**（不用重启）；改 `.py` 要重启服务。

### 接入判分执行器（agent）——判分能跑起来的关键

判分由**外部 AI 智能体（agent）**完成，不在本仓库。系统靠 `wake.py` 自动唤醒本机 DSH 平台上的 agent 会话：

```
前端点「开始复核」
  → server.py 建任务
  → wake.py 用本机 DSH 凭据库的签名密钥签发 cookie
  → 调 DSH 的 POST /api/session/prompt 注入唤醒消息
  → agent 会话收到消息 → 读《复核方法.md》→ 调 /api/run 判分回写
```

**接入前准备**（在目标机器上）：

1. 本机已运行 **DSH 平台**（判分 agent 跑在 DSH 的会话里）；
2. DSH 凭据库就位（`~\.dsh\.credentials.yaml` 或 `DSH_HOME\.credentials.yaml`）——`wake.py` 从中读签名密钥；
3. 在 DSH 里**已有一个复核会话**（如「投标文件商务部分复核」）。

**接入步骤**：

```cmd
python wake.py --list          # 列出 DSH 所有会话
python wake.py --set 3         # 按序号绑定复核会话（或直接给 session-id）
python wake.py --target        # 确认当前绑定到谁
python wake.py 测试             # 发一句测试消息，验证能唤醒
```

绑定写进 `work\wake_target.json`，服务端每次唤起时读，不用重启。

**环境变量**（`start_server.cmd` 已默认设好）：

| 变量 | 作用 |
|---|---|
| `ENABLE_WAKE=1` | 启用自动唤醒（前端点开始复核 → 自动唤醒 agent） |
| `ENABLE_AUTO_SESSION=1` | 项目无专属会话时自动新建 |
| `DSH_WEB_URL` | DSH Web 地址（默认 `http://127.0.0.1:43129`） |
| `DSH_SESSION_ID` | 兜底唤醒目标（wake_target.json 没绑定时用） |

> ⚠️ **部署边界**：这条唤醒链路**仅限单机自用**——凭据就在本机，等价于"能登录本机 DSH 的人即可驱动 agent"。
> 多用户 / 公网 / 需互相隔离的环境**不要部署这条链路**；DSH 日后提供官方唤醒 API 时优先改用。

### 当前 agent 环境：DSH（DeepSeek Harness）

本项目判分执行器**当前运行在 DSH 平台上**，具体形态：

| 项 | 说明 |
|---|---|
| 平台 | DSH（DeepSeek Harness），**本机运行**，Web 地址 `http://127.0.0.1:43129` |
| agent 形态 | DSH 上的**会话**（每个项目可建一个专属会话，绑定记录在 `work\wake_target.json`） |
| 唤醒 | `wake.py` 用本机 DSH 凭据签名 cookie，调 `session/prompt` 注入消息 |
| 判分依据 | agent 读《复核方法.md》《通用口径.md》《项目要点.md》，调 `/api/run` 判分回写 |

### 能否用其他 agent 环境：可以

判分执行器是一个**抽象角色**，只要满足三件事，**任何 agent 平台都能当判分执行器**：

1. 能读本机 `项目\` 下的投标文件；
2. 能发 HTTP 到 `http://127.0.0.1:8767/api/run`（带访问口令）；
3. 能按《复核方法.md》判分、输出结构化结果。

**换平台只动 `wake.py` 这一层**，其余（服务端、OCR、界面、文档）照旧。

### 换用其他 agent 环境怎么部署（三选一）

| 方式 | 做法 | 适用 |
|---|---|---|
| **A. 改 wake.py 对接新平台** | 把"签发 DSH cookie + 注入消息"替换成"调用新平台的启动 / 发消息 API"；项目→会话映射逻辑可复用 | 新平台有"程序化启动 agent"的 API |
| **B. 手动模式** | 设 `ENABLE_WAKE=0`（任务只入队、不自动唤醒），人工在新平台发起 agent，agent 自己调 `/api/run` 拿任务判分 | 新平台没有程序化 API |
| **C. 直连 LLM API** | 服务端直接调 LLM 判分，完全不需要 agent 平台 | 想彻底摆脱 agent 平台 |

> 三种方式的完整演进思路见 `wiki\判分架构演进方案.md`；当前生产默认用 DSH。

---

## 七、验证部署成功

按顺序看三个信号：

| # | 检查 | 期望 |
|---|---|---|
| 1 | 启动窗口横幅 | 显示 `版本 v1.13.0`、`唤醒 目标`、`绑定 127.0.0.1:8767` |
| 2 | 浏览器打开首页 | 看到「项目信息 / 评分标准 / 招标文件 / 投标文件 / 评分结果」五张卡片 |
| 3 | OCR 引擎自检 | 见下方命令 |

```cmd
python -c "import sys; sys.path.insert(0,'vendor'); import ocr_text; print('引擎:', ocr_text._ENGINE_NAME)"
```

- 输出 `引擎: openvino` → 已启用加速后端 ✅；
- 输出 `引擎: onnxruntime` → 未装 OpenVINO，能用但慢（按第五节补）。

---

## 八、完整跑一次（确认端到端）

验证部署不只是"能打开页面"，最好走一遍最小闭环：

1. 前端「项目信息」新建一个测试项目 → 保存；
2. 「招标文件」上传一份招标文件 → 保存；
3. 「评分标准」录入几条评分项 → 保存；
4. 「投标文件」上传一份投标文件 → 保存；
5. 「评分结果」选该单位 → 「自检」（只查材料齐备，不给分）；
6. 「开始复核」→ 提交任务（**若没有判分执行器，任务会停在"待处理"，这是正常的**）。

> 第 6 步需要判分执行器（外部 AI 智能体）才能真正判分；没有的话，前面 5 步已能确认"上传、预处理、OCR、界面"全部正常。

---

## 九、常见问题

| 现象 | 原因与处理 |
|---|---|
| `python.exe 无法启动 0xc0000142` | 内存不足。关掉占内存的进程，或加内存到 16 GB |
| OCR 慢（6~8 秒/页） | 没装 OpenVINO，正在用 onnxruntime。按第五节补 `vendor_ov\` |
| pip 直连超时 | 用清华镜像（`-i https://pypi.tuna.tsinghua.edu.cn/simple`） |
| 手写/印章/模糊影印识别错字 | PP-OCRv4 对手写弱，属模型固有边界，结果会带「疑手写·需回原图」标记 |
| 判分跑不起来 | 本仓库**不含判分执行器**，需另行配置外部 AI 智能体（见 `wake.py`、`复核方法.md`） |
| 访问口令忘了 | 看 `work\api_token.txt`；删掉它重启会重新生成 |

---

## 十、接手后的日常（改代码 / 发版 / 查日志）

### 改代码

- **先读 `目录说明与维护约定.md` 第八节「模块职责映射」**——按问题分类改对应模块，别把代码写回 `server.py`；
- 改 `.py` → 重启服务；改 `ui\main.html` → 刷新浏览器；
- 发布前必跑回归（见 `版本与发布.md` 第三节第 6.5 步）。

### 发版

照 `版本与发布.md` 第三节五步走，核心命令：

```cmd
python _new_release.py 1.14.0 "一句话标题" --bump
```

### 查日志

日志统一在 `log\` 目录，按天分文件：

| 文件 | 内容 |
|---|---|
| `server_YYYYMMDD.log` | 服务事件（启动、报错、安全、业务） |
| `access_YYYYMMDD.log` | HTTP 访问（带 IP） |
| `front_YYYYMMDD.log` | 前端上报 |

### 同步代码到 GitHub

```cmd
sync_github.cmd        # 一键同步纯代码 + push
```

---

## 十一、开发环境硬件与 OCR 引擎选择

### 开发环境（本系统在其上开发、调优、验收）

| 项 | 配置 |
|---|---|
| CPU | Intel Core i5-1035G4（4 核 8 线程，第 10 代 Ice Lake） |
| 内存 | 7.6 GB |
| 显卡 | Intel Iris Plus 核显（无独立显卡） |

这是一台**入门级笔记本**。当前 OCR 引擎（OpenVINO CPU + PP-OCRv4 轻量模型）正是**基于这台硬件的最优 / 最稳妥选择**：

- **OpenVINO**：Intel 官方推理引擎，对 Ice Lake 的 AVX-512 / DL Boost 指令集优化最好，CPU 上跑最快；
- **PP-OCRv4 轻量模型**：内存只有 7.6 GB、CPU 弱，只能用轻量模型才跑得动。

### 部署环境硬件更好时，怎么优化

**前提：模型不变（还是 PP-OCRv4 轻量）时，纯提速、准确率不变。**

| 部署环境硬件 | 可选的优化 | 效果 |
|---|---|---|
| 更强的 CPU（12 代+ / AMD Ryzen） | 不用换引擎，OpenVINO 自动吃更多核 / 更高频率 | 速度↑，准确率不变 |
| 内存 ≥ 16 GB | 可换 **PP-OCRv4 server 版**（更大的 det/rec 模型） | 准确率↑（手写/模糊更好），算力需求↑ |
| 有 NVIDIA GPU | 换 GPU 推理（ONNX Runtime GPU / TensorRT / PaddleOCR GPU） | 速度大幅↑，准确率不变（模型不变时） |

**换引擎 / 模型的判断口径**：

- 只想**提速**（准确率不变）→ 保持 PP-OCRv4 轻量模型，换更强 CPU 或 GPU 即可；
- 想**提准确率**（手写 / 印章 / 模糊识别更好）→ 换 PP-OCRv4 server 版（更大模型），但内存 / 算力要求更高；
- **两者都要** → 更强硬件 + 更大模型，但需重新在目标机器上验收（本系统的准确率基线是在开发机上调的）。

---

## 附：项目局限（务必了解）

本系统的边界与局限，见 `版本与发布.md` 末尾「项目局限」，接手前先读，避免误判"这是 bug"。
