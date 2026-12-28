# 言迹 Talktrace 官网与 Windows v1.1.0 便携版第三方声明

第一方源码适用 [Talktrace Source License](../LICENSE)。第三方代码、二进制、字体、图标及模型分别适用各自的许可。便携版的组件范围和许可文本位置见 [NOTICE](../NOTICE)。

## 官网

| 用途 | 项目 | 许可 |
| --- | --- | --- |
| 网页渲染 | [React、React DOM](https://github.com/facebook/react) | MIT |
| 页面路由 | [React Router、React Router DOM](https://github.com/remix-run/react-router) | MIT |
| 图标 | [Lucide React](https://github.com/lucide-icons/lucide) | ISC，源自 Feather 的图标适用 MIT |
| 网页字体 | [Noto Sans SC](https://github.com/notofonts/noto-cjk/tree/main/Sans) | [SIL Open Font License 1.1](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE) |
| 构建与检查 | [Vite](https://github.com/vitejs/vite)、[Vite React 插件](https://github.com/vitejs/vite-plugin-react)、[Oxlint](https://github.com/oxc-project/oxc) | MIT |
| 类型检查 | [TypeScript](https://github.com/microsoft/TypeScript) | Apache-2.0 |

官网字体文件 [talktrace-sans-sc.woff2](public/fonts/talktrace-sans-sc.woff2) 来自 Noto Sans SC 可变字体。项目通过[字体子集脚本](scripts/subset-font.sh)提取网页所需字符与 400–750 字重范围，转换为 WOFF2，在样式中称为 Talktrace Sans。字体子集沿用 [OFL-1.1](licenses/Noto-CJK-LICENSE.txt)。部署及再分发时请保留字体版权、许可与各软件包附带的声明。官网构建工具无需用户另行安装。

## Windows x64 便携包

约 74 MB 的 ZIP 内置运行环境。解压后的 `LICENSE`、`NOTICE`、`runtime/base/LICENSE.txt`、各 Python 包的 `.dist-info/` 和 `third-party/` 保留相应许可文本与声明。

| 组件 | 许可 |
| --- | --- |
| [CPython 3.13](https://github.com/python/cpython/tree/3.13) | PSF-2.0 与随附许可 |
| FastAPI、Pydantic、sounddevice | MIT |
| Starlette、Uvicorn、HTTPX、pypdf | BSD-3-Clause |
| structlog | MIT 或 Apache-2.0 |
| python-multipart、websocket-client | Apache-2.0 |
| [sherpa-onnx、sherpa-onnx-core](https://github.com/k2-fsa/sherpa-onnx) | Apache-2.0 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | MIT，见 [ONNX-Runtime-MIT.txt](../tools/thin_bundle/third-party/ONNX-Runtime-MIT.txt) |
| [NumPy](https://github.com/numpy/numpy) | BSD-3-Clause 与随附许可 |
| [imageio-ffmpeg 0.6.0](https://github.com/imageio/imageio-ffmpeg) | BSD-2-Clause，限 Python 封装库 |

PortAudio 和工作台前端依赖的版权与许可保留在 [ThirdPartyNotices.txt](../tools/thin_bundle/third-party/ThirdPartyNotices.txt)。

### FFmpeg 可执行文件

随包的 imageio-ffmpeg 包含独立执行的 FFmpeg 7.1 essentials 构建，由 [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) 提供，用于本地音频转换。版权所有 © 2000–2024 FFmpeg 开发者。该构建启用了 `--enable-gpl` 和 `--enable-version3`，适用 GPL-3.0-or-later。运行该程序的 `-L` 或 `-buildconf` 选项可查看许可和构建参数。

- [FFmpeg 7.1 上游源码](https://ffmpeg.org/releases/ffmpeg-7.1.tar.xz) · [FFmpeg 许可说明](https://ffmpeg.org/legal.html) · [随包 GPL-3.0 全文](../tools/thin_bundle/third-party/FFmpeg-GPL-3.0.txt)
- 该二进制的 SHA-256 见根目录 [NOTICE](../NOTICE)。再分发时请按 GPL 第 6 条提供对应版本的完整源码获取方式，包括相关链接库、必要补丁及构建脚本。仅有上游源码链接不能证明已满足此要求。

## 单独安装的语音模型

[X-ASR 960ms INT8](https://github.com/Gilgamesh-J/X-ASR) 模型适用 Apache-2.0，模型权重不在 ZIP 内。用户按需下载约 128 MB 的模型包，可使用主站加速、[GitHub 官方模型发布页](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models)或从本地导入。安装时核对 4 个必要文件的 SHA-256，实时转写和导入录音共用同一份模型。
