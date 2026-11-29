"""Lightweight stdlib HTTP server for live-previewing a trace DAG."""

from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from typing import Any
from urllib.parse import unquote

from .graph import build_dag
from .harness_sync import find_harness_managed_trace_conflict, get_harness_trace_binding
from .renderer import render_html
from .store import TraceStore, atomic_write_json


def serve_trace(store: TraceStore, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve live-reloading HTML viewer and JSON DAG API using Python stdlib only."""

    binding = find_harness_managed_trace_conflict(store.base_dir, store.trace_id, workspace_root=store.workspace_root) if store.trace_id else None
    if binding and store.meta_path.exists():
        source = get_harness_trace_binding(store)
        if not source or source["project_dir"] != binding["project_dir"]:
            raise ValueError("Existing trace belongs to a different project or is manually managed")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def reply(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if binding and self.path == "/api/preview":
                self.reply(200, "application/json", json.dumps(binding).encode())
                return
            if binding and not store.meta_path.is_file():
                if self.path in ("/", "/index.html"):
                    title = escape(binding["project_id"])
                    self.reply(200, "text/html; charset=utf-8", (
                        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<meta http-equiv="refresh" content="3"><title>项目实时追踪</title>'
                        f'<main><h1>{title} · 实时追踪</h1><p>等待 Harness 首次同步。数据就绪后此页会自动更新。</p></main></html>'
                    ).encode())
                    return
                if self.path == "/api/dag":
                    self.reply(202, "application/json", b'{"status":"awaiting_first_sync"}')
                    return

            if self.path in ("/", "/index.html"):
                dag = build_dag(store)
                body = render_html(dag, live_api="/api/dag").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/api/dag"):
                dag = build_dag(store)
                body = json.dumps(dag, ensure_ascii=False, allow_nan=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/artifacts/"):
                raw_name = unquote(self.path[len("/artifacts/"):].split("?", 1)[0])
                if not raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name:
                    self.send_response(400)
                    self.end_headers()
                    return
                art_root = store.artifacts_dir.resolve()
                target = (art_root / raw_name).resolve()
                if target.parent != art_root or not target.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                body = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(404)
            self.end_headers()

    server = HTTPServer((host, port), Handler)
    try:
        port = server.server_port
        if binding and host == "127.0.0.1":
            atomic_write_json(store.trace_dir / "live-preview.json", dict(binding, port=port))
        print(f"Serving live Agent Tracing viewer for '{store.trace_id}' at http://{host}:{port}/", flush=True)
        print("Press Ctrl+C to stop.")
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
