#!/usr/bin/env bash
# ============================================================================
# AI Movie Maker installer for Ubuntu 22.04+ and WSL 2 on a Windows host
# PRD addendum v1.4 INSTALL-01 to INSTALL-05 (amended by v1.5 B7: venvs h3, audio, import; upscale added by B11).
#
#   scripts/install.sh [--root DIR] [--skip-apt] [--skip-venvs] [--skip-upscaler] [--skip-pe] [--skip-frontend]
#                      [--dry-run] [--models all|none|<comma list>] [--skip-models] [--skip-h3-convert]
#   scripts/install.sh --redis-only      install or upgrade native Redis and stop there (needs root)
#   REDIS_SERIES=7.4 (default) picks the Redis release line that apt is pinned to.
#   --env-root DIR (or ENV_ROOT) keeps the Python environments in DIR and links them into the install root. Use a
#   folder on the Linux filesystem when the install root is on a Windows drive under /mnt/.
#
# Installs and starts native redis-server (no Docker, no Memurai), ffmpeg and rsync; creates the app venv and the
# engine venvs .venvs/h3, .venvs/audio, .venvs/import, .venvs/upscale (with the LightX2V source at a pinned commit in
# .vendor/LightX2V, for the RelayVSR upscaler) and .venvs/pe (SGLang for the MiniMax-H3-Image prompt expander, with the
# CUDA 13.0 toolkit it compiles kernels with); installs the pinned requirements; builds the frontend; creates
# .env (mode 0600) from .env.example; runs Alembic migrations; seeds the bootstrap Admin and the model packs.
# On a Windows host run it inside WSL 2 (Ubuntu), never from PowerShell.
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SKIP_APT=false; SKIP_VENVS=false; SKIP_UPSCALER=false; SKIP_PE=false; SKIP_FRONTEND=false; DRY_RUN=false; REDIS_ONLY=false
MODELS="all"; SKIP_H3_CONVERT=false   # foundation model downloads (LoRAs are never downloaded)
REDIS_SERIES="${REDIS_SERIES:-7.4}"   # the spec names Redis 7 (v1 3.4); 7.4 is its last release line
ENV_ROOT="${ENV_ROOT:-}"              # where venv, .venvs and .vendor really live; empty = inside the install root
while [[ $# -gt 0 ]]; do
    case "$1" in
        --root) ROOT="$2"; shift 2 ;;
        --skip-apt) SKIP_APT=true; shift ;;
        --skip-venvs) SKIP_VENVS=true; shift ;;
        --skip-upscaler) SKIP_UPSCALER=true; shift ;;
        --skip-pe) SKIP_PE=true; shift ;;
        --skip-frontend) SKIP_FRONTEND=true; shift ;;
        --dry-run) DRY_RUN=true; shift ;;
        --redis-only) REDIS_ONLY=true; shift ;;
        --models) MODELS="$2"; shift 2 ;;
        --models=*) MODELS="${1#--models=}"; shift ;;
        --skip-models) MODELS="none"; shift ;;
        --skip-h3-convert) SKIP_H3_CONVERT=true; shift ;;
        --env-root) ENV_ROOT="$2"; shift 2 ;;
        -h|--help) sed -n 2,18p "$0"; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
fail()  { echo -e "${RED}[ERROR]${NC} $*" >&2; exit 1; }
run()   { if $DRY_RUN; then echo "  + $*"; else "$@"; fi; }
SUDO=""; [[ $EUID -ne 0 ]] && SUDO="sudo"

is_wsl() { grep -qi microsoft /proc/version 2>/dev/null; }

# INSTALL-03: warn when the install root or a model root sits on a Windows drive through /mnt/.
warn_mnt() {
    local label="$1" path="$2"
    if [[ -n "$path" && "$path" == /mnt/* ]]; then
        warn "$label is under /mnt/ ($path). Reads from a Windows drive through WSL are slow for multi-gigabyte"
        warn "  weights; the WSL Linux filesystem (for example ~/aimm or /opt/aimoviemaker) is faster."
    fi
}

env_value() {  # value of KEY in .env, empty if unset
    [[ -f "$ROOT/.env" ]] || return 0
    grep -E "^\s*$1\s*=" "$ROOT/.env" | tail -1 | cut -d= -f2- | tr -d '"' | tr -d "'" | xargs || true
}

echo ""
echo "==========================================="
echo "   AI Movie Maker installer"
echo "==========================================="
info "Install root: $ROOT"
cd "$ROOT"
[[ -f backend/main.py ]] || fail "$ROOT does not look like the AI Movie Maker repository."
if ! grep -qi ubuntu /etc/os-release 2>/dev/null; then
    warn "This installer targets Ubuntu 22.04+ (including WSL 2). Continuing anyway."
fi
if is_wsl; then
    info "WSL 2 detected. The app, Redis and the workers all run inside this Ubuntu."
    info "WSL limits its memory by default; large model imports (37 to 60 GB) need more. Raise it in"
    info "  %UserProfile%\\.wslconfig, for example:  [wsl2]  memory=52GB  swap=96GB   then run: wsl --shutdown"
fi
warn_mnt "The install root" "$ROOT"

# ---------------------------------------------------------------------------
# 1. System packages: native Redis (INSTALL-02), ffmpeg, rsync, Python, Node
# ---------------------------------------------------------------------------
# The spec asks for Redis 7 (v1 3.4). Ubuntu 22.04 ships 6.0, so add the official Redis APT source when the
# candidate package is not on the wanted release line, and pin apt to that line: the official source also carries
# Redis 8, which the app's pinned client libraries were not tested against. Still a native package: no Docker.
ensure_redis_source() {
    local cand
    cand="$(apt-cache policy redis-server 2>/dev/null | awk '/Candidate:/{print $2}' | sed -E 's/^[0-9]+://')"
    if [[ "$cand" != "$REDIS_SERIES".* ]]; then
        info "Adding the official Redis APT source (candidate package: ${cand:-none}; wanted: $REDIS_SERIES.x)..."
        run $SUDO apt-get install -y -qq curl gpg lsb-release
        run bash -c "curl -fsSL https://packages.redis.io/gpg | $SUDO gpg --dearmor --yes -o /usr/share/keyrings/redis-archive-keyring.gpg"
        run bash -c "echo 'deb [signed-by=/usr/share/keyrings/redis-archive-keyring.gpg] https://packages.redis.io/deb $(lsb_release -cs 2>/dev/null || echo jammy) main' | $SUDO tee /etc/apt/sources.list.d/redis.list >/dev/null"
    fi
    # Priority 1001 keeps apt on this release line even when a newer one is offered.
    local pin="Package: redis redis-server redis-tools redis-sentinel
Pin: version 6:${REDIS_SERIES}.*
Pin-Priority: 1001"
    info "Pinning apt to Redis $REDIS_SERIES.x (/etc/apt/preferences.d/aimm-redis)"
    if $DRY_RUN; then echo "  + write /etc/apt/preferences.d/aimm-redis: Pin: version 6:${REDIS_SERIES}.*"
    else echo "$pin" | $SUDO tee /etc/apt/preferences.d/aimm-redis >/dev/null; fi
}

if ! $SKIP_APT; then
    ensure_redis_source
    run $SUDO apt-get update -qq
    # dpkg keeps a redis.conf that was edited; an untouched one is replaced by the new release's defaults.
    info "Installing Redis $REDIS_SERIES.x (a redis.conf you edited is kept)..."
    run $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq redis-server redis-tools \
        -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold
    if ! $REDIS_ONLY; then
        info "Installing system packages (ffmpeg, rsync, python3.11, nodejs)..."
        run $SUDO apt-get install -y -qq ffmpeg rsync python3.11 python3.11-venv python3.11-dev \
            build-essential git curl
        if ! command -v node &>/dev/null; then
            run $SUDO apt-get install -y -qq nodejs npm
        fi
    fi
fi

# ---------------------------------------------------------------------------
# 2. Start Redis natively (INSTALL-02, INSTALL-04). No Docker.
# ---------------------------------------------------------------------------
redis_version_note() {
    local v; v="$(redis-server --version 2>/dev/null | sed -nE 's/.*v=([0-9]+)[.]([0-9.]+).*/\1.\2/p')"
    if [[ "${v%%.*}" =~ ^[0-9]+$ && "${v%%.*}" -lt 7 ]]; then
        warn "Redis $v is running; the spec asks for Redis 7. Re-run this installer without --skip-apt to upgrade."
    fi
}
restart_redis() {
    if [[ "$(ps -p 1 -o comm= 2>/dev/null)" == "systemd" ]]; then run $SUDO systemctl restart redis-server
    else run $SUDO service redis-server restart; fi
}
start_redis() {
    if redis-cli ping &>/dev/null; then
        # After an upgrade the old server may still be the one answering: restart it so the new binary runs.
        local live inst
        live="$(redis-cli info server 2>/dev/null | tr -d '\r' | sed -nE 's/^redis_version:([0-9.]+).*/\1/p')"
        inst="$(redis-server --version 2>/dev/null | sed -nE 's/.*v=([0-9.]+).*/\1/p')"
        if [[ -n "$live" && -n "$inst" && "$live" != "$inst" ]]; then
            info "Redis $live is running but $inst is installed: restarting it"
            restart_redis
            $DRY_RUN || for _ in 1 2 3 4 5; do redis-cli ping &>/dev/null && break; sleep 1; done
        fi
        info "Redis: running"; redis_version_note; return
    fi
    if [[ "$(ps -p 1 -o comm= 2>/dev/null)" == "systemd" ]]; then
        run $SUDO systemctl enable --now redis-server
    else
        run $SUDO service redis-server start   # WSL without systemd
    fi
    $DRY_RUN && return
    for _ in 1 2 3 4 5; do redis-cli ping &>/dev/null && { info "Redis: started"; return; }; sleep 1; done
    fail "Redis did not start. Check: sudo service redis-server status"
}
if command -v redis-server &>/dev/null || $DRY_RUN; then start_redis; else fail "redis-server is not installed."; fi
if $REDIS_ONLY; then
    info "Redis only, done. Installed: $(redis-server --version 2>/dev/null | sed -nE 's/.*v=([0-9.]+).*/\1/p'). Running: $(redis-cli info server 2>/dev/null | tr -d '\r' | sed -nE 's/^redis_version:([0-9.]+).*/\1/p')."
    exit 0
fi

# ---------------------------------------------------------------------------
# 3. Python environments (INSTALL-01; v1.5 B7-03: h3, audio, import)
# ---------------------------------------------------------------------------
PY="$(command -v python3.11 || command -v python3)"
# INSTALL-03: with the install root on a Windows drive (/mnt/...), Python starts slowly from there, because an
# environment is tens of thousands of small files. --env-root DIR (or ENV_ROOT) keeps venv, .venvs and .vendor in DIR,
# on the Linux filesystem, and links them into the install root so every path in the app stays the same.
link_env_dirs() {
    [[ -z "$ENV_ROOT" ]] && return 0
    info "Python environments live in $ENV_ROOT (linked into the install root)"
    run mkdir -p "$ENV_ROOT/.venvs" "$ENV_ROOT/.vendor"
    local name
    for name in venv .venvs .vendor; do
        if [[ -L "$ROOT/$name" ]]; then continue; fi
        if [[ -e "$ROOT/$name" ]]; then
            warn "$ROOT/$name already exists and is not a link, so it stays where it is."
            continue
        fi
        run ln -s "$ENV_ROOT/$name" "$ROOT/$name"
    done
}
make_venv() {
    local dir="$1" reqs="$2" real
    real="$(readlink -m "$dir")"   # the real folder when $dir is a link whose target does not exist yet
    if $DRY_RUN && [[ -n "$ENV_ROOT" ]]; then real="${dir/#$ROOT/$ENV_ROOT}"; fi   # the links are not made in a dry run
    if [[ ! -x "$real/bin/python" ]]; then run "$PY" -m venv "$real"; fi
    run "$dir/bin/pip" install -q --upgrade pip
    run "$dir/bin/pip" install -q -r "$reqs"
}
if ! $SKIP_VENVS; then
    link_env_dirs
    info "App venv (venv/): API, Celery, migrations"
    make_venv "$ROOT/venv" "$ROOT/requirements/app.txt"   # requirements.txt plus the pinned PyTorch build
    info "Engine venvs (.venvs/h3, .venvs/audio, .venvs/import). The H3 stack is several GB."
    make_venv "$ROOT/.venvs/h3" "$ROOT/requirements/h3.txt"
    make_venv "$ROOT/.venvs/audio" "$ROOT/requirements/audio.txt"
    make_venv "$ROOT/.venvs/import" "$ROOT/requirements/import.txt"
    # SAM 3.1 masks (Phase 4 Note N7): the sam3 package is not on PyPI, so it comes from source at the commit that
    # was verified on the RTX 5090, into the audio venv. Its packages are pinned in requirements/audio.txt. The
    # weights are gated on Hugging Face and are not downloaded here.
    SAM3_REPO="https://github.com/facebookresearch/sam3.git"
    SAM3_COMMIT="31cb7e624e4fe95301b1be1d4e809111593d2e45"
    info "SAM 3 source (.vendor/sam3 at ${SAM3_COMMIT:0:7}) into the audio venv"
    if [[ ! -d "$ROOT/.vendor/sam3/.git" ]]; then
        run mkdir -p "$ROOT/.vendor"
        run git clone --quiet "$SAM3_REPO" "$ROOT/.vendor/sam3"
    fi
    run git -C "$ROOT/.vendor/sam3" fetch --quiet origin
    run git -C "$ROOT/.vendor/sam3" checkout --quiet "$SAM3_COMMIT"
    run "$ROOT/.venvs/audio/bin/pip" install -q --no-deps -e "$ROOT/.vendor/sam3"
fi

# RelayVSR upscaler (v1.5 B11): LightX2V's own PyTorch runner at a pinned commit, in its own venv. It runs as a
# subprocess of the gpu_h3 worker, so it does not carry the app requirements. The weights (lightx2v/RelayVSR_X2,
# about 10 GB) are not downloaded here: put them in UPSCALER_MODEL_DIR.
LIGHTX2V_REPO="https://github.com/ModelTC/LightX2V.git"
LIGHTX2V_COMMIT="0e5e721e1242f3bfb4a29a5ee842353fd3ebfa62"
if ! $SKIP_VENVS && ! $SKIP_UPSCALER; then
    info "Upscaler venv (.venvs/upscale) and LightX2V source (.vendor/LightX2V at ${LIGHTX2V_COMMIT:0:7})"
    if [[ ! -d "$ROOT/.vendor/LightX2V/.git" ]]; then
        run mkdir -p "$ROOT/.vendor"
        run git clone --quiet "$LIGHTX2V_REPO" "$ROOT/.vendor/LightX2V"
    fi
    run git -C "$ROOT/.vendor/LightX2V" fetch --quiet origin
    run git -C "$ROOT/.vendor/LightX2V" checkout --quiet "$LIGHTX2V_COMMIT"
    make_venv "$ROOT/.venvs/upscale" "$ROOT/requirements/upscale.txt"
    run "$ROOT/.venvs/upscale/bin/pip" install -q --no-deps -e "$ROOT/.vendor/LightX2V"
fi

# MiniMax-H3-Image prompt expander (December 15, 2026): MiniMax-H3-Image-PE on SGLang, in its own venv, run as a
# subprocess of the gpu_h3 worker before an H3-Image still. FlashInfer compiles its kernels on first use and needs a
# full CUDA 13.0 toolkit matching the venv's torch (the pip nvcc wheel has no headers), so the toolkit comes from
# NVIDIA's apt repository (WSL-Ubuntu flavour on WSL: it never installs a Linux GPU driver). The weights (about 18 GB)
# come with --models h3-image-pe.
PE_CUDA_HOME="${H3_IMAGE_PE_CUDA_HOME:-/usr/local/cuda-13.0}"
if ! $SKIP_VENVS && ! $SKIP_PE; then
    info "Prompt expander venv (.venvs/pe): SGLang 0.5.23 for MiniMax-H3-Image-PE"
    if [[ ! -x "$PE_CUDA_HOME/bin/nvcc" ]]; then
        if $SKIP_APT; then
            warn "No CUDA 13.0 toolkit at $PE_CUDA_HOME, and --skip-apt is set. The prompt expander cannot compile its"
            warn "  kernels until it is installed (apt package cuda-toolkit-13-0) or H3_IMAGE_PE_CUDA_HOME points at one."
        else
            if ! dpkg -s cuda-keyring &>/dev/null; then
                CUDA_REPO="ubuntu2204"; is_wsl && CUDA_REPO="wsl-ubuntu"
                run wget -q -O /tmp/cuda-keyring.deb \
                    "https://developer.download.nvidia.com/compute/cuda/repos/$CUDA_REPO/x86_64/cuda-keyring_1.1-1_all.deb"
                run $SUDO dpkg -i /tmp/cuda-keyring.deb
                run $SUDO apt-get update -qq
            fi
            run $SUDO apt-get install -y -qq cuda-toolkit-13-0
        fi
    fi
    make_venv "$ROOT/.venvs/pe" "$ROOT/requirements/pe.txt"
fi

# ---------------------------------------------------------------------------
# 4. Frontend
# ---------------------------------------------------------------------------
if ! $SKIP_FRONTEND && [[ -d frontend ]] && command -v npm &>/dev/null; then
    info "Building the frontend..."
    run bash -c "cd '$ROOT/frontend' && npm ci --silent && npm run build --silent"
fi

# ---------------------------------------------------------------------------
# 5. .env (Admin-managed secrets, mode 0600, never in git)
# ---------------------------------------------------------------------------
if [[ ! -f .env ]]; then
    info "Creating .env from .env.example (mode 0600). Fill in SECRET_KEY; the model folders default to the clone."
    run cp .env.example .env
fi
run chmod 600 .env

# ---------------------------------------------------------------------------
# 5b. Default layout (owner decision, December 8, 2026): model and storage folders inside the clone
# ---------------------------------------------------------------------------
# A relative value in .env is resolved against the install root by backend/repo_paths.py; an absolute value is used
# as written. Empty LIBRARY_STORAGE_DIR / IMPORT_STAGING_DIR sit under STORAGE_BASE_PATH.
resolve_layout_value() {  # one configured path -> absolute, the same rules as backend/repo_paths.resolve_repo_path
    local v="$1"
    case "$v" in
        /*) printf '%s' "$v" ;;
        "~") printf '%s' "$HOME" ;;
        "~/"*) printf '%s' "$HOME/${v#\~/}" ;;
        *) printf '%s' "$(realpath -m -s "$ROOT/$v")" ;;   # relative to the clone, with . and .. collapsed
    esac
}
layout_path() {  # absolute folder for KEY, falling back to the default relative folder
    local key="$1" default_rel="$2" v
    v="$(env_value "$key")"
    [[ -z "$v" ]] && v="$default_rel"
    resolve_layout_value "$v"
}
STORAGE_DIR="$(layout_path STORAGE_BASE_PATH storage)"
# LIBRARY_STORAGE_DIR / IMPORT_STAGING_DIR: empty means a folder under STORAGE_BASE_PATH, wherever that is.
lib_default="$STORAGE_DIR/library"; stage_default="$STORAGE_DIR/import_staging"
declare -a LAYOUT=(
    "H3_MODEL_DIR|$(layout_path H3_MODEL_DIR models/h3)|MiniMax H3 Diffusers repo (transformer, VAEs, text encoder)"
    "H3_CONVERTED_DIR|$(layout_path H3_CONVERTED_DIR models/h3-converted)|ModelOpt NVFP4 H3 checkpoints"
    "IMAGE_MODEL_ROOT|$(layout_path IMAGE_MODEL_ROOT models/image)|Keyframe image models (Krea-2-Turbo, Z-Image-Turbo, Klein, H3-Image)"
    "AUDIO_MODEL_ROOT|$(layout_path AUDIO_MODEL_ROOT models/audio)|whisper-large-v3-turbo, Qwen3-ASR, ForcedAligner, VoxCPM2, Kokoro-82M, sam3.1"
    "UPSCALER_MODEL_DIR|$(layout_path UPSCALER_MODEL_DIR models/upscalers/RelayVSR_X2)|RelayVSR X2: wan_x2.safetensors, flash_x2.safetensors"
    "FLUX1_DEV_DIR|$(layout_path FLUX1_DEV_DIR models/flux1-dev)|FLUX.1 Dev Diffusers folder (character stills)"
    "FLUX_LORA_ROOT|$(layout_path FLUX_LORA_ROOT models/loras/flux)|FLUX character LoRAs"
    "STORAGE_BASE_PATH|$STORAGE_DIR|Assets, outputs, snapshots, bundles"
    "LIBRARY_STORAGE_DIR|$(layout_path LIBRARY_STORAGE_DIR "$lib_default")|Converted library root"
    "  imported models|$(layout_path LIBRARY_STORAGE_DIR "$lib_default")/models|Imported and converted models (<import id>/)"
    "  imported LoRAs|$(layout_path LIBRARY_STORAGE_DIR "$lib_default")/loras|Imported LoRAs (<import id>/), sibling of models"
    "IMPORT_STAGING_DIR|$(layout_path IMPORT_STAGING_DIR "$stage_default")|Import staging"
)
info "Creating the default model and storage folders inside the clone..."
for row in "${LAYOUT[@]}"; do
    IFS='|' read -r key path _ <<< "$row"
    # Only folders inside the clone are created; a folder configured elsewhere in .env is left to its owner.
    if [[ "$path" == "$ROOT"/* ]]; then
        run mkdir -p "$path"
    else
        info "  $key is outside the clone ($path); not created by the installer."
    fi
    warn_mnt "$key" "$path"
done
ALLOWED_ROOTS="$(env_value LIBRARY_ALLOWED_ROOTS)"
[[ -z "$ALLOWED_ROOTS" ]] && ALLOWED_ROOTS="<clone>/models, <clone>/storage (plus the storage and H3 folders if elsewhere)"

# ---------------------------------------------------------------------------
# 5c. Foundation model downloads (owner request, December 8, 2026)
# ---------------------------------------------------------------------------
# scripts/download_models.py downloads the packs' Hugging Face repos into the configured folders (the clone-relative
# defaults when unset), resumes partial downloads, skips complete ones, checks free disk space first, and skips gated
# repos without HF_TOKEN. LoRAs are not downloaded. Then it converts the H3 quality base to NVFP4 unless
# --skip-h3-convert. Runs before the seed so the packs register the downloaded paths.
DL_ARGS=(--root "$ROOT" --models "$MODELS")
$DRY_RUN && DL_ARGS+=(--dry-run)
$SKIP_H3_CONVERT && DL_ARGS+=(--skip-h3-convert)
DL_STATUS=0
if [[ "$MODELS" == "none" ]]; then
    info "Model downloads skipped (--skip-models / --models none)."
else
    python3 "$SCRIPT_DIR/download_models.py" "${DL_ARGS[@]}" || DL_STATUS=$?
    if [[ $DL_STATUS -ne 0 ]]; then
        warn "Some model downloads failed or did not fit on disk (status $DL_STATUS). The install continues; rerun"
        warn "  scripts/download_models.py later to resume."
    fi
fi

# ---------------------------------------------------------------------------
# 6. Database and seed (v1 2.4.1 bootstrap Admin, H3 / image / audio packs)
# ---------------------------------------------------------------------------
APP_PY="$ROOT/venv/bin/python"
if [[ -x "$APP_PY" ]] || $DRY_RUN; then
    info "Running migrations..."
    run "$APP_PY" -m alembic upgrade head
    info "Seeding the bootstrap Admin and the model packs..."
    run "$APP_PY" -m backend.seed
else
    warn "App venv missing (--skip-venvs?): run migrations and the seed later with venv/bin/python."
fi

echo ""
info "Default layout (relative paths are resolved against the clone: $ROOT)"
printf '  %-20s %-48s %s\n' "SETTING" "FOLDER" "WHAT GOES THERE"
for row in "${LAYOUT[@]}"; do
    IFS='|' read -r key path desc <<< "$row"
    shown="${path/#$ROOT\//<clone>/}"
    printf '  %-20s %-48s %s\n' "$key" "$shown" "$desc"
done
echo "  LIBRARY_ALLOWED_ROOTS  $ALLOWED_ROOTS"
info "The installer downloads the foundation models into those folders (--models / --skip-models). LoRAs are not"
info "  downloaded; add them after install. A model whose folder is empty stays inactive in the registry."

info "Install complete. Start everything with:  ./start.sh"
info "start.sh starts Redis if needed, the Celery workers (main, gpu_h3, gpu_audio, import_cpu) and FastAPI."
