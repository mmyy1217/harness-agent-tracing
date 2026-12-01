"""Self-contained offline interactive HTML DAG & Phase Profiling renderer.

Loads packaged HTML/CSS/JS static assets via `importlib.resources` in an explicit
dependency order and performs a single-pass template substitution so user data
containing placeholder-like strings can never corrupt rendered output.
"""

from functools import lru_cache
import hashlib
import html as html_lib
from importlib import resources
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any, Dict, Optional, Tuple


# Explicit deterministic load order for the classic-script offline viewer bundle.
JS_ASSETS: Tuple[str, ...] = (
    "state.js",
    "layout.js",
    "dag_attempt.js",
    "dag_unified.js",
    "case_strategies.js",
    "drawer.js",
    "timeline.js",
    "profiling.js",
    "matrix.js",
    "materials.js",
    "app.js",
)

_PLACEHOLDER_RE = re.compile(r"__(TITLE|STYLES|DAG_JSON|LIVE_API|APP_JS)__")


def _sanitize_json_value(val: Any) -> Any:
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, dict):
        return {k: _sanitize_json_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_json_value(v) for v in val]
    return val


def _escape_inline_script_json(raw_json: str) -> str:
    """Escape sequences that can prematurely close or comment out an inline <script>."""
    return (
        raw_json.replace("</", "<\\/")
        .replace("<!--", "\\u003c!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


@lru_cache(maxsize=1)
def _load_bundle() -> Tuple[str, str, str, str]:
    """Load `(template_html, styles_css, app_js, assets_sig)` from packaged viewer assets."""
    assets_root = resources.files("harness_tracer.viewer").joinpath("assets")
    template_html = assets_root.joinpath("template.html").read_text(encoding="utf-8")
    styles_css = assets_root.joinpath("styles.css").read_text(encoding="utf-8")

    js_dir = assets_root.joinpath("js")
    js_parts = []
    digest = hashlib.sha256()
    digest.update(b"template.html\0")
    digest.update(template_html.encode("utf-8"))
    digest.update(b"styles.css\0")
    digest.update(styles_css.encode("utf-8"))
    for name in JS_ASSETS:
        src = js_dir.joinpath(name).read_text(encoding="utf-8")
        js_parts.append(src)
        digest.update(f"js/{name}\0".encode("utf-8"))
        digest.update(src.encode("utf-8"))

    app_js = "\n".join(js_parts)
    assets_sig = digest.hexdigest()[:12]
    return template_html, styles_css, app_js, assets_sig


VIEWER_ASSETS_SIG: str = _load_bundle()[3]


def render_html(dag: Dict[str, Any], live_api: Optional[str] = None) -> str:
    """Render a self-contained single-file offline HTML viewer for `dag`."""
    template_html, styles_css, app_js, _ = _load_bundle()
    title = html_lib.escape(str((dag.get("meta") or {}).get("title") or "Agent Tracing DAG"))
    safe_dag = _sanitize_json_value(dag)
    dag_json = _escape_inline_script_json(
        json.dumps(safe_dag, ensure_ascii=False, allow_nan=False)
    )
    live_js = (
        _escape_inline_script_json(json.dumps(live_api, ensure_ascii=False))
        if live_api
        else "null"
    )
    replacements = {
        "TITLE": title,
        "STYLES": styles_css,
        "DAG_JSON": dag_json,
        "LIVE_API": live_js,
        "APP_JS": app_js,
    }
    return _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], template_html)


def write_html_atomic(path: Path, html_text: str) -> None:
    """Atomically write rendered HTML via a same-directory temp file + `os.replace`.

    Resolves an existing symlink destination so published symlink targets stay updated,
    and preserves existing file mode (or applies process umask for new files) rather
    than leaving `mkstemp`'s `0600` mode behind.
    """
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: Optional[int] = None
    try:
        existing_mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        existing_mode = None

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(html_text)
            fh.flush()
        if existing_mode is not None:
            os.chmod(tmp_name, existing_mode)
        else:
            cur_umask = os.umask(0)
            os.umask(cur_umask)
            os.chmod(tmp_name, 0o666 & ~cur_umask)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
