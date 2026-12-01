"""Lightweight stdlib HTTP server for live-previewing a trace DAG."""

from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from typing import Any
from urllib.parse import unquote

from .harness.live import HarnessPreview, add_live_phases
from .harness.materials import collect_materials
from .graph import build_dag
from .harness_sync import find_harness_managed_trace_conflict, get_harness_trace_binding
from .renderer import render_html
from .store import TraceStore, atomic_write_json


def serve_trace(store: TraceStore, host: str = "127.0.0.1", port: int = 8765, follow_harness: bool = False) -> None:
    """Serve live-reloading HTML viewer and JSON DAG API using Python stdlib only."""

    binding = find_harness_managed_trace_conflict(store.base_dir, store.trace_id, workspace_root=store.workspace_root) if store.trace_id else None
    if binding and store.meta_path.exists():
        source = get_harness_trace_binding(store)
        if not source or source["project_dir"] != binding["project_dir"]:
            raise ValueError("Existing trace belongs to a different project or is manually managed")

    if follow_harness and (host != "127.0.0.1" or not binding):
        raise ValueError("following requires a loopback preview bound to an enabled Harness project")
    follower = HarnessPreview(store, binding) if follow_harness else None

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
            health = None
            if follower and self.path in ("/api/dag", "/api/selfcheck", "/", "/index.html"):
                try:
                    health = follower.check(self.server.server_port, force=self.path == "/api/selfcheck")
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    health = {"state": "unavailable", "error": str(exc)}
                if self.path == "/api/selfcheck":
                    self.reply(200, "application/json", json.dumps(health).encode())
                    return
            if self.path in ("/", "/index.html", "/api/dag"):
                try:
                    pending = binding and not store.meta_path.is_file()
                    if pending:
                        health = health or {"state": "awaiting_first_sync"}
                        project = Path(binding["project_dir"])
                        dag = {
                            "meta": {"trace_id": binding["trace_id"], "title": binding["project_id"]},
                            "event_count": 0, "attempts": [], "edges": [], "status": health["state"],
                            "operator_harness": {"project": {"project_id": binding["project_id"]},
                                                 "materials": collect_materials(project, [], {}, {})
                                                 if health["state"] == "awaiting_first_sync" else []},
                        }
                    else:
                        dag = build_dag(store)
                    if health:
                        dag["preview_health"] = health
                        if health["state"] == "current":
                            add_live_phases(follower.project, dag)
                    if self.path == "/api/dag":
                        body = json.dumps(dag, ensure_ascii=False, allow_nan=False).encode()
                        self.reply(202 if pending else 200, "application/json; charset=utf-8", body)
                    else:
                        self.reply(200, "text/html; charset=utf-8", render_html(dag, live_api="/api/dag").encode())
                except (ValueError, KeyError, TypeError) as exc:
                    self.reply(503, "text/plain; charset=utf-8", str(exc).encode())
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
