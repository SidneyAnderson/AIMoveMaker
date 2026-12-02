#!/usr/bin/env bash
# ============================================================================
# Store one Admin secret in the app's .env without showing it (PRD addendum v1.4 A4.5).
#
#   scripts/set_secret.sh VASTAI_API_KEY
#
# You paste the value at a hidden prompt. It is written to <repo>/.env (mode 0600, ignored by git), replacing any
# earlier line for the same name. The value is never printed, logged or passed on a command line.
# Run it inside WSL (Ubuntu), in a real terminal.
# ============================================================================
set -euo pipefail
umask 077

ALLOWED="VASTAI_API_KEY CIVITAI_API_KEY HF_TOKEN LLM_API_KEY ELEVENLABS_API_KEY SUNO_API_KEY SMTP_PASSWORD"
NAME="${1:-}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${AIMM_ENV_FILE:-$ROOT/.env}"

if [[ -z "$NAME" ]] || ! grep -qw -- "$NAME" <<<"$ALLOWED"; then
    echo "Usage: scripts/set_secret.sh NAME" >&2
    echo "NAME is one of: $ALLOWED" >&2
    exit 2
fi

if [[ -t 0 ]]; then
    printf 'Paste the value for %s (nothing will be shown), then press Enter: ' "$NAME" >&2
    IFS= read -rs VALUE
    printf '\n' >&2
else
    IFS= read -r VALUE || true   # piped input, for tests
fi
VALUE="${VALUE//$'\r'/}"                      # a paste from Windows can carry a carriage return
VALUE="${VALUE#"${VALUE%%[![:space:]]*}"}"    # trim leading whitespace
VALUE="${VALUE%"${VALUE##*[![:space:]]}"}"    # trim trailing whitespace

if [[ -z "$VALUE" ]]; then
    echo "Nothing was entered; $ENV_FILE was not changed." >&2
    exit 1
fi
if [[ "$VALUE" == *$'\n'* || "$VALUE" == *" "* ]]; then
    echo "The value contains a space or a line break, which a key should not; nothing was saved." >&2
    exit 1
fi

TMP="$(mktemp "$(dirname "$ENV_FILE")/.env.tmp.XXXXXX")"
trap 'rm -f "$TMP"' EXIT
if [[ -f "$ENV_FILE" ]]; then
    grep -v -E "^[[:space:]]*(export[[:space:]]+)?${NAME}[[:space:]]*=" "$ENV_FILE" > "$TMP" || true
fi
printf '%s=%s\n' "$NAME" "$VALUE" >> "$TMP"
chmod 600 "$TMP"
mv "$TMP" "$ENV_FILE"
trap - EXIT
chmod 600 "$ENV_FILE" 2>/dev/null || true

echo "Saved $NAME to $ENV_FILE (${#VALUE} characters, value not shown)."
