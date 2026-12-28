# 言迹 Talktrace · Windows v1.1.0

**本地免费实时转写 · 录音导入 · 可选 AI 校对与纪要 · 轻量 SQLite 项目资料库闭环**

[官网](https://talktrace.codexai.club/) · [使用指南](https://talktrace.codexai.club/docs) · [更新日志](https://talktrace.codexai.club/changelog) · [GitHub](https://github.com/luguochang/meeting-copilot) · [反馈问题](https://github.com/luguochang/meeting-copilot/issues)

- **约 74 MB** · Windows x64 便携 ZIP，内置运行环境，解压即用，无需 PyTorch、Node.js 或向量数据库。
- **约 128 MB** · 按需安装免费本地语音模型 `X-ASR 960ms INT8`，实时转写与 WAV / MP3 / M4A 导入共用。
- **闲置 < 100 MB** · 会中约 600 MB，会后自动释放语音模型，8 GB 内存轻薄本可用。
- **默认 100% 本地** · 录音、转写和项目资料留在自己的电脑。本地转写无需密钥。

## Windows 3 分钟上手

| [直接下载 ZIP · v1.1.0](https://github.com/luguochang/meeting-copilot/releases/download/v1.1.0/talktrace-web-v1.1.0-win-x64.zip) | 一行命令 / 复制给 AI 安装 |
| --- | --- |
| 完整解压到新文件夹，双击 `启动言迹.bat`。 | 任选下方一种方式，自动下载、安装到 `%USERPROFILE%\Talktrace` 并启动。 |

**在 PowerShell 运行**（可先[查看安装脚本](https://talktrace.codexai.club/install.ps1)，确认信任后再运行）

```powershell
irm https://talktrace.codexai.club/install.ps1 | iex
```

**或复制给能在本机执行命令的 AI**（Claude / Codex / Cursor）

```text
请帮我运行 irm https://talktrace.codexai.club/install.ps1 | iex 安装并启动「言迹」免费本地 AI 会议助手，安装完成后告诉我本机访问地址。
```

保留启动窗口，浏览器会自动打开工作台。在「离线能力」确认语音模型已就绪，尚未安装时点「在线下载」。取得参会者同意后点「开始会议」，或直接「导入录音」。只录音和转写无需密钥，想生成纪要再按[指南连接 AI](https://talktrace.codexai.club/docs#provider)。

<details>
<summary>进阶校验（可选）</summary>

本版尚未签名，Windows SmartScreen 可能提示风险。请先确认文件来自官方发布页。要核对 SHA-256，请在 ZIP 所在目录保存[同名校验文件](https://github.com/luguochang/meeting-copilot/releases/download/v1.1.0/talktrace-web-v1.1.0-win-x64.zip.sha256)，保留两个原文件名，再在该目录打开 PowerShell 运行以下命令。

```powershell
$zip = "talktrace-web-v1.1.0-win-x64.zip"
$expected = ((Get-Content -LiteralPath "$zip.sha256" -First 1) -split '\s+')[0]
(Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -eq $expected
```

显示 `True` 表示校验值一致。显示 `False` 或报错时请勿运行，核对文件名和来源，重新下载后再试。

</details>

## 从本次讨论到下次会议

以下五张截图均来自 v1.1.0 便携版的隔离环境，使用公开演示数据。转写来自本地识别，AI 回答和纪要使用示例文案。

### 会议记录 · 找到同一项目的讨论

从首页发起会议、导入录音，或按项目和状态筛选历史记录。

![会议记录工作台，按新版本发布项目筛选会议](docs/assets/release-v1.1.0/talktrace-v1.1-home.webp)

### 会中 · 核对回答依据

例如，问「上次会议决定先向多少用户开放？」点击回答下方的「资料原文」或「资料摘要」徽标，查看引用片段和资料版本。

![左侧分段实时转写，右侧询问 AI 展开资料原文](docs/assets/release-v1.1.0/talktrace-v1.1-live.webp)

### 会后 · 复核并归档

核对人名、金额、决定与截止时间，保存人工终稿。可导出 Markdown、DOCX 或 JSON，也可以用「归档到项目」将确认过的文稿加入资料库。

![会议复盘中的发布决定、分工、下一次确认与归档到项目入口](docs/assets/release-v1.1.0/talktrace-v1.1-review.webp)

### 资料库 · 接着上次的进度开会

在「项目资料」查看摘要与关键词，从「关联会议」回到原始记录。下次会前选择同一项目，就能看到「项目背景与上次遗留」简报，核对上次决定、未完成待办和本次要引用的资料。项目资料使用本机 SQLite FTS5 全文检索。

![资料库中的项目、资料列表、验收清单摘要与关键词](docs/assets/release-v1.1.0/talktrace-v1.1-library.webp)

### 离线能力 · 一次安装，两种转写

约 128 MB 是模型压缩包的下载大小，安装后占用约 161 MB。这里可以查看两种转写的状态、修改模型位置或立即释放模型。图中目录仅为示例。

![离线能力页显示 X-ASR 960ms INT8、实时转写与导入录音均已就绪](docs/assets/release-v1.1.0/talktrace-v1.1-capabilities.webp)

## 设备、隐私与备份

- **机器要求**　Windows 10/11 x64，推荐 8 GB 及以上内存，无需独显。便携版自带 Python。内存参考分别为闲置后端和会中语音进程的近似占用，浏览器另计，实际占用随环境变化。
- **本机处理**　服务默认仅监听 `127.0.0.1`。装好模型后可断网录音、识别和导入文件，无需 API Key，不上传声音。
- **远程 AI**　只有配置并启用远程 AI 时，才会将相应的会议文字、提问与选定资料片段发给你选择的服务商。请先确认资料允许外发。连接测试和模型调用都可能按量计费。
- **停止与备份**　结束会议，确认录音和文字已保存，再双击 `停止言迹.bat`。仅关闭网页不会停止服务。停服后备份便携目录中的 `data/` 和 `models/`，自定义模型位置则备份实际目录。`data/` 可能包含录音、文稿及已保存的密钥，请妥善保管。

## 常见问题 FAQ

**浏览器没自动打开怎么办？**

复制启动窗口打印的本机地址到浏览器。默认端口为 `8765`，若被占用，便携版会另选可用端口。请以窗口显示为准。

**模型下载很慢，或者会议电脑不能联网怎么办？**

在「离线能力」选择「仅 GitHub 官方源」，或展开「手动下载地址」，用另一台电脑下载原始压缩包，拷回后选择「导入本地模型包」。言迹会逐一校验四个模型文件的 SHA-256。

**为什么线上会议只录到自己的声音？**

浏览器麦克风只能录到它听见的声音，戴耳机时往往听不到远端发言。先试录并回放。需要完整对话时，可在获得同意后导入会议软件保存的录音。

**有文字，为什么没有 AI 纪要？**

本地转写与远程整理分开运行。打开「AI 设置」检查密钥和模型。DeepSeek 官方服务地址为 `https://api.deepseek.com`。使用中转时，按服务商说明选择 Chat Completions 或 Responses，保存后再测试。若会议没有有效文字，请先回放录音、核对收音情况。

更多帮助见工作台左下角「使用指引」。提交 [GitHub Issues](https://github.com/luguochang/meeting-copilot/issues) 前，请移除诊断信息和截图中的会议内容、个人信息、路径与密钥。

## 许可与第三方声明

第一方源码适用 [Talktrace Source License](LICENSE)，允许个人开发、测试、教育和内部评估。再分发、公开托管、商业分发或集成到其他产品前须取得权利人书面许可。

随包的 `sherpa-onnx` 与按需下载的 `X-ASR 960ms INT8` 均采用 Apache-2.0。模型权重单独安装。`imageio-ffmpeg` Python 封装采用 BSD-2-Clause，随包独立运行的 FFmpeg 7.1 二进制采用 GPL-3.0-or-later。组件清单、许可文本和上游源码信息见 [NOTICE](NOTICE)。

官网已迁至 [talktrace.codexai.club](https://talktrace.codexai.club/)，旧域名 `meeting.codexai.club` 仅作迁移期兼容入口。

[作者的 CSDN 博客](https://blog.csdn.net/luguochang) · [AI 赞助商 CodexAI](https://codexai.club/)

## 开发者从源码运行

<details>
<summary>展开 Windows x64 开发环境与便携包构建步骤</summary>

使用 [main 分支](https://github.com/luguochang/meeting-copilot/tree/main)。准备 Git、uv 和 Node.js 22.12+（含 npm）。以下 PowerShell 命令为后端及 CPU 语音运行时分别创建 Python 3.13 环境，Node.js 仅用于前端构建。

```powershell
git clone --branch main https://github.com/luguochang/meeting-copilot.git
Set-Location meeting-copilot

uv python install 3.13
uv sync --project code/web_mvp/backend --python 3.13 --frozen
uv venv --python 3.13 code/asr_runtime/.venv-sherpa
uv pip install --python code/asr_runtime/.venv-sherpa/Scripts/python.exe --require-hashes -r code/asr_runtime/scripts/requirements-xasr-cpu.lock

npm.cmd --prefix code/web_mvp/frontend_v2 ci
npm.cmd --prefix code/web_mvp/frontend_v2 run build

$py = ".\code\web_mvp\backend\.venv\Scripts\python.exe"
& $py -X utf8 tools/web_quality.py start --profile live
```

启动成功后打开 [本机工作台](http://127.0.0.1:8765/workbench)，首次在「离线能力」中安装模型。结束会议后，在同一 PowerShell 窗口停服。如需本地构建 Windows 便携包，再执行最后一条命令。

```powershell
& $py -X utf8 tools/web_quality.py stop --profile live
& $py -X utf8 tools/build_web_thin_bundle.py --version 1.1.0
```

产物在 `artifacts/tmp/release-v1.1.0/dist/`，包含 ZIP、`.zip.sha256` 和 `.manifest.json`。源码环境的会议数据默认保存在 `data/local_runtime/web-quality/`，与便携版目录分开。

</details>
