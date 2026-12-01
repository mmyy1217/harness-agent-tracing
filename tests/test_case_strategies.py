import hashlib
import json

import pytest

from harness_tracer.harness.strategies import case_assignments


def test_explicit_case_evidence_wins_over_legacy_and_verifies_coverage(tmp_path):
    project = tmp_path / '.workspace' / 'operator'
    project.mkdir(parents=True)

    def write(name, data):
        path = project / name
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        return {'path': str(path.relative_to(tmp_path)), 'sha256': hashlib.sha256(raw).hexdigest()}

    plan = write('plan.json', {'cases': [{'id': 'a'}, {'id': 'b'}]})
    launch = write('launch.json', {'static_configs': {'a': {'path': 'unroll', 'factor': 2}}})
    fields = {'launch': launch['path'], 'launch_sha256': launch['sha256']}
    run = {'evaluation_plan': plan}
    legacy = case_assignments(tmp_path, project, fields, run)
    assert legacy['cases'] == {'a': {'strategies': ['unroll'], 'params': {'factor': 2}}, 'b': None}
    rows = {key: {'strategies': ['vector'], 'params': {'width': width}} for key, width in [('a', 2), ('b', 8)]}
    for cases in [rows, {'a': rows['a']}]:
        ref = write('strategies.json', {'schema': 'operator-harness/case-strategies@1', 'cases': cases})
        fields.update(case_strategies=ref['path'], case_strategies_sha256=ref['sha256'])
        if cases == rows:
            assert case_assignments(tmp_path, project, fields, run) == {'evidence': ref, 'cases': rows}
        else:
            with pytest.raises(ValueError, match='coverage'):
                case_assignments(tmp_path, project, fields, run)
