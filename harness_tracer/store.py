"""Append-only, file-locked event store for Agent Tracing.

Python 3.9+ stdlib only. Supports single-agent and concurrent multi-agent appends
(uses POSIX fcntl locking when available, with a graceful no-op fallback on Windows).
"""

from contextlib import contextmanager
from datetime import datetime, timezone
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX (e.g. Windows)
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple
import uuid


DEFAULT_DIR_NAME = ".agent-tracing"
MAX_INLINE_DIFF_BYTES = 65536


REQUIRED_FIELDS_BY_EVENT_TYPE: Dict[str, Tuple[str, ...]] = {
    "attempt_created": ("attempt_id",),
    "attempt_updated": ("attempt_id",),
    "action_recorded": ("item_id",),
    "evidence_recorded": ("item_id",),
    "result_recorded": ("item_id",),
    "edge_added": ("source", "target"),
    "phase_started": ("span_id", "phase"),
    "phase_ended": ("span_id",),
    "block_started": ("block_id",),
    "block_ended": ("block_id",),
    "primitive_registered": ("name",),
}


VALID_EVIDENCE_QUALITIES: Tuple[str, ...] = ("exclusive", "diagnostic", "insufficient", "blocked")
VALID_ITEM_ROLES: Tuple[str, ...] = ("primary", "reference", "control")


def validate_event(parsed: Dict[str, Any]) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("JSON line must be an object")
    seq = parsed.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise ValueError("missing or invalid integer field 'seq'")
    for req in ("type", "event_id", "ts"):
        val = parsed.get(req)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"missing or invalid string field '{req}'")
    etype = parsed["type"]
    for req in REQUIRED_FIELDS_BY_EVENT_TYPE.get(etype, ()):
        val = parsed.get(req)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"event '{etype}' missing or invalid string field '{req}'")
    if "metrics" in parsed and parsed["metrics"] is not None and not isinstance(parsed["metrics"], dict):
        raise ValueError("field 'metrics' must be an object")
    if "artifacts" in parsed and parsed["artifacts"] is not None:
        if not isinstance(parsed["artifacts"], list) or not all(isinstance(a, dict) for a in parsed["artifacts"]):
            raise ValueError("field 'artifacts' must be a list of objects")
    if "tags" in parsed and parsed["tags"] is not None and not isinstance(parsed["tags"], list):
        raise ValueError("field 'tags' must be a list")
    if "git" in parsed and parsed["git"] is not None and not isinstance(parsed["git"], dict):
        raise ValueError("field 'git' must be an object")
    if "evidence_quality" in parsed and parsed["evidence_quality"] is not None:
        eq = parsed["evidence_quality"]
        if not isinstance(eq, str) or eq not in VALID_EVIDENCE_QUALITIES:
            raise ValueError(
                f"field 'evidence_quality' must be one of {list(VALID_EVIDENCE_QUALITIES)}"
            )
    if "role" in parsed and parsed["role"] is not None:
        role = parsed["role"]
        if not isinstance(role, str) or role not in VALID_ITEM_ROLES:
            raise ValueError(
                f"field 'role' must be one of {list(VALID_ITEM_ROLES)}"
            )
    if "case" in parsed and parsed["case"] is not None:
        case_val = parsed["case"]
        if not isinstance(case_val, str) or not case_val.strip():
            raise ValueError("field 'case' must be a non-empty string")
    duration = parsed.get("duration_s")
    if duration is not None and (
        isinstance(duration, bool) or not isinstance(duration, (float, int))
        or not math.isfinite(duration) or duration < 0
    ):
        raise ValueError("duration_s must be a finite nonnegative number")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip("-._")
    cleaned = cleaned[:80].rstrip("-._")
    return cleaned or f"trace-{uuid.uuid4().hex[:8]}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write_json(path: Path, payload: Any) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    atomic_write_bytes(path, encoded)


def capture_git_context(cwd: Path, artifact_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Capture current git commit, parent commit, branch, and optional dirty diff snapshot."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode != 0 or res.stdout.strip() != "true":
            return None
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
        )
        head = commit.stdout.strip() if commit.returncode == 0 else None
        parent = None
        if head:
            p = subprocess.run(
                ["git", "rev-parse", "HEAD^"],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=3,
            )
            if p.returncode == 0:
                parent = p.stdout.strip()
        branch_res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
        )
        branch = branch_res.stdout.strip() if branch_res.returncode == 0 else None
        status_res = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=3,
        )
        dirty = bool(status_res.stdout.strip()) if status_res.returncode == 0 else False
        diff_ref = None
        if dirty and artifact_dir is not None:
            diff_res = subprocess.run(
                ["git", "diff", "HEAD"],
                cwd=str(cwd),
                capture_output=True,
                timeout=5,
            )
            if diff_res.returncode == 0 and diff_res.stdout:
                data = diff_res.stdout[:MAX_INLINE_DIFF_BYTES]
                truncated = len(diff_res.stdout) > MAX_INLINE_DIFF_BYTES
                digest = sha256_bytes(data)
                artifact_dir.mkdir(parents=True, exist_ok=True)
                diff_path = artifact_dir / f"diff-{digest[:12]}.patch"
                if not diff_path.exists():
                    atomic_write_bytes(diff_path, data)
                diff_ref = {
                    "kind": "git_diff",
                    "path": str(diff_path.name),
                    "sha256": digest,
                    "size": len(data),
                    "truncated": truncated,
                }
        return {
            "commit": head,
            "parent_commit": parent,
            "branch": branch,
            "dirty": dirty,
            "diff_artifact": diff_ref,
        }
    except (OSError, subprocess.SubprocessError):
        return None


class TraceStore:
    """Manages a single trace directory under <base_dir>/traces/<trace_id>/."""

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        trace_id: Optional[str] = None,
        workspace_root: Optional[Path] = None,
    ):
        self.workspace_root = Path(workspace_root or os.getcwd()).resolve()
        env_dir = os.environ.get("AGENT_TRACING_DIR")
        if base_dir is not None:
            self.base_dir = Path(base_dir).resolve()
        elif env_dir:
            self.base_dir = Path(env_dir).resolve()
        else:
            self.base_dir = self.workspace_root / DEFAULT_DIR_NAME
        self.traces_root = self.base_dir / "traces"
        self.current_file = self.base_dir / "current"
        self.trace_id = trace_id or os.environ.get("AGENT_TRACING_TRACE") or self._read_current()
        self._thread_lock = threading.RLock()
        self._batch_owner_tid: Optional[int] = None
        self._batch_depth: int = 0
        self._batch_events: Optional[List[Dict[str, Any]]] = None
        self._batch_lines: List[str] = []
        self._batch_current_attempts: Optional[Dict[str, Optional[str]]] = None
        self._batch_event_index: Optional[Dict[str, Dict[str, Any]]] = None
        self._batch_max_seq: int = 0
        self._batch_id_sets: Optional[Dict[str, Set[str]]] = None
        self._batch_id_cursors: Optional[Dict[Tuple[str, str], int]] = None

    def _in_own_batch(self) -> bool:
        return self._batch_depth > 0 and self._batch_owner_tid == threading.get_ident()

    @property
    def config_path(self) -> Path:
        return self.base_dir / "config.json"

    def load_config(self) -> Dict[str, Any]:
        """Load optional project-level config from `<base_dir>/config.json`."""
        if not self.config_path.exists() or not self.config_path.is_file():
            return {}
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _effective_actor(actor: Optional[str] = None) -> str:
        return actor or os.environ.get("AGENT_TRACING_ACTOR") or "main"

    def _read_current(self) -> Optional[str]:
        if self.current_file.exists():
            text = self.current_file.read_text(encoding="utf-8").strip()
            return text or None
        return None

    @staticmethod
    def _validate_trace_id(trace_id: str) -> str:
        if (
            not trace_id
            or trace_id in (".", "..")
            or "/" in trace_id
            or "\\" in trace_id
            or ".." in trace_id
        ):
            raise ValueError(f"Invalid trace_id: {trace_id!r}")
        return trace_id

    def set_current(self, trace_id: str) -> None:
        self._validate_trace_id(trace_id)
        with self._thread_lock:
            self.base_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(self.current_file, (trace_id + "\n").encode("utf-8"))
            self.trace_id = trace_id

    @property
    def trace_dir(self) -> Path:
        if not self.trace_id:
            raise ValueError("No active trace selected. Run `harness-tracer init <title>` or pass --trace.")
        self._validate_trace_id(self.trace_id)
        candidate = (self.traces_root / self.trace_id).resolve()
        root_resolved = self.traces_root.resolve()
        if candidate.parent != root_resolved:
            raise ValueError(f"Invalid trace_id escaping traces root: {self.trace_id!r}")
        return candidate

    @property
    def meta_path(self) -> Path:
        return self.trace_dir / "meta.json"

    @property
    def events_path(self) -> Path:
        return self.trace_dir / "events.jsonl"

    @property
    def artifacts_dir(self) -> Path:
        return self.trace_dir / "artifacts"

    @property
    def current_attempts_path(self) -> Path:
        return self.trace_dir / "current_attempts.json"

    def _read_current_attempts_unlocked(self) -> Dict[str, str]:
        if not self.trace_id:
            return {}
        path = self.current_attempts_path
        if not path.exists() or not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}

    def _set_current_attempt_unlocked(self, attempt_id: Optional[str], actor: Optional[str] = None) -> None:
        eff_actor = self._effective_actor(actor)
        if self._in_own_batch():
            if self._batch_current_attempts is None:
                self._batch_current_attempts = dict(self._read_current_attempts_unlocked())
            if attempt_id is None:
                self._batch_current_attempts.pop(eff_actor, None)
            else:
                self._batch_current_attempts[eff_actor] = attempt_id
            return
        data = self._read_current_attempts_unlocked()
        if attempt_id is None:
            data.pop(eff_actor, None)
        else:
            data[eff_actor] = attempt_id
        atomic_write_json(self.current_attempts_path, data)

    def get_current_attempt(self, actor: Optional[str] = None) -> Optional[str]:
        """Return the active attempt ID for `actor` in the current trace, if any."""
        if not self.trace_id:
            return None
        eff_actor = self._effective_actor(actor)
        with self._shared_lock():
            if self._in_own_batch() and self._batch_current_attempts is not None:
                return self._batch_current_attempts.get(eff_actor)
            return self._read_current_attempts_unlocked().get(eff_actor)

    def set_current_attempt(self, attempt_id: Optional[str], actor: Optional[str] = None) -> None:
        """Persist the active attempt ID for `actor` in `<trace_dir>/current_attempts.json`."""
        with self._lock():
            self._set_current_attempt_unlocked(attempt_id, actor=actor)

    @contextmanager
    def _lock(self):
        with self._thread_lock:
            if self._in_own_batch():
                yield
                return
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            if fcntl is None:
                yield
                return
            lock_path = self.trace_dir / ".lock"
            with lock_path.open("a", encoding="utf-8") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def _shared_lock(self):
        with self._thread_lock:
            if self._in_own_batch() or fcntl is None:
                yield
                return
            if not self.trace_dir.exists():
                yield
                return
            lock_path = self.trace_dir / ".lock"
            if not lock_path.exists():
                yield
                return
            with lock_path.open("r", encoding="utf-8") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
                try:
                    yield
                finally:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def batch(self):
        """Acquire exclusive lock once, buffer event appends in memory, and flush/fsync once on exit."""
        with self._thread_lock:
            if self._in_own_batch():
                self._batch_depth += 1
                try:
                    yield self
                finally:
                    self._batch_depth -= 1
                return
            with self._lock():
                pinned_events_path = self.events_path
                pinned_current_attempts_path = self.current_attempts_path
                self._batch_owner_tid = threading.get_ident()
                self._batch_events = self._load_events_unlocked()
                self._batch_lines = []
                self._batch_current_attempts = None
                self._batch_event_index = {
                    e["event_id"]: e
                    for e in self._batch_events
                    if isinstance(e.get("event_id"), str) and e.get("event_id")
                }
                self._batch_max_seq = max(
                    (
                        e["seq"]
                        for e in self._batch_events
                        if isinstance(e.get("seq"), int) and not isinstance(e.get("seq"), bool)
                    ),
                    default=0,
                )
                self._batch_id_sets = {}
                self._batch_id_cursors = {}
                self._batch_depth = 1
                try:
                    yield self
                    if self._batch_lines:
                        with pinned_events_path.open("a", encoding="utf-8") as f:
                            f.writelines(self._batch_lines)
                            f.flush()
                            os.fsync(f.fileno())
                    if self._batch_current_attempts is not None:
                        cleaned = {k: v for k, v in self._batch_current_attempts.items() if isinstance(v, str) and v}
                        atomic_write_json(pinned_current_attempts_path, cleaned)
                finally:
                    self._batch_depth = 0
                    self._batch_owner_tid = None
                    self._batch_events = None
                    self._batch_lines = []
                    self._batch_current_attempts = None
                    self._batch_event_index = None
                    self._batch_max_seq = 0
                    self._batch_id_sets = None
                    self._batch_id_cursors = None

    def list_traces(self) -> List[Dict[str, Any]]:
        if not self.traces_root.exists():
            return []
        result = []
        current = self._read_current()
        for child in sorted(self.traces_root.iterdir()):
            meta_file = child / "meta.json"
            if child.is_dir() and meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    meta = {"trace_id": child.name}
                meta["active"] = child.name == current
                result.append(meta)
        return result

    def init_trace(
        self,
        title: str,
        trace_id: Optional[str] = None,
        operator: Optional[str] = None,
        target: Optional[str] = None,
        primary_metric: Optional[str] = None,
        lower_is_better: bool = True,
        description: Optional[str] = None,
        language: str = "zh-CN",
        set_active: bool = True,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        tid = slugify(trace_id or title)
        with self._thread_lock:
            previous_id = self.trace_id
            try:
                self.trace_id = tid
                self.trace_dir.mkdir(parents=True, exist_ok=True)
                self.artifacts_dir.mkdir(parents=True, exist_ok=True)
                meta = {
                    "schema": "agent-tracing/v1",
                    "trace_id": tid,
                    "title": title,
                    "operator": operator or title,
                    "target": target or "",
                    "primary_metric": primary_metric,
                    "lower_is_better": lower_is_better,
                    "description": description or "",
                    "language": language or "zh-CN",
                    "workspace_root": str(self.workspace_root),
                    "created_at": utc_now(),
                }
                with self._lock():
                    if not overwrite and self.meta_path.exists() and self.events_path.exists() and self.events_path.stat().st_size > 0:
                        raise FileExistsError(
                            f"Trace '{tid}' already exists with recorded events. Use a new --id or pass --force to overwrite."
                        )
                    atomic_write_json(self.meta_path, meta)
                    if overwrite or not self.events_path.exists():
                        self.events_path.write_text("", encoding="utf-8")
                    if overwrite:
                        for aux in (
                            self.current_attempts_path,
                            self.trace_dir / "index.html",
                            self.trace_dir / "render_state.json",
                            self.trace_dir / "hint_state.json",
                            self.trace_dir / "guard_state.json",
                            self.trace_dir / "active_runs.json",
                            self.trace_dir / "harness_sync_state.json",
                        ):
                            if aux.exists():
                                aux.unlink()
                if set_active:
                    self.set_current(tid)
                return meta
            except Exception:
                self.trace_id = previous_id
                raise

    def load_meta(self) -> Dict[str, Any]:
        if not self.meta_path.exists():
            raise FileNotFoundError(f"Trace metadata not found: {self.meta_path}")
        return json.loads(self.meta_path.read_text(encoding="utf-8"))

    def _load_events_unlocked(self) -> List[Dict[str, Any]]:
        if self._in_own_batch() and self._batch_events is not None:
            return self._batch_events
        if not self.events_path.exists():
            return []
        events: List[Dict[str, Any]] = []
        with self.events_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                events.append(json.loads(line))
        return events

    def load_events(self) -> List[Dict[str, Any]]:
        with self._shared_lock():
            return self._load_events_unlocked()

    def _next_id(self, prefix: str, events: List[Dict[str, Any]], key: str) -> str:
        if (
            self._in_own_batch()
            and self._batch_id_sets is not None
            and self._batch_id_cursors is not None
            and events is self._batch_events
        ):
            existing = self._batch_id_sets.get(key)
            if existing is None:
                existing = {str(e[key]) for e in events if e.get(key)}
                self._batch_id_sets[key] = existing
            idx = self._batch_id_cursors.get((prefix, key), 1)
            while f"{prefix}{idx}" in existing:
                idx += 1
            self._batch_id_cursors[(prefix, key)] = idx
            return f"{prefix}{idx}"
        existing = {e.get(key) for e in events if e.get(key)}
        idx = 1
        while f"{prefix}{idx}" in existing:
            idx += 1
        return f"{prefix}{idx}"

    def append_event(
        self,
        event_type: str,
        payload: Dict[str, Any],
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        *,
        ts_unknown: bool = False,
    ) -> Dict[str, Any]:
        with self._lock():
            ev, _ = self._append_event_unlocked(
                event_type, payload, actor=actor, ts=ts, event_id=event_id, ts_unknown=ts_unknown
            )
            return ev

    def _append_event_unlocked(
        self,
        event_type: str,
        payload: Dict[str, Any],
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        events: Optional[List[Dict[str, Any]]] = None,
        *,
        ts_unknown: bool = False,
    ) -> Tuple[Dict[str, Any], bool]:
        if not self.meta_path.exists():
            raise FileNotFoundError(f"Trace '{self.trace_id}' is not initialized. Run `harness-tracer init` first.")
        loaded = events if events is not None else self._load_events_unlocked()
        use_batch_index = (
            self._in_own_batch()
            and self._batch_event_index is not None
            and loaded is self._batch_events
        )
        if event_id:
            if use_batch_index:
                existing_ev = self._batch_event_index.get(event_id)
                if existing_ev is not None:
                    return existing_ev, False
            else:
                for existing in loaded:
                    if existing.get("event_id") == event_id:
                        return existing, False
        if use_batch_index:
            seq = self._batch_max_seq + 1
        else:
            seq = max(
                (e["seq"] for e in loaded if isinstance(e.get("seq"), int) and not isinstance(e.get("seq"), bool)),
                default=0,
            ) + 1
        event: Dict[str, Any] = {
            "seq": seq,
            "event_id": event_id or f"ev-{seq:05d}-{uuid.uuid4().hex[:6]}",
            "ts": ts or utc_now(),
            "type": event_type,
            "actor": actor or os.environ.get("AGENT_TRACING_ACTOR") or "main",
        }
        if ts_unknown:
            event["ts_unknown"] = True
        event.update(payload)
        validate_event(event)
        line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
        if self._in_own_batch():
            self._batch_lines.append(line)
        else:
            with self.events_path.open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        loaded.append(event)
        if use_batch_index:
            self._batch_max_seq = seq
            self._batch_event_index[event["event_id"]] = event
            if self._batch_id_sets is not None:
                for id_key, id_set in self._batch_id_sets.items():
                    if event.get(id_key):
                        id_set.add(str(event[id_key]))
        return event, True

    def reference_artifact(
        self,
        path_str: str,
        kind: str = "file",
        label: Optional[str] = None,
        copy_if_small: bool = False,
        max_copy_bytes: int = 65536,
    ) -> Dict[str, Any]:
        """Reference an external file by path + sha256 without copying large dumps."""
        p = Path(path_str)
        resolved = p if p.is_absolute() else (self.workspace_root / p).resolve()
        ref: Dict[str, Any] = {
            "kind": kind,
            "label": label or p.name,
            "path": path_str,
        }
        if resolved.exists() and resolved.is_file():
            size = resolved.stat().st_size
            digest = sha256_file(resolved)
            ref["size"] = size
            ref["sha256"] = digest
            if copy_if_small and size <= max_copy_bytes:
                self.artifacts_dir.mkdir(parents=True, exist_ok=True)
                snap_name = f"snap-{digest[:12]}-{resolved.name}"
                snap_path = self.artifacts_dir / snap_name
                if not snap_path.exists():
                    atomic_write_bytes(snap_path, resolved.read_bytes())
                ref["snapshot"] = snap_name
        else:
            ref["missing"] = True
        return ref

    def save_text_artifact(self, filename_prefix: str, content: str, kind: str = "log") -> Dict[str, Any]:
        data = content.encode("utf-8", errors="replace")
        digest = sha256_bytes(data)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        safe_prefix = slugify(filename_prefix)
        name = f"{safe_prefix}-{digest[:10]}.log"
        path = self.artifacts_dir / name
        if not path.exists():
            atomic_write_bytes(path, data)
        return {
            "kind": kind,
            "label": name,
            "path": name,
            "snapshot": name,
            "size": len(data),
            "sha256": digest,
        }

    def add_attempt(
        self,
        title: str,
        hypothesis: Optional[str] = None,
        relations: Optional[List[Tuple[str, str, Optional[str]]]] = None,
        actor: Optional[str] = None,
        capture_git: bool = True,
        attempt_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        *,
        ts_unknown: bool = False,
    ) -> Dict[str, Any]:
        with self._lock():
            events = self._load_events_unlocked()
            if event_id:
                for existing in events:
                    if existing.get("event_id") == event_id:
                        return existing
            eff_actor = self._effective_actor(actor)
            aid = attempt_id or self._next_id("A", events, "attempt_id")
            # Auto-close any dangling open phase belonging to the same actor on an earlier attempt
            # during live execution (ts is None) so finished attempts don't stay stuck as 'open'.
            # If the gap since the previous attempt's last activity exceeds 5 minutes (pause / handoff),
            # close at the previous attempt's last activity timestamp instead of inflating it with idle wait time.
            if ts is None and not ts_unknown:
                prev_open = self._find_open_phase(events, attempt_id=None, actor=eff_actor, exact_attempt=False)
                if prev_open is not None and prev_open.get("attempt_id") not in (None, aid):
                    prev_aid = prev_open.get("attempt_id")
                    close_ts = ts or utc_now()
                    try:
                        now_dt = datetime.fromisoformat(close_ts.replace("Z", "+00:00"))
                        last_dt = datetime.fromisoformat(prev_open["ts"].replace("Z", "+00:00"))
                        for pev in events:
                            if pev.get("attempt_id") == prev_aid and pev.get("ts"):
                                cand = datetime.fromisoformat(pev["ts"].replace("Z", "+00:00"))
                                if cand > last_dt:
                                    last_dt = cand
                        if (now_dt - last_dt).total_seconds() > 300.0:
                            close_ts = last_dt.isoformat()
                    except ValueError:
                        pass
                    self._append_event_unlocked(
                        "phase_ended",
                        {
                            "span_id": prev_open["span_id"],
                            "phase": prev_open["phase"],
                            "attempt_id": prev_aid,
                            "auto_closed": True,
                        },
                        actor=eff_actor,
                        ts=close_ts,
                        events=events,
                    )
            git_info = capture_git_context(self.workspace_root, self.artifacts_dir) if capture_git else None
            payload: Dict[str, Any] = {
                "attempt_id": aid,
                "title": title,
                "hypothesis": hypothesis or "",
                "tags": list(tags or []),
                "git": git_info,
            }
            ev, created = self._append_event_unlocked(
                "attempt_created", payload, actor=actor, ts=ts, event_id=event_id, events=events, ts_unknown=ts_unknown
            )
            if created:
                self._set_current_attempt_unlocked(aid, actor=actor)
                for src, edge_type, reason in relations or []:
                    self._append_event_unlocked(
                        "edge_added",
                        {
                            "source": src,
                            "target": aid,
                            "edge_type": edge_type,
                            "reason": reason or "",
                        },
                        actor=actor,
                        ts=ts,
                        events=events,
                        ts_unknown=ts_unknown,
                    )
            return ev

    def update_attempt(
        self,
        attempt_id: str,
        status: Optional[str] = None,
        summary: Optional[str] = None,
        abandon_reason: Optional[str] = None,
        metrics: Optional[Dict[str, Any]] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        *,
        selected: Optional[bool] = None,
        hypothesis: Optional[str] = None,
        promoted: Optional[bool] = None,
        promotion_reason: Optional[str] = None,
        promotion_run_id: Optional[str] = None,
        evidence_quality: Optional[str] = None,
        blocked_reason: Optional[str] = None,
        ts_unknown: bool = False,
        source_key: Optional[str] = None,
        source_revision: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"attempt_id": attempt_id}
        if status is not None:
            payload["status"] = status
        if summary is not None:
            payload["summary"] = summary
        if abandon_reason is not None:
            payload["abandon_reason"] = abandon_reason
        if metrics:
            payload["metrics"] = metrics
        if selected is not None:
            payload["selected"] = bool(selected)
        if hypothesis is not None:
            payload["hypothesis"] = hypothesis
        if promoted is not None:
            payload["promoted"] = bool(promoted)
        if promotion_reason is not None:
            payload["promotion_reason"] = promotion_reason
        if promotion_run_id is not None:
            payload["promotion_run_id"] = promotion_run_id
        if evidence_quality is not None:
            payload["evidence_quality"] = evidence_quality
        if blocked_reason is not None:
            payload["blocked_reason"] = blocked_reason
        if source_key is not None:
            payload["source_key"] = source_key
        if source_revision is not None:
            payload["source_revision"] = source_revision
        return self.append_event(
            "attempt_updated", payload, actor=actor, ts=ts, event_id=event_id, ts_unknown=ts_unknown
        )

    def add_action(
        self,
        primitive: str,
        title: str,
        attempt_id: Optional[str] = None,
        target: Optional[str] = None,
        detail: Optional[str] = None,
        status: Optional[str] = None,
        metrics: Optional[Dict[str, Any]] = None,
        artifacts: Optional[List[Dict[str, Any]]] = None,
        phase: Optional[str] = None,
        duration_s: Optional[float] = None,
        started_at: Optional[str] = None,
        ended_at: Optional[str] = None,
        block_id: Optional[str] = None,
        iteration: Optional[int] = None,
        branch: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        *,
        ts_unknown: bool = False,
        source_key: Optional[str] = None,
        source_revision: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock():
            events = self._load_events_unlocked()
            item_id = self._next_id("ACT", events, "item_id")
            payload: Dict[str, Any] = {
                "item_id": item_id,
                "attempt_id": attempt_id,
                "primitive": primitive,
                "title": title,
                "target": target or "",
                "detail": detail or "",
                "status": status or "ok",
                "metrics": metrics or {},
                "artifacts": artifacts or [],
                "phase": phase,
                "duration_s": duration_s,
                "started_at": started_at,
                "ended_at": ended_at,
                "block_id": block_id,
                "iteration": iteration,
                "branch": branch,
            }
            if source_key is not None:
                payload["source_key"] = source_key
            if source_revision is not None:
                payload["source_revision"] = source_revision
            ev, _ = self._append_event_unlocked(
                "action_recorded", payload, actor=actor, ts=ts, event_id=event_id, events=events, ts_unknown=ts_unknown
            )
            return ev

    def add_evidence(
        self,
        title: str,
        primitive: str = "analyze",
        attempt_id: Optional[str] = None,
        source: Optional[str] = None,
        summary: Optional[str] = None,
        artifacts: Optional[List[Dict[str, Any]]] = None,
        block_id: Optional[str] = None,
        iteration: Optional[int] = None,
        branch: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        *,
        ts_unknown: bool = False,
    ) -> Dict[str, Any]:
        with self._lock():
            events = self._load_events_unlocked()
            item_id = self._next_id("E", events, "item_id")
            payload: Dict[str, Any] = {
                "item_id": item_id,
                "attempt_id": attempt_id,
                "primitive": primitive,
                "title": title,
                "source": source or "",
                "summary": summary or "",
                "artifacts": artifacts or [],
                "block_id": block_id,
                "iteration": iteration,
                "branch": branch,
            }
            ev, _ = self._append_event_unlocked(
                "evidence_recorded", payload, actor=actor, ts=ts, event_id=event_id, events=events, ts_unknown=ts_unknown
            )
            return ev

    def add_result(
        self,
        title: str,
        status: str,
        attempt_id: Optional[str] = None,
        primitive: str = "eval_perf",
        metrics: Optional[Dict[str, Any]] = None,
        summary: Optional[str] = None,
        error: Optional[str] = None,
        artifacts: Optional[List[Dict[str, Any]]] = None,
        phase: Optional[str] = None,
        duration_s: Optional[float] = None,
        started_at: Optional[str] = None,
        ended_at: Optional[str] = None,
        block_id: Optional[str] = None,
        iteration: Optional[int] = None,
        branch: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        target: Optional[str] = None,
        measurements: Optional[List[Dict[str, Any]]] = None,
        *,
        evidence_quality: Optional[str] = None,
        case: Optional[str] = None,
        role: Optional[str] = None,
        ts_unknown: bool = False,
        source_key: Optional[str] = None,
        source_revision: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock():
            events = self._load_events_unlocked()
            item_id = self._next_id("R", events, "item_id")
            payload: Dict[str, Any] = {
                "item_id": item_id,
                "attempt_id": attempt_id,
                "primitive": primitive,
                "title": title,
                "target": target or "",
                "status": status,
                "metrics": metrics or {},
                "summary": summary or "",
                "error": error or "",
                "artifacts": artifacts or [],
                "phase": phase,
                "duration_s": duration_s,
                "started_at": started_at,
                "ended_at": ended_at,
                "block_id": block_id,
                "iteration": iteration,
                "branch": branch,
            }
            if measurements:
                payload["measurements"] = measurements
            if evidence_quality is not None:
                payload["evidence_quality"] = evidence_quality
            if case is not None:
                payload["case"] = case
            if role is not None:
                payload["role"] = role
            if source_key is not None:
                payload["source_key"] = source_key
            if source_revision is not None:
                payload["source_revision"] = source_revision
            ev, _ = self._append_event_unlocked(
                "result_recorded", payload, actor=actor, ts=ts, event_id=event_id, events=events, ts_unknown=ts_unknown
            )
            return ev

    def add_edge(
        self,
        source: str,
        target: str,
        edge_type: str = "motivated_by",
        reason: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
        *,
        ts_unknown: bool = False,
    ) -> Dict[str, Any]:
        return self.append_event(
            "edge_added",
            {
                "source": source,
                "target": target,
                "edge_type": edge_type,
                "reason": reason or "",
            },
            actor=actor,
            ts=ts,
            event_id=event_id,
            ts_unknown=ts_unknown,
        )

    def start_phase(
        self,
        phase: str,
        attempt_id: Optional[str] = None,
        label: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        auto_close_previous: bool = True,
    ) -> Dict[str, Any]:
        now_ts = ts or utc_now()
        with self._lock():
            events = self._load_events_unlocked()
            eff_actor = actor or os.environ.get("AGENT_TRACING_ACTOR") or "main"
            if auto_close_previous:
                open_span = self._find_open_phase(
                    events, attempt_id=attempt_id, actor=eff_actor, exact_attempt=True
                )
                if open_span is not None:
                    self._append_event_unlocked(
                        "phase_ended",
                        {
                            "span_id": open_span["span_id"],
                            "phase": open_span["phase"],
                            "attempt_id": open_span.get("attempt_id"),
                            "auto_closed": True,
                        },
                        actor=eff_actor,
                        ts=now_ts,
                        events=events,
                    )
            span_id = self._next_id("P", events, "span_id")
            ev, _ = self._append_event_unlocked(
                "phase_started",
                {
                    "span_id": span_id,
                    "phase": phase,
                    "label": label or phase,
                    "attempt_id": attempt_id,
                },
                actor=eff_actor,
                ts=now_ts,
                events=events,
            )
            return ev

    def end_phase(
        self,
        phase: Optional[str] = None,
        attempt_id: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        span_id: Optional[str] = None,
        exact_attempt: bool = False,
    ) -> Optional[Dict[str, Any]]:
        now_ts = ts or utc_now()
        with self._lock():
            events = self._load_events_unlocked()
            eff_actor = actor or os.environ.get("AGENT_TRACING_ACTOR") or "main"
            open_span = self._find_open_phase(
                events,
                attempt_id=attempt_id,
                actor=eff_actor,
                phase=phase,
                span_id=span_id,
                exact_attempt=exact_attempt,
            )
            if open_span is None:
                return None
            ev, _ = self._append_event_unlocked(
                "phase_ended",
                {
                    "span_id": open_span["span_id"],
                    "phase": open_span["phase"],
                    "attempt_id": open_span.get("attempt_id"),
                    "auto_closed": False,
                },
                actor=eff_actor,
                ts=now_ts,
                events=events,
            )
            return ev

    def _find_open_phase(
        self,
        events: List[Dict[str, Any]],
        attempt_id: Optional[str],
        actor: str,
        phase: Optional[str] = None,
        span_id: Optional[str] = None,
        exact_attempt: bool = False,
    ) -> Optional[Dict[str, Any]]:
        closed = {e.get("span_id") for e in events if e.get("type") == "phase_ended"}
        for ev in reversed(events):
            if ev.get("type") != "phase_started":
                continue
            if ev.get("span_id") in closed:
                continue
            if span_id is not None:
                if ev.get("span_id") == span_id:
                    return ev
                continue
            if ev.get("actor") != actor:
                continue
            if exact_attempt:
                if ev.get("attempt_id") != attempt_id:
                    continue
            elif attempt_id is not None and ev.get("attempt_id") != attempt_id:
                continue
            if phase is not None and ev.get("phase") != phase:
                continue
            return ev
        return None

    def start_block(
        self,
        kind: str,
        title: str,
        attempt_id: Optional[str] = None,
        parent_block_id: Optional[str] = None,
        branch: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        block_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock():
            events = self._load_events_unlocked()
            bid = block_id or self._next_id("B", events, "block_id")
            ev, _ = self._append_event_unlocked(
                "block_started",
                {
                    "block_id": bid,
                    "kind": kind,
                    "title": title,
                    "attempt_id": attempt_id,
                    "parent_block_id": parent_block_id,
                    "branch": branch,
                },
                actor=actor,
                ts=ts,
                events=events,
            )
            return ev

    def end_block(
        self,
        block_id: str,
        summary: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.append_event(
            "block_ended",
            {
                "block_id": block_id,
                "summary": summary or "",
            },
            actor=actor,
            ts=ts,
        )

    def register_primitive(
        self,
        name: str,
        category: str = "custom",
        label: Optional[str] = None,
        icon: str = "tag",
        default_phase: Optional[str] = None,
        description: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        return self.append_event(
            "primitive_registered",
            {
                "name": name,
                "category": category,
                "label": label or name,
                "icon": icon,
                "default_phase": default_phase,
                "description": description or "",
            },
            actor=actor,
        )

    def add_usage(
        self,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        total_tokens: Optional[int] = None,
        cost_usd: Optional[float] = None,
        model: Optional[str] = None,
        attempt_id: Optional[str] = None,
        source: Optional[str] = None,
        actor: Optional[str] = None,
        ts: Optional[str] = None,
        event_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        inp = max(0, int(input_tokens or 0))
        out = max(0, int(output_tokens or 0))
        cache_r = max(0, int(cache_read_tokens or 0))
        cache_w = max(0, int(cache_write_tokens or 0))
        reason = max(0, int(reasoning_tokens or 0))
        tot = max(0, int(total_tokens)) if total_tokens is not None else (inp + out)
        payload: Dict[str, Any] = {
            "attempt_id": attempt_id,
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_tokens": cache_r,
            "cache_write_tokens": cache_w,
            "reasoning_tokens": reason,
            "total_tokens": tot,
            "model": model or "",
            "source": source or "",
        }
        if cost_usd is not None:
            payload["cost_usd"] = round(float(cost_usd), 6)
        return self.append_event("usage_recorded", payload, actor=actor, ts=ts, event_id=event_id)
