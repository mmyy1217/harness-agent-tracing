"""Command wrapper that automatically captures timing, logs, exit code, and metrics."""

import codecs
import hashlib
import json
import math
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
from typing import Any, BinaryIO, Dict, List, Optional, Pattern, TextIO, Tuple

from .guard import register_active_run, unregister_active_run
from .store import TraceStore, utc_now

MAX_CAPTURED_LOG_CHARS = 1_000_000
READ_CHUNK_CHARS = 8192
MAX_REGEX_LINE_BUF_CHARS = 65536
MAX_REGEX_TAIL_CHARS = 65536


PHASE_TO_PRIMITIVE = {
    "compile": "compile",
    "build": "compile",
    "eval": "eval_perf",
    "accuracy": "eval_accuracy",
    "perf": "eval_perf",
    "simulate": "run_simulator",
    "profile": "run_profiler",
    "wait_device": "wait_device",
}

PRIMITIVE_TO_PHASE = {
    "compile": "compile",
    "eval_accuracy": "eval",
    "eval_perf": "eval",
    "run_simulator": "simulate",
    "run_profiler": "profile",
    "wait_device": "wait_device",
    "write_kernel": "edit",
}

_INFER_RULES: List[Tuple[Tuple[str, ...], Tuple[str, str]]] = [
    (("ncu", "nsys", "profile", "rocprof"), ("profile", "run_profiler")),
    (("sim", "simulator"), ("simulate", "run_simulator")),
    (("bench", "perf", "speed"), ("eval", "eval_perf")),
    (("verify", "test", "pytest", "check", "accuracy"), ("eval", "eval_accuracy")),
    (("build", "nvcc", "gcc", "g++", "clang", "clang++", "cmake", "ninja", "compile"), ("compile", "compile")),
]


def _cmd_word_tokens(args: List[str]) -> List[str]:
    words: List[str] = []
    for arg in args:
        words.extend(re.findall(r"[a-z0-9+]+", arg.lower()))
    return words


def infer_phase_and_primitive(cmd: List[str]) -> Tuple[str, str]:
    """Infer (phase, primitive) from command tokens when both are omitted."""
    if not cmd:
        return ("eval", "eval_perf")
    # Check executable token first so e.g. `nvcc test.cu` or `ncu ./bench` resolves by tool.
    head_words = set(_cmd_word_tokens([cmd[0]]))
    for keywords, result in _INFER_RULES:
        if any(k in head_words for k in keywords):
            return result
    all_words = set(_cmd_word_tokens(cmd))
    for keywords, result in _INFER_RULES:
        if any(k in all_words for k in keywords):
            return result
    return ("eval", "eval_perf")


def resolve_phase_and_primitive(
    cmd: List[str],
    phase: Optional[str] = None,
    primitive: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve effective (phase, primitive), inferring from cmd when both are omitted."""
    if phase is None and primitive is None:
        return infer_phase_and_primitive(cmd)
    eff_phase = phase or PRIMITIVE_TO_PHASE.get(primitive or "", "eval")
    eff_prim = primitive or PHASE_TO_PRIMITIVE.get(eff_phase, "eval_perf")
    return eff_phase, eff_prim


def _coerce_scalar(raw: str) -> Any:
    raw = raw.strip()
    try:
        if "." in raw or "e" in raw.lower():
            val = float(raw)
            return val if math.isfinite(val) else raw
        return int(raw)
    except ValueError:
        return raw


def _compile_regex_metrics(patterns: List[str]) -> List[Tuple[str, Pattern[str]]]:
    compiled: List[Tuple[str, Pattern[str]]] = []
    for spec in patterns:
        if "=" not in spec:
            raise ValueError(f"Metric regex must be name=REGEX, got: {spec!r}")
        key, pat = spec.split("=", 1)
        key_clean = key.strip()
        if not key_clean:
            raise ValueError(f"Metric regex name cannot be empty, got: {spec!r}")
        try:
            rx = re.compile(pat, flags=re.MULTILINE)
        except re.error as exc:
            raise ValueError(f"Invalid metric regex for '{key_clean}': {exc}") from exc
        compiled.append((key_clean, rx))
    return compiled


def _match_compiled_metrics(text: str, compiled: List[Tuple[str, Pattern[str]]], out: Dict[str, Any]) -> None:
    for key, rx in compiled:
        if key in out:
            continue
        m = rx.search(text)
        if m:
            val = m.group(1) if m.lastindex else m.group(0)
            out[key] = _coerce_scalar(val)


def _extract_regex_metrics(text: str, patterns: List[str]) -> Dict[str, Any]:
    metrics: Dict[str, Any] = {}
    _match_compiled_metrics(text, _compile_regex_metrics(patterns), metrics)
    return metrics


def _file_signature(path: Path) -> Optional[Tuple[int, int, int, Optional[str]]]:
    if not path.exists() or not path.is_file():
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    digest: Optional[str] = None
    if st.st_size <= 262_144:
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            digest = None
    return (st.st_ino, st.st_mtime_ns, st.st_size, digest)


def _is_sandbox_network_block(stderr_text: str) -> bool:
    low = (stderr_text or "").lower()
    if "operation not permitted" not in low:
        return False
    return any(tok in low for tok in ("ssh:", "connect", "socket", "port 22", "network", "sendto", "bind"))


_MEASUREMENT_LIST_KEYS = ("measurements", "cases", "results", "shapes")


def _is_scalar(val: Any) -> bool:
    if isinstance(val, (bool, str, int)):
        return True
    if isinstance(val, float):
        return math.isfinite(val)
    return False


def _normalize_measurement_rows(rows: List[Any]) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        row: Dict[str, Any] = {}
        for k, v in raw.items():
            key = str(k)
            if _is_scalar(v):
                row[key] = v
            elif isinstance(v, list) and 0 < len(v) <= 8 and all(_is_scalar(x) for x in v):
                row[key] = list(v)
        if row:
            cleaned.append(row)
    return cleaned


def _read_measurements(path: Path, strict: bool = False) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    if not path.exists() or not path.is_file():
        if strict:
            raise ValueError(f"Metric JSON file not found: {path}")
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"Failed to parse metric JSON '{path}': {exc}") from exc
        return {}, []
    if isinstance(data, list) and all(isinstance(row, dict) for row in data):
        return {}, data
    if not isinstance(data, dict):
        if strict:
            raise ValueError(f"Metric JSON '{path}' must be a JSON object or list of objects")
        return {}, []
    metrics: Dict[str, Any] = {}
    # Support either top-level numeric fields or nested "metrics" dict
    source = data.get("metrics") if isinstance(data.get("metrics"), dict) else data
    for k, v in source.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            metrics[str(k)] = v
    measurements: List[Dict[str, Any]] = []
    for list_key in _MEASUREMENT_LIST_KEYS:
        candidate = data.get(list_key)
        if isinstance(candidate, list) and candidate and all(isinstance(row, dict) for row in candidate):
            measurements = _normalize_measurement_rows(candidate)
            if measurements:
                break
    return metrics, measurements


def run_wrapped_command(
    store: TraceStore,
    cmd: List[str],
    attempt_id: Optional[str] = None,
    phase: Optional[str] = None,
    primitive: Optional[str] = None,
    title: Optional[str] = None,
    metric_regex: Optional[List[str]] = None,
    metric_json: Optional[str] = None,
    metric_json_optional: bool = False,
    block_id: Optional[str] = None,
    iteration: Optional[int] = None,
    branch: Optional[str] = None,
    actor: Optional[str] = None,
    cwd: Optional[Path] = None,
    echo: bool = True,
) -> Tuple[int, Dict[str, Any]]:
    """Run a shell/executable command, capturing exact timing, logs, and metrics."""
    if not cmd:
        raise ValueError("Command cannot be empty")

    # Validate & compile all metric regexes BEFORE executing the command so invalid
    # patterns fail fast instead of running an expensive command and dropping its result.
    compiled_regex = _compile_regex_metrics(metric_regex or [])

    resolved_metric_json: Optional[Path] = None
    pre_metric_json_sig: Optional[Tuple[int, int, int, Optional[str]]] = None
    if metric_json:
        mj_path = Path(metric_json)
        resolved_metric_json = mj_path if mj_path.is_absolute() else (store.workspace_root / mj_path).resolve()
        if metric_json_optional:
            pre_metric_json_sig = _file_signature(resolved_metric_json)

    eff_phase, eff_prim = resolve_phase_and_primitive(cmd, phase=phase, primitive=primitive)
    eff_title = title or " ".join(cmd[:4]) + (" ..." if len(cmd) > 4 else "")

    started_at = utc_now()
    t0 = time.monotonic()

    stdout_chunks: List[str] = []
    stderr_chunks: List[str] = []
    stdout_len = [0]
    stderr_len = [0]
    stdout_truncated = [False]
    stderr_truncated = [False]
    stdout_stream_metrics: Dict[str, Any] = {}
    stderr_stream_metrics: Dict[str, Any] = {}
    stdout_tail = [""]
    stderr_tail = [""]

    def _drain(
        stream: Optional[BinaryIO],
        chunks: List[str],
        length: List[int],
        trunc: List[bool],
        stream_metrics: Dict[str, Any],
        tail_holder: List[str],
        dest: Optional[TextIO],
    ) -> None:
        if stream is None:
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        read_fn = getattr(stream, "read1", stream.read)
        line_buf = ""
        tail_buf = ""

        def _process_text(text_piece: str) -> None:
            nonlocal line_buf, tail_buf
            if not text_piece:
                return
            text_piece = text_piece.replace("\r\n", "\n")
            if dest is not None:
                dest.write(text_piece)
                dest.flush()
            if length[0] < MAX_CAPTURED_LOG_CHARS:
                rem = MAX_CAPTURED_LOG_CHARS - length[0]
                piece = text_piece[:rem]
                chunks.append(piece)
                length[0] += len(piece)
                if len(text_piece) > rem:
                    trunc[0] = True
            else:
                trunc[0] = True
            if compiled_regex:
                if len(stream_metrics) < len(compiled_regex):
                    line_buf += text_piece
                    if "\n" in line_buf:
                        parts = line_buf.split("\n")
                        for complete_line in parts[:-1]:
                            _match_compiled_metrics(complete_line, compiled_regex, stream_metrics)
                        line_buf = parts[-1]
                    if len(line_buf) > MAX_REGEX_LINE_BUF_CHARS:
                        # Only match strictly before the retained overlap tail so a value
                        # straddling the buffer's right edge is never matched prematurely.
                        cut = len(line_buf) - 4096
                        for key, pattern in compiled_regex:
                            if key in stream_metrics:
                                continue
                            match = pattern.search(line_buf)
                            if match and match.start() < cut and match.end() < len(line_buf):
                                value = match.group(1) if match.lastindex else match.group()
                                stream_metrics[key] = _coerce_scalar(value)
                        line_buf = line_buf[-4096:]
                tail_buf = (tail_buf + text_piece)[-MAX_REGEX_TAIL_CHARS:]

        try:
            while True:
                raw = read_fn(READ_CHUNK_CHARS)
                if not raw:
                    break
                _process_text(decoder.decode(raw, final=False))
            _process_text(decoder.decode(b"", final=True))
            if compiled_regex and line_buf and len(stream_metrics) < len(compiled_regex):
                _match_compiled_metrics(line_buf, compiled_regex, stream_metrics)
            tail_holder[0] = tail_buf
        finally:
            stream.close()

    active_run_id = register_active_run(store, actor=actor, cmd_label=eff_title)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd or store.workspace_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
        )
    except OSError as exc:
        unregister_active_run(store, active_run_id)
        duration_s = round(time.monotonic() - t0, 4)
        ended_at = utc_now()
        err_msg = f"Failed to execute command: {exc}"
        if echo:
            sys.stderr.write(err_msg + "\n")
        combined = f"$ {shlex.join(cmd)}\n# exit_code=127 duration_s={duration_s}\n\n{err_msg}\n"
        artifacts = [store.save_text_artifact(f"run-{eff_prim}", combined, kind="command_log")]
        ev = store.add_result(
            title=eff_title,
            status="failed",
            attempt_id=attempt_id,
            primitive=eff_prim,
            target=shlex.join(cmd),
            metrics={},
            summary=f"exit=127, duration={duration_s:.2f}s",
            error=err_msg,
            artifacts=artifacts,
            phase=eff_phase,
            duration_s=duration_s,
            started_at=started_at,
            ended_at=ended_at,
            block_id=block_id,
            iteration=iteration,
            branch=branch,
            actor=actor,
        )
        return 127, ev

    try:
        t_out = threading.Thread(
            target=_drain,
            args=(proc.stdout, stdout_chunks, stdout_len, stdout_truncated, stdout_stream_metrics, stdout_tail, sys.stdout if echo else None),
        )
        t_err = threading.Thread(
            target=_drain,
            args=(proc.stderr, stderr_chunks, stderr_len, stderr_truncated, stderr_stream_metrics, stderr_tail, sys.stderr if echo else None),
        )
        t_out.start()
        t_err.start()
        proc.wait()
        t_out.join()
        t_err.join()
    finally:
        unregister_active_run(store, active_run_id)

    duration_s = round(time.monotonic() - t0, 4)
    ended_at = utc_now()

    stdout_text = "".join(stdout_chunks) + ("\n... [stdout truncated]\n" if stdout_truncated[0] else "")
    stderr_text = "".join(stderr_chunks) + ("\n... [stderr truncated]\n" if stderr_truncated[0] else "")

    combined = (
        f"$ {shlex.join(cmd)}\n"
        f"# exit_code={proc.returncode} duration_s={duration_s}\n\n"
        f"--- STDOUT ---\n{stdout_text}\n"
        f"--- STDERR ---\n{stderr_text}\n"
    )
    artifacts: List[Dict[str, Any]] = [
        store.save_text_artifact(f"run-{eff_prim}", combined, kind="command_log")
    ]

    metrics: Dict[str, Any] = {}
    if compiled_regex:
        # Prefer full-stream line matches first so values straddling the log truncation
        # boundary are never shadowed by a truncated prefix in stdout_text/stderr_text.
        for k, v in stdout_stream_metrics.items():
            metrics.setdefault(k, v)
        if stdout_tail[0]:
            _match_compiled_metrics(stdout_tail[0], compiled_regex, metrics)
        _match_compiled_metrics(stdout_text, compiled_regex, metrics)
        for k, v in stderr_stream_metrics.items():
            metrics.setdefault(k, v)
        if stderr_tail[0]:
            _match_compiled_metrics(stderr_tail[0], compiled_regex, metrics)
        _match_compiled_metrics(stderr_text, compiled_regex, metrics)
    measurements = []
    if metric_json and resolved_metric_json is not None:
        post_sig = _file_signature(resolved_metric_json)
        if post_sig is not None:
            # When using optional config default_metric_json, only read if created/modified during this run.
            is_fresh = (not metric_json_optional) or (pre_metric_json_sig is None) or (post_sig != pre_metric_json_sig)
            if is_fresh:
                json_metrics, measurements = _read_measurements(resolved_metric_json)
                metrics.update(json_metrics)
                artifacts.append(store.reference_artifact(metric_json, kind="metrics_json", copy_if_small=True))
        elif not metric_json_optional:
            artifacts.append(store.reference_artifact(metric_json, kind="metrics_json", copy_if_small=True))

    status = "passed" if proc.returncode == 0 else "failed"
    err_tail = ""
    if proc.returncode != 0:
        lines = [ln for ln in (stderr_text or stdout_text).splitlines() if ln.strip()]
        err_tail = "\n".join(lines[-8:])
        if echo and _is_sandbox_network_block(stderr_text):
            sys.stderr.write(
                "[trace-hint] 检测到本地沙箱拦截了网络/Socket 访问（非远端设备故障）。"
                "在 Codex/沙箱环境中运行 SSH 命令时，请直接对整条 `harness-tracer run -- ...` 申请提权；"
                "若受策略限制只能裸跑远端命令，跑完后请用 "
                '`harness-tracer result --target "<cmd>" --duration <秒> --metric-json <results.json> --log <job.log>` '
                "补齐命令、耗时与快照。\n"
            )

    ev = store.add_result(
        title=eff_title,
        status=status,
        attempt_id=attempt_id,
        primitive=eff_prim,
        target=shlex.join(cmd),
        metrics=metrics,
        measurements=measurements,
        summary=f"exit={proc.returncode}, duration={duration_s:.2f}s",
        error=err_tail,
        artifacts=artifacts,
        phase=eff_phase,
        duration_s=duration_s,
        started_at=started_at,
        ended_at=ended_at,
        block_id=block_id,
        iteration=iteration,
        branch=branch,
        actor=actor,
    )
    return proc.returncode, ev
