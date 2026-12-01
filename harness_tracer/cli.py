"""Command-line interface for agent-tracing (`harness-tracer` / `python3 -m harness_tracer`)."""

import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from . import __version__
from .checker import check_trace, format_check_report, record_render_state, select_inline_hint
from .exporters import export_bundle, export_mermaid, format_summary
from .graph import build_dag
from .guard import parse_hook_stdin, run_guard_post_tool, run_guard_stop
from .harness_sync import find_harness_managed_trace_conflict, get_harness_trace_binding, sync_harness_project
from .ingest import ingest_file, ingest_spans, run_adapter
from .renderer import render_html
from .runner import _read_measurements, resolve_phase_and_primitive, run_wrapped_command
from .server import serve_trace
from .store import TraceStore, VALID_EVIDENCE_QUALITIES, VALID_ITEM_ROLES, atomic_write_bytes, slugify, validate_event
from .usage import sync_usage_to_store


def _parse_kv_metrics(items: Optional[List[str]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for raw in items or []:
        if "=" not in raw:
            raise ValueError(f"Metric must be key=value, got: {raw}")
        k, v = raw.split("=", 1)
        v = v.strip()
        try:
            if "." in v or "e" in v.lower():
                fval = float(v)
                parsed: Any = fval if math.isfinite(fval) else v
            else:
                parsed = int(v)
        except ValueError:
            parsed = v
        out[k.strip()] = parsed
    return out


def _parse_relations(args: argparse.Namespace) -> List[Tuple[str, str, Optional[str]]]:
    rels: List[Tuple[str, str, Optional[str]]] = []
    reason = getattr(args, "reason", None)
    code_reason = getattr(args, "code_reason", None)
    has_explicit_code_from = bool(getattr(args, "code_from", None))
    first_motivated_src: Optional[str] = None
    for spec in getattr(args, "from_rel", None) or []:
        parts = spec.split(":", 2)
        if len(parts) == 3:
            src, etype, rel_reason = parts[0], parts[1], parts[2].strip()
        elif len(parts) == 2:
            src, etype, rel_reason = parts[0], parts[1], reason
        else:
            src, etype, rel_reason = parts[0], "motivated_by", reason
        src_clean = src.strip()
        etype_clean = etype.strip()
        if etype_clean == "code_from":
            has_explicit_code_from = True
        elif etype_clean in ("motivated_by", "derived_from") and first_motivated_src is None:
            first_motivated_src = src_clean
        rels.append((src_clean, etype_clean, rel_reason))
    for src in getattr(args, "pivot", None) or []:
        rels.append((src.strip(), "pivoted_from", reason))
    for src in getattr(args, "code_from", None) or []:
        src_clean = src.strip()
        eff_code_reason = code_reason if code_reason is not None else f"Reuse code base from {src_clean}"
        rels.append((src_clean, "code_from", eff_code_reason))
    for src in getattr(args, "absorb", None) or []:
        rels.append((src.strip(), "absorbed", reason))
    if (
        first_motivated_src is not None
        and not has_explicit_code_from
        and not getattr(args, "no_code_from", False)
    ):
        eff_code_reason = code_reason if code_reason is not None else f"Reuse code base from {first_motivated_src}"
        rels.append((first_motivated_src, "code_from", eff_code_reason))
    return rels


def _resolve_attempt_id(
    store: TraceStore,
    explicit: Optional[str],
    no_attempt: bool,
    actor: Optional[str],
) -> Optional[str]:
    if no_attempt:
        return None
    if explicit is not None:
        return explicit
    return store.get_current_attempt(actor=actor)


def _check_skill_mount(workspace_root: Path) -> Dict[str, Any]:
    home = Path.home()
    candidates = [
        ("workspace", workspace_root / ".agents" / "skills" / "harness-tracer"),
        ("workspace", workspace_root / ".claude" / "skills" / "harness-tracer"),
        ("workspace", workspace_root / ".cac" / "skills" / "harness-tracer"),
        ("global", home / ".gemini" / "config" / "skills" / "harness-tracer"),
        ("global", home / ".codex" / "skills" / "harness-tracer"),
        ("global", home / ".claude" / "skills" / "harness-tracer"),
        ("global", home / ".cac" / "skills" / "harness-tracer"),
    ]
    mounts: List[Dict[str, Any]] = []
    found_valid = False
    for scope, path in candidates:
        is_symlink = path.is_symlink()
        exists = path.exists()
        if is_symlink and not exists:
            mounts.append(
                {
                    "scope": scope,
                    "path": str(path),
                    "present": False,
                    "mode": "broken_symlink",
                    "target": str(path.readlink()),
                    "skill_md": False,
                }
            )
            continue
        if exists:
            skill_md = (path / "SKILL.md").is_file()
            entry: Dict[str, Any] = {
                "scope": scope,
                "path": str(path),
                "present": True,
                "mode": "symlink" if is_symlink else "copy",
                "skill_md": skill_md,
            }
            if is_symlink:
                entry["target"] = str(path.resolve())
            mounts.append(entry)
            if skill_md:
                found_valid = True
        else:
            mounts.append({"scope": scope, "path": str(path), "present": False, "mode": "missing", "skill_md": False})
    return {"status": "ok" if found_valid else "missing", "mounts": mounts}


def _scan_events_file(events_path: Path) -> Tuple[int, List[str], List[Dict[str, Any]]]:
    raw_lines = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
    valid_lines: List[str] = []
    invalid_lines: List[Dict[str, Any]] = []
    total = 0
    for lineno, raw in enumerate(raw_lines, start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        total += 1
        try:
            parsed = json.loads(stripped)
            validate_event(parsed)
            valid_lines.append(stripped)
        except (json.JSONDecodeError, ValueError) as exc:
            invalid_lines.append({"line": lineno, "error": str(exc)})
    return total, valid_lines, invalid_lines


def _run_doctor(store: TraceStore, repair: bool = False) -> Tuple[int, Dict[str, Any]]:
    skill_info = _check_skill_mount(store.workspace_root)
    trace_info: Dict[str, Any] = {
        "active_trace": store.trace_id,
        "status": "no_active_trace",
        "total_lines": 0,
        "valid_lines": 0,
        "invalid_lines": [],
        "repaired": False,
    }
    exit_code = 0

    if store.trace_id:
        events_path = store.events_path
        trace_info["events_path"] = str(events_path)
        if not events_path.exists():
            trace_info["status"] = "missing_events_file"
        elif repair:
            # Lock the entire read -> filter -> backup -> atomic replace sequence so concurrent appends are never lost.
            with store._lock():
                total, valid_lines, invalid_lines = _scan_events_file(events_path)
                trace_info["total_lines"] = total
                trace_info["valid_lines"] = len(valid_lines)
                trace_info["invalid_lines"] = invalid_lines
                if not invalid_lines:
                    trace_info["status"] = "ok"
                else:
                    bak_path = events_path.with_name(events_path.name + ".bak")
                    shutil.copy2(events_path, bak_path)
                    repaired_content = ("\n".join(valid_lines) + ("\n" if valid_lines else "")).encode("utf-8")
                    atomic_write_bytes(events_path, repaired_content)
                    trace_info["status"] = "repaired"
                    trace_info["repaired"] = True
                    trace_info["backup_path"] = str(bak_path)
                    trace_info["dropped_lines"] = len(invalid_lines)
        else:
            with store._shared_lock():
                total, valid_lines, invalid_lines = _scan_events_file(events_path)
            trace_info["total_lines"] = total
            trace_info["valid_lines"] = len(valid_lines)
            trace_info["invalid_lines"] = invalid_lines
            if not invalid_lines:
                trace_info["status"] = "ok"
            else:
                trace_info["status"] = "corrupt"
                exit_code = 1

    report = {
        "version": __version__,
        "workspace_root": str(store.workspace_root),
        "base_dir": str(store.base_dir),
        "skill_mount": skill_info,
        "trace": trace_info,
    }
    return exit_code, report


def _sync_copied_skill_mounts(repo_root: Path, workspace_root: Optional[Path]) -> Tuple[List[str], List[Dict[str, str]]]:
    """Update only repository-managed files (SKILL.md and references/*) in copy-mounted skill dirs."""
    ws = workspace_root or Path.cwd()
    info = _check_skill_mount(ws)
    synced: List[str] = []
    errors: List[Dict[str, str]] = []
    src_skill = repo_root / "SKILL.md"
    src_refs = repo_root / "references"
    if not src_skill.is_file():
        return synced, errors
    for m in info.get("mounts") or []:
        if not m.get("present") or m.get("mode") != "copy":
            continue
        dst_dir = Path(m["path"])
        try:
            if dst_dir.resolve() == repo_root.resolve():
                continue
            shutil.copy2(src_skill, dst_dir / "SKILL.md")
            if src_refs.is_dir():
                dst_refs = dst_dir / "references"
                for src_file in sorted(src_refs.rglob("*")):
                    if not src_file.is_file():
                        continue
                    rel = src_file.relative_to(src_refs)
                    dst_file = dst_refs / rel
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, dst_file)
            synced.append(str(dst_dir))
        except OSError as exc:
            errors.append({"path": str(dst_dir), "error": str(exc)})
    return synced, errors


def _run_upgrade(workspace_root: Optional[Path] = None) -> Tuple[int, Dict[str, Any]]:
    repo_root = Path(__file__).resolve().parents[1]
    is_git_repo = (repo_root / ".git").exists()
    if not is_git_repo:
        return 1, {
            "status": "not_a_git_repo",
            "repo_root": str(repo_root),
            "version": __version__,
            "message": f"{repo_root} is not a git repository; cannot run git pull.",
        }
    try:
        res = subprocess.run(
            ["git", "pull", "--ff-only"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        return 1, {
            "status": "failed",
            "repo_root": str(repo_root),
            "version": __version__,
            "error": str(exc),
        }
    pull_ok = res.returncode == 0
    synced_copies, sync_errors = _sync_copied_skill_mounts(repo_root, workspace_root) if pull_ok else ([], [])
    if not pull_ok:
        status = "failed"
        rc = 1
    elif sync_errors:
        status = "sync_failed"
        rc = 1
    else:
        status = "ok"
        rc = 0
    return rc, {
        "status": status,
        "repo_root": str(repo_root),
        "version": __version__,
        "returncode": res.returncode,
        "stdout": res.stdout.strip(),
        "stderr": res.stderr.strip(),
        "synced_copies": synced_copies,
        "sync_errors": sync_errors,
    }


def _print_result(data: Any, as_json: bool, human_line: str) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(human_line)


def _emit_inline_hint(store: TraceStore, command: str, attempt_id: Optional[str] = None) -> None:
    try:
        hint = select_inline_hint(store, command=command, attempt_id=attempt_id)
        if hint:
            print(hint, file=sys.stderr)
    except Exception:
        pass


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--trace", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--actor", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    p = argparse.ArgumentParser(
        prog="harness-tracer",
        description="Lightweight, pluggable DAG tracing and phase profiling for KernelAgents.",
    )
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--dir", type=Path, default=None, help="Trace storage root (default: .agent-tracing)")
    p.add_argument("--trace", default=None, help="Trace ID (defaults to active trace)")
    p.add_argument("--actor", default=None, help="Actor/agent identifier (default: main)")
    p.add_argument("--json", action="store_true", default=False, help="Output JSON")

    sub = p.add_subparsers(dest="command", required=True)

    # init
    sp = sub.add_parser("init", parents=[common], help="Initialize a new trace session")
    sp.add_argument("title", help="Trace title (e.g., 'GEMM FP16 optimization')")
    sp.add_argument("--id", dest="trace_id", default=None, help="Explicit trace ID")
    sp.add_argument("--operator", default=None, help="Operator name")
    sp.add_argument("--target", default=None, help="Hardware/backend target (e.g., Ascend910B, H100 CUDA, Triton)")
    sp.add_argument("--metric", default=None, help="Primary optimization metric (e.g., latency_ms, speedup)")
    sp.add_argument("--higher-is-better", action="store_true", help="Primary metric is higher-is-better")
    sp.add_argument("--description", default=None, help="Short description")
    sp.add_argument(
        "--lang",
        choices=["zh-CN", "en"],
        default=None,
        help="Language for narrative prose (hypothesis/summary/reason/descriptions; default: zh-CN)",
    )
    sp.add_argument("--force", action="store_true", help="Overwrite an existing trace with the same ID")

    # list / use
    sub.add_parser("list", parents=[common], help="List traces in the workspace")
    sp = sub.add_parser("use", parents=[common], help="Switch active trace")
    sp.add_argument("trace_id", help="Trace ID to activate")

    # attempt
    sp = sub.add_parser("attempt", parents=[common], help="Record a new optimization attempt (node in global DAG)")
    sp.add_argument("title", help="Short description of what this attempt tries")
    sp.add_argument("--id", dest="attempt_id", default=None, help="Optional custom attempt ID (e.g., A1)")
    sp.add_argument("--hypothesis", "--idea", dest="hypothesis", default=None, help="Optimization idea / rationale (bottleneck + change + expected win)")
    sp.add_argument(
        "--from",
        dest="from_rel",
        action="append",
        help="Causal/code link SRC, SRC:EDGE_TYPE, or SRC:EDGE_TYPE:REASON",
    )
    sp.add_argument("--pivot", action="append", help="Shortcut for --from SRC:pivoted_from")
    sp.add_argument("--code-from", action="append", help="Shortcut for --from SRC:code_from (override auto-inferred code parent)")
    sp.add_argument("--no-code-from", action="store_true", help="Do not auto-infer code_from from --from parent")
    sp.add_argument("--code-reason", default=None, help="Short reason for --code-from link(s)")
    sp.add_argument("--absorb", action="append", help="Shortcut for --from SRC:absorbed")
    sp.add_argument("--reason", default=None, help="Short reason for causal link(s)")
    sp.add_argument("--tag", action="append", help="Optional tag")
    sp.add_argument("--no-git", action="store_true", help="Skip automatic git commit/diff capture")

    # update
    sp = sub.add_parser("update", parents=[common], help="Update an attempt status, summary, abandon reason, or metrics")
    sp.add_argument("attempt_id", nargs="?", default=None, help="Attempt ID (e.g., A1; defaults to current active attempt)")
    sp.add_argument("--status", default=None, help="Status (running|passed|improved|regressed|failed|abandoned|blocked|timeout)")
    sp.add_argument("--hypothesis", "--idea", dest="hypothesis", default=None, help="Update optimization idea / rationale")
    sp.add_argument("--summary", default=None, help="Measured result & tradeoff summary")
    sp.add_argument("--abandon-reason", default=None, help="Why this direction was abandoned")
    sp.add_argument(
        "--evidence-quality",
        choices=list(VALID_EVIDENCE_QUALITIES),
        default=None,
        help="Evidence scope/validity (exclusive|diagnostic|insufficient|blocked)",
    )
    sp.add_argument("--blocked-reason", default=None, help="Why verification/retest was blocked or timed out")
    sp.add_argument("--metric", action="append", help="Metric key=value (repeatable)")
    sel_grp = sp.add_mutually_exclusive_group()
    sel_grp.add_argument("--select", action="store_true", help="Mark this attempt as the chosen delivery/handoff baseline")
    sel_grp.add_argument("--unselect", action="store_true", help="Clear the delivery/handoff baseline mark from this attempt")

    # action
    sp = sub.add_parser("action", parents=[common], help="Record a typed primitive action inside an attempt")
    sp.add_argument("primitive", help="Primitive name (e.g., write_kernel, use_skill, web_search, cite_knowledge)")
    sp.add_argument("title", help="Short action title")
    sp.add_argument("--attempt", default=None, help="Owning attempt ID (defaults to current active attempt)")
    sp.add_argument("--no-attempt", action="store_true", help="Do not attach to current active attempt")
    sp.add_argument("--target", default=None, help="Target URL, file path, skill name, etc. (auto-snapshotted for write_kernel if a file)")
    sp.add_argument("--detail", default=None, help="Detailed explanation (e.g., code-linked breakdown of changes and hardware rationale)")
    sp.add_argument("--detail-file", default=None, help="Read detailed multi-line explanation from a UTF-8 file")
    sp.add_argument("--status", default="ok", help="Status (ok|passed|failed|info)")
    sp.add_argument("--phase", default=None, help="Phase name for profiling")
    sp.add_argument("--duration", type=float, default=None, help="Duration in seconds (optional)")
    sp.add_argument("--metric", action="append", help="Metric key=value")
    sp.add_argument("--file", dest="code_files", action="append", help="Source file(s) to snapshot for parent-child code diff (repeatable)")
    sp.add_argument("--artifact", action="append", help="Referenced artifact path (auto-snapshotted if <=64KB)")
    sp.add_argument("--no-snapshot", action="store_true", help="Do not copy small artifacts into trace artifacts/")
    sp.add_argument("--block", default=None, help="Owning block ID (loop/tree)")
    sp.add_argument("--iter", dest="iteration", type=int, default=None, help="Loop iteration number")
    sp.add_argument("--branch", default=None, help="Tree branch name")

    # evidence
    sp = sub.add_parser("evidence", parents=[common], help="Record diagnostic evidence, profile finding, or knowledge citation")
    sp.add_argument("title", help="Evidence title")
    sp.add_argument("--attempt", default=None, help="Owning attempt ID (defaults to current active attempt)")
    sp.add_argument("--no-attempt", action="store_true", help="Do not attach to current active attempt")
    sp.add_argument("--primitive", default="analyze", help="Primitive (default: analyze)")
    sp.add_argument("--source", default=None, help="Source URL, file path, or tool")
    sp.add_argument("--summary", default=None, help="Key takeaway")
    sp.add_argument("--artifact", action="append", help="Referenced artifact path (auto-snapshotted if <=64KB)")
    sp.add_argument("--no-snapshot", action="store_true", help="Do not copy small artifacts into trace artifacts/")
    sp.add_argument("--block", default=None, help="Owning block ID")
    sp.add_argument("--iter", dest="iteration", type=int, default=None, help="Loop iteration number")
    sp.add_argument("--branch", default=None, help="Tree branch name")

    # result
    sp = sub.add_parser("result", parents=[common], help="Record a compile, accuracy, performance, or simulation result")
    sp.add_argument("title", help="Result title")
    sp.add_argument("--attempt", default=None, help="Owning attempt ID (defaults to current active attempt)")
    sp.add_argument("--no-attempt", action="store_true", help="Do not attach to current active attempt")
    sp.add_argument("--status", required=True, help="Status (passed|improved|regressed|failed|blocked|timeout|skipped)")
    sp.add_argument("--primitive", default="eval_perf", help="Primitive (default: eval_perf)")
    sp.add_argument(
        "--evidence-quality",
        choices=list(VALID_EVIDENCE_QUALITIES),
        default=None,
        help="Evidence scope/validity (exclusive|diagnostic|insufficient|blocked)",
    )
    sp.add_argument("--case", default=None, help="Case/shape label (e.g., distinct/gate_up)")
    sp.add_argument(
        "--role",
        choices=list(VALID_ITEM_ROLES),
        default=None,
        help="Result role (primary|reference|control); reference/control reruns do not overwrite attempt metrics/status",
    )
    sp.add_argument("--target", default=None, help="Command or target executed (useful when command ran outside `run`)")
    sp.add_argument("--metric", action="append", help="Metric key=value")
    sp.add_argument("--metric-json", default=None, help="Read numeric metrics from JSON file and attach it as an artifact")
    sp.add_argument("--summary", default=None, help="Short summary")
    sp.add_argument("--error", default=None, help="Error snippet if failed")
    sp.add_argument("--artifact", action="append", help="Referenced artifact path (auto-snapshotted if <=64KB)")
    sp.add_argument("--log", default=None, help="Attach command log file as command_log artifact (auto-snapshotted if <=64KB)")
    sp.add_argument("--no-snapshot", action="store_true", help="Do not copy small artifacts into trace artifacts/")
    sp.add_argument("--phase", default=None, help="Phase name")
    sp.add_argument("--duration", type=float, default=None, help="Duration in seconds")
    sp.add_argument("--started-at", default=None, help="ISO-8601 start timestamp (optional)")
    sp.add_argument("--ended-at", default=None, help="ISO-8601 end timestamp (optional)")
    sp.add_argument("--block", default=None, help="Owning block ID")
    sp.add_argument("--iter", dest="iteration", type=int, default=None, help="Loop iteration number")
    sp.add_argument("--branch", default=None, help="Tree branch name")

    # link
    sp = sub.add_parser("link", parents=[common], help="Add an explicit edge between two attempts or items")
    sp.add_argument("source", help="Source attempt or item ID")
    sp.add_argument("target", help="Target attempt ID")
    sp.add_argument("--type", dest="edge_type", default="motivated_by", help="Edge type (motivated_by|pivoted_from|absorbed|code_from|custom)")
    sp.add_argument("--reason", default=None, help="Reason for this causal/code relationship")

    # phase
    sp_phase = sub.add_parser("phase", parents=[common], help="Start or end a timed phase span (tool records timestamps automatically)")
    ph_sub = sp_phase.add_subparsers(dest="phase_cmd", required=True)
    ph_start = ph_sub.add_parser("start", parents=[common], help="Start a phase (auto-closes previous open phase by default)")
    ph_start.add_argument("phase", help="Phase name (e.g., analysis, edit, compile, wait_device, eval)")
    ph_start.add_argument("--attempt", default=None, help="Owning attempt ID (defaults to current active attempt)")
    ph_start.add_argument("--no-attempt", action="store_true", help="Do not attach to current active attempt")
    ph_start.add_argument("--label", default=None, help="Display label")
    ph_start.add_argument("--no-auto-close", action="store_true", help="Do not auto-close previous open phase")
    ph_end = ph_sub.add_parser("end", parents=[common], help="End an open phase")
    ph_end.add_argument("--phase", default=None, help="Specific phase name to close")
    ph_end.add_argument("--attempt", default=None, help="Owning attempt ID")

    # block
    sp_blk = sub.add_parser("block", parents=[common], help="Start or end a structured control-flow block (loop / tree)")
    blk_sub = sp_blk.add_subparsers(dest="block_cmd", required=True)
    blk_start = blk_sub.add_parser("start", parents=[common], help="Start a loop or tree block")
    blk_start.add_argument("kind", help="Block kind (loop | tree | custom)")
    blk_start.add_argument("title", help="Block title")
    blk_start.add_argument("--attempt", default=None, help="Owning attempt ID")
    blk_start.add_argument("--parent", default=None, help="Parent block ID")
    blk_start.add_argument("--branch", default=None, help="Branch label")
    blk_start.add_argument("--id", dest="block_id", default=None, help="Optional explicit block ID")
    blk_end = blk_sub.add_parser("end", parents=[common], help="End a block")
    blk_end.add_argument("block_id", help="Block ID to close")
    blk_end.add_argument("--summary", default=None, help="Block outcome summary")

    # run
    sp = sub.add_parser("run", parents=[common], help="Wrap a compile/eval/profile command with automatic timing and log capture")
    sp.add_argument("--attempt", default=None, help="Owning attempt ID (defaults to current active attempt)")
    sp.add_argument("--no-attempt", action="store_true", help="Do not attach to current active attempt")
    sp.add_argument("--phase", default=None, help="Phase name (e.g., compile, eval, simulate, profile, wait_device)")
    sp.add_argument("--primitive", default=None, help="Primitive name (e.g., compile, eval_accuracy, eval_perf)")
    sp.add_argument("--title", default=None, help="Result title")
    sp.add_argument("--metric-regex", action="append", help="Extract metric via name=REGEX from stdout/stderr")
    sp.add_argument("--metric-json", default=None, help="Read numeric metrics from a JSON file produced by command")
    sp.add_argument("--block", default=None, help="Owning block ID")
    sp.add_argument("--iter", dest="iteration", type=int, default=None, help="Loop iteration number")
    sp.add_argument("--branch", default=None, help="Tree branch name")
    sp.add_argument("cmd", nargs=argparse.REMAINDER, help="Command to execute (prefix with --)")

    # register-primitive
    sp = sub.add_parser("register-primitive", parents=[common], help="Register a custom primitive for visual grouping")
    sp.add_argument("name", help="Primitive identifier")
    sp.add_argument("--category", default="custom", help="Visual category (code_build|verify_diagnose|knowledge_input|knowledge_output|control|custom)")
    sp.add_argument("--label", default=None, help="Display label")
    sp.add_argument("--icon", default="tag", help="Icon key")
    sp.add_argument("--default-phase", default=None, help="Default profiling phase")
    sp.add_argument("--description", default=None, help="Short description")

    # ingest
    sp = sub.add_parser("ingest", parents=[common], help="Ingest an agent-tracing/ingest@1 JSON/JSONL file or run a plugin adapter")
    sp.add_argument("source", type=Path, help="Path to JSON/JSONL payload or external workspace/file (with --adapter)")
    sp.add_argument("--adapter", type=Path, default=None, help="Optional Python adapter file defining collect(source)")

    # ingest-spans
    sp = sub.add_parser(
        "ingest-spans",
        parents=[common],
        help="Batch-ingest multi-attempt JSONL/JSON execution spans with optional clock calibration and idempotent IDs",
    )
    sp.add_argument("sources", nargs="+", type=Path, help="One or more span JSONL/JSON files")
    clk_grp = sp.add_mutually_exclusive_group()
    clk_grp.add_argument(
        "--clock-offset",
        type=float,
        default=0.0,
        help="Seconds to add to remote span timestamps to align with host clock",
    )
    clk_grp.add_argument(
        "--clock-file",
        type=Path,
        default=None,
        help="Clock calibration JSON file ({before, after, remote} or {offset_s})",
    )
    sp.add_argument("--attempt", default=None, help="Default attempt ID for spans without attempt/version")
    sp.add_argument("--only-attempts", action="append", default=None, help="Comma-separated or repeatable attempt IDs to include")
    sp.add_argument("--exclude-attempts", action="append", default=None, help="Comma-separated or repeatable attempt IDs to skip")
    sp.add_argument(
        "--reference-attempts",
        action="append",
        default=None,
        help="Comma-separated or repeatable attempt IDs to tag as role=reference (e.g., baseline control reruns)",
    )
    sp.add_argument(
        "--role",
        choices=list(VALID_ITEM_ROLES),
        default=None,
        help="Default item role for spans without an explicit role",
    )
    sp.add_argument("--target", default=None, help="Default target label for spans without an explicit target")
    sp.add_argument(
        "--evidence-quality",
        choices=list(VALID_EVIDENCE_QUALITIES),
        default=None,
        help="Default evidence quality for spans without an explicit evidence_quality",
    )
    sp.add_argument(
        "--perf-evidence-quality",
        choices=list(VALID_EVIDENCE_QUALITIES),
        default=None,
        help="Default evidence quality applied only to eval_perf spans in mixed-phase sweep files",
    )
    sp.add_argument("--strict", action="store_true", help="Fail if any span references an unknown attempt ID")

    # show / export / render / serve
    sub.add_parser("show", parents=[common], help="Print a terminal summary of the current trace DAG and phase profiling")

    sp = sub.add_parser("export", parents=[common], help="Export JSON, Mermaid, or a portable trace ZIP bundle")
    sp.add_argument("--format", choices=["json", "mermaid", "bundle"], default="json", help="Export format")
    sp.add_argument("--output", "-o", type=Path, default=None, help="Write output to file instead of stdout")

    sp = sub.add_parser("render", parents=[common], help="Render a self-contained offline interactive HTML viewer")
    sp.add_argument("--output", "-o", type=Path, default=None, help="Output HTML path (default: <trace_dir>/index.html)")
    sp.add_argument("--all", dest="render_all", action="store_true", help="Render index.html for every trace in the workspace")

    sp = sub.add_parser("serve", parents=[common], help="Start a lightweight local live-preview web server")
    sp.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    sp.add_argument("--follow-harness", action="store_true", help="Self-check and refresh this enabled local Harness project")
    sp.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")

    # usage / sync-usage
    sp = sub.add_parser("usage", parents=[common], help="Record LLM token usage for an attempt or session")
    sp.add_argument("--attempt", default=None, help="Owning attempt ID (defaults to current active attempt)")
    sp.add_argument("--no-attempt", action="store_true", help="Do not attach to current active attempt")
    sp.add_argument("--input", dest="input_tokens", type=int, default=0, help="Input/prompt tokens")
    sp.add_argument("--output", dest="output_tokens", type=int, default=0, help="Output/completion tokens")
    sp.add_argument("--cache-read", dest="cache_read_tokens", type=int, default=0, help="Cache read tokens")
    sp.add_argument("--cache-write", dest="cache_write_tokens", type=int, default=0, help="Cache write tokens")
    sp.add_argument("--reasoning", dest="reasoning_tokens", type=int, default=0, help="Reasoning tokens")
    sp.add_argument("--total", dest="total_tokens", type=int, default=None, help="Total tokens (default: input+output)")
    sp.add_argument("--cost", dest="cost_usd", type=float, default=None, help="Estimated cost in USD")
    sp.add_argument("--model", default=None, help="Model name")
    sp.add_argument("--source", default="manual", help="Usage source label")

    sp = sub.add_parser("sync-usage", parents=[common], help="Auto-import LLM token usage from local Codex/Claude/generic session logs")
    sp.add_argument("--source", choices=["auto", "codex", "claude", "generic"], default="auto", help="Transcript format (default: auto)")
    sp.add_argument("--file", dest="session_file", type=Path, default=None, help="Explicit path to a session JSONL file")

    sp = sub.add_parser("sync-harness", parents=[common], help="Idempotently sync an Operator Harness project (.workspace/<project>) into a white-box trace")
    sp.add_argument("--project-dir", type=Path, required=True, help="Explicit path to the Operator Harness project directory (.workspace/<project_id>)")
    sp.add_argument("--no-render", action="store_true", help="Sync events and watermark without rendering index.html")

    # check / guard / doctor / upgrade
    sp = sub.add_parser("check", parents=[common], help="Check trace quality, primary metrics, causal reasons, and handoff readiness")
    sp.add_argument("--final", action="store_true", help="Also verify handoff readiness (running attempts, open phases, render freshness)")
    sp.add_argument("--quality", action="store_true", help="Audit narrative richness (optimization idea, result summary, code-linked explanations) across all attempts")
    sp.add_argument("--strict", action="store_true", help="Exit with code 1 if any warnings are found")

    sp = sub.add_parser("guard", parents=[common], help="Optional hook sentinel for stale-trace drift nudges and stop handoff checks")
    sp.add_argument("--event", choices=["post-tool", "stop"], default="post-tool", help="Hook event kind (default: post-tool)")
    sp.add_argument("--tool", default=None, help="Tool name (for post-tool)")
    sp.add_argument("--command", dest="tool_command", default=None, help="Executed command string (for post-tool)")
    sp.add_argument("--file", dest="file_path", default=None, help="Edited file path (for post-tool)")
    sp.add_argument("--stdin-json", action="store_true", help="Read Claude Code / CAC hook JSON payload from stdin")
    sp.add_argument(
        "--format",
        dest="guard_format",
        choices=["text", "json", "claude-hook"],
        default="text",
        help="Output format (text, json, or claude-hook JSON protocol on stdout)",
    )
    sp.add_argument("--stale-seconds", type=float, default=300.0, help="Idle seconds before nudging (default: 300)")
    sp.add_argument("--cooldown-seconds", type=float, default=300.0, help="Cooldown seconds between nudges per actor (default: 300)")
    sp.add_argument("--block-stop", action="store_true", help="For --event stop: block at most once (exit 2) when final check has warnings")

    sp = sub.add_parser("doctor", parents=[common], help="Verify skill mount, CLI version, and trace JSONL health")
    sp.add_argument("--repair", action="store_true", help="Back up corrupt events.jsonl to events.jsonl.bak and keep only valid lines")

    sub.add_parser("upgrade", parents=[common], help="Fast-forward pull the agent-tracing git repository")

    return p


_MANUAL_WRITE_COMMANDS = {
    "attempt",
    "update",
    "action",
    "evidence",
    "result",
    "link",
    "phase",
    "block",
    "run",
    "ingest",
    "ingest-spans",
    "register-primitive",
}


def _guard_harness_managed_trace_write(store: TraceStore, command: str) -> None:
    """Refuse manual write commands against a trace bound to an Operator Harness project."""
    if command not in _MANUAL_WRITE_COMMANDS or not store.trace_id:
        return
    try:
        binding = get_harness_trace_binding(store)
    except ValueError as exc:
        # Propagate corrupt/unreadable metadata errors; only ignore invalid trace_id format
        # so downstream store validation reports its standard trace_id error.
        if "Invalid trace_id" in str(exc):
            return
        raise
    if binding is not None:
        proj_id = binding["project_id"]
        proj_dir = binding["project_dir"]
        raise ValueError(
            f"Refusing manual `harness-tracer {command}` on Operator Harness-managed trace '{store.trace_id}' "
            f"(bound to project '{proj_id}' at {proj_dir}). "
            f"Do not mix manual harness-tracer events with sync-harness output; update the Operator Harness ledger "
            f"and run `harness-tracer --dir {store.base_dir} --trace {store.trace_id} sync-harness --project-dir {proj_dir}`, "
            f"or pass `--trace <separate_id>` for a standalone manual trace."
        )


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = TraceStore(base_dir=args.dir, trace_id=args.trace)
    actor = args.actor

    try:
        if args.command == "init":
            target_tid = slugify(args.trace_id or args.title)
            store._validate_trace_id(target_tid)
            if not args.force:
                conflict = find_harness_managed_trace_conflict(
                    store.base_dir,
                    target_tid,
                    workspace_root=store.workspace_root,
                )
                if conflict is not None:
                    raise ValueError(
                        f"Refusing to initialize manual trace '{target_tid}' at {store.base_dir}: "
                        f"this (store_dir, trace_id) is reserved by Operator Harness project "
                        f"'{conflict['project_id']}' ({conflict['project_dir']}). "
                        f"Do not mix manual `harness-tracer init/attempt/result` events into a Harness-managed trace. "
                        f"Use `harness-tracer --dir {store.base_dir} --trace {target_tid} sync-harness "
                        f"--project-dir {conflict['project_dir']}` (via $harness-tracing), "
                        f"choose a separate scratch `--id`, or pass `--force` to override."
                    )
                probe_store = TraceStore(base_dir=store.base_dir, trace_id=target_tid, workspace_root=store.workspace_root)
                binding = get_harness_trace_binding(probe_store)
                if binding is not None:
                    raise ValueError(
                        f"Refusing to overwrite Operator Harness-managed trace '{target_tid}' at {store.base_dir} "
                        f"(bound to project '{binding['project_id']}' at {binding['project_dir']}). "
                        f"Use `sync-harness` or choose a separate `--id` (or pass `--force` to override)."
                    )
            cfg = store.load_config()
            meta = store.init_trace(
                title=args.title,
                trace_id=target_tid,
                operator=args.operator,
                target=args.target if args.target is not None else cfg.get("default_target"),
                primary_metric=args.metric if args.metric is not None else cfg.get("default_metric"),
                lower_is_better=not args.higher_is_better,
                description=args.description,
                language=args.lang or cfg.get("default_language") or "zh-CN",
                overwrite=args.force,
            )
            _print_result(meta, args.json, f"Initialized trace '{meta['trace_id']}' at {store.trace_dir}")
            return 0

        _guard_harness_managed_trace_write(store, args.command)

        if args.command == "list":
            traces = store.list_traces()
            if args.json:
                print(json.dumps(traces, ensure_ascii=False, indent=2))
            else:
                if not traces:
                    print("No traces found.")
                for t in traces:
                    mark = "*" if t.get("active") else " "
                    print(f"{mark} {t['trace_id']:<28} {t.get('title', '')}")
            return 0

        if args.command == "use":
            store.trace_id = args.trace_id
            if not store.meta_path.exists():
                raise FileNotFoundError(f"Trace '{args.trace_id}' does not exist under {store.traces_root}")
            store.set_current(args.trace_id)
            _print_result({"active": args.trace_id}, args.json, f"Switched active trace to '{args.trace_id}'")
            return 0

        if args.command == "attempt":
            ev = store.add_attempt(
                title=args.title,
                hypothesis=args.hypothesis,
                relations=_parse_relations(args),
                actor=actor,
                capture_git=not args.no_git,
                attempt_id=args.attempt_id,
                tags=args.tag,
            )
            _print_result(ev, args.json, f"Recorded attempt {ev['attempt_id']}: {ev['title']}")
            _emit_inline_hint(store, "attempt", attempt_id=ev["attempt_id"])
            return 0

        if args.command == "update":
            target_attempt = args.attempt_id or store.get_current_attempt(actor=actor)
            if not target_attempt:
                raise ValueError(
                    "No attempt_id provided and no active attempt found. Pass an attempt_id or run `harness-tracer attempt` first."
                )
            selected_flag: Optional[bool] = True if args.select else (False if args.unselect else None)
            ev = store.update_attempt(
                attempt_id=target_attempt,
                status=args.status,
                summary=args.summary,
                abandon_reason=args.abandon_reason,
                metrics=_parse_kv_metrics(args.metric),
                actor=actor,
                selected=selected_flag,
                hypothesis=args.hypothesis,
                evidence_quality=args.evidence_quality,
                blocked_reason=args.blocked_reason,
            )
            _print_result(ev, args.json, f"Updated attempt {target_attempt}")
            _emit_inline_hint(store, "update", attempt_id=target_attempt)
            return 0

        if args.command == "action":
            copy_small = not getattr(args, "no_snapshot", False)
            detail_text = args.detail
            if args.detail_file:
                df_raw = Path(args.detail_file)
                df_path = df_raw if df_raw.is_absolute() else (store.workspace_root / df_raw).resolve()
                if not df_path.is_file():
                    raise ValueError(f"Detail file not found: {args.detail_file}")
                detail_text = df_path.read_text(encoding="utf-8")
            raw_code_files: List[str] = []
            seen_code_resolved: Set[Path] = set()
            for cf in args.code_files or []:
                cf_p = Path(cf)
                cf_res = cf_p if cf_p.is_absolute() else (store.workspace_root / cf_p).resolve()
                if not cf_res.is_file():
                    raise ValueError(f"Source file not found: {cf}")
                if cf_res not in seen_code_resolved:
                    raw_code_files.append(cf)
                    seen_code_resolved.add(cf_res)
            if args.primitive == "write_kernel" and args.target:
                tp = Path(args.target)
                t_res = tp if tp.is_absolute() else (store.workspace_root / tp).resolve()
                if t_res.is_file() and t_res not in seen_code_resolved:
                    raw_code_files.append(args.target)
                    seen_code_resolved.add(t_res)
            arts = [
                store.reference_artifact(
                    p,
                    kind="code_snapshot",
                    copy_if_small=copy_small,
                    max_copy_bytes=512 * 1024,
                )
                for p in raw_code_files
            ]
            seen_art_resolved = set(seen_code_resolved)
            for p in args.artifact or []:
                ap = Path(p)
                a_res = ap if ap.is_absolute() else (store.workspace_root / ap).resolve()
                if a_res not in seen_art_resolved:
                    arts.append(store.reference_artifact(p, copy_if_small=copy_small))
                    seen_art_resolved.add(a_res)
            target_attempt = _resolve_attempt_id(store, args.attempt, args.no_attempt, actor)
            ev = store.add_action(
                primitive=args.primitive,
                title=args.title,
                attempt_id=target_attempt,
                target=args.target,
                detail=detail_text,
                status=args.status,
                metrics=_parse_kv_metrics(args.metric),
                artifacts=arts,
                phase=args.phase,
                duration_s=args.duration,
                block_id=args.block,
                iteration=args.iteration,
                branch=args.branch,
                actor=actor,
            )
            _print_result(ev, args.json, f"Recorded action {ev['item_id']} [{args.primitive}]: {args.title}")
            _emit_inline_hint(store, "action", attempt_id=target_attempt)
            return 0

        if args.command == "evidence":
            copy_small = not getattr(args, "no_snapshot", False)
            arts = [store.reference_artifact(p, copy_if_small=copy_small) for p in (args.artifact or [])]
            target_attempt = _resolve_attempt_id(store, args.attempt, args.no_attempt, actor)
            ev = store.add_evidence(
                title=args.title,
                primitive=args.primitive,
                attempt_id=target_attempt,
                source=args.source,
                summary=args.summary,
                artifacts=arts,
                block_id=args.block,
                iteration=args.iteration,
                branch=args.branch,
                actor=actor,
            )
            _print_result(ev, args.json, f"Recorded evidence {ev['item_id']}: {args.title}")
            return 0

        if args.command == "result":
            copy_small = not getattr(args, "no_snapshot", False)
            metrics: Dict[str, Any] = {}
            measurements: List[Dict[str, Any]] = []
            if args.metric_json:
                mj_path = Path(args.metric_json)
                resolved_mj = mj_path if mj_path.is_absolute() else (store.workspace_root / mj_path).resolve()
                json_metrics, measurements = _read_measurements(resolved_mj, strict=True)
                metrics.update(json_metrics)
            metrics.update(_parse_kv_metrics(args.metric))
            raw_artifacts = list(args.artifact or [])
            arts = [store.reference_artifact(p, copy_if_small=copy_small) for p in raw_artifacts]
            seen_art_paths = set(raw_artifacts)
            if args.metric_json and args.metric_json not in seen_art_paths:
                arts.append(store.reference_artifact(args.metric_json, kind="metrics_json", copy_if_small=copy_small))
                seen_art_paths.add(args.metric_json)
            if args.log and args.log not in seen_art_paths:
                arts.append(store.reference_artifact(args.log, kind="command_log", copy_if_small=copy_small))
                seen_art_paths.add(args.log)
            duration_s = args.duration
            if duration_s is None and args.started_at and args.ended_at:
                from .graph import _parse_ts

                t0 = _parse_ts(args.started_at)
                t1 = _parse_ts(args.ended_at)
                if t0 is not None and t1 is not None and t1 >= t0:
                    duration_s = round(t1 - t0, 4)
            target_attempt = _resolve_attempt_id(store, args.attempt, args.no_attempt, actor)
            ev = store.add_result(
                title=args.title,
                status=args.status,
                attempt_id=target_attempt,
                primitive=args.primitive,
                target=args.target,
                metrics=metrics,
                measurements=measurements or None,
                summary=args.summary,
                error=args.error,
                artifacts=arts,
                phase=args.phase,
                duration_s=duration_s,
                started_at=args.started_at,
                ended_at=args.ended_at,
                block_id=args.block,
                iteration=args.iteration,
                branch=args.branch,
                actor=actor,
                evidence_quality=args.evidence_quality,
                case=args.case,
                role=args.role,
            )
            _print_result(ev, args.json, f"Recorded result {ev['item_id']} ({args.status}): {args.title}")
            _emit_inline_hint(store, "result", attempt_id=target_attempt)
            return 0

        if args.command == "link":
            ev = store.add_edge(
                source=args.source,
                target=args.target,
                edge_type=args.edge_type,
                reason=args.reason,
                actor=actor,
            )
            _print_result(ev, args.json, f"Linked {args.source} --[{args.edge_type}]--> {args.target}")
            _emit_inline_hint(store, "link", attempt_id=args.target)
            return 0

        if args.command == "phase":
            if args.phase_cmd == "start":
                target_attempt = _resolve_attempt_id(store, args.attempt, args.no_attempt, actor)
                ev = store.start_phase(
                    phase=args.phase,
                    attempt_id=target_attempt,
                    label=args.label,
                    actor=actor,
                    auto_close_previous=not args.no_auto_close,
                )
                _print_result(ev, args.json, f"Started phase '{args.phase}' ({ev['span_id']})")
            else:
                ev = store.end_phase(phase=args.phase, attempt_id=args.attempt, actor=actor)
                if ev is None:
                    _print_result({"closed": False}, args.json, "No matching open phase to close.")
                else:
                    _print_result(ev, args.json, f"Ended phase '{ev['phase']}' ({ev['span_id']})")
            return 0

        if args.command == "block":
            if args.block_cmd == "start":
                target_attempt = _resolve_attempt_id(store, args.attempt, False, actor)
                ev = store.start_block(
                    kind=args.kind,
                    title=args.title,
                    attempt_id=target_attempt,
                    parent_block_id=args.parent,
                    branch=args.branch,
                    actor=actor,
                    block_id=args.block_id,
                )
                _print_result(ev, args.json, f"Started {args.kind} block {ev['block_id']}: {args.title}")
            else:
                ev = store.end_block(args.block_id, summary=args.summary, actor=actor)
                _print_result(ev, args.json, f"Ended block {args.block_id}")
            return 0

        if args.command == "run":
            cmd = list(args.cmd)
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            if not cmd:
                raise ValueError("Missing command after --. Example: harness-tracer run --phase compile -- make")
            target_attempt = _resolve_attempt_id(store, args.attempt, args.no_attempt, actor)
            eff_phase, eff_prim = resolve_phase_and_primitive(cmd, phase=args.phase, primitive=args.primitive)
            cfg = store.load_config()
            eff_metric_json = args.metric_json
            metric_json_optional = False
            eff_metric_regex = list(args.metric_regex or [])
            if eff_prim == "eval_perf":
                if eff_metric_json is None and cfg.get("default_metric_json"):
                    eff_metric_json = str(cfg["default_metric_json"])
                    metric_json_optional = True
                if not eff_metric_regex and cfg.get("default_metric_regex"):
                    raw_rx = cfg["default_metric_regex"]
                    if isinstance(raw_rx, str):
                        eff_metric_regex = [raw_rx]
                    elif isinstance(raw_rx, list):
                        eff_metric_regex = [str(x) for x in raw_rx]
            rc, ev = run_wrapped_command(
                store=store,
                cmd=cmd,
                attempt_id=target_attempt,
                phase=eff_phase,
                primitive=eff_prim,
                title=args.title,
                metric_regex=eff_metric_regex or None,
                metric_json=eff_metric_json,
                metric_json_optional=metric_json_optional,
                block_id=args.block,
                iteration=args.iteration,
                branch=args.branch,
                actor=actor,
                echo=not args.json,
            )
            if args.json:
                print(json.dumps({"returncode": rc, "event": ev}, ensure_ascii=False, indent=2))
            _emit_inline_hint(store, "run", attempt_id=target_attempt)
            return rc

        if args.command == "register-primitive":
            ev = store.register_primitive(
                name=args.name,
                category=args.category,
                label=args.label,
                icon=args.icon,
                default_phase=args.default_phase,
                description=args.description,
                actor=actor,
            )
            _print_result(ev, args.json, f"Registered primitive '{args.name}' in category '{args.category}'")
            return 0

        if args.command == "ingest":
            if args.adapter:
                counts = run_adapter(store, args.adapter, args.source, default_actor=actor)
            else:
                counts = ingest_file(store, args.source, default_actor=actor)
            _print_result(counts, args.json, f"Ingested into '{store.trace_id}': {counts}")
            return 0

        if args.command == "ingest-spans":
            def _parse_id_set(values: Optional[List[str]]) -> Optional[Set[str]]:
                if not values:
                    return None
                out: Set[str] = set()
                for raw in values:
                    for part in str(raw).split(","):
                        p = part.strip()
                        if p:
                            out.add(p)
                return out

            summary = ingest_spans(
                store,
                args.sources,
                clock_offset_s=args.clock_offset,
                clock_file=args.clock_file,
                default_attempt=args.attempt,
                only_attempts=_parse_id_set(args.only_attempts),
                exclude_attempts=_parse_id_set(args.exclude_attempts),
                reference_attempts=_parse_id_set(args.reference_attempts),
                default_role=args.role,
                default_target=args.target,
                default_evidence_quality=args.evidence_quality,
                perf_evidence_quality=args.perf_evidence_quality,
                default_actor=actor,
                strict=args.strict,
            )
            unk_note = (
                f", skipped_unknown={summary['skipped_unknown']} ({summary['unknown_attempts']})"
                if summary["skipped_unknown"]
                else ""
            )
            _print_result(
                summary,
                args.json,
                f"Ingested {summary['ingested']} span(s) into '{store.trace_id}' "
                f"(duplicates={summary['skipped_duplicates']}, filtered={summary['skipped_filtered']}{unk_note}, "
                f"clock_offset={summary['clock_offset_s']:+.3f}s)",
            )
            return 0

        if args.command == "show":
            dag = build_dag(store)
            if args.json:
                print(json.dumps(dag, ensure_ascii=False, indent=2))
            else:
                print(format_summary(dag))
            return 0

        if args.command == "export":
            if args.format == "bundle":
                if not args.output:
                    raise ValueError("Bundle export requires --output FILE.zip")
                export_bundle(store, args.output)
                _print_result({"output": str(args.output)}, args.json, f"Exported trace bundle to {args.output}")
                return 0
            dag = build_dag(store)
            if args.format == "json":
                out = json.dumps(dag, ensure_ascii=False, indent=2) + "\n"
            else:
                out = export_mermaid(dag) + "\n"
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(out, encoding="utf-8")
                _print_result({"output": str(args.output)}, args.json, f"Exported {args.format} to {args.output}")
            else:
                sys.stdout.write(out)
            return 0

        if args.command == "render":
            if args.render_all:
                if args.output is not None:
                    raise ValueError("--output cannot be combined with --all")
                traces = store.list_traces()
                rendered: List[str] = []
                for t in traces:
                    t_store = TraceStore(
                        base_dir=store.base_dir,
                        trace_id=t["trace_id"],
                        workspace_root=store.workspace_root,
                    )
                    dag = build_dag(t_store)
                    out_path = t_store.trace_dir / "index.html"
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_text(render_html(dag), encoding="utf-8")
                    record_render_state(t_store, out_path, dag)
                    rendered.append(str(out_path))
                summary_line = (
                    f"Rendered {len(rendered)} trace(s):\n" + "\n".join(f"  - {p}" for p in rendered)
                    if rendered
                    else "No traces found to render."
                )
                _print_result({"count": len(rendered), "rendered": rendered}, args.json, summary_line)
                return 0
            dag = build_dag(store)
            out_path = args.output or (store.trace_dir / "index.html")
            html = render_html(dag)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(html, encoding="utf-8")
            record_render_state(store, out_path, dag)
            _print_result({"output": str(out_path)}, args.json, f"Rendered interactive DAG viewer to {out_path}")
            return 0

        if args.command == "serve":
            serve_trace(store, host=args.host, port=args.port, follow_harness=args.follow_harness)
            return 0

        if args.command == "usage":
            has_write_args = any(
                (
                    args.input_tokens,
                    args.output_tokens,
                    args.cache_read_tokens,
                    args.cache_write_tokens,
                    args.reasoning_tokens,
                    args.total_tokens is not None,
                    args.cost_usd is not None,
                    args.model is not None,
                )
            )
            if not has_write_args:
                dag = build_dag(store)
                gu = dag.get("global_usage") or {}
                human = (
                    f"Token usage: total={gu.get('total_tokens', 0)} "
                    f"(input={gu.get('input_tokens', 0)}, output={gu.get('output_tokens', 0)}, "
                    f"cache_read={gu.get('cache_read_tokens', 0)}, calls={gu.get('calls', 0)})"
                )
                _print_result(gu, args.json, human)
                return 0
            target_attempt = _resolve_attempt_id(store, args.attempt, args.no_attempt, actor)
            ev = store.add_usage(
                input_tokens=args.input_tokens,
                output_tokens=args.output_tokens,
                cache_read_tokens=args.cache_read_tokens,
                cache_write_tokens=args.cache_write_tokens,
                reasoning_tokens=args.reasoning_tokens,
                total_tokens=args.total_tokens,
                cost_usd=args.cost_usd,
                model=args.model,
                attempt_id=target_attempt,
                source=args.source,
                actor=actor,
            )
            _print_result(
                ev,
                args.json,
                f"Recorded usage ({ev['total_tokens']} tokens) on {target_attempt or 'session'}",
            )
            return 0

        if args.command == "sync-usage":
            summary = sync_usage_to_store(
                store=store,
                source=args.source,
                session_path=args.session_file,
                actor=actor,
            )
            if not args.json:
                for warning in summary["warnings"]:
                    print(f"warning: {warning}", file=sys.stderr)
            _print_result(
                summary,
                args.json,
                f"Synced {summary['imported']} usage record(s) ({summary['total_tokens_imported']} tokens) "
                f"from {len(summary['files_scanned'])} file(s) (skipped {summary['skipped_duplicates']} duplicates)",
            )
            return 0

        if args.command == "sync-harness":
            explicit_store = TraceStore(base_dir=args.dir) if args.dir is not None else None
            summary = sync_harness_project(
                project_dir=args.project_dir,
                store=explicit_store,
                trace_id=args.trace,
                render=not args.no_render,
            )
            prom = f", promoted={summary['promoted_candidate_id']}" if summary.get("promoted_candidate_id") else ""
            best = f", best={summary['best_attempt_id']}" if summary.get("best_attempt_id") else ""
            human = (
                f"Synced Operator Harness project '{summary['project_id']}' -> trace '{summary['trace_id']}' "
                f"(+{summary['added_events']} event(s), total={summary['total_events']}, "
                f"upstream_events={summary['upstream_event_count']}{prom}{best})\n"
                f"Viewer: {summary['viewer_path']}"
            )
            _print_result(summary, args.json, human)
            return 0

        if args.command == "check":
            report = check_trace(store, final=args.final, quality=args.quality)
            public_report = {k: v for k, v in report.items() if not k.startswith("_")}
            _print_result(public_report, args.json, format_check_report(public_report))
            return 1 if (args.strict and not public_report["ok"]) else 0

        if args.command == "guard":
            eff_fmt = "json" if args.json else args.guard_format
            stdin_parsed: Dict[str, Any] = {}
            if args.stdin_json and not sys.stdin.isatty():
                stdin_parsed = parse_hook_stdin(sys.stdin.read())
            if args.event == "stop":
                rc, res = run_guard_stop(
                    store,
                    actor=actor,
                    block_stop=args.block_stop,
                    stop_hook_active=bool(stdin_parsed.get("stop_hook_active")),
                )
                if eff_fmt == "json":
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                elif eff_fmt == "claude-hook":
                    if res.get("blocked") and res.get("message"):
                        print(json.dumps({"decision": "block", "reason": res["message"]}, ensure_ascii=False))
                        return 0
                    if res.get("message"):
                        print(json.dumps({"systemMessage": res["message"]}, ensure_ascii=False))
                    return 0
                elif res.get("message"):
                    print(res["message"], file=sys.stderr)
                return rc
            tool = args.tool or stdin_parsed.get("tool")
            cmd_str = args.tool_command or stdin_parsed.get("command")
            fpath = args.file_path or stdin_parsed.get("file")
            rc, res = run_guard_post_tool(
                store,
                actor=actor,
                tool=tool,
                command=cmd_str,
                file_path=fpath,
                stale_seconds=args.stale_seconds,
                cooldown_seconds=args.cooldown_seconds,
            )
            if eff_fmt == "json":
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif eff_fmt == "claude-hook":
                if res.get("nudged") and res.get("message"):
                    payload = {
                        "hookSpecificOutput": {
                            "hookEventName": "PostToolUse",
                            "additionalContext": res["message"],
                        }
                    }
                    print(json.dumps(payload, ensure_ascii=False))
            elif res.get("nudged") and res.get("message"):
                print(res["message"], file=sys.stderr)
            return rc

        if args.command == "doctor":
            rc, report = _run_doctor(store, repair=args.repair)
            tr = report["trace"]
            sm = report["skill_mount"]
            human = (
                f"harness-tracer v{report['version']}\n"
                f"  skill_mount: {sm['status']}\n"
                f"  trace: {tr['active_trace'] or '(none)'} [{tr['status']}] "
                f"({tr['valid_lines']}/{tr['total_lines']} valid events)"
            )
            if tr.get("repaired"):
                human += f"\n  repaired: dropped {tr['dropped_lines']} invalid line(s), backup at {tr['backup_path']}"
            _print_result(report, args.json, human)
            return rc

        if args.command == "upgrade":
            rc, report = _run_upgrade(workspace_root=store.workspace_root)
            if report["status"] == "ok":
                human = f"Upgraded {report['repo_root']}: {report.get('stdout') or 'ok'}"
                if report.get("synced_copies"):
                    human += "\n  synced skill copies: " + ", ".join(report["synced_copies"])
            else:
                detail = report.get("stderr") or report.get("message") or report.get("error") or ""
                if report.get("sync_errors"):
                    err_txt = "; ".join(f"{e['path']}: {e['error']}" for e in report["sync_errors"])
                    detail = f"{detail}; {err_txt}".strip("; ")
                human = f"Upgrade failed ({report['status']}): {detail or 'failed'}"
            _print_result(report, args.json, human)
            return rc

        parser.error(f"Unknown command: {args.command}")
        return 2
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
