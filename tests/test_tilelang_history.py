import hashlib
import json
from pathlib import Path

from harness_tracer.harness.tilelang_history import add_tilelang_bench_phases
from harness_tracer.harness_sync import sync_harness_project


def _phase(span, *, evaluation="a", phase="accuracy", start="2020-01-01T00:00:10Z", end=None,
           duration=1, status="completed"):
    operation = "bench_phase_end" if end else "bench_phase_start"
    payload = dict(operation=operation, span_id=span * 32, evaluation_id=evaluation * 32,
                   evaluation_kind="bench", phase=phase, case="small", started_at=start)
    if end:
        payload.update(ended_at=end, duration_s=duration, status=status)
    return dict(schema="tilelang-harness/history@1", arguments=dict(operation=operation), response=payload)


def _history(project, run_id, *records, tail=""):
    path = project / "runs" / run_id / "history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records) + tail, encoding="utf-8")
    return path


def test_local_phase_projection_preserves_incomplete_failed_and_unaligned_observations(tmp_path):
    project = tmp_path.resolve() / ".tilelang-harness" / "demo"
    ended = _phase("1", end="2020-01-01T00:00:11Z", status="failed")
    _history(project, "local", _phase("1"), ended, ended, _phase("2", evaluation="b", phase="profile"),
             _phase("3", phase="benchmark", start="2020-01-01T00:01:10Z", end="2020-01-01T00:01:11Z"),
             tail='{"unfinished')
    sibling = _history(project.with_name("sibling"), "linked", _phase("5"))
    linked = project / "runs" / "linked"
    linked.symlink_to(sibling.parent, target_is_directory=True)
    runs = [dict(run_id=run_id, open=False, admitted_at="2020-01-01T00:00:00Z",
                 ended_at="2020-01-01T00:00:30Z", phase_spans=[]) for run_id in ("local", "linked", "missing")]

    assert not add_tilelang_bench_phases(project, {"runs": runs}, checked_at="2020-01-01T00:02:00Z")
    phases = runs[0]["phase_spans"]
    assert [(row["status"], row["aligned"], row["duration_s"]) for row in phases] == [
        ("failed", True, 1), ("end_unknown", True, None), ("completed", False, 1),
    ]
    assert {row["source"] for row in phases} == {"tilelang_bench"}
    assert {row["source_path"] for row in phases} == {".tilelang-harness/demo/runs/local/history.jsonl"}
    assert phases[1]["evaluation_id"] == "b" * 32
    assert not runs[1]["phase_spans"] and not runs[2]["phase_spans"]


def test_sync_refreshes_view_from_native_phase_events_without_appending_trace_events(tmp_path):
    ws = tmp_path.resolve()
    project = ws / ".tilelang-harness" / "demo"
    task = project / "runs" / "r1" / "TASK.md"
    task.parent.mkdir(parents=True)
    task_data = ("<!-- harness-metadata -->\n- contract: operator-harness/node-task@4\n"
                 "- project_id: demo\n- run_id: r1\n<!-- /harness-metadata -->\n")
    task.write_text(task_data, encoding="utf-8")
    task_ref = dict(path=task.relative_to(ws).as_posix(), sha256=hashlib.sha256(task_data.encode()).hexdigest())
    (project / "project.json").write_text(json.dumps(dict(schema="operator-harness/project@1", id="demo")), encoding="utf-8")
    tree_file = project / "search" / "tree.json"
    tree_file.parent.mkdir()
    tree_file.write_text(json.dumps({
        "schema": "operator-harness/search@1", "project_id": "demo",
        "runs": {"r1": {"stage": "establish-baseline", "search_node_id": "N0", "task": task_ref}},
        "nodes": {"N0": {"parent": None}},
        "events": [{"at": "2020-01-01T00:00:00Z", "operation": {"op": "run", "id": "r1", "event_id": "admit"}}],
    }), encoding="utf-8")
    start = _phase("1")
    _history(project, "r1", start)
    first = sync_harness_project(project)
    metadata = Path(first["viewer_path"]).with_name("meta.json")

    def projected_phase():
        view = json.loads(metadata.read_text(encoding="utf-8"))["operator_harness"]
        phase, = view["execution_timeline"]["runs"][0]["phase_spans"]
        return phase

    assert projected_phase()["status"] == "end_unknown"
    finish = _phase("1", end="2020-01-01T00:00:11Z", status="failed")
    _history(project, "r1", start, finish)
    second = sync_harness_project(project)
    assert second["added_events"] == 0 and second["rendered"]
    assert projected_phase()["status"] == "failed"
    assert 'TileLang 本地 bench 阶段' in Path(second["viewer_path"]).read_text(encoding="utf-8")
    third = sync_harness_project(project)
    assert third["added_events"] == 0 and not third["rendered"]
