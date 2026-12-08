"""Stalled-job attribution tests.

The audit found jobs sitting in ``dispatched``/``queued`` with no worker process
alive and no way to say why.  These tests pin the discrimination: the same
"stuck" symptom must produce different, actionable reasons.
"""
import json
import time
from pathlib import Path

from partner.runtime import stall_attribution as sa


def _job(**kw):
    base = {"job_id": "job_t", "flow_type": "pdf_report", "status": "dispatched",
            "updated_at": "2026-11-05T00:00:00+00:00", "cancel_requested": 0}
    base.update(kw)
    return base


def test_no_worker_outranks_everything():
    row = _job(flow_type="not_a_flow", cancel_requested=1)
    assert sa.attribute(row, names={"pdf_report"}, has_worker=False) == "no_worker"


def test_unknown_flow_is_named():
    row = _job(flow_type="never_registered")
    assert sa.attribute(row, names={"pdf_report"}, has_worker=True) == "unknown_flow"


def test_lease_expired_is_distinct_from_stale():
    row = _job(status="running", lease_expiry=time.time() - 60)
    assert sa.attribute(row, names={"pdf_report"}, has_worker=True) == "lease_expired"


def test_queued_without_lease_and_old_is_stale():
    row = _job(status="queued", updated_at="2026-01-01T00:00:00+00:00")
    assert sa.attribute(row, names={"pdf_report"}, has_worker=True) == "stale_no_update"


def test_cancel_pending_reported():
    row = _job(cancel_requested=1)
    assert sa.attribute(row, names={"pdf_report"}, has_worker=True) == "cancel_pending"


def test_diagnose_buckets_real_job_files(tmp_path):
    jobs = tmp_path / "state" / "application" / "jobs"
    jobs.mkdir(parents=True)
    (jobs / "job_a.json").write_text(json.dumps(_job(job_id="job_a")), encoding="utf-8")
    (jobs / "job_b.json").write_text(json.dumps(_job(
        job_id="job_b", flow_type="no_such_flow")), encoding="utf-8")
    (jobs / "job_c.json").write_text(json.dumps(_job(
        job_id="job_c", status="completed")), encoding="utf-8")
    report = sa.diagnose(str(tmp_path), has_worker=False)
    assert report["active_jobs"] == 2
    assert report["reasons"] == {"no_worker": 2}
    assert all(r["job_id"] != "job_c" for r in report["jobs"])


def test_report_is_persisted(tmp_path):
    jobs = tmp_path / "state" / "application" / "jobs"
    jobs.mkdir(parents=True)
    (jobs / "job_a.json").write_text(json.dumps(_job(job_id="job_a")), encoding="utf-8")
    path = sa.write_report(str(tmp_path), has_worker=False, stamp="test")
    assert path.is_file() and path.parent.name == "evolution_regression"
    body = json.loads(path.read_text(encoding="utf-8"))
    assert body["reasons"]["no_worker"] == 1


def test_attribute_accepts_object_rows():
    class Row:
        job_id = "job_o"
        flow_type = "pdf_report"
        status = "queued"
        updated_at = "2026-11-05T00:00:00+00:00"
        cancel_requested = 0
        lease_expiry = None
    assert sa.attribute(Row(), names={"pdf_report"}, has_worker=False) == "no_worker"
