"""Phase 0 gate status (v1.4 A19.2): a gate passes only when phase0/results/<gate>.json has "status": "pass".

A missing or unreadable file means the gate has not passed. `gated_no_access` is not a pass (AGENTS.md).
"""
import json
from functools import lru_cache
from pathlib import Path

from backend.config import get_settings


def _results_dir() -> Path:
    configured = get_settings().PHASE0_RESULTS_DIR
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[3] / "phase0" / "results"


@lru_cache(maxsize=64)
def _read(gate: str, results_dir: str) -> dict | None:
    path = Path(results_dir) / f"{gate}.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def gate_result(gate: str) -> dict | None:
    return _read(gate, str(_results_dir()))


def gate_passed(gate: str) -> bool:
    result = gate_result(gate)
    return bool(result) and result.get("status") == "pass"


def refresh_gates() -> None:
    """Re-read results after the owner re-runs Phase 0."""
    _read.cache_clear()
