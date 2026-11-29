"""Project recorded case assignments without inferring dispatch from source or timing."""
import json

from .contracts import _require, _verify_ref


def strategy_labels(project):
    """Optional project-local display names. Recorded strategy IDs remain unchanged."""
    path = project / "strategy-labels.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
            return {}
        data = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {group: {key: name for key, name in values.items() if isinstance(name, str) and name.strip()}
            for group in ("strategies", "params")
            if isinstance(values := data.get(group), dict)}


def case_assignments(workspace, project, fields, producer):
    ids = []
    if producer.get("evaluation_plan"):
        plan = _verify_ref(workspace, project, producer["evaluation_plan"], "strategy case list")
        ids = [case["id"] for case in json.loads(plan.read_bytes()).get("cases", [])]
    rows = {}
    ref = None
    if "case_strategies" in fields:
        ref = {"path": fields["case_strategies"], "sha256": fields.get("case_strategies_sha256")}
        path = _verify_ref(workspace, project, ref, "case strategies")
        snapshot = json.loads(path.read_bytes())
        _require(isinstance(snapshot, dict) and snapshot.get("schema") == "operator-harness/case-strategies@1",
                 "invalid strategy snapshot")
        rows = snapshot.get("cases")
        _require(isinstance(rows, dict) and (not ids or set(rows) == set(ids)), "invalid strategy case coverage")
        for row in rows.values():
            _require(isinstance(row, dict) and isinstance(row.get("strategies"), list) and row["strategies"]
                     and all(isinstance(s, str) and s.strip() for s in row["strategies"])
                     and isinstance(row.get("params", {}), dict), "invalid case assignment")
    elif fields.get("launch") and fields.get("launch_sha256"):
        launch = {"path": fields["launch"], "sha256": fields["launch_sha256"]}
        try:
            path = _verify_ref(workspace, project, launch, "legacy launch")
            data = json.loads(path.read_bytes()) if path.stat().st_size <= 1024 * 1024 else None
            configs = data.get("static_configs") if isinstance(data, dict) else None
            if isinstance(configs, dict):
                for key, config in configs.items():
                    if ids and key not in ids:
                        continue
                    if not isinstance(config, dict) or not isinstance(config.get("path"), str) or not config["path"]:
                        continue
                    names = [config["path"]]
                    if isinstance(config.get("cache_hint"), str):
                        names.append("cache_hint=" + config["cache_hint"])
                    rows[key] = {"strategies": names,
                                 "params": {k: v for k, v in config.items() if k not in ("path", "cache_hint")}}
                ref = launch
        except (OSError, ValueError, RecursionError):
            pass  # Older launch artifacts can be binaries, free text or absent.
    return {"cases": {key: rows.get(key) for key in (ids or rows)}, "evidence": ref}
