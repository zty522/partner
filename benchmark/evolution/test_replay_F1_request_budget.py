"""REPLAY_CASE_F1 — validate_constraints 已知 7 个 key 全部 type / range check.

Source contract: partner/runtime/request_budget.py:6-30.
These tests pin the contract; any deviation = partner regression.
"""
import pytest
from partner.runtime.request_budget import validate_constraints


def test_F1_all_seven_known_keys_accepted():
    """All 7 known keys accepted; type/range checks fire correctly."""
    base = {
        "run_until_epoch": 1.0e15,
        "max_rounds": 5,
        "proposal_only": False,
        "read_only_paths": ["/etc"],
        "evolution_cycle": True,
        "evolution_apply": True,
        "action_seconds": 600,
    }
    out = validate_constraints(base)
    assert isinstance(out, dict)
    assert out["evolution_cycle"] is True
    assert out["max_rounds"] == 5
    assert out["action_seconds"] == 600
    assert out["run_until_epoch"] == 1.0e15


def test_F1_unknown_key_rejected():
    """Unknown key raises ValueError immediately."""
    with pytest.raises(ValueError, match="unknown execution constraint"):
        validate_constraints({"not_a_real_key": 1})


def test_F1_evolution_cycle_must_be_bool():
    """evolution_cycle non-bool raises ValueError."""
    with pytest.raises(ValueError, match="evolution_cycle must be boolean"):
        validate_constraints({"evolution_cycle": "true"})


def test_F1_evolution_apply_must_be_bool():
    """evolution_apply non-bool raises ValueError."""
    with pytest.raises(ValueError, match="evolution_apply must be boolean"):
        validate_constraints({"evolution_apply": 1})


def test_F1_action_seconds_clamped_to_60_1800():
    """action_seconds is clamped (not raised) into [60, 1800]."""
    assert validate_constraints({"action_seconds": 30})["action_seconds"] == 60
    assert validate_constraints({"action_seconds": 9999})["action_seconds"] == 1800
    assert validate_constraints({"action_seconds": 60})["action_seconds"] == 60
    assert validate_constraints({"action_seconds": 1800})["action_seconds"] == 1800


def test_F1_run_until_epoch_rejects_nonpositive():
    """run_until_epoch must be finite positive number."""
    with pytest.raises(ValueError, match="invalid observation deadline"):
        validate_constraints({"run_until_epoch": 0})
    with pytest.raises(ValueError, match="invalid observation deadline"):
        validate_constraints({"run_until_epoch": -1.0})
    with pytest.raises(ValueError, match="invalid observation deadline"):
        validate_constraints({"run_until_epoch": float("inf")})


def test_F1_max_rounds_in_1_to_50():
    """max_rounds out of 1..50 raises ValueError."""
    with pytest.raises(ValueError, match="request round limit must be 1..50"):
        validate_constraints({"max_rounds": 0})
    with pytest.raises(ValueError, match="request round limit must be 1..50"):
        validate_constraints({"max_rounds": 51})
    assert validate_constraints({"max_rounds": 1})["max_rounds"] == 1
    assert validate_constraints({"max_rounds": 50})["max_rounds"] == 50


def test_F1_empty_dict_accepted():
    """Empty dict is valid (all keys optional)."""
    assert validate_constraints({}) == {}
