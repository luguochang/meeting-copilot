# Windows 便携版与模型镜像部署

言迹的工作台由用户电脑上的 Python 服务提供，浏览器负责显示和收音。静态站点只分发安装文件、模型和帮助页面。部署到内网时，每台电脑各自运行便携版，共享同一个模型下载站即可。不要把带有个人会议数据的本地端口代理到公网。

| 使用场景 | 需要交付的文件 | 首次启动后 |
| --- | --- | --- |
| 普通办公电脑 | Windows x64 ZIP 和同名 `.sha256` | 在「离线能力」下载模型 |
| 无法访问外网的电脑 | 同上，另附经过校验的 X-ASR 原始压缩包 | 选择「导入本地模型包」 |
| 统一内网分发 | 同上，将模型原包放入受控静态站点 | 启动前指定镜像地址，再从「离线能力」下载 |

录音、转写和录音导入不需要 AI 密钥。远程纪要与副驾涉及文字出站，具体范围见[隐私与安全](privacy-and-security.md)。

## 1. 在干净工作区构建便携版

在 Windows 10/11 x64 上准备 Git、uv、Node.js 22.12+ 和 npm。构建器按 Windows CPython 3.13 的 DLL 与标准库布局收集依赖。使用锁文件分别安装后端、CPU 识别运行时和前端依赖，用户电脑无需再安装 Python、Node.js 或 PyTorch。

以下示例在待发布版本的仓库根目录运行。版本号是构建参数，请按实际发布版本填写。使用新的输出目录可保留旧版回滚包。

```powershell
$ErrorActionPreference = "Stop"
$version = "1.2.0"
$out = "artifacts/tmp/release-v$version/dist"
if (Test-Path -LiteralPath $out) { throw "输出目录已存在，请另选仓库内的新目录" }

uv python install 3.13
if ($LASTEXITCODE) { throw "Python 安装失败" }
uv sync --project code/web_mvp/backend --python 3.13 --frozen
if ($LASTEXITCODE) { throw "后端依赖安装失败" }
uv venv --python 3.13 code/asr_runtime/.venv-sherpa
if ($LASTEXITCODE) { throw "识别环境创建失败" }
uv pip install --python code/asr_runtime/.venv-sherpa/Scripts/python.exe --require-hashes -r code/asr_runtime/scripts/requirements-xasr-cpu.lock
if ($LASTEXITCODE) { throw "识别依赖安装或校验失败" }

npm.cmd --prefix code/web_mvp/frontend_v2 ci
if ($LASTEXITCODE) { throw "前端依赖安装失败" }
npm.cmd --prefix code/web_mvp/frontend_v2 run build
if ($LASTEXITCODE) { throw "前端构建失败" }
$py = ".\code\web_mvp\backend\.venv\Scripts\python.exe"
& $py -X utf8 tools/build_web_thin_bundle.py --version $version --output-dir $out
if ($LASTEXITCODE) { throw "打包或审计失败" }
```

[构建器](../tools/build_web_thin_bundle.py)会拒绝过期的前端产物，验证两个隔离运行时，并扫描压缩包内的禁入项。模型权重通过下一节的独立渠道交付。发布前核对三件套，建议另存校验结果与清单。

```powershell
$stem = Join-Path $out "talktrace-web-v$version-win-x64"
$manifest = Get-Content -LiteralPath "$stem.manifest.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$expected = ((Get-Content -LiteralPath "$stem.zip.sha256" -Raw).Trim() -split '\s+')[0]
$actual = (Get-FileHash -LiteralPath "$stem.zip" -Algorithm SHA256).Hash
if (-not $manifest.passed -or $manifest.version -ne $version -or
    $manifest.sha256 -ne $actual -or $actual -ne $expected -or
    $manifest.zip_bytes -ne (Get-Item -LiteralPath "$stem.zip").Length) {
  throw "校验失败，请勿发布"
}
$manifest.scan
```

检查 `scan` 各项为 0。将 ZIP 与 `.zip.sha256` 同名配对发布，保留 `.manifest.json` 用于审计。请一并保留随包许可证、第三方声明及 FFmpeg 的对应源码获取说明，见 [NOTICE](../NOTICE)。不要重新压缩一台已经运行过的用户电脑上的目录。

## 2. 准备与校验独立模型包

当前 X-ASR 960ms INT8 的原包大小为 133,895,831 字节（约 128 MiB），安装后的四个运行文件共 169,225,888 字节。安装时还需要临时下载、解压和校验空间。下载源和版本可在[模型目录清单](../code/web_mvp/backend/meeting_copilot_web_mvp/services/model_catalog.py)核对。

在联网设备上从上游取得原始文件。以下命令要求目标文件尚不存在。

```powershell
$name = "sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2"
$expectedModel = "0a92b798bd6801c333c7ce8aebf5ba769bfe7f3f3511699a67837b2288428603"
if (Test-Path -LiteralPath $name) { throw "请先选择空的下载目录" }
$source = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$name"
curl.exe --fail --location --output $name $source
if ($LASTEXITCODE) { throw "模型下载失败" }
if ((Get-Item -LiteralPath $name).Length -ne 133895831 -or
    (Get-FileHash -LiteralPath $name -Algorithm SHA256).Hash -ne $expectedModel) {
  throw "模型原包不匹配，请勿导入或分发"
}
```

- **离线安装**　把原始 `.tar.bz2` 连同便携包复制到目标电脑。打开「离线能力 → 导入本地模型包」，直接选择原包，不需要手动解压。
- **联网安装**　默认优先从主站加速源下载，失败后尝试 GitHub 官方源。也可在页面选择「仅 GitHub 官方源」。设置了自定义镜像时，以下一节的专用地址为准。
- **文件校验**　程序会校验 `encoder.int8.onnx`、`decoder.onnx`、`joiner.int8.onnx`、`tokens.txt`。四个 SHA-256 由[模型校验模块](../code/web_mvp/backend/meeting_copilot_web_mvp/asr/model_verification.py)固定。模型升级时应同时核对目录清单、运行文件摘要和[安装脚本](../website/public/install.ps1)的原包摘要。

## 3. 在内网托管模型

将原包原名放在静态站点的 `models/` 目录。若与 SPA 共用域名，可把以下片段放入静态站点已有的 HTTPS `server` 块，沿用该站点的 `root`。用 `nginx -t` 验证配置通过后再平滑重载。

```nginx
location ^~ /models/ {
    types { application/octet-stream bz2; }
    default_type application/octet-stream;
    max_ranges 1;
    send_timeout 180s;
    try_files $uri =404;
}
```

用内网实际地址替换示例域名。先检查响应，再完整下载到新的临时文件，复核第二节的摘要。缺失文件必须返回 404，不能回退到首页或登录页。

```powershell
$mirror = "https://models.example.org/models"
curl.exe --fail --head "$mirror/$name"
curl.exe --fail --range 0-1023 --dump-header - --output NUL "$mirror/$name"
```

完整请求应返回 200 和正确的 `Content-Length`，范围请求应返回 206 与 `Content-Range: bytes 0-1023/133895831`。下载站仅需读取静态文件，不需要访问任何工作台的数据目录。官网、发布清单和安装脚本的缓存策略见[官网部署指南](../website/DEPLOYMENT.md)。

在已解压的便携目录打开 PowerShell，启动一个新实例。该环境变量只影响当前进程及其子进程。

```powershell
$env:MEETING_COPILOT_MODEL_MIRROR_BASE_URL = "https://models.example.org/models"
& ".\启动言迹.bat"
```

镜像可填目录地址或以 `.tar.bz2` 结尾的完整文件地址，不可携带用户名、密码、查询参数或片段。**自定义镜像会独占自动下载来源**，页面选择官方源也不会使程序回退公网。恢复默认来源时先停服，在未设置该变量的新终端启动。镜像仅控制模型下载，不会替代 AI 服务地址。

## 4. 首次启动、升级与回滚

1. 用可信发布渠道的摘要核对 ZIP。完整解压至本机可写的短路径，双击 `启动言迹.bat`，保留启动窗口。未签名版本可能触发 SmartScreen，请核对来源后再决定是否运行。
2. 以启动窗口显示的地址为准。默认监听 `127.0.0.1:8765`，端口被占用时自动另选端口。可在启动前设置 `$env:TALKTRACE_PORT`。浏览器没有自动打开时，复制窗口中的地址并访问 `/workbench`。
3. 安装模型后确认「已启用（开会自动加载）」。用一段非敏感录音验证导入、转写、结束、回放和导出。需要 AI 时，进入「AI 设置」填写服务地址、模型和密钥，先保存配置，再测试连接。
4. 升级前先结束会议并确认已保存，双击同一目录的 `停止言迹.bat`，等待服务退出。仅关闭网页不会停服。备份整个 `data/`（可能含录音、配置和密钥）以及 `models/`，自定义模型目录则备份实际位置。
5. 将新版解压到新目录，在停服状态复制备份数据并核验权限。保留旧版和升级前快照，先验证历史会议、回放和新建。回滚时先停新版，再用旧版与升级前快照启动。不要让两个版本同时使用同一数据目录，不要把新版写过的数据库直接交给旧程序。

默认模型位于便携目录的 `models/sherpa-xasr-960/`。源码开发环境使用独立数据目录，详见[开发指南](development.md)和[启动器配置](../tools/thin_bundle/launcher.py)。
