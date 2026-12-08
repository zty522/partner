import importlib.util
import json
from pathlib import Path


def _module():
    path = Path("scripts/campaigns/run_seed_all.py").resolve()
    spec = importlib.util.spec_from_file_location("run_seed_all_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_acceptance_seed_has_five_distinct_project_messages():
    module = _module()
    assert set(module.ROLES) == {"01", "02", "03", "04", "05"}
    messages = [info[1] for info in module.ROLES.values()]
    assert len(set(messages)) == 5
    assert all("[instance_native=" not in value for value in messages)
    assert all("[native_kind=" not in value for value in messages)


def test_05_seed_rotates_work_instead_of_forcing_a_candidate_every_run():
    module = _module()
    message = module.ROLES["05"][1]
    assert "证据充分时" in message
    assert "生产代码 Candidate" not in message
