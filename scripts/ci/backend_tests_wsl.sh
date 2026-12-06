#!/usr/bin/env bash
# Backend test run for the MesaAI self-hosted runner (WSL Ubuntu-22.04).
# CPU only: CUDA is hidden and a CPU build of PyTorch is installed, so this never touches the GPU that ComfyUI and
# other jobs use. Run from the repo root (the workflow does `wsl --cd <checkout>`).
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"
export CUDA_VISIBLE_DEVICES=""
SRC="$(pwd)"
CI_ROOT="${AIMM_CI_ROOT:-$HOME/ci}"
WORK="$CI_ROOT/work"
mkdir -p "$CI_ROOT"

# 1) Copy the checkout onto the Linux filesystem (the Windows drive is slow from WSL).
rm -rf "$WORK"; mkdir -p "$WORK"
tar -C "$SRC" --exclude=./.git --exclude=./frontend/node_modules --exclude=./frontend/dist \
    --exclude=./venv --exclude=./.venvs --exclude=./.vendor --exclude='*.mp4' -cf - . | tar -C "$WORK" -xf -

# 2) Cached CPU-only venv, rebuilt only when the requirements change. The two newest venvs are kept.
KEY="$(cat "$WORK/requirements.txt" "$WORK/requirements-dev.txt" | sha256sum | cut -c1-12)"
VENV="$CI_ROOT/venv-$KEY"
if [ ! -x "$VENV/bin/python" ]; then
  echo "Building CI venv $VENV (CPU PyTorch)"
  rm -rf "$VENV"
  uv venv -q --python 3.11 "$VENV"
  uv pip install -q --python "$VENV/bin/python" --index-strategy unsafe-best-match \
      --extra-index-url https://download.pytorch.org/whl/cpu "torch==2.11.0" -r "$WORK/requirements-dev.txt"
  ls -dt "$CI_ROOT"/venv-* | tail -n +3 | xargs -r rm -rf
fi

# 3) Tests
cd "$WORK"
"$VENV/bin/python" -c "import torch; print('torch', torch.__version__, 'cuda available:', torch.cuda.is_available())"
"$VENV/bin/python" -m pytest backend/tests -q -p no:cacheprovider
