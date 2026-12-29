#!/bin/bash
# 言迹 macOS Apple Silicon 预览版。使用源码安装，不需要管理员权限。
set -euo pipefail

fail() {
  printf '安装已停止。%s\n' "$1" >&2
  exit 1
}

main() {
  [[ "$(uname -s)" == Darwin ]] || fail '请在 macOS 上运行。'
  [[ "$(uname -m)" == arm64 ]] || fail '目前仅支持 Apple Silicon，请使用原生终端并关闭 Rosetta。'

  local tool
  for tool in git uv node npm; do
    command -v "$tool" >/dev/null 2>&1 || fail "缺少 $tool，请先安装 Git、uv 和 Node.js 22.12 以上版本（含 npm）。"
  done
  git --version >/dev/null 2>&1 || fail '请先安装并启用 Xcode 命令行工具。'
  node -e 'const [major, minor] = process.versions.node.split(".").map(Number)
    process.exit(process.arch === "arm64" && (major > 22 || (major === 22 && minor >= 12)) ? 0 : 1)' ||
    fail '请使用 Apple Silicon 版 Node.js 22.12 或更新版本。'

  local dir="${HOME:?未找到用户主目录}/Talktrace"
  [[ ! -e "$dir" && ! -L "$dir" ]] || fail "$dir 已存在。为保护原有文件，请先检查该目录。"
  umask 077
  unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV
  local version='v1.2.1'
  printf '正在下载言迹 %s 源码至 %s…\n' "$version" "$dir"
  GIT_TERMINAL_PROMPT=0 git clone --depth 1 --single-branch --branch "$version" \
    https://github.com/luguochang/meeting-copilot.git "$dir"
  cd "$dir"
  [[ "$(git rev-parse HEAD)" == "$(git rev-parse "refs/tags/$version^{commit}")" ]] ||
    fail '源码与指定的发布标签不一致。'

  printf '正在准备 Python 3.13 和本地语音识别环境…\n'
  uv python install 3.13
  uv sync --project code/web_mvp/backend --python 3.13 --frozen --no-dev
  local voice=code/asr_runtime/.venv-sherpa
  uv venv --python 3.13 "$voice"
  # 仓库的 CPU 锁文件只收录 Windows 轮子的哈希。这里安装同版本的 macOS 二进制包。
  uv pip install --python "$voice/bin/python" --only-binary :all: \
    'numpy==2.5.5' 'sherpa-onnx==2.0.4' 'sherpa-onnx-core==2.0.4'
  "$voice/bin/python" -I -c 'import numpy, sherpa_onnx'

  printf '正在构建工作台…\n'
  npm --prefix code/web_mvp/frontend_v2 ci
  npm --prefix code/web_mvp/frontend_v2 run build

  cat > 启动言迹.command <<'START'
#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$PWD/code/web_mvp/backend/.venv/bin:$PATH"
code/web_mvp/backend/.venv/bin/python -X utf8 tools/web_quality.py start --profile live
printf '本机访问地址为 http://127.0.0.1:8765/workbench\n'
open 'http://127.0.0.1:8765/workbench'
START

  cat > 停止言迹.command <<'STOP'
#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
code/web_mvp/backend/.venv/bin/python -X utf8 tools/web_quality.py stop --profile live
STOP

  chmod u+x 启动言迹.command 停止言迹.command
  printf '已安装至 %s。以后可双击「启动言迹.command」，保存会议后双击「停止言迹.command」。\n' "$dir"
  printf '首次转写前，请在「离线能力 → 一键下载」安装约 128 MB 的语音模型。\n'
  ./启动言迹.command
}

# 整段函数接收完成后才开始安装，避免子进程读取管道里剩余的脚本。
main </dev/null
