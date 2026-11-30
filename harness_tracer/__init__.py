"""Lightweight, pluggable DAG tracing and phase profiling for KernelAgents."""

from .graph import build_dag
from .primitives import (
    DEFAULT_PRIMITIVES,
    EDGE_TYPES,
    VISUAL_CATEGORIES,
    PrimitiveRegistry,
)
from .store import TraceStore

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "DEFAULT_PRIMITIVES",
    "EDGE_TYPES",
    "VISUAL_CATEGORIES",
    "PrimitiveRegistry",
    "TraceStore",
    "build_dag",
]
