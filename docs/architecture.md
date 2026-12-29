# 言迹 Talktrace v1.2 架构

网页版是一套运行在用户电脑上的单用户服务。打开 `/workbench` 后，浏览器负责采音和交互，FastAPI 负责组织会议，独立 CPU 进程负责识别语音。本地录音、转写、回放和资料检索都可以在模型就绪后离线使用。配置远程 AI 后，模型请求由后端发起。

```mermaid
flowchart TB
    subgraph browser["浏览器"]
        Audio["麦克风 · 可选共享音频"] --> Mix["Web Audio / AudioWorklet"]
        UI["React 工作台"] --> Client["领域客户端 · 契约解析"]
        Events["事件与快照 → reducer"] --> UI
    end
    subgraph local["本机"]
        API["FastAPI routers"] --> Flow["services 业务编排"]
        WS["asr/ws_session"] --> Recorder["录音记账与落盘"]
        WS --> Strategy["ASR 注册表与会话控制器"]
        Strategy --> Worker["隔离 CPU 识别进程"]
        Worker --> WS
        WS --> Repo["repositories"]
        Recorder --> Disk["受控文件目录"]
        Flow --> Repo
        Repo --> DB[("SQLite / FTS5")]
        Flow --> Copilot["Python 实时副驾"]
        Copilot --> Tools["单轮工具管线"]
        Tools --> Repo
        Copilot --> LLM["模型协议与传输"]
        Flow --> LLM
    end
    Mix -->|PCM / WebSocket| WS
    Client -->|HTTP| API
    API -->|快照 / SSE| Events
    WS -->|识别状态| Events
    LLM -.->|可选文本请求| Remote["已配置的模型服务"]
```

后端相对路径从 `code/web_mvp/backend/meeting_copilot_web_mvp/` 算起，前端相对路径从 `code/web_mvp/frontend_v2/src/` 算起。`app.py` 装配应用，`v2_persistence.py` 汇总持久化方法，`asr_stream.py` 保留流式识别入口。新逻辑放到对应领域模块。

## 沿一场会议读代码

1. **准备与采集**。用户选择项目和收音方式。双路模式在建会前请求共享授权。默认 X-ASR 支持双轨时，`features/live-meeting/useWebDualTrack.ts` 分别向 `/live/asr/stream/ws/{meeting_id}` 建立两条连接，按来源发送 16 kHz 单声道 PCM 帧，分别等待保存回执。旧服务或不支持双轨的引擎使用兼容混音。停止共享时保留麦克风。
2. **录音与识别**。`asr/audio_recorder.py` 独立记录录音、采样进度和缺口。`asr/engine_lifecycle.py` 按需拉起经校验的本地引擎，会后空闲释放。识别分支按段更新草稿，最终段写入数据库。识别器尾部补零只用于排空解码器。导入录音经文件转写入口，不依赖浏览器麦克风。
3. **副驾与引用**。`services/copilot_v2_engine.py` 是当前实时副驾入口。它从近期发言和用户请求构造上下文，至多执行一个匹配工具。内置资料检索遵守本场项目范围，引用由 `CopilotTools.bind` 校验。增量正文以 `copilot_v2.delta` 经 SSE 推送，终态写入 `meeting_events`。未授权的项目资料不得作为上下文。
4. **恢复与复盘**。刷新后从 `GET /v2/meetings/{meeting_id}/snapshot` 重建视图。会后仍可查看已持久化的副驾卡片。复盘、待办和导出依赖有效稿件及版本，人工修订后需按新版本重生成。录音状态、识别结果和文档任务分别展示，单独的导出成功不能证明音频完整。
5. **跨会复用**。独立笔记和会议笔记通过笔记 API 进入项目资料。已生效版本进入 SQLite FTS5 检索范围。下次建会选择项目后，副驾才能在该范围内查找资料。

## 扩展一 · 本地语音引擎

检查 `asr/protocol.py` 的 `AsrEngineProtocol`。`prepare` 返回路径、文件摘要和启动方式，`health` 返回模型版本与缺失原因，两者都不应启动进程。会话和文件转写分别走 `create_stream_session` 与 `transcribe_file`。

下面用同一 X-ASR 安装演示策略注册和卸载。示例沿用已验证的 worker 与 provider，方便先验证调度。

```python
from dataclasses import replace
from meeting_copilot_web_mvp.asr.adapters.sherpa_xasr import SherpaXasr
from meeting_copilot_web_mvp.asr.registry import (
    get_asr_engine, register_asr_engine, unregister_asr_engine,
)

class LabXasr(SherpaXasr):
    engine_id = "lab_xasr"
    display_name = "实验室 X-ASR"

    def prepare(self, data_dir=None):
        return replace(super().prepare(data_dir), name=self.engine_id)

register_asr_engine(LabXasr())
try:
    assert get_asr_engine("lab_xasr").prepare().name == "lab_xasr"
finally:
    unregister_asr_engine("lab_xasr")
```

独立模型需要自己的 `EngineSpec`、可信文件清单、进程环境和批处理实现。流式 worker 应支持会话隔离、段边界确认、结束排空和中止。先注册再构造控制器，等活跃会话结束再卸载。新引擎公开给用户前，另行检查设置白名单、真实 provider 校验及文件导入选择策略。用 `tests/test_asr_registry.py` 检查发现与分派，再用真实 WAV 校验录音时长、尾字和退出回收。

默认 `get_asr_engine()` 返回 `sherpa_xasr_960`。`list_asr_engines(include_legacy=True)` 可查看可选 `funasr_pytorch`。旧适配器位于 `asr/adapters/funasr_legacy/`，顶层 `funasr_resident.py` 和 `asr_refiner.py` 保留原导入。列举引擎不会加载模型权重。

## 扩展二 · 模型协议适配

`llm/config.py` 管理模型配置，`llm/adapters/base.py` 定义 JSON 请求契约。Chat Completions 处理 DeepSeek 的输出预算和关闭思考字段，Responses 负责自己的输入、输出转换。网络超时、认证和代理交给传输层。`llm_service.py` 维持原调用接口。

例如在兼容 Chat 的服务上增加一个专用请求字段，先在进程启动时注册，再给内部调用的 `LlmConfig.api_style` 指定 `lab_chat`。

```python
from meeting_copilot_web_mvp.llm.adapters import (
    ChatCompletionsAdapter, register_llm_adapter,
)

class LabChat(ChatCompletionsAdapter):
    api_style = "lab_chat"

    def encode_request(self, url, body):
        return url, {**body, "output_format": "text"}

register_llm_adapter(LabChat())
```

响应结构不同还需实现 `decode_response`，并核对 `token_limit`、`reasoning_options`。用 `tests/test_llm_adapters.py` 分别验证同步和异步 JSON。新线协议若涉及流式输出，还需实现对应 SSE 解码、取消与错误映射，并验证前端允许选择该协议。避免把授权头或原始错误体放进日志。

## 扩展三 · 实时副驾工具

`services/copilot_tools_registry.py` 按顺序选择第一个匹配工具。新注册项优先于内置简报和通用资料检索。`should_run` 只做廉价判断，`execute` 在线程中执行。下面的本地词表只响应明确提问，不读取项目文件。

```python
from meeting_copilot_web_mvp.services.copilot_tools_registry import (
    CopilotToolContext, default_registry,
)

class LocalGlossary:
    name = "local_glossary"
    description = "解释本地词表中的缩写"

    def should_run(self, ctx: CopilotToolContext) -> bool:
        return ctx.request == "词表解释 FTS5"

    def execute(self, ctx: CopilotToolContext) -> list[dict]:
        return [{"term": "FTS5", "text": "SQLite 的全文检索模块"}]

default_registry.register(LocalGlossary())
```

普通扩展结果经 `supplement` 提供给模型，不能冒充项目原文。读取项目资料前须检查 `ctx.tools.has_scope` 并经授权范围查询。对外联网的工具需额外处理用户许可、最小化输入与超时。参考 `tests/test_copilot_tool_registry.py` 验证命中、跳过和卸载。

## 扩展四 · 前端按领域组合

按变化方向从网络边界向视图推进。`api/schemas/` 校验未知输入，`api/clients/` 负责请求，`domain/reducers/` 管理纯状态转换，`features/` 负责交互。原 `api/schema.ts`、`api/client.ts` 和 `domain/reducer.ts` 保持稳定导入路径。

例如在 `api/clients/notes.ts` 内组合已有的笔记读取方法，复用响应校验与请求取消。

```ts
export async function getNoteTitle(
  http: HttpTransport, noteId: string, signal?: AbortSignal,
): Promise<string> {
  return (await getNote(http, noteId, signal)).title
}
```

需对外公开时同步补齐 `MeetingApi` 和 `HttpMeetingApi` 的薄转发，并添加错误输入、取消和空结果测试。新事件在领域 reducer 中按会议和版本处理，入口只分派。复盘页签参考 `features/review/tabs/`，由 `ReviewWorkspace.tsx` 装配。样式按 `main.tsx` 和 `styles.css` 的导入顺序生效，调整顺序后须复核窄屏、展开态和弹窗。

## 兼容边界和下一步

`realtime_intelligence.py` 转发到 `legacy_intelligence/`，用于兼容早期接口。公开主线聚焦 Web 便携版和纯 Python 实时副驾。运行便携版无需 Node.js、旧 Pi 桥或 Tauri 桌面壳。

- [开发与测试](development.md)
- [便携版与模型部署](deployment.md)
- [隐私与安全](privacy-and-security.md)
