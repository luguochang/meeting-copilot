<div align="center">

<img src="assets/brand/talktrace-app-icon.svg" width="84" height="84" alt="Talktrace 言迹 Logo" />

<h1>言迹 · Talktrace</h1>

<p>
  <strong>本地优先的开源中文会议助手与实时深度副驾</strong><br />
  <sub>Local-First AI Meeting Assistant &amp; Real-Time Streaming Copilot — 100% Free Offline ASR, Dual-Audio Capture &amp; Project Knowledge Loop</sub>
</p>

<p>
  <a href="https://github.com/luguochang/meeting-copilot/releases/latest">
    <img src="https://img.shields.io/github/v/release/luguochang/meeting-copilot?style=flat-square&color=2563EB&label=Release" alt="Release" />
  </a>
  <a href="https://github.com/luguochang/meeting-copilot/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/luguochang/meeting-copilot/ci.yml?branch=main&style=flat-square&label=CI" alt="CI Status" />
  </a>
  <img src="https://img.shields.io/badge/Offline_ASR-128MB_Free-10B981?style=flat-square" alt="Offline ASR 128MB Free" />
  <img src="https://img.shields.io/badge/Windows_Portable-74_MiB-0F172A?style=flat-square" alt="Windows Portable 74 MiB" />
  <img src="https://img.shields.io/badge/Stack-FastAPI_%2B_React_19-6366F1?style=flat-square" alt="FastAPI + React 19" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-Talktrace_Source-64748B?style=flat-square" alt="License" />
  </a>
</p>

<p>
  <a href="https://talktrace.codexai.club/"><strong>🌐 官方网站</strong></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/luguochang/meeting-copilot/releases/latest"><strong>⬇️ 下载 Windows 便携版</strong></a>
  &nbsp;·&nbsp;
  <a href="docs/architecture.md"><strong>📖 系统架构</strong></a>
  &nbsp;·&nbsp;
  <a href="docs/development.md"><strong>🛠️ 开发指南</strong></a>
  &nbsp;·&nbsp;
  <a href="CHANGELOG.md"><strong>📋 更新日志</strong></a>
</p>

<br />

<img src="docs/assets/release-v1.2.0/talktrace-v1.2-live.webp" width="100%" alt="Talktrace v1.2.0 双路收音与实时流式深度副驾" />

<p><sub>▲ 浏览器原生「麦克风 + 会议声音」双路收音 · 本机免费中文转写 · 纯 Python 流式深度副驾（首字 &lt; 1s）</sub></p>

</div>

---

## 为什么做言迹（Talktrace）？

大多数会议助手要么把你的原始录音上传到云端按小时计费，要么动辄打包数 GB 的 PyTorch / Electron 客户端，会中给的建议更是两行车轱辘话。

**言迹 v1.2** 选择了一条完全不同的工程路径——**极轻量本地运行 + 真深度实时副驾 + 项目资料长期闭环**：

| 维度 | 传统云端工具 / 重型客户端 | Talktrace 言迹 v1.2 |
| :--- | :--- | :--- |
| **语音转写费用与隐私** | 云端按时长计费，上传原始音频 | **100% 本机 CPU 离线免费**（128 MB Sherpa X-ASR INT8，会后空闲自动释放内存） |
| **线上会议 / 面试收音** | 戴耳机只录自己，听不到对面提问 | **浏览器原生「麦克风 + 会议声音」双路混流**，零虚拟声卡、零客户端听清双方 |
| **会中 AI 副驾体验** | 机械摘要两行字，或阻塞等待十余秒 | **纯 Python 流式深度副驾**（首字 `< 1s`、Markdown 分点拆解、概念科普 + 项目资料引用） |
| **知识库与上下文串联** | 需要折腾 Docker / 向量数据库 | **零向量库，纯 SQLite FTS5 毫秒级检索（~2 ms）**，笔记、复盘与项目资料一键闭环 |
| **安装包体量与依赖** | 数 GB 安装包或手动配 Node / PyTorch | **Windows 便携包仅 74 MiB**，解压即用，零 Node.js、零 PyTorch、零环境污染 |
| **开源可扩展性** | 巨石脚本耦合，难以二次开发 | **4 大清晰扩展边界**（ASR 注册表 / LLM 适配器 / 副驾工具管线 / 前端领域模块） |

---

## ✨ 核心特性一览

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🎯 划词即科普，追问不打断</h3>
      <p>会中听到陌生架构术语或业务概念？直接划词或点段落右上角「解释」，右侧立即流式展开原理与上下文拆解；副驾卡片一键「继续追问」，无缝带入 <code>询问 AI</code> 深聊。</p>
      <img src="docs/assets/release-v1.2.0/talktrace-v1.2-explain.webp" width="100%" alt="划词解释与追问" />
    </td>
    <td width="50%" valign="top">
      <h3>📝 零噪音复盘，会中干货全保留</h3>
      <p>点击「结束并整理」，首屏直见结构化纪要、已确认决策与行动项；会中实时副驾生成的全部深度卡片完整保留在「会中建议与问答」，支持音频回放与 Markdown / DOCX / JSON 导出。</p>
      <img src="docs/assets/release-v1.2.0/talktrace-v1.2-review.webp" width="100%" alt="会后复盘与会议纪要" />
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🗂️ 资料库 × 笔记闭环，下次开会接着聊</h3>
      <p>两栏笔记支持随时新建或一键收藏副驾卡片并直入项目资料库；三页签资料库（项目资料 / 关联会议 / 决策与待办）传完即生效，点「为此项目开始会议」把上次遗留直接带进下一场会。</p>
      <img src="docs/assets/release-v1.2.0/talktrace-v1.2-library.webp" width="100%" alt="三页签项目资料库" />
    </td>
    <td width="50%" valign="top">
      <h3>⚡ 极简本地工作台，3 秒开录</h3>
      <p>去除冗余表单与噪音横幅，开始会议一屏搞定收音选择与项目关联；同时支持导入本地 WAV / MP3 / M4A 录音文件，所有原始音频与会议数据库默认留在你自己的硬盘里。</p>
      <img src="docs/assets/release-v1.2.0/talktrace-v1.2-home.webp" width="100%" alt="简洁本地会议工作台" />
    </td>
  </tr>
</table>

---

## 🚀 快速开始

### 方式 A · Windows 便携版（推荐，约 74 MiB 免配环境）

在 PowerShell 中运行官网安装脚本，自动下载对应版本的便携包与 128 MB 中文语音模型并启动（建议先核对 [install.ps1](https://talktrace.codexai.club/install.ps1)）：

```powershell
irm https://talktrace.codexai.club/install.ps1 | iex
```

或前往 [GitHub Releases](https://github.com/luguochang/meeting-copilot/releases/latest) 手动下载 `talktrace-web-v1.2.0-win-x64.zip`：

1. **解压启动**：完整解压到任意可写目录，双击 `启动言迹.bat` 自动打开工作台。
2. **装语音模型（一次性，免费）**：进入左侧「离线能力」点击下载约 128 MB 轻量中文模型（支持主站加速与 GitHub 官方源，也支持离线导入压缩包）。
3. **可选连接 AI**：进入右上角「AI 设置」填入 DeepSeek 官方（推荐 `deepseek-flash`）或任意 OpenAI 兼容网关 Key，**保存配置 → 测试连接** 即可开启实时流式副驾与纪要整理。不配 AI 也能 100% 离线免费录音转写。

<details>
<summary><strong>🔍 手动 SHA-256 校验、优雅停服与版本升级说明</strong></summary>

<br />

**校验便携包完整性**（便携包暂未做商业代码签名，SmartScreen 首次可能提示）：

```powershell
Get-FileHash -Algorithm SHA256 .\talktrace-web-v1.2.0-win-x64.zip
Get-Content .\talktrace-web-v1.2.0-win-x64.zip.sha256
```

**停止服务与无损升级**：
- 关闭浏览器不会自动终止后台服务，退出请双击同目录 `停止言迹.bat`。
- 升级前先停服并备份 `data/` 与 `models/` 目录，将新版本解压至新文件夹后迁入数据目录。详见 [部署、模型镜像与升级指南](docs/deployment.md)。

</details>

### 方式 B · 开发者源码运行

前置环境：Python `3.12+`（推荐 [`uv`](https://docs.astral.sh/uv/)）与 Node.js `22+`（仅用于构建前端）。

```bash
# 1. 克隆仓库
git clone https://github.com/luguochang/meeting-copilot.git
cd meeting-copilot

# 2. 构建前端工作台
cd code/web_mvp/frontend_v2
npm ci && npm run build

# 3. 安装后端依赖并启动本地服务（默认 http://127.0.0.1:8787/workbench）
cd ../backend
uv sync --frozen
uv run uvicorn meeting_copilot_web_mvp.app:app --host 127.0.0.1 --port 8787
```

更多测试分组、无 Node 回归与打包脚本说明见 [开发指南](docs/development.md)。

---

## 🏗️ 系统架构与扩展设计

言迹采用**浏览器采音交互 + 本机单用户 FastAPI 编排 + 隔离 CPU 语音进程 + SQLite FTS5 持久化**的轻量分层架构，纯 Python 内置流式副驾，无需额外常驻中间件或向量数据库。

```mermaid
flowchart LR
    subgraph Browser["浏览器工作台 (React 19 + TypeScript)"]
        Audio["麦克风 + 会议/网页声音<br/>Web Audio 混流 · 16kHz PCM"]
        UI["实时转写 · 流式深答副驾<br/>复盘 · 笔记 · 项目资料库"]
    end

    subgraph Local["本机后端 (FastAPI · 仅监听 127.0.0.1)"]
        WS["ASR WebSocket & 录音记账"]
        ASR["ASR 策略注册表<br/>Sherpa X-ASR 960ms INT8"]
        Copilot["纯 Python 流式副驾引擎<br/>Tool Registry 单轮工具管线"]
        LLM["LLM 协议适配器<br/>Chat Completions / Responses"]
        DB[("SQLite + FTS5<br/>会议 · 笔记 · 项目资料")]
    end

    Audio -->|WebSocket PCM16| WS
    WS --> ASR
    WS --> DB
    UI <-->|HTTP & SSE Delta| Copilot
    Copilot --> DB
    Copilot --> LLM
    LLM -.->|可选文本请求| Remote["DeepSeek / OpenAI 兼容网关"]
```

### 面向社区的 4 大可扩展接口

所有核心能力均通过显式 Protocol / Registry 解耦，新增引擎、模型协议或副驾技能无需修改主调度循环（完整可执行代码示例见 [系统架构文档](docs/architecture.md)）：

| 扩展方向 | 设计模式 | 核心入口 | 典型扩展场景 |
| :--- | :--- | :--- | :--- |
| **本地语音引擎** | Strategy + Registry | [`asr/registry.py`](code/web_mvp/backend/meeting_copilot_web_mvp/asr/registry.py) | 接入 Whisper.cpp、SenseVoice ONNX、Apple MLX 或自定义流式识别器 |
| **大模型协议** | Adapter | [`llm/adapters/`](code/web_mvp/backend/meeting_copilot_web_mvp/llm/adapters/) | 扩展 Anthropic / Gemini 原生协议或本地 Ollama 特殊参数 |
| **实时副驾技能** | Tool Registry + Pipeline | [`services/copilot_tools_registry.py`](code/web_mvp/backend/meeting_copilot_web_mvp/services/copilot_tools_registry.py) | 扩展本地词表、代码库检索、联网查概念或 MCP 工具 |
| **前端业务域** | Feature-Sliced + Barrel | [`frontend_v2/src/`](code/web_mvp/frontend_v2/src/) | `api/schemas` → `api/clients` → `domain/reducers` → `features` 分层扩展 |

---

## 🗺️ 路线图（Roadmap）

- [x] **v1.0** · 100% 本地免费 `sherpa-onnx` X-ASR 960ms INT8 实时转写与 74 MiB Windows 便携包
- [x] **v1.1** · 零向量库 SQLite FTS5 项目资料库、一键归档与 WAV/MP3/M4A 录音导入
- [x] **v1.2** · 纯 Python 流式深答副驾（零 Node.js）、网页原生双路收音、全站去噪闭环与 4 大开源扩展架构
- [ ] **v1.3（规划中）** · macOS（Apple Silicon）便携包、多语种/Whisper 引擎适配器、副驾外部工具 / MCP 扩展、第三方笔记导出（Obsidian / Notion）

---

## 🔒 隐私、安全与合规

- **本地优先**：服务默认仅监听 `127.0.0.1`，原始录音、转写文本与 SQLite 数据库全部保存在本机；不配置远程 AI 即可完全离线使用录音、回放与转写。
- **最小化外发**：仅在启用远程 AI 时向你自行配置的模型服务发送所需文字片段或资料摘录；全站 Markdown 渲染统一禁用原始 HTML 与外链图片。
- **安全边界与反馈**：详见 [隐私与安全说明](docs/privacy-and-security.md) 与 [SECURITY.md](SECURITY.md)（请勿在公开 Issue 中附带真实会议内容或 API Key）。

---

## 🤝 参与贡献与许可

欢迎提交 Bug 报告、功能建议与 Pull Request！开始前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [开发指南](docs/development.md)。

- **问题反馈**：[GitHub Issues](https://github.com/luguochang/meeting-copilot/issues)
- **源码许可**：第一方源码适用 [Talktrace Source License](LICENSE)（支持个人开发、测试、学习与内部评估；公开托管、商业分发或集成再分发需取得权利人书面许可）。第三方组件、开源语音模型与独立 FFmpeg 许可声明详见 [NOTICE](NOTICE)。

<div align="center">
  <br />
  <sub>如果言迹帮你在会议和面试中省下了心力，欢迎点一个 ⭐ Star 支持持续演进！</sub>
</div>
