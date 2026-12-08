"""Static tests for partner.research.adapters.gepa.GepaOptimizer.

The adapter is real code: propose / record_fitness / select_next /
archive / lineage.  Tests use a deterministic fake evaluator.
"""
from __future__ import annotations

import pytest


def _make_optimizer(*, budget=None):
    from partner.research.adapters.gepa import GepaOptimizer
    return GepaOptimizer(evaluator=None, budget=budget or {"candidate_attempts": 4})


def test_propose_creates_candidate_with_parent():
    opt = _make_optimizer()
    parent = opt.propose(parent=None, change_summary="seed",
                         diff_fingerprint="d0000")
    child = opt.propose(parent=parent, change_summary="refine",
                        diff_fingerprint="d0001")
    assert child.parent_id == parent.candidate_id
    assert child.candidate_id != parent.candidate_id


def test_propose_rejects_empty_change_summary():
    opt = _make_optimizer()
    with pytest.raises(Exception):
        opt.propose(parent=None, change_summary="", diff_fingerprint="d")


def test_propose_rejects_empty_diff_fingerprint():
    opt = _make_optimizer()
    with pytest.raises(Exception):
        opt.propose(parent=None, change_summary="x", diff_fingerprint="")


def test_record_fitness_requires_unit_interval():
    opt = _make_optimizer()
    cand = opt.propose(parent=None, change_summary="x", diff_fingerprint="d")
    with pytest.raises(Exception):
        opt.record_fitness(cand, score=2.0)


def test_select_next_prefers_higher_parent_fitness():
    opt = _make_optimizer()
    p1 = opt.propose(parent=None, change_summary="a", diff_fingerprint="a")
    p2 = opt.propose(parent=None, change_summary="b", diff_fingerprint="b")
    opt.record_fitness(p1, score=0.9)
    opt.record_fitness(p2, score=0.3)
    # Both children of p1 (higher) and p2 should be eligible; select_next
    # prefers the child whose parent has higher fitness.
    c1 = opt.propose(parent=p1, change_summary="c1", diff_fingerprint="ca")
    c2 = opt.propose(parent=p2, change_summary="c2", diff_fingerprint="cb")
    # select_next picks c1 because its parent has higher fitness.
    next_c = opt.select_next()
    assert next_c.candidate_id == c1.candidate_id


def test_archive_returns_only_evaluated():
    opt = _make_optimizer()
    a = opt.propose(parent=None, change_summary="x", diff_fingerprint="d")
    opt.record_fitness(a, score=0.5)
    b = opt.propose(parent=None, change_summary="y", diff_fingerprint="e")
    arc = opt.archive()
    assert len(arc) == 1
    assert arc[0].candidate_id == a.candidate_id


def test_budget_exceeded_raises():
    opt = _make_optimizer(budget={"candidate_attempts": 2})
    opt.propose(parent=None, change_summary="a", diff_fingerprint="d")
    opt.propose(parent=None, change_summary="b", diff_fingerprint="e")
    from partner.research.adapters.gepa import GepaBudgetExceeded
    with pytest.raises(GepaBudgetExceeded):
        opt.propose(parent=None, change_summary="c", diff_fingerprint="f")


def test_lineage_returns_ancestor_chain():
    opt = _make_optimizer()
    a = opt.propose(parent=None, change_summary="a", diff_fingerprint="d")
    b = opt.propose(parent=a, change_summary="b", diff_fingerprint="e")
    c = opt.propose(parent=b, change_summary="c", diff_fingerprint="f")
    chain = opt.lineage(c.candidate_id)
    ids = [n.candidate_id for n in chain]
    assert ids == [a.candidate_id, b.candidate_id, c.candidate_id]
