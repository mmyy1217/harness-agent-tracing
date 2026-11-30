"""Compatibility entry point for installations using agent_tracing."""
from harness_tracer.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
