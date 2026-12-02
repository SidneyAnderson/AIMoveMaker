"""Family adapters (v1.4 A19; v1.5 B1-03: one adapter, MiniMax H3)."""
from backend.pipelines.adapters.base import (
    CoreOperation, EngineNotReady, FamilyAdapter, RouteResult, RouteTrace, RoutingError, ShotRequest,
    parse_core_operation,
)
from backend.pipelines.adapters.h3 import MiniMaxH3Adapter

_ADAPTERS: dict[str, FamilyAdapter] = {"minimax_h3": MiniMaxH3Adapter()}


def get_adapter(family: str) -> FamilyAdapter:
    adapter = _ADAPTERS.get(family)
    if adapter is None:
        raise RoutingError("core_model_required", f"No adapter for core video model '{family}'.")
    return adapter


__all__ = [
    "CoreOperation", "EngineNotReady", "FamilyAdapter", "RouteResult", "RouteTrace", "RoutingError", "ShotRequest",
    "get_adapter", "parse_core_operation",
]
