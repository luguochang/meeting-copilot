# 言迹 Talktrace 网页版交接文档

更新于 2026-12-17，面向在同一台 Windows 电脑上继续排查和开发的 AI 或工程师。本文件记录交接时的状态、证据和用户要求。建议顺序和验收数值可据复测调整。

## 1. 先找对项目

| 项目 | 交接时的情况 |
|---|---|
| **实际代码根目录** | `E:\project\study\codex\meeting-copilot\source`。先进入这里，用 `git rev-parse --show-toplevel` 核实。另一个目录 `E:\project\study\codex\meeting\meeting-copilot` 是独立仓库，容易误改。 |
| 运行入口 | [本机工作台](http://127.0.0.1:8768/workbench)。12 月 17 日 19:40 复查时服务健康、运行身份校验通过。端口 8768 属于本次实例，部署文档中的默认端口为 8765。接手时重新核实。 |
| 版本 | 本地分支 `feat/pi-realtime-coach-agent-loop`，HEAD 为 `423153a`。12 月 17 日查到的远端同名分支也是该提交，`main` 为 `4aac628`。实际测试使用了本地未提交内容。 |
| 本地变更 | 增加这份文档前，Git 简短状态列出 129 项已跟踪修改、93 项未跟踪条目，包含启动工具、前后端代码和文档。先查看差异，保留已有工作。不要直接重置、清理、切换分支或整体覆盖。 |
| 相关文档 | [验收与整改记录](windows-release-plan-20261201.md)包含 12 月 17 日、12 月 5 日及更早的记录，按日期区分结论。[Windows 安装与运行](web-deployment.md)说明运行环境、模型目录和启动命令。 |
| **磁盘** | **用户已确认磁盘问题解决。** 旧记录中的系统盘告急属于历史环境信息。当前不需要清盘，也没有证据能将下述异常归因于磁盘。未重新进行解决后的整场录音验收。 |

在 PowerShell 中先执行以下只读检查。服务健康时优先复用。若已停止，先核对原有数据目录、模型路径和启动参数。隔离测试另用数据目录和端口，避免两个服务同时写同一个会议库。

```powershell
Set-Location -LiteralPath 'E:\project\study\codex\meeting-copilot\source'
git rev-parse --show-toplevel
git status --short --branch
& '.\code\web_mvp\backend\.venv\Scripts\python.exe' -B tools/workbench_server.py status --port 8768 --pid-file artifacts/realtime-participation-20261007/server.pid
```

## 2. 产品背景与用户要求

产品面向希望在 Windows 上用浏览器完成一场会议的普通用户。React 工作台连接本机 FastAPI 服务，SQLite 保存会议，FunASR 负责本地识别。普通网页通过麦克风收音。电脑正在播放音频，不代表浏览器能直接收到应用的系统声音。直接打开源码 HTML 或把本机回环地址发给别人，都无法让客户在自己的电脑上使用完整功能。

用户临近交付，主要担心开会时长时间等待、停止出字却没有提示、结束后纪要失败、编辑内容没保存，以及需要理解太多检查和选项。期望接手者主动复现、修复并验证全流程，尽量用固定样本自动重测，减少反复要求用户操作或对着麦克风说话。

**已明确的范围**

- 先完成网页版。保留实时录音、暂停继续、导入、转写、校对、回放、问答、纪要、分析建议、决策与待办、人工终稿、笔记、项目资料、历史检索及导出。Pi 教练保留开关，默认关闭。关闭后仍应允许手动问答。
- 区分本地实时识别、本地离线精修、大模型文字校对和会后 AI 任务。用户可以不启用精修。基本录音和具备本地模型时的基础转写不应依赖远程密钥或 Pi。大模型校对关闭也不等于禁用了所有远程 AI 功能。
- 继续兼容 DeepSeek 官方 `deepseek-flash` 的 Chat Completions 和原 `codexai.club` 的 OpenAI Responses 配置。使用各自已有的凭据来源，禁止把密钥写入文档、代码、日志或提交。真实会议资料不要用于对外测试。
- **用户最终确认网页验收前，不打包 EXE。** 不擅自发布、推送、删除历史会议、改动用户配置或重复下载模型。历史测试记录供查看，复现时使用新测试 ID，避免覆盖原始证据。
- 源码交付需要本机服务、依赖和语音模型。轻量与完整模型约 0.83 GiB、2.9 GiB，仅指模型体积。现有机器能运行部分场景，尚无最低硬件配置、全新机器首装或长会稳定性结论。

## 3. 最近一次实测证据

以下来自 2026-12-17 的三场测试，均已结束。**第一场走浏览器真实麦克风，后两场走实时识别 WebSocket，绕过麦克风。** 交接时仅核对记录与服务状态，没有追加录音。

| 可打开的本机记录 | 已观察到的结果 | 还需判断什么 |
|---|---|---|
| [A · 默认麦克风外放](http://127.0.0.1:8768/workbench?meeting_id=rec_mxrfjy3q_6ba1276c4d2c) | 会议起止差 223.953 秒，WAV 156.696 秒，差 67.257 秒。共 32 个分片，前 6 个约每 5 秒写入，之后约每 7.6 秒写入 5 秒音频。每秒电平中位数约 −58 dBFS。0 段正式文字，记录有 `asr_no_final`。会中显示「采集正常」，会后无纪要任务却仍显示 20% 和「等待开始」。 | 需区分设备、驱动、浏览器音频时钟、上传和服务端写入。没有证据表明缺失的 67 秒全部是发言，或单靠更换模型能解决。 |
| [B · 请求本地精修与大模型校对](http://127.0.0.1:8768/workbench?meeting_id=rec_review_20261217_1847_sample) | 识别约 30.79 秒就绪。发生 `asr_ready_buffer_overflow` 和本地精修资源保护，实际降级。仅 3 段共 10 字，校对保留原文。索引成功，纪要和建议失败，错误为 `post_meeting_source_ineligible`。点击「重试会议纪要任务」后仍失败，界面仍为 1/3。 | 要核对缓冲溢出、资源保护与任务准入分别产生了什么影响。缺少有效输入时，单独重试纪要可能无法解决。 |
| [C · 轻量模式与大模型校对](http://127.0.0.1:8768/workbench?meeting_id=rec_review_20261217_1849_light) | 识别约 0.20 秒就绪，6 段共 89 字，5 段无需修改、1 段修正。结束后约 3.07 秒纪要就绪，建议、索引成功。页面核对了回放、决策、两位负责人的待办。Markdown 与 Word 接口导出内容包括姓名、期限、5% 范围和停止条件。 | 这是一条可用的回归基线。未验证 Office 排版，也不足以证明所有设备、长会或冷启动都稳定。 |

**重要对照。** B、C 用同一段 27.32 秒语音和 2 秒尾静音，两个 29.32 秒 WAV 的采样数据完全一致。录音保存成功与识别完整应分别判定。两次的就绪时间和精修配置都变了，不能据此认定离线精修一定有问题或轻量模式一定更好。

A 之后还做过一次独立的 Windows 输入测量。默认扬声器播放约 10 秒语音，Ysd-Anzija 和 K66 均未测到稳定清晰的人声。18 秒观测窗口分别读到约 11.1 秒和 11.0 秒采样。这个结果支持优先检查设备和时钟，尚不能确定根因。

**历史正向证据。** 12 月 5 日曾有两次真实麦克风短会成功，分别保存 78.24 秒和 92.096 秒，后一场本地精修和大模型校对均有结果。导入文件、保存笔记、重新生成、人工稿导出也有通过记录。当天原中转站模型列表返回 200，实际文本请求返回 503。协议兼容与服务商当时是否可用需独立判断。这些历史结果不能替代当前复测。

## 4. 建议接手步骤

先比对当前代码和本机运行版本，再根据证据决定修复顺序。以下是建议，不要求照搬先前的技术方案。

### 第一步　用现有证据复现

下列相对路径均从第 1 节的代码根目录起算。

| 入口 | 用法 |
|---|---|
| `artifacts/realtime-participation-20261007/server.log` | 按测试时间和错误码查找。关联记录可能采用会议 ID 的哈希。不要把整份日志或真实会议内容贴入报告。 |
| `artifacts/realtime-participation-20261007/runtime/meeting_copilot.db` | 优先读本机接口。如需核对源数据，只读打开 SQLite。按测试 ID 查看 `meetings`、`recording_sessions`、`audio_chunks`、`asr_live_sessions`、`transcript_segments`、`jobs`。 |
| `GET /v2/meetings/{meeting_id}/snapshot` | 核对 `audio`、`runtime`、`segments`、`correction_runtime`、`review_jobs`。同一会议下用 `/events?after_seq=0` 对齐事件，用 `/audio/content` 核算 WAV 样本数，用 `/export?format=markdown` 或 `docx` 核对终稿。 |
| `tmp/web-rectification-acceptance/meeting-fixture.wav` | 本机合成验收语音，16 kHz、单声道、16 位、437120 个采样，874286 字节。SHA-256 为 `ae69d1e260060369eb4a106fe164da9b4a37828a8fce7f18bdd105267dd83d77`。临时目录不一定随仓库分发。 |
| `tools/pi_stage0_production_replay.py` | 可复用 `inspect_wav`、`JsonHttpClient`、`stream_wav`、`end_meeting_with_retry`。先创建独立测试会议，再保存准备配置。B、C 的 `correction_mode` 分别为 `local_and_llm` 和 `llm_only`。显式设 `audio_source="simulated_realtime_wav"`、`pace=1.0`、`chunk_seconds=0.1`、`tail_silence_seconds=2.0`。不要将样本直连计入真实麦克风验收。 |

1. **分离变量。** 在隔离环境里分别跑轻量冷启动、轻量预热、完整冷启动、完整预热。每组建议至少 3 次，记录请求模式、实际模式、就绪耗时、首字时间、最终文字、录音长度、降级原因、纪要状态。不要为制造冷启动去中断用户的会议。
2. **测量采集链。** 分别记下有效录音时长、设备和浏览器收到的采样数、已发送帧数、服务端确认范围、回放 WAV 时长。暂停另计。用编号语音验证头、中、尾，涵盖弱声、正常发言、设备切换和断线。实际听不到有效输入时，如实标注本次验证边界。
3. **复现后再修。** 对每个已定位问题先准备能暴露问题的测试，验证修复前后差异。不要通过跳过质量保护、强制任务成功、掩盖缺口或删除现有功能使检查变绿。

### 第二步　优先处置影响录音、文字和保存的问题

前端目录为 `code/web_mvp/frontend_v2/src`，后端目录为 `code/web_mvp/backend/meeting_copilot_web_mvp`。以下行号对应交接时的工作区。**实测**指已观察到的现象，**待复现**指源代码中存在相关路径，尚未在本轮以故障注入确认。

| 依据与优先级 | 发现和定位入口 | 验收要点 |
|---|---|---|
| 实测 · 先处理 | 弱声或长期无字仍显示正常。前端 `features/live-meeting/LiveMeetingWorkbench.tsx:180`、`meetingSessionState.ts:80–84`、`TranscriptPane.tsx:698`。 | 录音中可见设备、输入强弱、已保存时长和最近一次识别状态。安静时允许开始。无信号、准备中、识别停滞各有可执行提示。 |
| 实测 · 先处理 | 识别就绪前缓冲溢出。后端 `asr_stream.py:154–155,4023–4035` 的准备超时 60 秒，按本次 100 毫秒一块计算，240 块仅覆盖约 24 秒。 | 模拟 35 秒才就绪，核对开头到结尾。评估从已保存音频补读取代单纯延长等待。避免重复转写或静默遗漏。 |
| 实测 · 先处理 | 无文字仍显示整理进度，输入不合格时重试无效。前端 `features/review/ReviewWorkspace.tsx:276,1215–1220`，后端 `app.py:18513`、`post_meeting_failures.py`。 | 区分无有效发言、需补识别、模型临时失败和正常排队。提示一次有效操作。原稿和音频可用，补齐输入后能重新整理。 |
| 待复现 · 数据安全 | 前端 `features/live-meeting/useBrowserMicrophone.ts:329,735–762,790` 的断线缓冲仅在内存，结束时存在跳过尾帧发送或等不到回执却进入已封存状态的路径。 | 模拟断线后继续说话再结束、断线超过缓冲再刷新。以服务端回执核实，能恢复则续传，无法恢复则准确提示缺失区间。 |
| 待复现 · 数据安全 | 笔记 700 毫秒自动保存间隔内跳原文、编辑资料时创建项目、双标签冲突后继续输入。前端 `features/notes/NotesCenter.tsx:140–165,306,345`、`features/knowledge-library/KnowledgeLibrary.tsx:133,193,235`、`features/review/useReviewDocumentDraft.ts:180`。 | 立即跳转、保存错误及 409 冲突均保留草稿，不静默覆盖另一版本。 |
| 待复现 · 内容一致 | 人工改稿后，重生成纪要仍可能取识别稿。查后端 `app.py:10745–10748,10845`、`review_export.py:64` 和前端 `features/review/ReviewWorkspace.tsx:1653`。 | 把「周四」改为「周五」，捕获实际送入模型的内容，再比对纪要、待办、导出。生成中再次改稿也要防止旧结果覆盖。 |
| 待复现 · 跨模块 | 建会、导入回包丢失后可能重复创建。问答成功后章节或笔记读取失败可能提示重问。删除网页配置后环境配置仍在，界面可能误报。查前端 `features/live-meeting/LiveMeetingWorkbench.tsx:406–465`、`api/client.ts:754`、`features/live-meeting/AiWorkspace.tsx:177,277–287`、`features/settings/ProviderSettingsControl.tsx:572–581`。 | 丢一次回包只留一场。局部刷新失败不重复计费。设置页与后台实际配置及刷新后保持一致。 |

### 第三步　体验和交付检查

- 开会弹窗突出设备、声音反馈、录音告知、开始。专业选项按需展开。会中让转写占主要区域，空白 AI 面板可收起。会后优先展示可用内容，将重复报错合并。核对 1366 × 768、125% 缩放及窄屏下主按钮可达、无横向遮挡。
- 分开验证无密钥、本地精修开关、大模型校对开关、Pi 默认关闭与手动开启、模型缺失、限流和超时。走通“会中提问 → 存笔记 → 返回原文 → 项目资料复用 → 新会议引用”和“结束 → 编辑 → 刷新 → 重新生成 → 导出”。导入文件也走一遍。
- 本机新版启动器和说明尚未完整进入远端提交。交接时 `git show HEAD:tools/web_quality.py` 中没有工作区文档使用的 `--profile` 和 `--prepare-models` 参数。检查 `tools/web_quality.py` 和 `tools/workbench_server.py` 的实例复用、同库多端口、实际模型目录与运行模式。客户交付前从明确版本在干净 Windows 环境复验。
- 建议最终在两台机器、两种输入设备上做短会和 60 分钟长会，目标为扣除暂停后时长偏差不超过 1%，关键句可回放且文字可核对。无法取得的设备和未跑的场景单列为未验证。

### 可选的首批定向回归

从代码根目录运行。下列命令供接手时使用，本次文档交接未执行测试。前后端单元测试不能替代真实浏览器和设备验证。

```powershell
npm --prefix code/web_mvp/frontend_v2 run test -- useBrowserMicrophone.test.tsx meetingSessionState.test.ts ReviewWorkspace.recovery.test.tsx
& '.\code\web_mvp\backend\.venv\Scripts\python.exe' -B -m pytest -q -p no:cacheprovider code/web_mvp/backend/tests/test_asr_stream.py code/web_mvp/backend/tests/test_asr_stream_resource_fallback.py code/web_mvp/backend/tests/test_post_meeting_recovery.py
```

## 5. 交回用户时需要说明

逐项列明复现条件、证据、判断、实际修改和回归结果。明确哪些来自真实麦克风、哪些来自样本回放或模拟服务。报告修改文件、运行地址、测试会议、未验证内容和剩余风险。最终分别判断本机试用、源码交付和正式发布是否具备条件。用户将依据网页效果决定是否进入 EXE 阶段。
