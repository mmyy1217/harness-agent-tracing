"""Project reading material embedded in live and standalone Harness reports."""
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import tarfile

from .contracts import _safe_local_path, _verify_ref, _extract_source_files

TEXT_LIMIT = 192 * 1024
ARCHIVE_LIMIT = 8 * 1024 * 1024
SOURCE_EXT = set(".c .cc .cpp .cxx .h .hh .hpp .cuh .cu .py .rs .go .cl .hip .asc .cce .mlir .s .f .f90 .jl .java .kt .swift .js .ts".split())
LINK = re.compile(r"\[([^\]\n]*)\]\(<?([^()<>\n]+?)>?\)")


def archive_sources(path):
    """Read regular source members in memory; bound both compressed and expanded input."""
    if path.stat().st_size > ARCHIVE_LIMIT:
        raise ValueError("源码归档过大")
    opener = gzip.open if path.name.lower().endswith((".tgz", ".tar.gz")) else open
    with opener(path, "rb") as stream:
        raw = stream.read(ARCHIVE_LIMIT + 1)
    if len(raw) > ARCHIVE_LIMIT:
        raise ValueError("源码归档展开后过大")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for i, member in enumerate(archive):
            if i >= 512:
                raise ValueError("源码归档文件过多")
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or not member.isfile() or name.suffix.lower() not in SOURCE_EXT:
                continue
            if member.size > TEXT_LIMIT:
                yield str(name), None
            else:
                with archive.extractfile(member) as stream:
                    yield str(name), stream.read()


def collect_materials(project, ordered_runs, candidates, run_records):
    workspace = project.parent.parent
    entries = {}
    seen_baselines = set()
    remaining = 4 * 1024 * 1024
    test_versions = {}

    def add(group, title, path, raw, run=None, notice=None):
        nonlocal remaining
        key = (group, path, title)
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
        if group == "tests" and digest:
            key = test_versions.setdefault((title, Path(path).name, digest), key)
        if key not in entries:
            item = dict(group=group, title=title, path=path, runs=[])
            if raw is not None and len(raw) > remaining:
                notice = "离线材料已达容量上限，请按路径打开原件"
            elif raw is not None:
                try:
                    body = raw.decode("utf-8-sig")
                    if "\0" in body:
                        raise ValueError
                    item.update(body=body, sha256=digest)
                    remaining -= len(raw)
                except ValueError:
                    notice = "文件不是 UTF-8 文本"
            if notice:
                item["notice"] = notice
            entries[key] = item
        if run and run not in entries[key]["runs"]:
            entries[key]["runs"].append(run)
        return entries[key]

    def read(group, title, path, run=None, ref=None):
        label = str(path.relative_to(workspace))
        try:
            if ref is not None:
                _verify_ref(workspace, project, ref, title)
            path = _safe_local_path(workspace, project, label)
            if ref is None:
                path.relative_to(project)
            if not path.is_file():
                return None
            with path.open("rb") as stream:
                raw = stream.read(TEXT_LIMIT + 1)
            if len(raw) > TEXT_LIMIT:
                return add(group, title, label, None, run, "文件较大，请按路径打开原件")
            return add(group, title, label, raw, run)
        except (ValueError, OSError, RuntimeError):
            return add(group, title, label, None, run, "文件缺失或未通过路径与摘要核验")

    def bound(group, title, ref, run):
        if not isinstance(ref, dict) or not isinstance(ref.get("path"), str) or Path(ref["path"]).is_absolute():
            return None
        return read(group, title, workspace / ref["path"], run, ref)

    def baseline(directory, run):
        try:
            directory = directory.resolve()
            directory.relative_to(project)
        except (ValueError, OSError, RuntimeError):
            return
        if directory in seen_baselines:
            return
        seen_baselines.add(directory)
        for filename, title in (("BASELINE.md", "基线说明"), ("SOURCE.md", "来源与调用链"), ("PROTOCOL.md", "测量协议")):
            doc = read("baseline", title, directory / filename, run)
            if not doc:
                continue
            for caption, target in LINK.findall(doc.get("body", "")):
                target = target.split("#")[0]
                if not target or ":" in target or Path(target).is_absolute():
                    continue
                try:
                    source = (directory / target).resolve()
                    source.relative_to(project)
                    if not source.is_file():
                        continue
                    if source.suffix.lower() in SOURCE_EXT:
                        read("baseline", source.name, source, run)
                    elif source.name.lower().endswith((".tar.gz", ".tar", ".tgz")) and re.search(
                            "源码|源归档|安装源|source|kernel", caption + " " + source.name, re.I):
                        rel = str(source.relative_to(workspace))
                        for name, data in archive_sources(source):
                            add("baseline", PurePosixPath(name).name, rel + "!/" + name, data, run,
                                "文件较大，请查看原归档" if data is None else None)
                except (OSError, ValueError, EOFError, RuntimeError, tarfile.TarError):
                    if target.lower().endswith((".tar.gz", ".tgz", ".tar")):
                        add("baseline", caption, target, None, run, "归档无法读取或超过预览限制")

    for filename, title in (("PROJECT.md", "项目契约"), ("REQUIREMENTS.md", "验收要求")):
        read("contract", title, project / filename)

    for rid, run in ordered_runs:
        task = bound("tasks", rid, run.get("task"), rid)
        if task and task.get("body") and run.get("stage") == "establish-baseline":
            baseline((workspace / task["path"]).parent, rid)
        ref = run.get("evaluation_plan")
        if not isinstance(ref, dict):
            continue
        try:
            plan_path = _verify_ref(workspace, project, ref, "evaluation plan")
            plan = json.loads(plan_path.read_bytes())
        except (ValueError, OSError, RuntimeError):
            continue
        if (not isinstance(plan, dict) or plan.get("schema") != "operator-harness/evaluation-plan@1"
                or plan.get("project_id") != project.name or plan.get("run_id", rid) != rid):
            continue
        inputs = plan.get("inputs")
        if isinstance(inputs, dict):
            for field, title in (("cases", "用例与测试入口"), ("reference", "正确性参考"), ("comparator", "精度比较器")):
                entry = bound("tests", title, inputs.get(field), rid)
                if entry and entry["path"].endswith(".json") and entry.get("body"):
                    try:
                        index = json.loads(entry["body"])
                    except ValueError:
                        continue
                    if isinstance(index, dict) and index.get("schema") == "operator-harness/artifact-index@1":
                        for child in index.get("files") or []:
                            if isinstance(child, dict) and isinstance(child.get("path"), str):
                                name = Path(child["path"])
                                if name.suffix.lower() in SOURCE_EXT:
                                    bound("tests", name.name, child, rid)
        execution = plan.get("execution")
        if isinstance(execution, dict):
            bound("tests", "评测适配器", execution.get("adapter"), rid)

    if not seen_baselines:
        baseline(project, None)
    runs = dict(ordered_runs)
    for cid, candidate in candidates.items():
        rid = candidate.get("producer_run")
        run = run_records.get(rid, {})
        if run.get("stage") != "port-baseline" and run.get("operation") != "initial-and-validate":
            continue
        evaluated = (runs.get(rid, {}).get("acceptance", {}).get("validation") or {}).get("candidate_id")
        try:
            paths = _extract_source_files(workspace, project, candidate.get("declared_source"),
                                          candidate.get("source_sha256"), require_sha256=True)
            for path in paths:
                entry = read("initial", cid + " · " + Path(path).name, workspace / path, rid)
                if entry and cid == evaluated:
                    entry["evaluated"] = True
        except (ValueError, OSError, RuntimeError):
            continue
    return list(entries.values())
