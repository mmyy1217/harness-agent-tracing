"""Modular self-contained HTML viewer package for agent-tracing."""

from .render import (
    JS_ASSETS,
    VIEWER_ASSETS_SIG,
    _sanitize_json_value,
    render_html,
    write_html_atomic,
)

__all__ = [
    "JS_ASSETS",
    "VIEWER_ASSETS_SIG",
    "_sanitize_json_value",
    "render_html",
    "write_html_atomic",
]
