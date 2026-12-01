"""Compatibility entry point for installations using agent_tracing."""
import sys
from importlib import import_module

sys.modules[__name__] = import_module("harness_tracer.harness.projections")
