# 参与言迹 Talktrace

先读 [许可](LICENSE) 和 [开发指南](docs/development.md)。公开主线围绕 Web 工作台、本地语音与纯 Python 副驾展开。处理真实会议内容之前，请先用虚构资料复现问题。安全问题按 [私密报告流程](SECURITY.md) 处理。

## 从哪里开始

| 你想改什么 | 入口 |
| --- | --- |
| 语音识别与收音 | `code/asr_runtime/scripts/`、后端 `asr/` 和前端 `src/features/live-meeting/` |
| HTTP、快照与持久化 | `code/web_mvp/backend/meeting_copilot_web_mvp/` 下的 `routers/`、`services/`、`repositories/` |
| 浏览器工作台 | `code/web_mvp/frontend_v2/src/` 下的 `features/`、`api/`、`domain/`、`styles/` |
| 核心判定与证据 | `code/core/meeting_copilot_core/` |
| 构建、检查与文档 | `tools/`、`tests/`、`website/`、`docs/` |

先在 Issue 里描述用户动作、期望结果和复现条件。基于目标分支新建短期分支，单个 PR 解决一个问题。提交标题建议写成 `fix(notes): 切换笔记前保存修改`。仅暂存明确相关的文件，保留本地配置与个人数据。

## 本地验证

在 Windows x64 仓库根目录打开 PowerShell。需要 uv、Python 3.13 和 Node.js 22.12+。完整语音环境和工作台启动方式见[开发指南](docs/development.md)。

```powershell
$backend = "code/web_mvp/backend"
$frontend = "code/web_mvp/frontend_v2"
$env:PYTHON_DOTENV_DISABLED = "1"
$testRoot = Join-Path (Get-Location) ("artifacts/tmp/check-" + [guid]::NewGuid().ToString("N"))
$env:MEETING_COPILOT_DATA_DIR = Join-Path $testRoot "data"
$env:MEETING_COPILOT_SHERPA_LAUNCH_DEFAULT = Join-Path $testRoot "empty-models"

npm.cmd --prefix $frontend ci
npm.cmd --prefix $frontend run typecheck
npm.cmd --prefix $frontend run lint
npm.cmd --prefix $frontend test -- --run
npm.cmd --prefix $frontend run build

uv sync --project $backend --frozen --group dev
Push-Location $backend
try {
    uv lock --check
    uv run --frozen ruff check meeting_copilot_web_mvp
    uv run --frozen python -m pytest tests -q --basetemp "$testRoot/pytest"
} finally { Pop-Location }
```

每条命令都应返回 0。请在无真实 AI 环境变量的终端中运行。上面的空模型路径用于隔离测试，做真实语音验收前另开终端并参考[分层验证](docs/development.md)。改官网时，在 `website/` 中依次运行 `npm.cmd ci`、`npm.cmd run check` 和 `npm.cmd run build`。

## 四个扩展入口

[架构文档](docs/architecture.md)提供可执行示例。优先新增小模块，并补上成功、异常和退出清理测试。

1. **语音引擎**。实现 `AsrEngineProtocol` 并调用 `register_asr_engine`。声明模型版本、文件校验、隔离进程、流式会话与文件转写。注册、健康查询都不应加载模型。用 `test_asr_registry.py` 和真实 WAV 验证首句、末字、落盘时长与空闲释放。
2. **模型协议**。在 `llm/adapters/` 实现 `LlmAdapterProtocol`，用 `register_llm_adapter` 注册唯一的 `api_style`。验证同步、异步、超时和错误脱敏。流式协议另外验证 SSE 分帧和取消，保留 DeepSeek 与 OpenAI Responses 兼容性。
3. **副驾工具**。在 `services/copilot_tools_registry.py` 所定义的协议下提供 `should_run` 与 `execute`。一轮只选一个工具，匹配阶段不做 I/O。资料查询不得扩大会议范围，外部结果不得伪装成项目证据。
4. **前端领域**。由 `api/schemas/` 解析未知输入，`api/clients/` 发送请求，`domain/reducers/` 合并事件，`features/` 呈现交互。旧入口保留兼容导出。验证快照重放、空态、错误态及窄屏布局。

## 体量与评审

生产模块不超过 500 行，编排外壳不超过 600 行，单函数不超过 60 行，样式文件不超过 800 行。模型协议模块控制在 400 行内。接近上限时沿职责拆分，保持 `app.py`、`asr_stream.py` 和 `v2_persistence.py` 只做装配与兼容。请勿通过合并物理行或移除断言满足指标。

- [ ] 提供修改前可复现的失败条件、修复方案、回退方式和验证命令。
- [ ] 原有接口、录音回放、资料权限及离线行为保持兼容，或明确说明迁移影响。
- [ ] 涉及界面时附桌面和窄屏截图，覆盖展开与异常状态。涉及识别时附真实 PCM 结果并标明模拟部分。
- [ ] 报告通过、失败和条件跳过数量，未新增无理由跳过。
- [ ] 已复核暂存文件、依赖许可和文档链接，未附密钥、安装目录、录音、数据库、模型权重或构建产物。
