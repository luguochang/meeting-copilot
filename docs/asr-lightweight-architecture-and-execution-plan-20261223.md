# 言迹 Talktrace｜语音转写轻量化架构评估、实施计划与 AI 执行验收指南

**日期**：2026-12-23  
**定位**：由架构与验收方（QA Gatekeeper）结合**本机源码/环境实测**与**全网 2025–2026 轻量本地中文/中英 ASR 技术调研**独立编制，用于指导执行 AI 分阶段落地轻量化改造，并作为严格验收把关标准。  
**适用项目根目录**：`E:\project\study\codex\meeting-copilot\source`（分支基线：`feat/pi-realtime-coach-agent-loop`）

---

## 0. 战略判断（先给结论）

1. **不要放弃言迹项目**：项目真正具备长期价值和壁垒的是完整本地会议闭环（录音证据链、原文↔笔记↔纪要↔项目资料库↔Wiki 溯源、隐私本地化、DeepSeek/OpenAI 双兼容、Apple 桌面级前端体验）。当前“一启动就卡死其他软件、安装包巨大”的病根 **90% 集中在 ASR 语音底座过重且启动生命周期耦合过死**，是可替换底座问题，不是产品失败。
2. **核心改造目标（两条硬指标）**：
   - **日常零负担**：打开工作台、查历史、写笔记、管资料库时，**语音模型常驻进程数 = 0**，后端内存 **< 120 MB**，绝不拖慢 IDE、浏览器或会议软件。
   - **会中轻量化 + 可切换回退**：在保住中文技术会议原话、关键事实（数字/金额/否定词/英文术语）和 L2 校对终稿质量的前提下，通过 **`sherpa-onnx` 统一轻量底座**将实时引擎从 **~4.2 GB 内存 / 2.96 GB PyTorch 模型** 压缩到 **~300–600 MB 内存 / ~134–230 MB INT8 模型**，同时保留原有 FunASR PyTorch 引擎作为互斥可切换回退选项，**绝不把原功能改坏**。
3. **附带交付红利**：一旦 `sherpa-onnx` 验证达标成为默认引擎，后续路线 2（Windows 瘦包 + 在线下载模型）将从“下载 3 GB 模型 + 2 GB PyTorch”降维为“下载 ~140–230 MB 模型 + ~40 MB `sherpa-onnx`”，交付复杂度直接下降 80%。

---

## 1. 本机现状实测核查（纠正盲区）

对照 [言迹_中文会议转写架构评审交接_2026-12-22 (1).md](file:///E:/project/study/codex/meeting/docs/言迹_中文会议转写架构评审交接_2026-12-22%20(1).md) 与本机实测核对结果如下：

| 核查项 | 本机实测事实 | 影响与结论 |
|---|---|---|
| 已安装推理栈 | `code/asr_runtime/.venv-funasr` 为 `torch 2.12.1+cpu`（`cuda_avail: False`）；`onnxruntime=False`、`funasr_onnx=False`、`sherpa_onnx=False`；无 `.venv-sherpa` | **RTX 4060 Ti 8GB 显卡完全未启用**，全部 FP32 推理压在 CPU 和系统内存上；当前无法仅靠改环境变量秒切 ONNX/Sherpa |
| 磁盘模型实测 (`data/local_runtime/web-models/`) | `online` 847.9 MB + `offline` 951.9 MB + **`punc` 1,131.6 MB（仅标点就占 1.13 GB！）** + `camplus` 27.6 MB + `vad` 1.7 MB = **2.96 GB** | 两遍全开时两个 PyTorch CPU 进程合计占用 **~9.3 GB 提交内存**，极易触发系统内存压力并拖慢其他桌面软件 |
| 启动路径 (`tools/web_quality.py`) | 默认 `--profile full`：先对 2.96 GB 模型做全量 SHA-256 哈希读盘，再起临时 Python `import funasr, torch, torchaudio, soundfile`，强制写入 `MEETING_COPILOT_FUNASR_ENGINE=pytorch` 与 `REFINER_POLICY=prewarm` | 即使只想看历史记录，启动瞬间就会产生高磁盘 IO、CPU 与内存尖峰 |
| 服务预热 (`app.py:17761-17868`) | FastAPI `startup` 钩子无条件调用 `asr_stream.prewarm_funasr_resident_manager()` | 网页未开会也常驻 3–4.2 GB 在线模型进程，且关掉浏览器标签页不会释放 |
| 现有抽象层 (`asr_stream.py:591-654`) | 已有 `StreamRecognizer` 协议（`recognize_chunk / finalize / abort`）与 `get_recognizer()`，但路由优先写死 FunASR 且下游边界/就绪状态多处特判 FunASR | **无需推翻重写**，只需把引擎选择、能力声明与进程生命周期解耦为显式插槽 |

---

## 2. 全网轻量中文/中英本地 ASR 生态评估（2025–2026）

除用户此前调研的清语（TaroVoice）、X-ASR、antirez/qwen-asr 之外，经全网检索评估 2025–2026 主流本地免费开源方案，得出完整选型矩阵：

### 2.1 为什么统一收口到 `sherpa-onnx`（k2-fsa）底座？
- **极轻运行时**：Windows x64 官方 `pip install sherpa-onnx`（CPU 版核心 wheel + `onnxruntime` 合计仅 **~30–50 MB**，零 PyTorch、零 Node 语音服务、零 C/C++ 本地编译，仅需标准 VC++ 运行库）。
- **单底座覆盖全栈**：同一个 `sherpa-onnx` Python 独立子进程即可统一承载 **实时流式 ASR + 可选离线复听 ASR + Silero VAD (~2 MB) + INT8 标点 + 热词偏置**，极大降低长期维护和打包成本。
- **支持按需升级 GPU（未来可选）**：后续如需释放 4060 Ti 性能，同底座可平滑切换 `onnxruntime-directml` 或 `sherpa-onnx+cuda`，不改业务协议。

### 2.2 候选模型全维度对比矩阵

| 层级 | 模型方案 | 架构与语言 | INT8 体积 | 标点与规范化 | 热词支持 | 定位与推荐度 |
|---|---|---|---|---|---|---|
| **流式主候选 A** | **`sherpa-onnx` X-ASR (`960ms` / `480ms`)** (`2026-06-05` 官方 INT8) | Zipformer2 Transducer (~160M)，中英混说 | **~134 MB** | **模型原生内置标点与英文大小写**（直接省掉 1.13 GB `punc`！） | 支持（`modified_beam_search` + Aho-Corasick 热词文件，需测 CPU 开销） | **首选第一候选**：体积极小、原生标点、中英混说强，960ms 稳健、480ms 低延迟 |
| **流式主候选 B** *(原文档遗漏)* | **`sherpa-onnx-streaming-paraformer-bilingual-zh-en` (INT8)** | Paraformer 流式双语（`encoder.int8.onnx` 158MB + `decoder.int8.onnx` 68MB） | **~226 MB** | 无内置标点（需配合轻量 L2 校对或 INT8 `ct-transformer`） | 较弱（依赖 L2 术语表纠错） | **首选第二候选 / 同源替代**：同源阿里 Paraformer 体系，**完全替代依赖老旧的 `funasr_onnx`** |
| **离线复听候选 1** *(原文档未纳入)* | **`sherpa-onnx-sense-voice` (INT8)** | SAN-M 非自回归，中/英/粤/日/韩 | **~200–300 MB** | 支持 **ITN（数字/金额/日期规范化）** 与标点 | 弱 | **会后轻复听候选**：极快、支持 ITN，适合补数字与短段复听 |
| **离线复听候选 2** *(原文档未纳入)* | **`sherpa-onnx-funasr-nano-int8` (`2025-12-30`)** | SenseVoice 编码器 + Qwen3-0.6B 解码器 | **~1.0–1.2 GB** | 原生标点、强远场抗噪、26+ 中文口音/方言 | **原生 Prompt 注入热词**（`热词列表：[...]`） | **复杂会议室/重口音/高噪场景会后精听最强候选**（释放实时进程后再按需加载） |
| **离线复听候选 3** | **`sherpa-onnx-qwen3-asr-0.6B-int8`** | Qwen3-ASR 0.6B ONNX 导出 | 运行峰值 ~2.1–2.8 GB RAM | 原生标点与多语种 | 原生 Prompt 注入热词 | 若要测 Qwen3-ASR，**优先测此 ONNX 版**，避免踩 `antirez/qwen-asr` Windows 编译坑 |
| **兼容保留** | **现有 FunASR PyTorch (`paraformer-zh-streaming`)** | PyTorch CPU FP32 | 848 MB（全套 2.96 GB） | 需外挂 1.13 GB `punc` | 离线 SeACo 支持热词 | **仅作兼容回退引擎**，不再在打开工作台时默认预热 |

### 2.3 明确否决 / 暂不采纳的路线（避免浪费工期）

1. **跳过 `funasr_onnx`（原文档 P1）**：`sherpa-onnx` 官方已提供 `streaming-paraformer-bilingual-zh-en` INT8（~226 MB）与 `X-ASR` INT8（~134 MB），继续折腾维护不活跃且 Windows 依赖容易冲突的 `funasr_onnx` 纯属重复造轮子。
2. **不把 `antirez/qwen-asr` C 源码接入会中实时流**：缺少原生 Windows 构建保障，且其 stdout 流式输出缺少言迹必需的段 ID、草稿覆盖、边界 ACK 与末段排空协议；后续若评估 Qwen3-ASR 复听价值，直接复用 `sherpa-onnx-qwen3-asr-0.6B-int8`。
3. **不在正式版常驻清语（TaroVoice）Node.js 服务**：言迹后端是 Python FastAPI，额外常驻 Node 语音服务会增加端口冲突、进程泄漏与打包负担；统一由 Python 独立子进程直接调用 `sherpa-onnx`。
4. **暂不引入 `FireRedASR-Large` 做默认引擎**：虽中英技术词强，但体积与资源开销偏大，不符合当前轻量化第一优先级。

---

## 3. 分阶段实施路线图（防改坏、可独立回滚）

> **铁律**：每完成一个 Stage，必须提交完整实测证据并经**验收方（QA Gatekeeper）审查通过**后，才允许进入下一 Stage。禁止跨阶段大改。

```
Stage L0（0.5 天，零业务代码改动）
  └─ 独立隔离环境跑本机真实中文会议 WAV 盲测：
     对比 FunASR 现网基线 vs X-ASR 960ms/480ms (greedy & hotwords) vs Streaming Paraformer INT8
     → 用实测内存、CPU、CER、关键事实、尾字数据拍板默认轻量模型！
          │
          ▼（验收通过后进入）
Stage L1（1~2 天，先治本：消除“一启动就卡其他软件”）
  └─ 拆解启动自检与模型加载：
     1) 日常打开工作台 0 语音模型进程（<120MB RAM），移除全量 SHA-256 与临时 import torch
     2) 准备会议时异步按需加载 + 有界音频缓存队列（保住第一句话不丢）
     3) 默认 llm_only（关闭 5GB 离线精修 + 1.13GB 标点），会议结束保存后自动释放语音进程
          │
          ▼（验收通过后进入）
Stage L2（2~3 天，轻量化核心：统一引擎插槽 + sherpa-onnx 互斥切换）
  └─ 不动前端录音/WebSocket/SQLite/L2/Pi 协议：
     1) 新增统一引擎清单与能力声明（EngineRegistry，禁止通配符猜 .onnx）
     2) 新增独立子进程 sherpa_onnx_stream_worker.py（支持 X-ASR 与 Streaming Paraformer INT8）
     3) 严格实现：草稿覆盖、flush_utterance 补尾排空、幂等边界 ACK、尾字保护、防 mock 污染
     4) 设置页/能力页支持两场会议间互斥切换引擎（先停旧进程再起新进程），保留 FunASR 一键回退
          │
          ▼（验收通过后进入）
Stage L3（按需，视 L0/L2 实测结果决定）
  └─ 若单遍轻量 + DeepSeek L2 在高噪/口音/数字上仍有明确短板：
     1) 接入会后按需选段复听（先释放实时进程，再按需加载 SenseVoice INT8 或 Fun-ASR-Nano INT8）
     2) 对接路线 2 瘦包 + 原子化在线模型下载器（~140–230 MB 模型包 + SHA-256 校验）
```

---

## 4. 给执行 AI 的分阶段提示词（直接复制下发）

### 全局约束（每次下发提示词时必须附带在最前面）

```markdown
【全局红线 — 必须严格遵守】
1. 唯一操作目录：E:\project\study\codex\meeting-copilot\source（严禁触碰其他同名目录）。
2. 严禁删除用户历史会议数据库、录音文件、已下载模型目录、.env 配置；严禁 git reset / git checkout -- / git clean / git push。
3. 严禁引入任何收费云 ASR；必须保持 100% 本地免费语音识别；必须保留 DeepSeek 官方接口 + OpenAI 中转站兼容；Pi 教练默认关闭且保留开关。
4. 严禁修改前端已定型的 V4 视觉样式架构（src/styles/*.css），除非本阶段明确要求新增引擎选择/状态控件。
5. 严禁使用伪造/模拟识别文本（FakeStreamRecognizer）冒充真实会议正文；模型缺失或失败必须显式提示并允许降级为仅录音模式。
6. Windows PowerShell 下运行 npm 使用 npm.cmd；后端 Python 为 code\web_mvp\backend\.venv\Scripts\python.exe。
7. 每次交付必须附带真实命令输出、进程内存/耗时实测数据与自动化测试结果；未测项必须如实写“未测”。
```

---

### Stage L0 执行提示词：独立盲测与数据选型（不改任何业务代码）

```markdown
【任务：Stage L0 — 独立隔离环境轻量 ASR 盲测对照】
（附带上述全局红线）

一、任务目标
在完全不修改言迹业务代码的前提下，于独立虚拟环境中对比以下本地免费流式引擎在本机（Windows, 32GB RAM）上的真实资源占用与中文技术会议转写质量，输出客观选型报告，为 Stage L2 决定默认轻量模型。

二、允许新建/操作范围
- 仅允许在项目外临时目录或 `artifacts/tmp/asr_lightweight_bakeoff/` 下建立独立虚拟环境（如 `.venv-sherpa-bench`）、存放下载的测试模型、评测脚本与 JSON/Markdown 报告。
- **严禁修改 `code/`、`tools/`、`configs/` 下的任何现有文件**。

三、必须完成的实测步骤
1. 准备隔离环境：`python -m venv .venv-sherpa-bench`，安装 `sherpa-onnx`（CPU 版）、`numpy`、`psutil`，记录安装包总大小与依赖列表。
2. 下载官方 `k2-fsa/sherpa-onnx` INT8 模型包（记录真实下载体积、解压体积与 SHA-256）：
   - 候选 1：`sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05`
   - 候选 2：`sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05`
   - 候选 3：`sherpa-onnx-streaming-paraformer-bilingual-zh-en`（使用其中的 `encoder.int8.onnx` + `decoder.int8.onnx` + `tokens.txt`）
3. 选取 3~5 份本机已有获准中文/中英技术会议 WAV 样本（16kHz 单声道 PCM16），其中至少包含：
   - 标准中文技术讨论（含英文缩写/接口名/数字/金额/责任人）
   - 含明确否定句或短句（如“先别发”“十五万”“不行”）且**无长尾静音直接结束**的边界音频
   - 较长连续口语片段（>= 60 秒）
4. 对每个候选模型按 100ms 真实节拍送音，记录：
   - 导入耗时、模型加载耗时、首条非空草稿延迟、整段解码 RTF
   - 进程内存：WorkingSet MB、Private Commit MB（空载导入后 / 加载后 / 解码峰值）
   - 对比 `X-ASR` 的 `greedy_search` vs `modified_beam_search`（带 `configs/asr_hotwords.json` 中的技术术语热词）：记录热词命中率提升与额外 CPU/延迟代价
   - **尾字保护测试**：分别测试末尾补零 `0s / 0.8s / 1.5s / 2.0s` 时最后 3~5 个字是否被截断
   - 与当前 FunASR PyTorch 基线稿（原始稿 + 同一 L2 校对提示词/配置后的终稿）进行逐句人工+CER 对照（明确列出关键事实：数字、金额、否定词、英文术语的纠对/改错/漏字明细）

四、交付物
输出完整实测报告至 `artifacts/tmp/asr_lightweight_bakeoff/bakeoff-report-20261223.md`，明确给出：
1) 各项量化指标对比表（含当前 FunASR 实测基线）；
2) 推荐的 Stage L2 默认流式引擎（X-ASR 960ms / 480ms / Streaming Paraformer INT8）及是否开启 `modified_beam_search` 热词；
3) 是否存在需要会后复听兜底的明确短板（以及具体失败例句）。
```

---

### Stage L1 执行提示词：按需加载 + 会后释放 + 消除启动卡顿

```markdown
【任务：Stage L1 — 启动轻量化、按需加载与会后自动释放语音进程】
（附带上述全局红线）

一、任务目标
彻底解决“每次启动言迹就拖慢其他桌面程序、看历史也常驻 4GB+ 内存、结束会议不释放内存”的问题，同时保持现有 FunASR 语音识别精度与全部会议功能零退化。

二、核心改动要求
1. **启动路径去重（`tools/web_quality.py` & `tools/workbench_server.py`）**：
   - 将 2.96 GB 全量模型 SHA-256 哈希检查和临时 `import funasr, torch, torchaudio, soundfile` 移出日常 `start` 路径，仅在显式执行 `doctor`、`models` 或 `--verify-models` 时运行。
   - 日常启动使用轻量元数据检查（存在性 + 可信校验缓存，文件 mtime/size 变化时触发重新校验，禁止只用文件存在替代完整性判断）。
   - 未启用 Pi 教练时，不预热 Pi Node 桥接进程。
2. **工作台 0 语音模型常驻启动（`code/web_mvp/backend/meeting_copilot_web_mvp/app.py` & `asr_stream.py`）**：
   - 取消后端 `startup` 阶段的无条件 `prewarm_funasr_resident_manager()`（保留环境变量显式开启预热的能力供兼容测试，但默认值改为按需加载 `lazy`）。
   - 日常启动后，`/health` 正常、首页/历史/笔记/资料库全部秒开，且系统内**不存在任何语音模型子进程**。
3. **准备会议按需加载 + 首句防丢保护**：
   - 用户进入“准备开始会议”弹窗或发起会议准备时，异步启动并加载选定语音引擎，状态接口明确区分：`idle_unloaded / preparing / ready / failed`。
   - 明确前端/后端保护策略：若允许在就绪前提前点录音，必须将带采样位置的 PCM 音频写入有界内存/临时缓冲队列，引擎就绪后按序追赶且不丢第一句话；若队列超限或加载失败，明确提示“录音中，转写待补”并保留完整录音供补转（严禁静默丢开头）。
4. **默认单遍 + L2 校对 & 会后自动释放**：
   - 默认会议配置改为 `llm_only`（不启动 5 GB 离线二遍与 1.13 GB 本地标点进程），保留手动开启 `local_and_llm` 的能力。
   - 会议结束且最后一段正文与录音落盘完成后，经过可配置的短时宽限期（默认 60 秒，测试可配 1~5 秒，且当前无其他活跃会话或准备任务）**自动终止并回收言迹启动的语音子进程**，确认系统内存回落。
   - 提供手动“立即释放语音模型”内部钩子/接口及状态展示。

三、必补自动化测试与实测证据
- 新增/更新 pytest 用例覆盖：
  1) 日常启动不触发 `prewarm_funasr_resident_manager` 且无模型子进程；
  2) 准备会议异步拉起并在首段音频到来时正确衔接不丢开头；
  3) 会议结束保存完毕后，空闲宽限期满子进程被彻底回收（`process_running=False`）；
  4) 连续开第二场会议时正确重新拉起且不串话、不残留旧会话回执。
- 跑完现有后端 ASR 相关回归测试 + 前端 `typecheck / lint / test / build`，并提交启动前后、开会中、会后 90 秒的真实进程内存（WorkingSet & Private Commit）对比截图/日志。
```

---

### Stage L2 执行提示词：`sherpa-onnx` 轻量引擎插槽与互斥切换

```markdown
【任务：Stage L2 — 统一 ASR 引擎插槽 + sherpa-onnx 独立子进程 + 互斥切换】
（附带上述全局红线，且须在 Stage L0 与 Stage L1 验收通过后执行）

一、任务目标
在不破坏现有前端录音采集、分段器、WebSocket、SQLite 原文库、L2 校对与 Pi 教练的前提下，引入统一的 `sherpa-onnx` 独立子进程作为轻量实时识别引擎，并与原有 FunASR PyTorch 引擎形成**可配置、互斥、可一键回退**的双引擎架构。

二、架构与契约要求（严格遵守）
1. **统一引擎清单与配置（严禁通配符猜文件）**：
   - 新增显式引擎配置与能力声明（如 `asr_engine_registry.py`），明确声明每个引擎所需的完整文件列表、SHA-256、Python 解释器路径和能力标志（`supports_boundary_ack`、`supports_punctuation`、`supports_hotwords`、`supports_draft_replace`）。
   - 至少支持以下引擎标识：
     - `sherpa_xasr_960`（或 L0 选定的 `480`）：`OnlineRecognizer.from_transducer`，`model_type="zipformer2"`，关闭内部自动端点检测（由言迹分段器统一控段），按 L0 结论配置 `greedy_search` 或 `modified_beam_search` + 热词。
     - `sherpa_paraformer_int8`（如 L0 决定保留）：`OnlineRecognizer.from_paraformer`，显式指向 `encoder.int8.onnx` / `decoder.int8.onnx` / `tokens.txt`。
     - `funasr_pytorch`：原有引擎完整保留，行为不变。
   - 解除 `web_quality.py` 与 `asr_stream.py` 对 `pytorch/onnx` 的硬编码，优先读取用户/配置显式选定的引擎；禁止在 `sherpa-onnx` 进程中导入 `torch` 或 `funasr`。
2. **独立轻量工作进程（`code/asr_runtime/scripts/sherpa_onnx_stream_worker.py`）**：
   - 严格对齐现有常驻子进程协议（`ready` / `start_session` / `session_started` / `audio` / `flush_utterance` / `utterance_boundary_complete` / `end_session` / `abort_session`）。
   - **音频格式强校验**：清晰处理 16kHz 单声道小端 PCM16 → float32 归一化（避免与 float32 字节流混用失真）。
   - **草稿覆盖规则**：`get_result` 返回当前段累计假设，按同一 `segment_id` 覆盖更新，绝不重复拼接，绝不把未闭合草稿多次送给 Pi。
   - **边界排空与尾字保护**：收到 `flush_utterance(session_id, boundary_id)` 或 `end_session` 时，先消费全部已收真实音频，再送入 L0 验证通过的补零尾长（不计入录音时间轴）、调用 `input_finished()`、排空输出完整末稿、发出带 `session_id + boundary_id + segment_seq` 的回执，再为下一段新建独立 stream。重复请求必须幂等，不得重复入库。
   - **防 mock 污染**：同步更新 `asr_stream.py` 真实录音校验，确保 `sherpa_onnx` 标记为真实本地识别器，同时保留阻止 `FakeStreamRecognizer` 进入正式会议的保护。
3. **互斥切换与安全回退（后端 + 最小前端 UI）**：
   - 切换引擎仅在**两场会议之间**生效（开会中锁定本场引擎）。
   - 切换动作必须严格串行：等待当前活跃会话末段提交归零 → 终止并确认旧语音子进程退出 → 校验目标引擎文件与依赖完整 → 写入配置。**绝不同时加载两套权重**。
   - 若目标引擎模型缺失或启动失败，保留原可用配置并给出明确中文错误，绝不静默切回重型引擎或 mock。
   - 在“离线能力”页或“会议前检/转写设置”中清晰展示：当前选定引擎、实际运行引擎、模型版本、进程状态（未加载 / 就绪 / 已释放）与切换入口（沿用 V4 Apple Desktop 样式，不破坏现有布局）。

三、必过验收与回归
1. 后端 pytest：新增 `sherpa_onnx` worker 协议单元测试（草稿覆盖、短句“不行/十五万”、零尾静音停止、重复边界 ACK 幂等、切换引擎互斥杀旧进程、缺模型失败回退、确认进程 `sys.modules` 不含 `torch`）+ 原有 FunASR 全部回归测试通过。
2. 真实音频端到端回放验证：同一份中文会议 WAV 分别用 `sherpa_onnx` 和 `funasr_pytorch` 跑通完整录制 → 落库 → L2 校对 → 纪要/复盘链路，验证无丢段、无重复入库、无尾字截断。
3. 前端 `typecheck` / `lint` / `test` / `build` 全绿，且提供真实浏览器 1600×960 截图验证新增引擎切换 UI 无错位、无溢出。
```

---

### Stage L3 执行提示词（条件触发）：会后按需复听与瘦包在线下载衔接

```markdown
【任务：Stage L3 — 可选会后按需复听 & 路线 2 模型清单衔接（仅在 L2 验收通过后启动）】
（附带上述全局红线）

1. **条件触发**：仅当 L0/L2 实测显示单遍轻量 + L2 校对在特定场景（如远场噪声、重口音、复杂数字）仍有明显误识时，才实现“会后选段/整场按需复听”。
2. **互斥内存纪律**：复听任务开始前，必须确认实时流式语音进程已退出释放内存；按需加载 `sherpa-onnx` 离线模型（优先 `SenseVoice INT8` ~250MB 或 `Fun-ASR-Nano INT8` ~1.1GB），复听落盘后立即卸载释放进程。
3. **统一模型下载清单**：将选定的 `sherpa-onnx` INT8 模型包（含官方直链、镜像策略、SHA-256、解压后必需文件列表）接入 `runtime_config.json` 与原子化在线下载/校验器（临时目录下载 → 校验 SHA-256 → 原子替换），为后续 Windows 瘦包发行铺平道路。
```

---

## 5. 验收方（QA Gatekeeper）把关标准（硬门槛）

每一阶段执行 AI 提交结果后，我将按以下 **6 条红线** 逐项独立复验，**任何一条不通过即打回返工**：

| 序号 | 验收维度 | 硬性通过标准（Pass Gate） |
|---|---|---|
| **G1** | **日常零负担（Stage L1+）** | 启动言迹并打开首页/历史/笔记/资料库后，系统内语音模型进程数 = **0**，无 `import torch` 临时进程，无全量 3GB 读盘哈希；FastAPI 后端常驻内存 **< 150 MB** |
| **G2** | **内存显著下降与彻底释放（Stage L1/L2）** | 轻量引擎会中稳态 Private Commit 相比当前 FunASR（4.2 GB）下降 **>= 70%**（目标 **<= 1.0 GB**，理想 300–600 MB）；会议结束保存完成 + 宽限期满后，语音子进程彻底退出，内存回落至空闲基线 |
| **G3** | **对其他程序零明显卡顿** | 浏览历史及会中持续转写期间，同机运行固定前台任务（如前端构建或 IDE 索引）中位耗时增幅 **<= 5%**，不触发系统内存告警 |
| **G4** | **识别质量与边界零退化** | 实测中文技术会议样本经同一 L2 校对后：关键事实（数字/金额/日期/责任人/否定词）**无新增严重错误**；短句“不行/十五万/先别发”和零尾静音停止 **不丢尾字**；60 分钟等效长流 **无丢段、无重复入库、无积压崩溃** |
| **G5** | **引擎切换与回退零风险** | 切换引擎严格互斥（绝不同时存在两个模型进程）；缺模型/依赖异常时保留原配置并明确中文报错，**绝不静默回落 mock 或强行拉起 PyTorch**；原有 FunASR 引擎随时可切回正常工作 |
| **G6** | **全量回归与真机视觉** | 后端 ASR + 持久化核心 pytest 回归全绿；前端 `typecheck / lint / test / build` 零错误零警告；新增 UI 经真实浏览器截图确认无横向溢出、无样式冲突 |
