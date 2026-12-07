#!/usr/bin/env bash
# ============================================================================
# AI Movie Maker — Start Script
# ============================================================================
# Launches all services: Redis check, Celery worker, FastAPI, Vite dev server.
# Usage:
#   ./start.sh          # Start backend + frontend (dev mode)
#   ./start.sh --api    # Real use: API server + Celery, the built frontend at http://localhost:8000, no auto-reload
#   ./start.sh --stop   # Stop a running copy of this app (API and workers), wherever it was started from
# If the app is already running, starting it again says so and changes nothing.
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error() { echo -e "${RED}[ERROR]${NC} $*"; }

API_ONLY=false
STOP_ONLY=false
case "${1:-}" in
    --api) API_ONLY=true ;;
    --stop) STOP_ONLY=true ;;
esac
PORT="${AIMM_PORT:-8000}"
CELERY_WORKERS=(main h3 audio import)

echo ""
echo "==========================================="
echo "   AI Movie Maker"
echo "==========================================="
echo ""

# Processes of THIS app only: the command line must match and the working directory must be this folder.
app_pids() {
    local pid
    for pid in $(pgrep -f "$1" 2>/dev/null || true); do
        if [[ "$(readlink "/proc/$pid/cwd" 2>/dev/null)" == "$SCRIPT_DIR" ]]; then echo "$pid"; fi
    done
}
stop_app() {
    local pid name stopped=0
    for pid in $(app_pids "uvicorn backend.main:app") $(app_pids "celery -A backend.celery_app worker"); do
        kill "$pid" 2>/dev/null && stopped=$((stopped + 1))
    done
    sleep 2
    for pid in $(app_pids "uvicorn backend.main:app") $(app_pids "celery -A backend.celery_app worker"); do
        kill -9 "$pid" 2>/dev/null || true
    done
    for name in "${CELERY_WORKERS[@]}"; do rm -f "logs/celery-$name.pid"; done
    if [[ $stopped -gt 0 ]]; then info "Stopped the running copy ($stopped processes)."; else info "Nothing was running."; fi
}
if $STOP_ONLY; then
    stop_app
    exit 0
fi

# Starting a second copy cannot work (the port is taken), and its clean-up on exit used to stop the first copy's
# workers. So check first, and leave a running copy alone.
if command -v curl &> /dev/null && curl -s -m 3 "http://127.0.0.1:$PORT/api/health" &> /dev/null; then
    info "AI Movie Maker is already running: http://localhost:$PORT"
    info "Nothing was started. To restart it, run:  bash start.sh --stop   and then start it again."
    exit 0
fi
if command -v ss &> /dev/null && ss -ltn 2>/dev/null | grep -q ":$PORT "; then
    error "Port $PORT is in use by another program, so the app cannot start."
    error "Find it with:  ss -ltnp | grep :$PORT"
    exit 1
fi

# ---------------------------------------------------------------------------
# 1. Virtual environment
# ---------------------------------------------------------------------------
if [ ! -d "venv" ]; then
    error "Virtual environment not found. Run ./setup.sh first."
    exit 1
fi
source venv/bin/activate
info "Virtual environment: activated"

# ---------------------------------------------------------------------------
# 2. Redis
# ---------------------------------------------------------------------------
if command -v redis-cli &> /dev/null; then
    if redis-cli ping &> /dev/null 2>&1; then
        info "Redis: running"
    else
        info "Starting Redis..."
        redis-server --daemonize yes 2>/dev/null || warn "Could not start Redis as daemon"
        sleep 1
        if redis-cli ping &> /dev/null 2>&1; then
            info "Redis: started"
        else
            warn "Redis failed to start. Celery and real-time features unavailable."
        fi
    fi
else
    warn "Redis not installed. Celery worker and WebSocket streaming disabled."
fi

# ---------------------------------------------------------------------------
# 3. Celery workers (background): v1 priority queues plus the engine queues (v1.5 B7-01)
# ---------------------------------------------------------------------------
# gpu_h3 runs in the H3 venv (torch, diffusers, modelopt); one task at a time, the GPU mutex guards the card.
# Override the venvs with H3_VENV / AUDIO_VENV / IMPORT_VENV. A missing venv falls back to the app's celery.
venv_celery() {
    local venv="$1"
    if [ -n "$venv" ] && [ -x "$venv/bin/celery" ]; then echo "$venv/bin/celery"; else command -v celery; fi
}
STARTED_WORKERS=()   # only the workers this run started are stopped when it exits
start_worker() {
    local name="$1" queues="$2" celery_bin="$3" concurrency="$4" pidfile="logs/celery-$1.pid" old
    if [ -f "$pidfile" ]; then
        old="$(cat "$pidfile" 2>/dev/null || true)"
        if [[ -n "$old" ]] && kill -0 "$old" 2>/dev/null; then
            warn "Celery worker $name is already running (PID $old); not starting a second one"
            return
        fi
        rm -f "$pidfile"   # left behind by a copy that is gone
    fi
    if "$celery_bin" -A backend.celery_app worker -Q "$queues" -n "$name@%h" --concurrency="$concurrency" \
        --loglevel=info --logfile="logs/celery-$name.log" --pidfile="$pidfile" --detach 2>/dev/null
    then info "Celery worker $name ($queues): started"; STARTED_WORKERS+=("$name")
    else warn "Celery worker $name failed to start (non-critical for dev)"
    fi
}
mkdir -p logs
if command -v celery &> /dev/null && redis-cli ping &> /dev/null 2>&1; then
    info "Starting Celery workers (background)..."
    # v1.6 C16: expandable segments let empty_cache() return a freed stage's VRAM to the driver. Without it a few MB
    # left in a large block (the cuBLAS workspace) pins the whole block: 8.9 GiB of T5 stayed reserved on MesaAI.
    export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
    H3_VENV="${H3_VENV:-$([ -d .venvs/h3 ] && echo .venvs/h3 || echo "$HOME/.venvs/aimm-modelopt")}"
    start_worker main "high,medium,default,low" "$(command -v celery)" 2
    start_worker h3 "gpu_h3" "$(venv_celery "$H3_VENV")" 1
    AUDIO_VENV="${AUDIO_VENV:-$([ -d .venvs/audio ] && echo .venvs/audio || echo "$HOME/.venvs/aimm-audio")}"
    start_worker audio "gpu_audio" "$(venv_celery "$AUDIO_VENV")" 1
    start_worker import "import_cpu" "$(venv_celery "${IMPORT_VENV:-$H3_VENV}")" 1
else
    warn "Skipping Celery workers (redis or celery not available)"
fi

# ---------------------------------------------------------------------------
# 4. Frontend dev server (background, unless --api)
# ---------------------------------------------------------------------------
FRONTEND_PID=""
if [[ "$API_ONLY" == "false" ]] && command -v node &> /dev/null && [ -d "frontend" ]; then
    info "Starting Vite dev server on http://localhost:3000 (background)..."
    (cd frontend && npm run dev > ../logs/vite.log 2>&1) &
    FRONTEND_PID=$!
    info "Vite dev server: PID $FRONTEND_PID"
fi

# ---------------------------------------------------------------------------
# 5. FastAPI server (foreground)
# ---------------------------------------------------------------------------
echo ""
info "Open the app in your browser at:  http://localhost:$PORT"
info "(Uvicorn reports 0.0.0.0:$PORT below: that means it listens on every address. It is not a page to open.)"
info "API docs:  http://localhost:$PORT/docs"
if [[ -n "$FRONTEND_PID" ]]; then
    info "Frontend:  http://localhost:3000"
fi
echo ""

# Trap to clean up background processes on exit
cleanup() {
    if [[ -n "${FRONTEND_PID:-}" ]] && kill -0 "$FRONTEND_PID" 2>/dev/null; then
        info "Stopping Vite dev server..."
        kill "$FRONTEND_PID" 2>/dev/null || true
    fi
    # Stop the Celery workers this run started, and no others
    for name in ${STARTED_WORKERS[@]+"${STARTED_WORKERS[@]}"}; do
        if [ -f "logs/celery-$name.pid" ]; then
            CELERY_PID=$(cat "logs/celery-$name.pid" 2>/dev/null)
            if [[ -n "$CELERY_PID" ]] && kill -0 "$CELERY_PID" 2>/dev/null; then
                info "Stopping Celery worker $name..."
                kill "$CELERY_PID" 2>/dev/null || true
            fi
        fi
    done
}
trap cleanup EXIT

# Auto-reload restarts the API whenever a file changes: right for development (with the Vite dev server), wrong for
# real use, where a restart in the middle of a job is unwanted. So --api runs without it.
if [[ "$API_ONLY" == "true" ]]; then
    uvicorn backend.main:app --host 0.0.0.0 --port "$PORT"
else
    uvicorn backend.main:app --host 0.0.0.0 --port "$PORT" --reload
fi
