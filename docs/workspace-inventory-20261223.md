# Step 0 工作区与后端结构基线 · 2026-12-23

开工快照共有 **2,338 个唯一文件路径**。其中 51 项是已跟踪文件的未暂存状态，2,287 项未跟踪，暂存项为 0。51 项中只有 16 项的文件内容与 Git 索引不同。前端 V4 已在提交 `675ad41` 中，既有 Windows 安装器改动与网页交付分开评审。

## 盘点范围

| 核对项 | 结果 |
|---|---|
| 仓库 | 首次执行 `git rev-parse --show-toplevel` 得到 `E:/project/study/codex/meeting-copilot/source` |
| 分支 / HEAD | `feat/pi-realtime-coach-agent-loop` / `675ad415803853ff7eadfc0b3912abfdd70c694e`，2026-12-19 |
| 固定输入 | [all-before.txt](../artifacts/tmp/asr_lightweight_bakeoff/evidence/all-before.txt)，175,584 字节，SHA-256 `54a98ed22855a26e7d3f0107e894bc1e3b8b58a2ab2a943e9d60b74f4b80f17d` |
| 生成口径 | 上述输入来自 `git -c core.longpaths=true status --short --untracked-files=all -z`。按 NUL 分割，一项保留一个原路径和两字符 XY 状态，保留前导空格。忽略项本就不进入该状态命令 |
| 时间边界 | 输入文件写入时间 2026-12-23 06:07:11 UTC。本轮新建门禁 `tools/asr_regression_gate.py`、本盘点文档和隔离证据均不计入 2,338。12 月 23 日的总纲、轻量化方案已位于基线内 |
| 可追溯性 | [2,338 项逐条 TSV](../artifacts/tmp/asr_lightweight_bakeoff/inventory/paths.tsv) · [统计 JSON](../artifacts/tmp/asr_lightweight_bakeoff/inventory/summary.json)。TSV 含分类依据、原状态、已跟踪项的字节比较结果和两侧 CRLF 个数。未跟踪的会议库、音频、图片和配置仅按路径盘点 |

状态快照固定的是路径与 XY。字节比较、忽略规则和 AST 是此次对现有工作树与索引的只读复核。这份盘点可以复核文件归类和结构规模，不能单独证明所有未跟踪文件在两个时间点内容完全相同。

## A / B / C 分类

| 类别 | 已跟踪 M | 未跟踪 | 合计 | 分组依据与后续处理 |
|---|---:|---:|---:|---|
| A · 网页运行与其维护、验收依据 | 7 | 31 | **38** | 根 README 和规范、交接、历史验收文字共 36 项，网页教练验收夹具 2 项。历史结论保留日期，按需选择与当前版本相符的内容 |
| B · 单独验收的桌面交付与设计草稿 | 9 | 62 | **71** | 桌面运行、安装打包及验证共 47 项；19 份历史计划、1 份头脑风暴、4 份静态设计原型共 24 项。保留已有工作，网页源码交付时独立评审 |
| C · 运行产物、历史附件和生成文件状态 | 35 | 2,194 | **2,229** | 顶层 `tmp/` 有 1,997 项；历史截图、报告导出与测试输出 197 项；35 个已跟踪桌面生成文件没有内容差异。此分类用于识别发布范围，保留现有文件及证据 |
| **合计** | **51** | **2,287** | **2,338** | 每个路径恰好归入一类 |

**A 类的实际改动。** 七项已跟踪变更为 `README.md`、`docs/architecture-current-pi.md`、`docs/handoff-20261001.md`、`docs/installation.md`、`docs/pi-workbench-startup.md` 和两份 `tools/coach_*_fixture.py`。两份夹具各增加一行，在测试场景显式启用教练。`tools/web_quality.py`、`tools/workbench_server.py` 都已在 HEAD 且不在开工变更表中。当前总纲、治理、UX、联动审计与网页交接等参考文件按有效文档保留；A 类文档和测试工具不等于终端用户运行依赖。

**B 类的安装器数量。** `tools/windows_*.py` 在工作树共 18 份，其中 **15 份未跟踪**。另 3 份已经跟踪：`windows_bundled_runtime.py` 和 `windows_thin_runtime_bundle.py` 有内容修改，`windows_real_machine_verification.py` 未列入基线。与它们相关的 22 份新 Windows 测试及 1 份新桌面 Rust 存储文件也列 B。B 类中另外 9 个已跟踪项是桌面 README、3 个 Rust 源文件、2 个 Windows 测试、2 个 Windows runtime 脚本和 1 个 Tauri 打包脚本。12 月 17 日材料中的“18 个未提交安装脚本”不能作为今天的未跟踪数。

**V4 与设计稿。** `git ls-tree -r --name-only HEAD -- code/web_mvp/frontend_v2/src/styles` 可见 `tokens.css`、`shell-and-home.css`、`live-meeting.css`、`review-workspace.css`、`dialogs-and-capabilities.css` 与 `shell-and-home.test.ts`。12 月 19 日提交包含 55 个前端路径变更，开工清单没有 `frontend_v2/` 路径。未跟踪的四份 `docs/ui-design-*.html` 包括 V4 静态原型，仅作为设计资料单列；已提交的产品样式按现有基线继续保留。前端验收状态据 12 月 23 日总纲，本盘点没有重跑前端测试。

**C 类的实际暴露。** `tmp/` 内可见 Node 编译缓存 1,050 项，另有历史后端试验目录 625 项、隔离试验目录 149 项等。按文件名后缀，可见 `.db` 605 个、`.db-shm` 和 `.db-wal` 各 54 个、`.sqlite3` 48 个、`.wav` 3 个、`.pcm` 12 个。另 197 项由 `docs/assets/` 两批未跟踪截图（172 + 23）、`output/pdf/` 的 1 份导出和 Pi 桥接目录的 1 份测试输出组成。这些可作为本地验收记录；公开交付前应逐项筛选其用途与披露范围。已有 14 个 `docs/assets/` 文件受 Git 跟踪，截图不能按整个目录统一处置。

### 换行与真实内容

对冻结清单中每个已跟踪文件，将当前原始字节与 `git show :<path>` 的索引 blob 比较，并单独把 CRLF 折为 LF 后再比一次。结果是 **35 个字节完全相同、0 个仅换行不同、16 个有内容差异**。16 个中又有 12 个同时含相对索引的 CRLF 变化，另 4 个工作树文件没有 CRLF。独立执行 `git --no-optional-locks -c core.longpaths=true diff --numstat --no-ext-diff --no-textconv` 亦列出这 16 项。

35 个内容相同的路径全部为 Tauri 的 2 个生成 JSON Schema 和 33 个生成权限 TOML，索引和工作树均无 CRLF。此机 `core.autocrlf=true`，读 diff 时 Git 会提示下次可能写成 CRLF；该提示不能证明当前字节已变。保留状态快照中的原始 M 及生成契约原件。

## 忽略规则覆盖与遗漏

使用 `git --no-optional-locks -c core.longpaths=true check-ignore --no-index -v -n -z --stdin` 检查基线每个路径，并以另 19 个路径验证代表性规则。探针只传路径，不创建样例文件，不读取凭据或业务数据。[范围、命中规则及行号](../artifacts/tmp/asr_lightweight_bakeoff/inventory/ignore-probes.tsv)

- **已覆盖。** `artifacts/` 及本次证据目录、`.env`、`.env.local`、`configs/local/`、`data/local_runtime/`、本地 ASR 样本、`code/asr_runtime/models/`、虚拟环境、前端 `dist/` 与 `node_modules/` 均命中规则。`tmp/example.zip` 因全局 `*.zip` 命中。
- **实际遗漏。** 顶层 `tmp/` 没有统一忽略，1,997 个文件已出现在基线中。197 个未跟踪历史截图、导出或测试输出也可被 Git 选中。基线 2,338 项逐项以 `--no-index` 测试均未命中。Git 索引在顶层 `tmp/`、相关 `artifacts/` 和 `output/pdf/` 的核对范围内未列出已跟踪项。
- **路径探针所见。** `logs/example.log`、`fixtures/example.wav`、`.env.production` 没有规则命中，仅证明这些命名不受现有规则兜底。建议后续单独审核顶层临时目录与生成输出规则，保留明确要维护的文档图片和合成测试样本。本轮没有改写忽略配置。

## Step 1 后端结构对照

物理行从工作树原字节计算，计入注释、空行及最后一个非空终止行。使用 Python AST 静态统计 `def` 与 `async def`。按最近的具名定义域，函数互斥归为模块函数、类方法、函数内嵌套函数。异步列是总数的子集。未导入业务模块、未启动服务。

| 文件 | 物理行 | 类 | 模块函数 | 类方法 | 嵌套函数 | 函数 / 方法总数 | 其中异步 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `app.py` | **20,240** | 36 | 122 | 17 | 365 | **504** | 69 |
| `v2_persistence.py` | **14,340** | 14 | 46 | 231 | 7 | **284** | 0 |
| `asr_stream.py` | **5,338** | 9 | 60 | 36 | 62 | **158** | 18 |
| 合计 | **39,918** | 59 | 228 | 284 | 434 | **946** | 87 |

当前 `v2_persistence.py` 比规划引用的 13,784 行多 556 行，以本次 14,340 为 Step 1 对照。按 AST 定义起止行，`app.py` 的 `create_app` 为 15,742 行，持久化类的 `apply_intelligence_response` 为 1,002 行，`asr_stream.py` 的 `handle_stream` 为 2,957 行。外层函数跨度包含内层定义，不能把跨度相加作为文件行数。[946 个函数与方法的限定名、行号和长度](../artifacts/tmp/asr_lightweight_bakeoff/inventory/functions.tsv)

### 路由

静态读取 `app.py` 直接注册的路由以及 `create_app` 显式挂载的 10 个本地 API 模块。清单解析常量路径、路由前缀和补识别的拼接路径。三大文件中，其余两个文件均无直接应用路由注册。

| 注册位置 | GET | POST | PATCH | PUT | DELETE | HTTP 小计 | WebSocket |
|---|---:|---:|---:|---:|---:|---:|---:|
| `app.py` 直接声明 | 70 | 38 | 13 | 4 | 7 | 132 | 1 |
| 10 个外部 API 模块 | 42 | 36 | 5 | 3 | 2 | 88 | 0 |
| **合计** | **112** | **74** | **18** | **7** | **9** | **220** | **1** |

10 个外部模块分别为资料库 23、项目状态 13、项目导出 1、笔记和终稿入库 3、项目核对 5、术语偏好 6、记忆候选作业 7、会前准备作业 5、会议附件 20、补识别 5。另有 1 个依赖前端构建目录存在的静态资源挂载 `/workbench-assets`。框架自带文档页、中间件与生命周期钩子未计入应用路由。Step 1 可先按请求方法与完整路径对齐 221 个唯一条目，再核对处理函数迁移；响应体、动态状态码及 SQLite 契约仍须独立回归。[路由、处理函数与显式状态码](../artifacts/tmp/asr_lightweight_bakeoff/inventory/routes.tsv) · [挂载入口](../artifacts/tmp/asr_lightweight_bakeoff/inventory/mounts.tsv)

### 如何复核

在仓库根目录运行下列命令。采集脚本只读取固定路径快照、当前源码与 Git 索引，输出限于自身所在的忽略目录。已有清单会逐项复核；出现差异即报告并保留原文件。

```powershell
git rev-parse --show-toplevel
.\code\web_mvp\backend\.venv\Scripts\python.exe -B -X utf8 artifacts/tmp/asr_lightweight_bakeoff/inventory/collect.py
```

提交与分发应逐项选择 A 类，有独立验收需求时再处理 B 类；C 类留作本地证据。本文只完成 Step 0 的盘点部分，ASR 两轮门禁、轻量引擎盲测和整阶段放行另行核验。
