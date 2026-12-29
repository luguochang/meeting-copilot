# 开发言迹 Talktrace

本文沿着一条能独立验证的路径展开。在 Windows x64 上启动一个空工作台，导入一段测试音频，再运行与你修改的模块对应的测试。想直接使用成品，请看[便携版与模型部署](deployment.md)。

## 从源码启动

在含 v1.2 源码的仓库根目录打开新的 PowerShell 窗口。准备 Git、uv、Node.js 22.12+ 和 npm。推荐 Python 3.13，后端声明支持 3.11 至 3.13。Node.js 负责开发、构建和前端测试。使用已构建的网页、Python 实时副驾和轻量语音引擎时不需要 Node.js。

### 1. 安装两个独立的 Python 环境，构建网页

```powershell
$backend = "code/web_mvp/backend"
$frontend = "code/web_mvp/frontend_v2"
$asr = "code/asr_runtime"

uv python install 3.13
uv sync --project $backend --python 3.13 --frozen --group dev
uv venv --python 3.13 "$asr/.venv-sherpa"
uv pip install --python "$asr/.venv-sherpa/Scripts/python.exe" --require-hashes -r "$asr/scripts/requirements-xasr-cpu.lock"

npm.cmd --prefix $frontend ci
npm.cmd --prefix $frontend run build
$py = (Resolve-Path "$backend/.venv/Scripts/python.exe").Path
```

后端环境运行 FastAPI 和持久化服务，`.venv-sherpa` 只负责轻量识别。把两者分开，能够独立验证推理依赖，也避免 Web 服务进程常驻加载模型。构建产物在 `code/web_mvp/frontend_v2/dist/`。

### 2. 为本次开发分配端口、数据目录和模型目录

以下命令在当前 PowerShell 进程内禁用 dotenv 自动加载，并移除会触发 AI 调用的网关环境变量。关闭窗口后不会更改系统设置。请在没有个人配置的开发副本中运行。使用已占用的端口时，先更换 `$port`。

```powershell
$port = 18765
if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
    throw "端口已占用，请更换开发端口"
}
$env:PYTHON_DOTENV_DISABLED = "1"
Get-ChildItem Env:LLM_GATEWAY_* | ForEach-Object {
    Remove-Item -LiteralPath "Env:$($_.Name)"
}
$dev = Join-Path (Get-Location) "artifacts/tmp/dev"
$data = Join-Path $dev "d-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
$models = Join-Path $dev "models"
$launch = @("--profile", "live", "--port", $port, "--data-dir", $data, "--model-root", $models)
& $py -X utf8 tools/web_quality.py start @launch
& $py -X utf8 tools/web_quality.py status @launch
```

打开 `http://127.0.0.1:18765/workbench`，端口与 `$port` 一致。在「离线能力」安装约 128 MB 的轻量模型，也可导入已校验的本地模型包。语音识别保持本地运行，未加载的模型会在准备会议时启动。

**检查一次最短闭环。** 新建一条独立笔记，保存后加入测试项目。在资料库确认显示「已生效」，从该项目发起会议，检查弹窗中的预选项目。没有麦克风时，可取消开会，回首页导入一段已获授权的中文 WAV，检查转写、回放与导出。未配置 AI 时，验证到本地文字和录音即可。

### 3. 改前端时开启热更新

保持后端运行，另开 PowerShell 窗口，仍从仓库根目录执行。

```powershell
$env:VITE_DEV_API_TARGET = "http://127.0.0.1:18765"
npm.cmd --prefix code/web_mvp/frontend_v2 run dev
```

打开 Vite 打印的回环地址，通常是 `http://127.0.0.1:5174/workbench-assets/`。`VITE_DEV_API_TARGET` 必须显式指向本次开发后端，不要把服务密钥放在任何 `VITE_` 变量中。后端直接托管的 `/workbench` 只展示最近构建的 dist。

### 4. 停止自己的实例

在 Vite 窗口按 Ctrl+C。确认会议已结束并保存，再回到原 PowerShell 窗口执行以下命令。保留原 `$launch` 参数以便匹配进程记录。

```powershell
& $py -X utf8 tools/web_quality.py stop @launch
& $py -X utf8 tools/web_quality.py status @launch
```

保留 `$data` 就能检查同一组测试数据。新开实例请分配新目录。Windows 上请尽量缩短源码和测试目录的层级，便于附件、音频分片及测试临时文件写入。

## 修改落在哪里

| 目标 | 源码入口 | 首先验证 |
| --- | --- | --- |
| 会议生命周期与查询 | `code/web_mvp/backend/meeting_copilot_web_mvp/` 下的 `routers/`、`services/`、`repositories/`、`schemas/` | API 参数、状态码与 SQLite 事务边界 |
| 识别、音频与模型 | 后端 `asr/`、`runtime_paths.py`，以及 `code/asr_runtime/scripts/` | 正式段、录音时长、切换引擎与空闲释放 |
| AI 与副驾 | 后端 `llm/adapters/`、`services/copilot_tools_registry.py`、`services/copilot_v2_engine.py` | 线上协议字段、无项目范围、引用有效性与取消 |
| 界面与状态 | `code/web_mvp/frontend_v2/src/` 下的 `features/`、`api/clients/`、`api/schemas/`、`domain/reducers/`、`styles/` | 请求与事件解析、重连重放、组件交互、视觉回归 |
| 平台无关逻辑 | `code/core/` | 领域模型与状态约束 |
| 启动、分发与官网 | `tools/`、根目录 `tests/`、`website/` | 产物清单、模型校验、下载地址 |

新增语音引擎、模型协议或副驾工具时，先按[架构与扩展示例](architecture.md)实现协议，再在组合入口注册。新增页面从 feature 组件和领域状态开始，保留旧导出路径。记录新配置的默认值、数据去向和关闭方式。

## 分层验证

在前述 PowerShell 窗口运行。临时目录使用新名字，避免 pytest 复用已有工作目录。不要把数据库、录音或需要保留的目录传给 `--basetemp`。

```powershell
$check = Join-Path $dev "t-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
New-Item -ItemType Directory -Path $check | Out-Null
$env:TMP = $env:TEMP = $check
$env:MEETING_COPILOT_DATA_DIR = Join-Path $check "data"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUTF8 = "1"

Push-Location $backend
try {
    & $py -m pytest -q --basetemp="$check/registry" tests/test_asr_registry.py tests/test_llm_adapters.py tests/test_copilot_tool_registry.py
    & $py -m pytest -q --basetemp="$check/copilot" tests/test_copilot_v2_engine.py tests/test_pi_copilot_v2.py tests/test_pi_copilot_tools.py tests/test_copilot_stream.py tests/test_copilot_settings.py tests/test_ask_stream.py
    & $py -m ruff check meeting_copilot_web_mvp
    & $py -m pytest -q --basetemp="$check/all" tests
    & $py -m pytest -q --basetemp="$check/core" ../../core
} finally {
    Pop-Location
}
```

每条命令分别看退出码和测试统计。要验证副驾在纯 Python 环境下可运行，用只含后端虚拟环境和 Windows 系统目录的临时 PATH 运行第二组，先用 `shutil.which("node")` 确认为空。旧桥的专用集成测试仍依赖 Node.js。恢复 PATH 后单独验证，记录任何跳过项的原因。

```powershell
npm.cmd --prefix $frontend run typecheck
npm.cmd --prefix $frontend run lint -- --max-warnings 0
npm.cmd --prefix $frontend test -- --run
npm.cmd --prefix $frontend run build
```

改动语音链路时，加跑 Windows WAV 直注回归。脚本使用默认开发模型目录 `data/local_runtime/web-models/` 下的现有模型和独立端口。指定一个存在的 16 kHz 单声道 PCM16 中文测试文件，核对 JSON 中的 `passed`、输入与保存时长、有效文字、导出和 `owned_pids_after_cleanup`。该门禁不能证明物理麦克风、浏览器原生共享选择器或回声抑制效果。

```powershell
& $py -X utf8 tools/asr_regression_gate.py --engine sherpa_xasr_960 --port 18778 --wav "$dev/sample.wav"
```

## 变更与审查约定

- 新增生产模块一般不超过 500 行，核心编排外壳不超过 600 行，样式模块不超过 800 行，单函数不超过 60 行。LLM 子包采用 400 行上限，复盘页签、API 客户端和 reducer 模块采用 450 行上限。
- API 契约变化同时更新服务端校验、客户端解析和回归测试。数据库变更分别验证空库初始化及脱敏旧库升级，保持迁移可重复执行。
- 改样式请检查至少 1440×900 和 1280×800 两个视口，覆盖空态、长内容、展开状态、错误与恢复。记录控制台错误与横向溢出。不可用删除断言或跳过用例来消除失败。
- Python 与 Node 依赖分别使用 `uv.lock` 与 `package-lock.json`。模型及二进制材料需核对许可、版本和哈希。只提交需要的源码、测试和文档。请先阅读[隐私与安全边界](privacy-and-security.md)。
