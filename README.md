# 言迹 Talktrace · v1.2.0

**在电脑上免费转写中文会议，戴耳机也能听清对面。** 浏览器同时采集麦克风和会议声音，本机完成录音与识别。需要帮助时，实时副驾可以解释刚才的术语、梳理答题思路，或找出项目资料中的依据。

[官网](https://talktrace.codexai.club/) · [Windows 便携包](https://github.com/luguochang/meeting-copilot/releases/download/v1.2.0/talktrace-web-v1.2.0-win-x64.zip) · [校验文件](https://github.com/luguochang/meeting-copilot/releases/download/v1.2.0/talktrace-web-v1.2.0-win-x64.zip.sha256) · [更新记录](CHANGELOG.md) · [开发指南](docs/development.md)

![会议工作台和本地会议记录](docs/assets/release-v1.2.0/talktrace-v1.2-home.webp)

## 第一次使用

| 准备项 | 需要做什么 |
| --- | --- |
| Windows 10/11 x64 | 下载约 74 MiB 的 ZIP，完整解压到可写的新文件夹。已包含 Python 和推理运行时，无需安装 Node.js。 |
| 本地免费转写 | 双击 `启动言迹.bat`，在浏览器打开的工作台进入「离线能力」，下载约 128 MB 的中文语音模型。也可导入原始模型压缩包。 |
| 可选 AI | 在「AI 设置」填写服务地址、模型和自己的 API Key，先点「保存配置」，再点「测试连接」。支持 DeepSeek 官方和 OpenAI 兼容的 Chat Completions、Responses 服务。 |

录音与中文转写 **100% 在本机完成**，不收取云端识别费用。模型就绪后可以断网录音、回放、转写和导入 WAV、MP3、M4A。按需加载的 X-ASR 960ms INT8 模型在会后空闲时自动释放。

远程 AI 会收到必要的文字、提问或所选资料，可能产生费用。涉及敏感内容时先确认授权和当前配置，参阅[隐私与安全](docs/privacy-and-security.md)。

### 用 PowerShell 安装

先核对[安装脚本](https://talktrace.codexai.club/install.ps1)来源和内容。下列命令下载并执行官网当前 Windows 安装程序，默认准备应用、模型并启动。需要固定版本时请使用上方 ZIP。

```powershell
irm https://talktrace.codexai.club/install.ps1 | iex
```

手动安装时可在下载目录计算 SHA-256，与同名 `.sha256` 中的 64 位摘要逐字符核对。当前便携包未签名，SmartScreen 可能提醒。来源或校验不符时停止运行。

```powershell
Get-FileHash -Algorithm SHA256 .\talktrace-web-v1.2.0-win-x64.zip
Get-Content .\talktrace-web-v1.2.0-win-x64.zip.sha256
```

## 从开会到下次跟进

### 让副驾听清双方

线下开会选「仅麦克风」。网页会议或在线面试选「麦克风 + 会议声音」。在新版 Edge 或 Chrome 里选择会议标签页并勾选共享音频。桌面会议软件可尝试共享整个屏幕与系统音频，具体取决于浏览器和系统。停止共享时，麦克风继续录制。请先征得参会者同意。

配置好 AI 后，内置的**纯 Python 流式实时副驾**可以在发言间隙给出分点解答，也能按你的要求回顾刚才的讨论、建议追问、组织回应或解释新概念。可以暂停自动监听，保留手动提问。

![双路收音下的本地转写和实时副驾](docs/assets/release-v1.2.0/talktrace-v1.2-live.webp)

### 选中一句话，接着问

选中转写内容，在「询问 AI」中解释术语、比较方案或继续追问。遇到数字、时间和负责人时，先核对本场发言与引用资料。

![选中会议文字后查看解释与追问](docs/assets/release-v1.2.0/talktrace-v1.2-explain.webp)

### 会后核对结果

点击「结束并整理」，确认录音和文字已保存。复盘页可以核对纪要、决策和待办，在「会中建议与问答」找回副驾卡片，也能回放录音或导出 Markdown、DOCX、JSON。

![会后复盘与会议纪要](docs/assets/release-v1.2.0/talktrace-v1.2-review.webp)

### 让资料在下一场会继续有用

在两栏笔记里新建、编辑或收藏副驾建议，点「加入项目资料」。资料库的三个页签分别管理项目资料、关联会议、决策与待办。可读文件解析成功后默认生效，支持 SQLite FTS5 本地全文检索。点「为此项目开始会议」，下一场会就能带上这个项目。

![从笔记归入项目的资料与三栏资料库](docs/assets/release-v1.2.0/talktrace-v1.2-library.webp)

## 保存、退出和升级

- 以启动窗口显示的回环地址为准。关闭浏览器后服务可能仍在运行，退出请双击同目录的 `停止言迹.bat`。
- 升级前先停服，备份 `data/` 和 `models/`。新版本解压到新目录，保留旧版和升级前的备份。转交他人时仅分享原始发行包。
- [部署、模型镜像与升级](docs/deployment.md) · [安全问题私密报告](SECURITY.md) · [一般问题反馈](https://github.com/luguochang/meeting-copilot/issues)

## 参与开发

[系统架构](docs/architecture.md)给出四个可执行的扩展示例。[贡献指南](CONTRIBUTING.md)列出开发环境、回归命令和评审要求。

| 扩展点 | 实现入口 |
| --- | --- |
| 本地 ASR 引擎 | [策略与注册表](code/web_mvp/backend/meeting_copilot_web_mvp/asr/registry.py) |
| LLM 协议 | [请求和响应适配器](code/web_mvp/backend/meeting_copilot_web_mvp/llm/adapters/) |
| 实时副驾技能 | [工具注册表与选择管线](code/web_mvp/backend/meeting_copilot_web_mvp/services/copilot_tools_registry.py) |
| 前端领域模块 | [类型、客户端、状态与界面](code/web_mvp/frontend_v2/src/) |

## 许可

第一方代码适用 [Talktrace Source License](LICENSE)，允许个人开发、测试、教育及内部评估。再分发、公开托管、商业分发或集成至其他产品须先取得权利人书面许可。第三方依赖、模型与 FFmpeg 分别适用各自许可，详见 [NOTICE](NOTICE)。
