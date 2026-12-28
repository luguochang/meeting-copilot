# 言迹 Talktrace｜v1.0 → v1.5 交付与产品演进总规划（2026-12-27 修订版）

> **文档定位**：承接 [unified-master-plan-and-ai-prompts-20261223.md](./unified-master-plan-and-ai-prompts-20261223.md) 已全部通过验收的 **Step 0 ～ Step 2C**，固化后续 **M1（本地底版封版）→ M2（v1.0 轻量纯净版打包）→ M3（v1.1 SQLite FTS5 轻量资料库真闭环）→ M4（v1.5 可选会中助手重塑）** 的完整产品决策、技术边界与逐阶段验收门禁。  
> **协作规则**：**架构师 + 验收方（我）只负责规划、写提示词与逐阶段独立复测（PASS / REJECT）；本机其他执行 AI 每次只拿一个子阶段提示词执行，上一步不 PASS 绝不下发下一步。**  
> **唯一仓库目录**：以 `git rev-parse --show-toplevel` 输出的仓库根目录为准（分支：`feat/pi-realtime-coach-agent-loop`）

---

## 一、已验收通过的黄金地基（截至 2026-12-27）

| 已完成阶段 | 验收结论 | 核心实测证据 |
|---|---|---|
| **Step 0**：免外放 WAV 门禁 + 轻量 ASR 盲测 | **PASS** | 产出 `tools/asr_regression_gate.py`；实测 `sherpa-onnx` X-ASR 960ms INT8 内存较 FunASR 降 85.2%，加载快 6.5×，中文 CER 0.35% 优于 FunASR 1.39% |
| **Step 1A / 1B / 1C**：三巨石等价拆分 | **PASS** | `asr_stream.py` 5,338→347 行、`v2_persistence.py` 14,340→328 行、`app.py` 20,240→538 行；221/221 路由 100% 等价；0 处超限新文件/长函数 |
| **Step 2A**：0 模型惰性启动 + 双引擎切换 | **PASS** | 闲置启动 1.8–2.3s、0 语音子进程、后端 91 MiB；会中 `sherpa_xasr_960` 289 MiB WS / 626 MiB PC、96/96 字准确；会后自动释放；保留 FunASR 一键回退 |
| **Step 2B + 服务商兼容修复**：数据一致性与 AI 兼容 | **PASS** | 4 大 P0 缺陷全部补齐自动化复现；修复换源残留模型名与本地代理 502 误报；DeepSeek `deepseek-flash` 非思考模式实测 ~0.5s 跑通；后端 **4,204 passed / 0 failed** |
| **Step 2C**：全站动态展开态与跨页对齐深度巡检 | **PASS** | 修复 Ask AI 过期提示竖排、AI 设置诊断与用量错位、笔记/资料库跨页跳动；291 张多视口截屏 0 溢出 0px 漂移；前端 **90 文件 / 1,108 测试全绿** |

---

## 二、已确认的 3 项核心产品与交付决策

1. **先打本地黄金底版，再做 v1.0 可用瘦包**：
   - 先把已验收的 A 类核心代码精准提交为本地里程碑 commit + tag `v1.0-web-base`（不推远端、不混入旧 Tauri/Windows 安装器草稿和临时产物），建立零风险回退点；
   - 优先交付 **v1.0 轻量纯净版** 投入真实会议使用，再迭代资料库闭环，避免战线拉太长迟迟不可用。
2. **v1.0 瘦包不包含 Pi 实时教练运行时（Node 22+ 桥接）**：
   - 旧版 Pi 实时主动建议目前未达可用标准，强行打进 v1.0 只会增加 Node 22+ 运行时体积、端口/子进程故障点并拉低信任感；
   - v1.0 瘦包保持 **纯 Python 后端 + 静态前端 + `sherpa-onnx`（~134 MB 在线按需下载）**，前端默认隐藏 Pi 实时教练入口（源码与实验开关保留兼容）；
   - 会中手动「询问 AI（含“我刚错过了什么”+ 原文时间依据）」、文字校对、纪要/复盘/待办全部走纯 Python 直连 DeepSeek/OpenAI，**0 依赖 Pi/Node**。
3. **资料库坚持“单人轻量本地 SQLite FTS5 + 结构化摘要”，绝不上重型向量库**：
   - 后端 Python 已内置 **SQLite 3.50.4 FTS5**，且 `knowledge_repository.py` 已具备中文 1/2-gram FTS5 倒排索引与术语别名扩展；
   - 当前“没串联、没闭环”的真正根因不是缺向量库，而是：
     1. 缺**文档/会议轻量摘要兜底**（概括性问题字面未命中关键词时 FTS5 返回空）；
     2. 复盘归档存在 **5 步操作迷宫**（`ReviewProjectActions.tsx` 藏在折叠条、必须先手动编辑成终稿、入库后再去资料库确认、文案还误导性地写着“让 Pi 核对项目变化”）；
     3. 缺少**首页项目标签、项目关联会议反查、会前项目遗留简报、会中/纪要显式资料引用提示**。

---

## 三、后续阶段全景路线图（M1 → M4，共 6 个可执行子阶段）

> **强制铁律（沿用全部 7 条架构红线）**：新建后端模块 <= 500 行（核心协调器 <= 600 行）、单函数 <= 60 行；禁止膨胀 `app.py` / `v2_persistence.py` / `asr_stream.py` / 旧 `src/styles.css`；严禁泄露任何 API Key；本机无外放环境统一采用 WAV 直注与 Chromium 虚拟音频测试；严禁 `git push` / `git reset --hard` / `git clean -fd` / 删除用户历史数据或 `.env`。

### 里程碑 M1：锁定黄金底版（先保底，再打包）

#### Step 3A：精准本地底版提交（`v1.0-web-base`）
- **目标**：只将 Step 0 ～ Step 2C 已验收通过的 **A 类资产**提交为一个干净的本地 Git commit，并打上轻量 tag `v1.0-web-base`。
- **精准范围（白名单）**：
  - `code/web_mvp/`（后端模块化拆分与测试、前端 V4 重构与测试，排除 `node_modules/`、`dist/` 若被 ignore、`.venv/`）
  - `code/asr_runtime/`（`sherpa_onnx_stream_worker.py`、`funasr_ordered_stream_worker.py`、`requirements-xasr-cpu.lock` 及对应单测）
  - `tools/asr_regression_gate.py`、`tools/web_quality.py`、`tools/workbench_server.py`
  - `tests/test_web_asr_launch.py`
  - 本次规划与验收文档：`docs/unified-master-plan-and-ai-prompts-20261223.md`、`docs/asr-lightweight-architecture-and-execution-plan-20261223.md`、`docs/workspace-inventory-20261223.md`、`docs/delivery-architecture-and-governance-20261217.md`、`docs/ai-execution-prompts-and-qa-gate-20261217.md`、`docs/ux-audit-and-redesign-spec-20261217.md`、`docs/knowledge-linkage-audit-20261217.md`、`docs/roadmap-v1-to-v1.5-and-staged-prompts-20261227.md`、`docs/ui-design-*.html`
- **严格排除（黑名单）**：
  - `code/desktop_tauri/`、`tools/windows_*.py`、`tools/package_tauri_runtime_app.py`、`tests/test_windows_*.py`（历史 B 类旧草稿，原样保留在工作区不动）；
  - `artifacts/`、`tmp/`、`output/`、`data/`、`.env`、任何日志/数据库/模型文件。
- **验收门禁**：
  1. `git show --stat v1.0-web-base` 100% 落在白名单内；
  2. 提交内容扫描 0 密钥（无 `sk-`）、0 临时产物、0 历史 DB；
  3. 仅本地提交，未执行 `git push`；未删除或改动任何 B 类文件及 `.env`/用户数据。

---

### 里程碑 M2：v1.0 轻量纯净版交付（不含 Pi / Node）

#### Step 3B：在线模型目录、原子下载、自定义目录与 v1.0 精简入口
- **目标**：把本地模型从“手工拷贝”变成“界面可控、路径可改、在线原子下载、免重启热激活”，并在 v1.0 默认模式隐藏未成熟的 Pi 实时教练入口。
- **核心交付**：
  1. **唯一配置真相源 `runtime_config.json`**：扩展 `runtime_paths.py`，支持通过 `runtime_config.json` 持久化自定义 `data_dir` 与 `models_dir`（严格支持中文与空格路径；解析优先级：环境变量 > `runtime_config.json` > 默认目录）。
  2. **后端模型管理模块（全新小模块，<= 500 行/文件）**：
     - `services/model_catalog.py`：声明轻量模型清单（默认 `xasr_960` ~134 MB，明确版本号、文件列表、SHA-256、主/备下载地址，禁止通配符猜文件）；
     - `services/model_manager.py`：原子下载到 `.part` 临时目录 → SHA-256 校验 → 解压校验必要权重 → 原子切换目录 → 通知引擎注册表热刷新；支持下载进度查询、取消、失败自动清理残留 `.part`、已有离线目录一键识别导入；
     - `routers/models.py`：暴露 `/v2/models/catalog`、`/v2/models/config`（读/写存储目录）、`/v2/models/download`（启动/查询进度/取消）、`/v2/models/activate`。
  3. **前端「离线能力」页升级**：
     - 展示轻量模型下载状态、已用空间、存储路径设置与修改提示；
     - 支持一键下载（实时进度条 + 速度/百分比 + 取消按钮 + 明确中文错误与重试）、下载完成自动就绪，**免重启直接可录会**；
     - 支持“切换默认引擎”（默认 `sherpa_xasr_960`，高级折叠区保留既有 `funasr_pytorch` 本地回退）。
  4. **v1.0 默认隐藏 Pi 实时教练**：
     - 默认构建/运行态（未显式开启 `MEETING_COPILOT_SHOW_EXPERIMENTAL_PI=1` 时），前端设置与诊断面板不展示“尚未测试 Pi 工具调用 / 开启 Pi 实时教练”等半成品提示，保持界面纯粹；后端及代码保留原兼容开关。
- **验收门禁**：
  1. AST 体量红线 0 违规；旧 `src/styles.css` 0 改动；
  2. **中文+空格空目录端到端实测**：使用全新隔离目录（如 `artifacts/tmp/step3b/言迹 测试目录/models`）启动服务 → 界面显示未下载 → 通过本地临时 HTTP 静态镜像触发 `/v2/models/download` → 校验 SHA-256 → **不重启服务**直接 WAV 直注录会并正确出字；
  3. 断网/校验失败/取消下载均能自动清理 `.part` 且给出清晰中文报错；
  4. 后端单测 + 前端 `typecheck / lint / test / build` 全绿 + 真实浏览器截屏核验。

#### Step 3C：v1.0 轻量瘦包构建器与洁净目录冒烟验收
- **目标**：产出真正轻量、拿去就能跑的 Windows 网页版 v1.0 瘦包 ZIP，并在完全隔离的洁净目录跑通“解压 → 启动 → 下载模型 → 开会 → 纪要导出”全流程。
- **核心交付**：
  1. `tools/build_web_thin_bundle.py`（<= 500 行，只做网页瘦包，不碰旧 Tauri 安装器）：
     - 打包内容：后端核心代码 + 前端 `dist/` 静态产物 + 轻量化 `sherpa-onnx` 运行依赖清单/最小运行时 + 一键启动脚本（`start-talktrace.bat` / `stop-talktrace.bat`，自动拉起健康检查并打开浏览器）+ `README-v1.0.txt`；
     - **强制排除清单**：零 PyTorch / FunASR / ModelScope 权重、零 Node.js / `code/agent_runtime/pi_coach_bridge`、零 `artifacts/` / `tmp/` / `output/` / `.env` / 历史 DB / 测试音频；
     - 输出产物清单 `manifest.json`（含文件体积分布、排除项校验报告、SHA-256）。
  2. 洁净目录端到端冒烟验证脚本（落 `artifacts/tmp/step3c/`）。
- **验收门禁**：
  1. 瘦包扫描：0 PyTorch/FunASR 权重、0 Pi/Node 桥接、0 `.env`/密钥/用户数据，总体积达轻量目标；
  2. 解压到全新含中文与空格路径目录启动：冷启动 < 3 秒、闲置内存 < 150 MB、0 语音子进程；
  3. 在线下载 `xasr_960` 后，用测试 WAV 跑通完整会议（转写 → 校对/纪要 → 导出 MD/DOCX），并验证 `stop` 后无残留僵尸进程。

> **里程碑节点**：Step 3C 验收 `PASS` 后，**言迹 Talktrace v1.0 轻量网页版正式交付可用**，可直接投入日常真实开会！

---

### 里程碑 M3：v1.1 资料库轻量真闭环（SQLite FTS5 + 结构化摘要，零向量库）

#### Step 4A：后端轻量摘要、混合召回与“一步归档”API
- **目标**：在不引入任何向量数据库或本地 Embedding 模型的前提下，把已有 SQLite FTS5 资料库升级为“搜得到、答得准、归档一步到位、项目与会议双向可查”的后端闭环。
- **核心交付（全部落新小模块，严禁膨胀旧文件）**：
  1. **SQLite 轻量摘要扩展（平滑增量迁移，0 丢历史数据）**：
     - 为资料文档版本/已归档会议增加轻量摘要字段（`summary_text`、`key_terms_json`、`summary_source`：`llm` / `extractive`）；
     - 新增 `services/knowledge_summary.py`：资料确认入库或会议归档时，若已配置 AI（如 `deepseek-flash`）则异步生成 <= 200 字结构化摘要 + 关键实体词；若未配置 AI 或调用失败，则用纯本地规则提取首段+标题要点兜底，**绝不阻塞入库**。
  2. **混合轻量召回升级（`knowledge_context.py` / `services/knowledge_retrieval.py`）**：
     - 保留现有 SQLite FTS5 BM25 精准片段召回（专治人名/代号/数字/术语）；
     - 新增 **摘要兜底通道**：当提问偏概括（如“这个项目目前进度/上次决定了什么”）导致 FTS5 精准片段为空或不足时，自动补入所选项目的最新已确认决策/未完成待办 + Top-N 资料轻量摘要（严格受字符预算控制），并附带可验证来源元数据（文档标题/版本号/会议标题）。
  3. **打通 3 条断层 API（`routers/knowledge_closure.py` + `services/knowledge_closure.py`）**：
     - `GET /v2/knowledge/projects/{project_id}/meetings`：按项目反查全部关联历史会议（含日期、状态、纪要状态、未完待办数）；
     - 会议列表摘要补充轻量 `project_id` / `project_name` 字段；
     - `POST /v2/meetings/{meeting_id}/archive-to-project`：**一步归档闭环接口**（在用户显式点击确认后，一次性完成：绑定/复用项目 → 若当前还是 AI 初稿则经用户确认晋升为已保存终稿并记版本 → 写入项目资料库并标记当前版本可用 → 可选异步生成摘要与提取待办候选），彻底消灭 5 步迷宫且 100% 保留人工确认与版本溯源安全底线；
     - `GET /v2/knowledge/projects/{project_id}/briefing`：返回「上次会议结论 + 未闭环待办 + 核心资料摘要」轻量会前简报（纯 SQLite 查询，毫秒级返回，0 LLM 调用）。
- **验收门禁**：
  1. 零新增向量库/嵌入模型依赖；对真实旧 SQLite 副本执行迁移 100% 兼容不丢任何记录；
  2. 自动化测试覆盖：① 专有名词精准 FTS5 命中；② 概括性问题摘要兜底命中；③ 一步归档后立刻在项目关联会议和下次会前简报可见；④ 来源修改后仍正确触发 `needs_review`；
  3. AST 红线 0 违规 + 后端全量回归全绿。

#### Step 4B：会议 ↔ 笔记 ↔ 资料库可见串联 UI 与前端边界修复
- **目标**：把 Step 4A 的轻量闭环做成普通用户“一眼懂、顺手用、看得见效果”的桌面工具体验。
- **核心交付**：
  1. **复盘页一步沉淀入口**：
     - 将归档入口从隐蔽折叠区提升为复盘页顶部清晰操作条「归档到项目」；
     - 弹窗一步展示：目标项目选择 + 归档内容预览（会议纪要/决策/待办）+ 确认按钮，同时将误导文案“让 Pi 核对项目变化”更名为清晰的「AI 提取项目决策与待办」；
     - 归档成功后给出明确反馈与“查看该项目”直达链接。
  2. **项目 ↔ 会议双向穿梭**：
     - 首页「会议记录」每行增加轻量项目徽标（可按项目筛选）；
     - 资料库页以“项目”为第一主轴，扁平化二级导航（消灭两层嵌套 Tab 迷宫），新增「关联会议」视图、资料卡片摘要预览、以及集中的「待复核提醒（`needs_review`）」横幅。
  3. **会前带入 + 会中可见引用**：
     - 新建会议选择项目后，预检框与会中侧栏自动展示轻量「上次遗留待办 & 项目背景」简报卡片；
     - 会中「询问 AI」和会后「会议纪要」实际引用了项目资料或历史会议时，在回答下方显式渲染清晰来源标签（如 `参考资料：XXX 方案 v2` / `上次会议：12/20 评审会`），点击可查看引用片段。
  4. **补齐既有前端数据安全小缺陷**：
     - 修复 `KnowledgeLibrary.tsx` 新建项目绕过未保存草稿保护的问题；
     - 修复 `NotesCenter.tsx` 700ms 防抖窗口内切页可能丢字的问题（切页/卸载前主动 flush）。
- **验收门禁**：
  1. 完整端到端走通 2 场连续会议闭环（第 1 场一步归档到项目 → 第 2 场选该项目自动看到上次遗留 → 询问 AI 显式展示资料来源标签）；
  2. 4 视口（1600 / 1366 / 390 / 360）覆盖静态态 + 展开态截屏，0 溢出、0 错位、0px 跨页跳动；
  3. 前端 `tsc -b / eslint --max-warnings 0 / vitest / vite build` 全绿，旧 `src/styles.css` 0 改动。

---

### 里程碑 M4：v1.5 会中实时助手重塑（按需启动，不在 v1.0/v1.1 强绑）

#### Step 5（预留规划，待 v1.0 + v1.1 真实使用反馈后再拍板）
- **立项前提**：先用 v1.0 + v1.1 跑完 5~10 场真实会议，确认“会中主动提示”到底在哪些具体时刻真正省事，再决定是否启动。
- **架构方向**：彻底摆脱重型 Node 22+ Pi 桥接，改用 **纯 Python + 当前配置轻量 LLM + SQLite FTS5 资料库**，仅聚焦 2 个克制、高信噪比场景：
  1. **查资料速递**：当实时转写出现项目关键词/疑问句时，先纯本地毫秒级查 FTS5 资料库，只在命中高相关段落时在右栏弹出 1 张精简资料卡（零废话、几乎零 Token）；
  2. **待办/承诺速记**：检测到明确“我来跟进 / 周五前发你”等承诺时，弹出可一键确认的轻量待办草稿。
- 默认仍保持独立开关可控，绝不拖慢转写主链路。

---

## 四、当前执行指针（一步一走）

| 顺序 | 当前待执行阶段 | 状态 |
|---|---|---|
| 1 | **Step 3A**：精准提交 A 类已验收代码为本地黄金底版 `v1.0-web-base` | **已验收 PASS** |
| 2 | **Step 3B**：`runtime_config.json` + `/v2/models/*` 在线原子下载与热激活 + 默认隐藏 Pi 入口 | **已验收 PASS** |
| 3 | **Step 3C**：v1.0 纯净瘦包构建与洁净目录冒烟验收 | **已验收 PASS** |
| 4 | **Step 4A**：后端 SQLite FTS5 轻量摘要 + 混合召回 + 一步归档与双向反查 API | **已验收 PASS** |
| 5 | **Step 4B**：会议 ↔ 笔记 ↔ 资料库可见串联 UI + 前端边界修复 | **已验收 PASS** |
| 6 | **v1.1.0 公开上线冲刺（Stage P1 → P4）**：去旧 8G/FunASR 展示 + 新手引导 + 模型本地导入 + 最终瘦包 + 官网与 README 焕新 + GitHub 发版 | **已立项，详见 [public-launch-plan-v1.1.0-20261228.md](./public-launch-plan-v1.1.0-20261228.md)** |
| 7 | **Step 5**：v1.5 极简纯 Python 会中助手（可选） | 待公开上线后按真实反馈决定 |
