#!/usr/bin/env bash
# ============================================================================
# AI Movie Maker installer for Ubuntu 22.04+ and WSL 2 on a Windows host
# PRD addendum v1.4 INSTALL-01 to INSTALL-05 (amended by v1.5 B7: venvs h3, audio, import; upscale added by B11).
#
#   scripts/install.sh [--root DIR] [--skip-apt] [--skip-venvs] [--skip-upscaler] [--skip-frontend] [--dry-run]
#
# Installs and starts native redis-server (no Docker, no Memurai), ffmpeg and rsync; creates the app venv and the
# engine venvs .venvs/h3, .venvs/audio, .venvs/import, .venvs/upscale (with the LightX2V source at a pinned commit in
# .vendor/LightX2V, for the RelayVSR upscaler); installs the pinned requirements; builds the frontend; creates
# .env (mode 0600) from .env.example; runs Alembic migrations; seeds the bootstrap Admin and the model packs.
# On a Windows host run it inside WSL 2 (Ubuntu), never from PowerShell.
# ============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKIP_APT=false; SKIP_VENVS=false; SKIP_UPSCALER=false; SKIP_FRONTEND=false; DRY_RUN=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --root) ROOT="$2"; shift 2 ;;
        --skip-apt) SKIP_APT=true; shift ;;
        --skip-venvs) SKIP_VENVS=true; shift ;;
        --skip-upscaler) SKIP_UPSCALER=true; shift ;;
        --skip-frontend) SKIP_FRONTEND=true; shift ;;
        --dry-run) DRY_RUN=true; shift ;;
        -h|--help) sed -n 2,14p "$0"; exit 0 ;;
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
# distro candidate is older than 7. Still a native package: no Docker.
ensure_redis7_source() {
    local major
    major="$(apt-cache policy redis-server 2>/dev/null | awk '/Candidate:/{print $2}' | sed -E 's/^[0-9]+://' | cut -d. -f1)"
    if [[ -n "$major" && "$major" =~ ^[0-9]+$ && "$major" -ge 7 ]]; then return; fi
    info "Adding the official Redis APT source (the distro package is older than Redis 7)..."
    run $SUDO apt-get install -y -qq curl gpg lsb-release
    run bash -c "curl -fsSL https://packages.redis.io/gpg | $SUDO gpg --dearmor --yes -o /usr/share/keyrings/redis-archive-keyring.gpg"
    run bash -c "echo 'deb [signed-by=/usr/share/keyrings/redis-archive-keyring.gpg] https://packages.redis.io/deb $(lsb_release -cs 2>/dev/null || echo jammy) main' | $SUDO tee /etc/apt/sources.list.d/redis.list >/dev/null"
}

if ! $SKIP_APT; then
    ensure_redis7_source
    info "Installing system packages (redis-server, ffmpeg, rsync, python3.11, nodejs)..."
    run $SUDO apt-get update -qq
    run $SUDO apt-get install -y -qq redis-server ffmpeg rsync python3.11 python3.11-venv python3.11-dev \
        build-essential git curl
    if ! command -v node &>/dev/null; then
        run $SUDO apt-get install -y -qq nodejs npm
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
start_redis() {
    if redis-cli ping &>/dev/null; then info "Redis: running"; redis_version_note; return; fi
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

# ---------------------------------------------------------------------------
# 3. Python environments (INSTALL-01; v1.5 B7-03: h3, audio, import)
# ---------------------------------------------------------------------------
PY="$(command -v python3.11 || command -v python3)"
make_venv() {
    local dir="$1" reqs="$2"
    if [[ ! -d "$dir" ]]; then run "$PY" -m venv "$dir"; fi
    run "$dir/bin/pip" install -q --upgrade pip
    run "$dir/bin/pip" install -q -r "$reqs"
}
if ! $SKIP_VENVS; then
    info "App venv (venv/): API, Celery, migrations"
    make_venv "$ROOT/venv" "$ROOT/requirements.txt"
    info "Engine venvs (.venvs/h3, .venvs/audio, .venvs/import). The H3 stack is several GB."
    make_venv "$ROOT/.venvs/h3" "$ROOT/requirements/h3.txt"
    make_venv "$ROOT/.venvs/audio" "$ROOT/requirements/audio.txt"
    make_venv "$ROOT/.venvs/import" "$ROOT/requirements/import.txt"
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
    info "Creating .env from .env.example (mode 0600). Fill in SECRET_KEY and the model paths."
    run cp .env.example .env
fi
run chmod 600 .env
for key in H3_MODEL_DIR H3_CONVERTED_DIR AUDIO_MODEL_ROOT IMAGE_MODEL_ROOT UPSCALER_MODEL_DIR LIBRARY_STORAGE_DIR         STORAGE_BASE_PATH; do
    warn_mnt "$key" "$(env_value "$key")"
done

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
info "Install complete. Start everything with:  ./start.sh"
info "start.sh starts Redis if needed, the Celery workers (main, gpu_h3, gpu_audio, import_cpu) and FastAPI."
