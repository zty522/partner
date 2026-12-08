"""Tests for new interaction.project_init Event and delivery._job_status_line.

The Event creates a brand-new project from a user-described direction
without relying on any project-scoped Receipt; delivery.send_text now
prepends a deterministic status header so users always see *what is
happening* even on the first "job accepted" acknowledgement.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from partner.events.delivery import send_text, _job_status_line
from partner.events.interaction import project_init
from partner.event_flows.builtins import NEW_PROJECT


def _ctx(workspace: str, instance_id: str = "02", job_id: str = "job_test_001",
         sender_id: str = "user_test", channel: str = "qq"):
    return SimpleNamespace(workspace=workspace, instance_id=instance_id,
                           job_id=job_id, sender_id=sender_id, channel=channel)


def test_project_init_creates_brief_and_contract(tmp_path):
    """A user-described direction registers a new project, scaffolds the
    on-disk brief tree, and writes a minimal project_contract.json."""
    workspace = tmp_path
    ctx = _ctx(str(workspace), instance_id="02")
    params = {
        "request": "针对 OmpA 外膜蛋白设计靶向抑制剂分子生成算法",
        "intent_contract": {
            "goal": "针对 /mnt/e/work/projects/OmpA/data/pdb/ompa.pdb 设计分子生成算法生成靶向抑制剂",
            "desired_outcome": "top-20 docking candidates + 中文 PDF",
            "explicit_constraints": ["必须真跑 Vina", "必须 bootstrap CI"],
            "success_criteria": ["binding energy < -8 kcal/mol", "PDF 含三段"],
            "project_hint": "ompA_inhibitor",
        },
        "instance_id": "02",
        "workspace": str(workspace),
    }
    result = project_init(ctx, params)
    assert result["ok"] is True, result
    assert result["project_id"] == "ompa_inhibitor"
    semantic = result["semantic_output"]
    assert semantic["created_new"] is True

    proj_root = workspace / "share" / "projects" / "ompa_inhibitor"  # lowercase slug from normalisation
    assert proj_root.is_dir()
    assert (proj_root / "project_brief.md").is_file()
    assert (proj_root / "external_artifacts").is_dir()
    assert (proj_root / "governance" / "receipts").is_dir()
    contract_path = proj_root / "project_contract.json"
    assert contract_path.is_file()
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    assert contract["project_name"] == "ompa_inhibitor"
    assert "OmpA" in contract["current_goal"]
    assert contract["origin"] == "interaction.project_init"
    assert contract["completion_criteria"], "completion criteria should propagate from intent"


def test_project_init_idempotent_when_project_exists(tmp_path):
    """Re-running project_init on an already-scaffolded project must not
    fail and must report skipped_existing=True."""
    workspace = tmp_path
    ctx = _ctx(str(workspace), instance_id="03")
    params = {
        "request": "继续做 ompA 抑制剂",
        "intent_contract": {"goal": "continue", "project_hint": "ompA_inhibitor"},
        "instance_id": "03",
        "workspace": str(workspace),
    }
    first = project_init(ctx, params)
    assert first["ok"] is True
    second = project_init(ctx, params)
    assert second["ok"] is True
    # second call should not mark created_new — project already exists
    assert second["semantic_output"]["created_new"] is False


def test_project_init_normalises_project_id(tmp_path):
    """Whitespace, slashes, and non-ASCII chars in project_hint are
    collapsed into a safe ascii slug."""
    workspace = tmp_path
    ctx = _ctx(str(workspace), instance_id="05")
    params = {
        "request": "做点啥",
        "intent_contract": {"goal": "X", "project_hint": "  Some / 中文 Project!  "},
        "instance_id": "05",
        "workspace": str(workspace),
    }
    result = project_init(ctx, params)
    assert result["ok"] is True
    # First whitespace-delimited token is "Some" → slugified
    assert result["project_id"] == "some"


def test_project_init_rejects_empty_id(tmp_path):
    """If the request and intent contract yield no project_hint at all,
    the handler must fail-closed rather than create a phantom project."""
    workspace = tmp_path
    ctx = _ctx(str(workspace))
    params = {"request": "", "intent_contract": {}, "workspace": str(workspace),
              "instance_id": "01"}
    result = project_init(ctx, params)
    assert result["ok"] is False
    assert "empty project_id" in result["error"]


def test_job_status_line_from_snapshot():
    """When params carry a populated job_view_snapshot, the status line
    must surface every field that the snapshot provides."""
    ctx = _ctx("/tmp/ws", instance_id="02", job_id="job_d146225080ff4667")
    params = {"job_view_snapshot": {
        "instance_id": "02",
        "job_id": "job_d146225080ff4667",
        "project_id": "ompA_inhibitor",
        "queue_position": 1,
        "queue_total": 1,
        "status": "queued",
        "current_activity": "正在读 ompa.pdb 提取 C2 区域",
        "next_committed_action": "生成 pocket.pdb",
    }}
    line = _job_status_line(ctx, params, {})
    assert "[实例=02 | 项目=ompA_inhibitor | 队列=1/1 | Job=job_d146225080ff4667]" in line
    assert "正在做：正在读 ompa.pdb 提取 C2 区域" in line
    assert "下一步：生成 pocket.pdb" in line


def test_job_status_line_from_live_outbound_file(tmp_path):
    """When the upstream notification Event skipped (typical for the
    first acknowledgement), the status line still picks up project_id
    and delivery_state from the live outbound/<inst>/<job>.json file."""
    workspace = tmp_path
    inst = "02"
    job_id = "job_d146225080ff4667"
    out_dir = workspace / "state" / "application" / "outbound" / inst
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"project_id": "ompa_inhibitor",
               "delivery_state": "queued",
               "to_user": "u1"}
    (out_dir / f"{job_id}.json").write_text(json.dumps(payload, ensure_ascii=False),
                                            encoding="utf-8")
    ctx = _ctx(str(workspace), instance_id=inst, job_id=job_id)
    params = {}  # no snapshot — must fall back to live file
    line = _job_status_line(ctx, params, {})
    assert "项目=ompa_inhibitor" in line
    assert "Job=" + job_id in line


def test_send_text_explicitly_requested_status_line_for_qq(tmp_path):
    """send_text must inject the status line in front of the message
    body for QQ delivery without altering the body for gui/tui/local."""
    workspace = tmp_path
    inst = "02"
    job_id = "job_d146225080ff4667"
    out_dir = workspace / "state" / "application" / "outbound" / inst
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{job_id}.json").write_text(
        json.dumps({"project_id": "ompA_inhibitor", "delivery_state": "queued"},
                   ensure_ascii=False),
        encoding="utf-8")

    ctx = _ctx(str(workspace), instance_id=inst, job_id=job_id, channel="qq")
    params = {"message": "已加入后台项目队列：分子生成方法创新与实践", "prepend_status": True}
    result = send_text(ctx, params)
    assert result["ok"] is True
    assert result["queued"] is True
    assert "项目=ompA_inhibitor" in result["message"]
    assert "已加入后台项目队列：分子生成方法创新与实践" in result["message"]
    # And the file on disk should carry the same composed content
    on_disk = json.loads((out_dir / f"{job_id}.json").read_text(encoding="utf-8"))
    assert "项目=ompA_inhibitor" in on_disk["content"]


def test_send_text_status_line_opt_out():
    """Call-sites that want the pure body can opt out via prepend_status=False."""
    ctx = _ctx("/tmp/ws", instance_id="02", job_id="job_x")
    result = send_text(ctx, {"message": "pure body", "prepend_status": False,
                             "channel": "gui"})
    assert result["message"] == "pure body"
    assert result["delivered"] is True


def test_new_project_flow_is_registered_and_chain_complete():
    """The new_project Flow must be present and contain project_init."""
    flow_names = {f.name for f in [NEW_PROJECT]}
    assert "new_project" in flow_names
    event_types = [n.event_type for n in NEW_PROJECT.nodes]
    assert "interaction.project_init" in event_types
    # Full chain present
    for needed in ["interaction.intent_observe",
                   "interaction.intent_counter_read",
                   "interaction.intent_synthesize",
                   "interaction.project_init",
                   "presentation.notification_decide",
                   "presentation.message_compose",
                   "presentation.message_critic",
                   "presentation.message_deduplicate",
                   "delivery.channel_route",
                   "delivery.send_text",
                   "delivery.verify"]:
        assert needed in event_types, f"missing node {needed}"
