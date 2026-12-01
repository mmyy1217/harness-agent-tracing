import hashlib
import io
import json
import tarfile

from harness_tracer.harness.materials import collect_materials


def test_reader_uses_project_documents_bound_tests_and_linked_sources(tmp_path):
    project = tmp_path / ".workspace/demo"
    base = project / "runs/base"
    base.mkdir(parents=True)
    def write(path, text):
        data = text.encode()
        path.write_bytes(data)
        return dict(path=str(path.relative_to(tmp_path)), sha256=hashlib.sha256(data).hexdigest())

    write(project / "PROJECT.md", "# Demo")
    task = write(base / "TASK.md", "Establish baseline")
    write(base / "BASELINE.md", "[baseline source](src.tgz) [CUDA](kernel.cu) [external](../../../other.cu)")
    write(base / "kernel.cu", "// CUDA baseline")
    write(project.parent / "other.cu", "not this project")
    with tarfile.open(base / "src.tgz", "w:gz") as archive:
        for name in ("src/kernel.hpp", "../outside.hpp"):
            data = b"// Archived source"
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    cases = write(project / "bench.py", "def check_case(): pass")
    bad = write(project / "comparator.py", "unverified")
    plan = write(project / "plan.json", json.dumps(dict(
        schema="operator-harness/evaluation-plan@1", project_id="demo", run_id="base",
        inputs=dict(cases=cases, comparator=dict(bad, sha256="0" * 64)))))
    run = dict(stage="establish-baseline", task=task, evaluation_plan=plan)
    rows = collect_materials(project, [("base", run)], {}, {})
    items = {item["title"]: item for item in rows}
    assert items["项目契约"]["body"] == "# Demo"
    assert items["base"]["runs"] == ["base"]
    assert items["用例与测试入口"]["body"] == "def check_case(): pass"
    assert items["kernel.cu"]["body"] == "// CUDA baseline"
    assert items["kernel.hpp"]["path"].endswith("src.tgz!/src/kernel.hpp")
    assert "outside.hpp" not in items and "other.cu" not in items
    assert "notice" in items["精度比较器"] and "body" not in items["精度比较器"]
