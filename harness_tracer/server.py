"""Lightweight stdlib HTTP server for live-previewing a trace DAG."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from typing import Any
from urllib.parse import unquote

from .graph import build_dag
from .renderer import render_html
from .store import TraceStore


def serve_trace(store: TraceStore, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve live-reloading HTML viewer and JSON DAG API using Python stdlib only."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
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
    print(f"Serving live Agent Tracing viewer for '{store.trace_id}' at http://{host}:{port}/")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
