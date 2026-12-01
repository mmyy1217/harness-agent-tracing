"""Backward-compatible facade for the modular self-contained HTML viewer.

Implementation and static assets live in `harness_tracer.viewer`.
"""

from .viewer.render import (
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
