from pathlib import Path
from partner.runtime.matched_execution import isolate, execute, compare


def test_real_isolated_repair_preserves_live_source_and_tests(tmp_path):
    repo=tmp_path/'repo';(repo/'partner').mkdir(parents=True);(repo/'benchmark').mkdir()
    (repo/'partner/__init__.py').write_text('')
    source=repo/'partner/small.py';source.write_text('def increment(x):\n    return x - 1\n')
    (repo/'benchmark/test_small.py').write_text('from partner.small import increment\ndef test_increment():\n    assert increment(1) == 2\ndef test_type():\n    assert isinstance(increment(1), int)\n')
    c={'unified_diff':'--- a/partner/small.py\n+++ b/partner/small.py\n@@ -1,2 +1,2 @@\n def increment(x):\n-    return x - 1\n+    return x + 1\n',
       'reproducer_tests':['benchmark/test_small.py::test_increment'],'regression_tests':['benchmark/test_small.py::test_type']}
    m=isolate(tmp_path/'workspace',c,repo)
    before=execute(tmp_path/'workspace',m['experiment_id'],'baseline')
    after=execute(tmp_path/'workspace',m['experiment_id'],'candidate')
    result=compare(tmp_path/'workspace',before,after)
    assert before['exit_code']==1 and after['exit_code']==0
    assert result['improved'] and result['regression_passed']
    assert 'x - 1' in source.read_text()
    # Reusing the frozen receipt does not rerun an already executed test.
    assert execute(tmp_path/'workspace',m['experiment_id'],'candidate')['started_at']==after['started_at']
    # A forged result dictionary cannot supply evidence.
    assert not compare(tmp_path/'workspace',{'exit_code':1},{'exit_code':0})['improved']
    # Comparison detects changed output artifacts.
    Path(after['receipt_path']).with_name('candidate.log').write_text('tampered')
    assert not compare(tmp_path/'workspace',before,after)['improved']
