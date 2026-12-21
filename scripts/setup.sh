#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON="${QWEN_TTS_PYTHON:-$HOME/qwen-tts-env/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
  echo "Python not found: $PYTHON. Set QWEN_TTS_PYTHON to a compatible Apple Silicon Python environment." >&2
  exit 1
fi
mkdir -p .runtime/vendor .runtime/pip-cache
export PYTHONDONTWRITEBYTECODE=1
"$PYTHON" -c 'from importlib.metadata import version; assert version("mlx") == "0.33.0" and version("mlx-audio") == "0.6.12"; import markdown_it' || {
  echo "Install mlx==0.33.0, mlx-audio==0.6.12 and markdown-it-py==4.4.0 in your chosen Python environment first." >&2
  exit 1
}
if ! PYTHONPATH="$PWD/.runtime/vendor" "$PYTHON" -c 'import webview; import WebKit; from importlib.metadata import version; assert version("pywebview") == "6.1"'; then
  "$PYTHON" -m pip install --target .runtime/vendor --cache-dir .runtime/pip-cache 'pywebview==6.1'
fi
printf '%s\n' "$PYTHON" > .runtime/python-path
