# 言迹 Talktrace v1.1.0｜公开上线全景规划与缺口清单（2026-12-28）

> **文档定位**：承接已全部通过验收的 **M1（底版封版）→ M2（v1.0 轻量瘦包）→ M3（v1.1 SQLite FTS5 轻量资料库真闭环）**，针对「**面向外部真实用户公开上线（GitHub 开源仓库 + GitHub Releases 便携下载 + 官方主页 `talktrace.codexai.club` + 完整操作指引）**」梳理全部遗漏项，并拆分为 **4 个严格顺序、逐步验收的上线冲刺阶段（Stage P1 → P4）**。  
> **协作规则**：架构师 + 验收方（我）只做规划、把关与逐阶段独立复测（`PASS / REJECT`）；执行 AI 每次只领取一个子阶段提示词，上一步不 `PASS` 绝不下发下一步。  
> **唯一仓库目录**：以 `git rev-parse --show-toplevel` 输出的仓库根目录为准

---

## 一、公开上线前盘点出的 10 大遗漏与风险清单

以下全部来自对当前代码、瘦包清单、`README.md`、`website/`、`NOTICE` 与 `.github/workflows/ci.yml` 的实地审计：

| 序号 | 遗漏 / 风险点 | 当前现状（为什么现在上线会劝退外部用户） | 上线前明确处置方案 | 归属阶段 |
|---|---|---|---|---|
| **1** | **旧 8G 内存 / FunASR / 离线精修文案与入口仍残留在页面** | `MeetingPreflightDialog.tsx` 仍展示「可用提交内存 / 物理内存 / 离线精修保守启动余量 / 本地精修+大模型校对」；`LocalCapabilities.tsx` 与 `RealtimeEngineRow.tsx` 在源码态仍显示 `FunASR · 兼容模式`、`2.9 GiB 完整能力包`、`0.83 GiB`。 | **默认产品界面彻底移除旧 8G/FunASR/离线精修选项与吓人内存门槛**，只呈现极简的「本地轻量语音识别（X-ASR 960ms，按需加载）+ 可选 AI 校对与整理」。后端兼容代码不暴力删除（保护既有几百条单测），统一收口到隐藏开关 `MEETING_COPILOT_ENABLE_LEGACY_FUNASR=1`（默认 `0`）。 | **Stage P1** |
| **2** | **瘦包首页「导入录音」诚实闭环** | 瘦包内不含 FunASR，但首页顶部仍显示「导入录音」按钮，用户点进去传 MP3/WAV 会报离线组件缺失；且瘦包里已打包 `imageio-ffmpeg`（83.58 MB）。 | **优先方案（推荐）**：用瘦包里已有的 `ffmpeg` 解码 WAV/MP3/M4A 为 16kHz PCM，直接复用已安装的 `sherpa-onnx` X-ASR 960ms 本地离线转写，让 74 MB 瘦包 **0 增重即可真正支持「导入录音」**！（若实现复杂度超预算，则兜底方案 B：在 `thin` 模式自动隐藏「导入录音」按钮，绝不留死按钮）。 | **Stage P1** |
| **3** | **国内用户在线下载 128 MB 模型直连 GitHub 慢/超时** | `services/model_catalog.py` 目前只配了 `github.com` / `api.github.com` 两个官方链接，国内普通用户极易卡死或下载失败。 | ① 离线能力页新增 **「从本地文件导入模型包（.tar.bz2 / .zip）」**（同样走安全防穿越解压 + 4/4 SHA-256 严格校验，用户可从你提供的国内网盘/站内镜像手动下载后一键导入）；② 离线能力页允许填入可选「镜像下载地址」或通过配置预置你的国内加速镜像（优先主站镜像 → 自动回退 GitHub Releases）。 | **Stage P1** |
| **4** | **首次打开缺少「新手引导 + 站内操作指引」** | 外部用户首次双击 `启动言迹.bat` 打开网页，不知先下模型、先配 Key 还是直接开会；不懂浏览器麦克风权限与录线上会议声音的注意事项；侧栏无帮助入口。 | ① 首页新增可关闭/自动收起的 **「3 步快速上手」实时进度卡**（① 下载 128 MB 语音模型 → ② 可选配置 DeepSeek/OpenAI Key → ③ 开始首场会议并体验一键归档），每步读取真实状态自动打勾；② 侧栏左下角新增极简 **「使用指引」** 弹窗/抽屉（涵盖：首次准备、本地采音/线上会议收音建议、DeepSeek 推荐配置与费用透明说明、资料库 3 步闭环、数据备份与迁移、导出脱敏诊断包与 GitHub Issues 反馈入口）。 | **Stage P1** |
| **5** | **v1.1 便携瘦包尚未包含 Step 4A/4B 新能力与新清理** | 现有 `talktrace-web-v1.0-win-x64.zip` 打于 Step 3C，尚未包含 v1.1 资料库闭环和 Stage P1 体验打磨。 | 重建正式 **`talktrace-web-v1.1.0-win-x64.zip`** + **`.sha256`** + **`manifest.json`**，在全新中文+空格洁净目录完成全链路冒烟（含新手引导、本地模型包导入、实时转写、导入录音、一步归档、会前简报、询问 AI 引用与停服清理）。 | **Stage P2** |
| **6** | **第三方许可与合规（`NOTICE` / `THIRD_PARTY_NOTICES.md`）过期** | `NOTICE` 仍只写旧 FunASR/ModelScope 且标注“未批准公开分发”；瘦包内新引入 `CPython 3.13`、`sherpa-onnx`、`numpy`、`imageio-ffmpeg` 及在线下载的 `X-ASR 960ms` 均未在 `NOTICE` 中声明。 | 核对并更新根目录 `NOTICE`、`website/THIRD_PARTY_NOTICES.md` 与 `使用说明.txt`：清晰区分「随 ZIP 分发组件（CPython PSF-2.0 / FastAPI MIT / sherpa-onnx Apache-2.0 / numpy BSD-3 / imageio-ffmpeg 许可证核查）」与「用户按需在线下载模型（X-ASR 960ms INT8）」，以及 Windows SmartScreen 未签名提醒说明。 | **Stage P2** |
| **7** | **GitHub `README.md` 与官网产品截图严重过期** | `README.md` 还在主推 Pi 教练 + 32 GB 内存 + 2.9 GB FunASR + Node 22 + `feat/pi-realtime-coach-agent-loop` 分支；`website/public/product/` 截图仍停在 `2026-08-03 v0.1.0`。 | 从 Stage P2 验收通过的最终 v1.1.0 真实运行实例中，用干净公开演示数据统一采集 **5 张高质量苹果风桌面截图**（首页+项目筛选、会中实时转写+询问 AI 引用、复盘一步归档、资料库项目空间+关联会议、离线能力一键下载），同步给 `README.md` 与官网 `website/public/product/`。 | **Stage P2 + P3** |
| **8** | **官方主页 `website/` 仍停在 `v0.1.0` 旧版内容与旧 `.exe` 下载链接** | `website/public/releases/latest.json` 指向 `v0.1.0` 未签名 `.exe`；`site.ts` / `HomePage.tsx` / `DocsPage.tsx` / `changelog.ts` 都在讲旧 0.1.0 预览版，完全没展示 v1.1.0 的极致轻量、74 MB 便携包、X-ASR 960ms 与 SQLite FTS5 资料库闭环。 | 全面升级 `website/` 文案、产品截图、文档页（含国内下载/本地导入模型指引、AI 配置与隐私边界、SmartScreen 校验说明）、更新日志与 `public/releases/latest.json`（指向 `v1.1.0` GitHub Release ZIP + `.sha256`），跑通 `npm run check` 并做桌面/移动双端实机截屏验收。 | **Stage P3** |
| **9** | **GitHub Actions CI（Linux + Python 3.12）兼容性未验证** | `.github/workflows/ci.yml` 在 `push` 到 `main` 时会跑 4 个 Job：`frontend`、`backend`（Ubuntu + **Python 3.12** + `uv lock --check` + `ruff check` + 全量 `pytest`）、`website`、`desktop`（`cargo check`）。 | 在合并/推送前本地模拟核验 `uv lock --check`、`ruff check meeting_copilot_web_mvp`、跨平台路径/编码兼容性、`website` `npm run check`，确认无 Windows 专属硬编码导致 Linux CI 变红。 | **Stage P3** |
| **10** | **Git 分支割裂 + 工作区 137 个旧 B 类草稿 + 推送前防泄密** | `main` 停在旧提交 `4aac628`；当前工作区混有 `code/desktop_tauri/`、`tools/windows_*` 等未提交旧草稿；公网推送绝不能泄露 `.env`、个人会议库、任何 `sk-` 密钥或临时产物。 | 先精准提交 A 类全部 v1.1.0 资产并全量扫描 0 密钥/0 个人数据；整理干净合入 `main`（保护好本地旧草稿备份）；**经你最终核对批准后**再推送 `main` + tag `v1.1.0`、创建 GitHub Release 上传 ZIP + `.sha256`，最后部署官网并真网实测一次下载校验。 | **Stage P4** |

---

## 二、公开上线 4 阶段执行路线图（Stage P1 → P4）

> **沿用全部既有架构铁律**：新建后端 Python 文件 <= 500 行、单函数 <= 60 行；旧 8,916 行 `src/styles.css` 0 改动；不引入重型向量库/PyTorch/Node Pi 运行时；严禁泄露任何真实 API Key；未获最终确认绝不擅自 `git push`。

### Stage P1：产品去重、新手引导、国内模型兜底与导入录音闭环
- **核心目标**：让外部普通用户第一次打开就能“零困惑、不卡网、零吓人参数”顺利完成整场会议。
- **交付项**：
  1. **默认隐藏旧 8G 内存 / FunASR / 离线精修门槛**（前后端配合）：
     - 后端提供只读开关 `legacy_funasr_visible`（默认 `False`，仅当显式设置 `MEETING_COPILOT_ENABLE_LEGACY_FUNASR=1` 时为 `True`，保护全部既有 FunASR 单测 0 破坏）；
     - 前端默认态下，`MeetingPreflightDialog.tsx` 不再显示「本地精修+大模型校对 / 可提交内存 8 GiB / 离线精修保守启动余量」等旧门槛卡片；`LocalCapabilities.tsx` / `RealtimeEngineRow.tsx` 默认只呈现轻量 `X-ASR 960ms INT8`，不再暴露 FunASR 2.9 GiB 安装与引擎下拉切换。
  2. **离线能力页国内防卡网增强**：
     - 后端新增 `POST /v2/models/import-archive`（上传或校验本地 `.tar.bz2` / `.zip` 归档，复用 `model_archive.py` 严格防路径穿越 + 4/4 SHA-256 校验 + 原子替换）；支持在 `runtime_config.json` / 界面配置可选自定义加速镜像 URL；
     - 前端离线能力页在「在线下载」旁提供轻量的 **「导入本地模型包」** 按钮与可选镜像设置提示（下载失败时自动给出清晰指引：可换镜像或从网盘/官网下载模型包后本地导入）。
  3. **瘦包「导入录音」诚实闭环**（优先实现方案 A，真正打通）：
     - 利用已随瘦包分发的 `imageio-ffmpeg`（解任意 WAV/MP3/M4A 为 16kHz 单声道 PCM16）+ 已安装的 `sherpa-onnx` X-ASR 960ms 流式引擎分片批量识别，让**无需 FunASR 的轻量版也 100% 支持「导入录音」生成会议文字与复盘**；
     - 若模型尚未下载，点击「导入录音」时明确引导先在「离线能力」下载 128 MB 语音模型。
  4. **新手「3 步快速上手」卡片 + 侧栏「使用指引」弹窗**：
     - 首页新增可关闭/完成后自动折叠的「3 步快速上手」实时清单（① 下载 128 MB 语音模型 → ② 可选配置 AI Key → ③ 开始首场会议）；
     - 侧栏底部新增 **「使用指引」** 入口，打开极简清爽的帮助抽屉/弹窗（含：麦克风与线上会议收音技巧、DeepSeek `deepseek-flash` 低成本配置说明、资料库 3 步闭环、数据本地隐私与备份 `data/` 指南、导出脱敏诊断包与 GitHub Issues 反馈链接）。
- **验收门禁**：
  - AST 体量 0 违规、旧 `src/styles.css` 0 改动、全量前端门禁 + 后端相关测试全绿；
  - 无头 Edge 实测：默认态无任何 8G/FunASR/Pi 残留文案、3 步上手随真实状态打勾、本地上传 `xasr_960` 归档成功激活、瘦包同款 `sherpa-onnx` 路径实测导入 WAV/MP3 成功出字！

### Stage P2：v1.1.0 最终瘦包重建、合规更新、洁净目录验收与官方新截图
- **核心目标**：打出最终可公开分发的 `talktrace-web-v1.1.0-win-x64.zip` + `.sha256`，并从该同一版本采集官方高质量产品截图。
- **交付项**：
  1. 更新根目录 `NOTICE`、瘦包 `tools/thin_bundle/使用说明.txt`（补齐 `sherpa-onnx` / `X-ASR 960ms` / `CPython` / `numpy` / `imageio-ffmpeg` 许可说明，补齐 Windows SmartScreen 未签名提示与 SHA-256 核验、国内模型包本地导入方法）；
  2. 更新 `tools/build_web_thin_bundle.py` 版本号为 `v1.1.0`（可接受 `--version 1.1.0`），构建产出：
     - `artifacts/tmp/release-v1.1.0/dist/talktrace-web-v1.1.0-win-x64.zip`
     - `artifacts/tmp/release-v1.1.0/dist/talktrace-web-v1.1.0-win-x64.zip.sha256`
     - `artifacts/tmp/release-v1.1.0/dist/talktrace-web-v1.1.0-win-x64.manifest.json`
  3. 在全新中文+空格洁净目录跑通 v1.1.0 端到端全链路冒烟（冷启动、3 步上手、在线下载 & 本地导入模型包、实时 WAV 转写、导入 WAV/MP3 转写、一步归档到项目、会前简报、询问 AI 来源引用、停服 0 残留）；
  4. 用干净、专业、脱敏的公开演示场景（如“北辰 Orion-R20 发布评审”），在 `1600×900`（2x 或清晰 WebP/PNG）统一采集 **5 张官方产品截图**，落盘至 `docs/assets/release-v1.1.0/` 与 `website/public/product/`：
     - `01-home.webp`（首页会议记录 + 项目筛选 + 3 步引导/工作台全貌）
     - `02-live-citations.webp`（会中实时转写 + 右栏询问 AI 显式资料来源徽标展开）
     - `03-review-archive.webp`（会后复盘纪要 + 顶部「归档到项目」一步弹窗）
     - `04-library-closure.webp`（资料库扁平项目空间 + 资料摘要 + 关联会议）
     - `05-capabilities.webp`（离线能力一键下载 128 MB X-ASR 模型与自定义目录）
- **验收门禁**：
  - ZIP 全量禁入扫描 0 违规（0 PyTorch/FunASR/Pi/Node/权重/密钥/宿主机路径）；
  - `.sha256` 校验与 ZIP 一致；洁净目录全链路实测 PASS；5 张官方截图亲自逐张审看清晰美观。

### Stage P3：官方主页 `website/` 重塑 + `README.md` 焕新 + CI 绿灯体检
- **核心目标**：让 GitHub 首页与官网 `talktrace.codexai.club` 同步升级到 v1.1.0 真实产品力，图文一致、信息诚实、下载路径清晰。
- **交付项**：
  1. **重写根目录 `README.md`**（面向 v1.1.0 外部用户 + 开发者）：
     - 顶部聚焦核心价值与 **「Windows 74 MB 便携包 3 分钟上手」**（直接指向 GitHub Releases `v1.1.0`）；
     - 嵌入 Stage P2 采集的全新 5 张截图；
     - 清晰呈现真实机器要求（普通 8 GB 内存轻薄本即可流畅运行：闲置 < 100 MB、会中 ~600 MB、模型仅 128 MB、零 PyTorch / 零 Node）、数据本地隐私边界、DeepSeek `deepseek-flash` 推荐配置、国内模型导入方案、以及折叠的“开发者源码启动”指南；
     - 彻底移除过时的“32 GB 内存起点 / 2.9 GB FunASR / 主打 Pi 教练 / `feat/pi-realtime-coach-agent-loop` 分支提醒”。
  2. **升级官方主页 `website/`**：
     - 更新 `website/public/releases/latest.json` 为 `1.1.0`（`status: "public"`，指向 `https://github.com/luguochang/meeting-copilot/releases/download/v1.1.0/talktrace-web-v1.1.0-win-x64.zip` 及 `.sha256`，诚实注明便携压缩包、未签名 SmartScreen 提示、零 PyTorch 按需下载 128 MB 模型）；
     - 更新 `website/src/content/site.ts`、`HomePage.tsx`、`ProductPreview.tsx`、`ReleasePanel.tsx`、`DocsPage.tsx`、`changelog.ts`、`THIRD_PARTY_NOTICES.md`：
       - 产品预览区替换并展示 Stage P2 全新 v1.1.0 高清截图（多标签可切换查看：实时转写与引用 / 会后复盘与一步归档 / 项目资料库与简报 / 本地轻量模型）；
       - 文档页更新为 v1.1.0 真实使用手册（下载解压与 SHA-256 校验 → 启动言迹 → 在线下载或本地导入 128 MB 模型 → 配置 DeepSeek/OpenAI → 会议与资料库闭环 → 隐私与数据备份 → FAQ）；
       - 更新日志新增 `1.1.0` 正式版本条目。
     - 保持官网原有苹果/现代精致设计风格与响应速度，跑通 `cd website && npm run check`（lint + typecheck + build）全绿，并用无头 Edge 截取官网首页/文档页/更新日志页（`1440×900` 与 `390×844`）供验收方看图。
  3. **GitHub Actions CI 预体检**：
     - 本地核查 `uv lock --check`、`ruff check meeting_copilot_web_mvp`、Linux 兼容性（无漏掉的 `os.name == "nt"` 保护导致 Ubuntu 报错），记录结果至 `artifacts/tmp/stage-p3/`。
- **验收门禁**：
  - `website` `npm run check` 退出码 0，桌面/手机官网截屏 0 溢出 0 破图 0 死链；
  - `README.md` 与 `website` 所有版本号、文件名、内存/体积指标、许可说明 100% 相互一致；
  - 0 真实 API Key / 本地路径泄露。

### Stage P4：Git 清理封版、合并 `main`、推送 GitHub、发布 `v1.1.0` Release 与官网上线核验
- **核心目标**：安全、零失误地完成公开发布。
- **交付项（需经用户最终确认后再执行公网推送）**：
  1. 精准提交全部已验收的 A 类 v1.1.0 资产（含 `code/web_mvp`、`code/asr_runtime`、`tools/build_web_thin_bundle.py`、`tools/thin_bundle/`、`website/`、`README.md`、`NOTICE`、新截图与文档），**严禁混入 B 类旧草稿（`code/desktop_tauri/`、`tools/windows_*`）与 `artifacts/tmp/.env/用户数据`**；
  2. 全量扫描即将推送的 commit 历史与 tree，确认 **0 密钥、0 `.env`、0 个人录音/数据库**；
  3. 审慎将已验收成果合并/合入 `main` 分支，打正式发布标签 `v1.1.0`；
  4. **经你明确批准后**：
     - `git push origin main` 与 `git push origin v1.1.0`；
     - 在 GitHub Releases 创建 `v1.1.0` Release（附结构化中文 Release Notes + SHA-256 校验值），上传 `talktrace-web-v1.1.0-win-x64.zip` 与 `talktrace-web-v1.1.0-win-x64.zip.sha256`（以及可选同时挂载一份 `sherpa-onnx-x-asr-960ms-...tar.bz2` 或国内镜像说明）；
     - 验证 GitHub Actions CI 4 个 Job 全绿；
     - 将 `website/dist` 部署至 `talktrace.codexai.club`，从公网实测点击下载链接与 `.sha256` 校验，完成正式上线！

---

## 三、已拍板的 2 项关键方案（2026-12-28 确认落地）

1. **瘦包「导入录音」能力（已确认方案 A）**：
   - 复用瘦包已自带的 `imageio-ffmpeg`（解码 WAV/MP3/M4A/AAC/FLAC 等为 16kHz 单声道 PCM16）+ 已安装的 `sherpa-onnx` X-ASR 960ms INT8 引擎（新建精简模块 `services/sherpa_batch_transcribe.py`），**0 增重让 74 MB 瘦包原生支持「导入录音」完整转写与会后复盘**；导入完成后立即释放子进程内存，不受旧 8 GiB FunASR 内存门槛拦截。
2. **模型多源下载 + 本地导入 + 防半残污染（已确认双源 + 本地导入）**：
   - 统一使用同一份不可变官方归档 `sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2` 与同一套 4 文件 SHA-256 真相源（`SHERPA_XASR_FILES`）：
     - **主站加速源（默认优先）**：`https://talktrace.codexai.club/models/sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2`
     - **官方 GitHub 源（自动回退，且界面明确展示并允许用户手动切换/直接复制下载）**：`https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2`（及 Asset API 兜底）
     - **本地文件导入兜底**：离线能力页提供「导入本地模型包（.tar.bz2 / .zip）」，任何来源手动下载的合法模型包均可一键校验导入。
   - **严格防半残污染与跨源切换兼容**：每次下载使用独立的唯一任务临时文件（`<models_dir>/.downloads/<job_id>.part`，绝不向不同来源的半残 `.part` 续写）；任一源失败、超时或用户取消时立即关闭并彻底删除该 `.part` 与 staging 目录；无论之前在哪个源下到一半取消/失败，立即切换另一源或改用「本地导入模型包」都能 100% 干净成功。
