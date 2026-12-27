# 言迹 Talktrace｜统一总规划：代码防劣化重构 + 语音轻量化 + 网页版交付（2026-12-23 总纲）

> **文档定位**：本文件记录「2026-12-23 统一重构与轻量化总纲」。截至 **2026-12-27**，本文规划的 **Step 0、Step 1A/1B/1C、Step 2A、Step 2B、Step 2C 已全部验收 `PASS`**。  
> **最新后续路线图（M1 本地封版 → M2 v1.0 无 Pi 轻量瘦包 → M3 v1.1 SQLite FTS5 轻量资料库真闭环 → M4 v1.5 可选助手重塑）** 已正式升级并固化至：[roadmap-v1-to-v1.5-and-staged-prompts-20261227.md](./roadmap-v1-to-v1.5-and-staged-prompts-20261227.md)，后续所有阶段执行与验收均以该文档为准。  
> **分工模式**：由本机其他 AI 严格按阶段逐个执行；**验收方（我）只做架构把关与逐阶段独立复测（PASS / REJECT）**。  
> **唯一仓库目录**：`E:\project\study\codex\meeting-copilot\source`（分支：`feat/pi-realtime-coach-agent-loop`）

---

## 一、现状盘点（已做什么 vs 尚未落地）

| 模块 | 当前状态 | 说明 |
|---|---|---|
| **前端 V4 视觉与交互重设计** | **已完成并实机截屏验收** | 已完成 `src/styles/*.css` 模块化样式、Apple Desktop 风格、全部弹窗/下拉框/资料库/笔记/会中/复盘修复，`1,054/1,054` 前端测试全绿。**后续后端改造严禁破坏前端样式。** |
| **后端万行巨石重构（12-17 原计划 Phase 1）** | **尚未执行** | `app.py` 20,240 行、`v2_persistence.py` 13,784 行、`asr_stream.py` 5,338 行、`tools/` 碎片脚本仍未拆解。 |
| **语音轻量化与按需释放（12-23 新发现）** | **尚未执行** | 日常启动仍会全量哈希 2.96 GB 模型 + 临时 `import torch` + 常驻 4.2 GB FunASR CPU 进程，拖慢其他软件。 |
| **网页版 4 大后端 P0 缺陷修复（12-17 Phase 2）** | **尚未执行** | 在线/离线彻底解耦、结束回执诚实、0 字状态与无效重试拦截、人工终稿版本一致性。 |
| **路线 2 瘦包 + 在线下载（12-17 Phase 3）** | **等待网页版确认后再启动** | 若轻量 `sherpa-onnx`（~134–226 MB）达标，瘦包在线下载体积将从 3 GB 降至 ~150–230 MB。 |

---

## 二、为什么必须合并顺序：“先立门禁 + 盲测 → 再拆巨石 → 再做轻量化与修 Bug”

如果直接在当前 `app.py`（2 万行）和 `asr_stream.py`（5 千行）里硬塞“按需启动 + 会后释放 + `sherpa-onnx` 双引擎切换”，必然导致：
1. 巨石文件突破 25,000 行，AI 改一处坏三处，再次把语音转文字改坏；
2. 重复写多套路径解析与进程管理逻辑，制造新一轮垃圾代码。

因此强制执行以下 **4 步合并总路线（一步一验收，上一步不 PASS 绝不发下一步）**：

| 阶段 | 核心目标 | 改业务代码？ | 工期预估 | 为什么必须排在这一步 |
|---|---|---|---|---|
| **Step 0：基线门禁 + 轻量引擎盲测** | ① 盘点未提交改动；② 写出**免外放 WAV 直注回归门禁** `tools/asr_regression_gate.py`；③ 隔离环境跑 `sherpa-onnx`（X-ASR 960/480ms + Streaming Paraformer INT8）对比现有 FunASR 盲测 | **零生产代码改动** | 0.5~1 天 | 先给当前能跑的系统上保险锁，并用真实数据决定轻量引擎选型 |
| **Step 1：先拆万行巨石（严格等价重构）** | 用绞杀者模式拆解 `asr_stream.py` → `asr/`、`app.py` → `routers/+services/`、`v2_persistence.py` → `repositories/`，收敛唯一路径模块 `runtime_paths.py` | **只拆结构，0 语义变更** | 2~3 天 | 先腾出干净、短小、边界清晰的模块化地基，消灭万行垃圾堆 |
| **Step 2：轻量化底座 + 4 大 P0 修复** | 在 Step 1 拆出的干净模块中落地：① 0 模型常驻启动 + 准备会议按需加载 + 会后自动释放（Step 2A PASS）；② `sherpa-onnx` 独立子进程 + 与 FunASR 互斥切换（Step 2A PASS）；③ 网页版 4 大 P0 数据一致性修复 + AI 换服务商残留修复（Step 2B PASS） | 业务改造（全部落在新模块） | 已验收 PASS | 新功能全部写在清晰小模块里，代码越改越干净，一次解决卡顿+轻量化+Bug |
| **Step 2C：全站动态展开态与跨页样式深度巡检修复** | 专治静态截屏漏掉的隐藏/展开态 UI 缺陷：① 会中「询问 AI」过期提示竖排面条；②「AI 设置 → ▼ 诊断与用量」展开错位与压边；③「笔记」与「资料库」顶部/列框架不对齐及切换卡片/页签整页跳动；④ 全站所有折叠项/弹窗/报错条/多页签展开态逐一截屏排查修复 | 仅前端交互与样式（不动后端/ASR） | 0.5 天 | 确保网页版每个角落（含折叠/报错/切换态）都稳重对齐，再去打包路线 2 |
| **Step 3：路线 2 瘦包 + 在线下载** | **等 Step 2C 验收 PASS 且用户亲自确认网页版满意后启动**：统一 `runtime_config.json` + 原子化在线下载轻量模型 + 瘦包构建 | 交付与打包 | 2 天 | 轻量引擎已达标，用户只需下载 ~134 MB，零 PyTorch |

---

## 三、严防“再写一堆垃圾代码”的 7 条架构铁律（验收方一票否决）

执行 AI 在所有阶段必须遵守以下硬规则，**违反任一条直接 `REJECT` 打回重写**：

1. **文件与函数体量红线**：
   - 所有**新建 Python 模块 <= 500 行**（核心协调器上限 600 行），单函数 **<= 60 行**，职责单一。
   - **严禁**再向 `app.py`、`v2_persistence.py`、`asr_stream.py`、`styles.css` 追加大段新逻辑；Step 1 后这几个巨石文件只允许“瘦身”或保留薄转发入口，行数必须严格下降。
2. **一件事只有一套真相源（防重复造轮子）**：
   - 路径解析只允许一套 `runtime_paths.py`；
   - 引擎清单与能力声明只允许一套 `asr/engine_registry.py`（严禁用通配符 `*.onnx` 猜模型）；
   - 严禁再新建重复的 `tools/*installer*` / `tools/*launcher*` 脚本。
3. **强制兼容重导出，禁止推倒重写**：
   - 重构采用 Strangler Fig（绞杀者模式）：拆分后原模块保留向后兼容导出，已有接口 URL、HTTP 状态码、JSON Schema、SQLite 表结构 100% 不破坏。
4. **纯本地免费 ASR + AI 双兼容底线**：
   - 100% 本地免费语音识别，绝不接入收费云 ASR；
   - 保留 DeepSeek 官方接口 + OpenAI Responses 中转兼容；
   - Pi 教练默认关闭且保留开启能力；严禁任何 API Key 进代码/日志/文档。
5. **严禁伪造测试与静默降级**：
   - 禁止删测试、跳断言、用 `FakeStreamRecognizer` 冒充真实识别；
   - 缺模型/加载失败必须明确中文报错，绝不静默切回重型 PyTorch 或 mock。
6. **无外放硬件限制下的标准测试协议（本机目前外放无声音）**：
   - **严禁**依赖“电脑外放 → 麦克风收音”的声学回环测试！
   - 全部回归与实测必须使用 **WAV / PCM 直注方式**：
     1. 后端流式识别回归：用本地 16kHz PCM16 WAV 按真实 100ms 节拍直注 WebSocket / `StreamRecognizer` 跑完全链路；
     2. 导入录音测试：直接调用导入接口上传 WAV/MP3；
     3. 如需测浏览器端麦克风采集链路：使用 Edge/Chromium 原生虚拟音频参数 `--use-fake-device-for-media-stream --use-file-for-fake-audio-capture=<wav>`（完全不依赖声卡外放！）；
     4. 凡涉及真实物理喇叭/麦克风声学场景的验收项，**必须如实标注“因本机无外放未测，待有声设备复核”**，严禁假装测过。
7. **每步最小闭环、可随时回滚**：
   - 严禁跨阶段夹带私货；严禁删除用户历史会议数据库、录音、模型、`.env`；严禁 `git reset --hard` / `git clean -fd` / 推送远程。

---

## 四、验收方（我）的逐阶段独立复测清单

每当执行 AI 交卷一个 Step，用户将对方报告和改动发回，我按以下硬门禁逐项复查并输出 `PASS / CONDITIONAL / REJECT`：

- **Step 0 放行门禁**：
  - [ ] `git diff` 证明 **0 生产代码被改动**，工作区盘点清晰无误删；
  - [ ] 我亲自在隔离端口（如 `8778`）独立复跑 `tools/asr_regression_gate.py` 连续 2 次均绿（不依赖外放）；
  - [ ] 盲测报告包含真实实测数据（RAM WorkingSet/Private Commit、加载耗时、首字延迟、CER、数字/金额/否定词/英文术语、0s~2s 补零尾字实测），给出明确推荐结论。
- **Step 1 放行门禁（防垃圾代码核心关）**：
  - [ ] `app.py`、`v2_persistence.py`、`asr_stream.py` 行数大幅下降且无新巨石文件（新模块 <= 500~600 行）；
  - [ ] 接口路由、JSON Schema、SQLite 表结构 0 破坏；
  - [ ] 后端核心 `pytest` 回归全绿 + 我亲自复跑 `tools/asr_regression_gate.py` 证明语音转文字 0 退化。
- **Step 2 放行门禁**：
  - [ ] 打开工作台查历史/写笔记时，语音模型进程数 = **0**，后端常驻内存 **< 150 MB**；
  - [ ] 轻量 `sherpa-onnx` 会中内存较 FunASR（4.2 GB）下降 **>= 70%**（目标 <= 1 GB），会后宽限期满进程彻底退出回收；
  - [ ] 切换引擎严格互斥（先杀旧再起新，绝不同时驻留两套权重），原有 FunASR 可一键切回；
  - [ ] 4 大 P0 缺陷均有自动化复现测试通过，且前端 `typecheck / lint / test / build` 全绿 + 真实浏览器截图无错位。
- **Step 3 放行门禁（用户验收网页版后再启动）**：
  - [ ] 瘦包不含 3 GB 模型且无 `artifacts/`/`tmp/`/`.env`；
  - [ ] 中文+空格路径空目录在线下载轻量模型 → SHA-256 校验 → **免重启立即可录会出字**。

---

## 五、分阶段发给本机其他 AI 的完整任务提示词

> **使用顺序**：先只复制发送 **Step 0 提示词** → 等它交卷给我验收 PASS → 再发 **Step 1** → 验收 PASS → 再发 **Step 2** → 用户真机验收网页版后再发 **Step 3**。
> 各阶段详细技术细则同时参考本目录中的 [asr-lightweight-architecture-and-execution-plan-20261223.md](file:///E:/project/study/codex/meeting-copilot/source/docs/asr-lightweight-architecture-and-execution-plan-20261223.md) 与 [delivery-architecture-and-governance-20261217.md](file:///E:/project/study/codex/meeting-copilot/source/docs/delivery-architecture-and-governance-20261217.md)。

### Step 0 提示词（现在就发这个）
见本轮回复中直接提供的可复制代码块（含完整约束、免外放 WAV 回归门禁 + 轻量引擎盲测要求）。

### Step 1 提示词（Step 0 验收 PASS 后发）
按本文“二、Step 1”与 `docs/ai-execution-prompts-and-qa-gate-20261217.md` 阶段 1 执行严格等价拆分：
- 先拆 `asr_stream.py` → `asr/`（`audio_recorder.py`、`readiness.py`、`vad_segmenter.py`、`ws_session.py`、`engine_registry.py` 占位）；
- 再拆 `app.py` → `routers/` + `services/`；
- 再拆 `v2_persistence.py` → `repositories/`；
- 新建唯一路径模块 `runtime_paths.py`；
- 新建模块单文件 <= 500 行、单函数 <= 60 行，每拆完一个大模块必须跑通 `pytest` + `tools/asr_regression_gate.py`。

### Step 2 提示词（Step 1 验收 PASS 后发）
在 Step 1 拆出的干净模块中落地：
1. `docs/asr-lightweight-architecture-and-execution-plan-20261223.md` 的 **Stage L1**（日常启动 0 模型进程、移除启动全量 3GB 哈希与临时 `import torch`、准备会议按需加载+首句缓存队列、默认 `llm_only`、会后自动释放语音进程）；
2. **Stage L2**（`sherpa_onnx_stream_worker.py` 独立子进程 + 按 L0 胜出模型接入 + 补零排空/幂等 ACK/防 mock 污染 + 两场会议间互斥切换 + 保留 FunASR 一键回退）；
3. `docs/ai-execution-prompts-and-qa-gate-20261217.md` 阶段 2 的 **4 大 P0 后端与数据一致性修复**。
- 所有测试采用免外放 WAV 直注与 Chromium 虚拟音频文件捕获，不得假装测过物理声学回环。

### Step 3 提示词（用户验收网页版后再发）
按 `docs/ai-execution-prompts-and-qa-gate-20261217.md` 阶段 3 + `docs/asr-lightweight-architecture-and-execution-plan-20261223.md` Stage L3 执行：统一 `runtime_config.json` + 原子在线下载轻量模型（~140–230 MB）+ 瘦包打包。
