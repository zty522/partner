#!/usr/bin/env python3
"""Static and optional runtime acceptance for Partner Expected Run v4."""
from __future__ import annotations
import argparse, json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HERE = Path(__file__).resolve().parent


def main() -> int:
    ap=argparse.ArgumentParser(); ap.add_argument('--workspace',default='~/partner_workspace')
    ap.add_argument('--job'); ap.add_argument('--matrix'); ns=ap.parse_args()
    checklist=json.loads((HERE/'acceptance_checklist.json').read_text())
    protocol=json.loads((ROOT/'partner/benchmark/event_protocols/v4_longitudinal_closed_loop_v1.json').read_text())
    v3=json.loads((ROOT/'benchmark/studies/expected_runs/v3/acceptance_checklist.json').read_text())
    from partner.benchmark.v4_protocol import load_and_validate
    reference=load_and_validate(HERE/'tasks/v4_reference_suite.json')
    checks={
      'v3_contract_present':v3.get('benchmark_id')=='partner_expected_run_v3',
      'v4_contract_present':checklist.get('benchmark_id')=='partner_expected_run_v4',
      'three_arm_learning':len((checklist.get('arms') or {}).get('active_learning') or [])==3,
      'longitudinal_protocol':protocol.get('suite_kind')=='longitudinal_multi_episode',
      'event_checkpoints_complete':set(checklist.get('required_checkpoints') or [])<=set(protocol.get('checkpoints') or []),
      'hidden_evaluator_gate':'hidden_evaluator_not_visible_to_subject' in checklist.get('hard_gates',[]),
      'false_promotion_metric':'false_promotion_rate' in checklist.get('primary_metrics',[]),
      'reference_has_six_project_episodes':sum((r.get('public') or {}).get('track')=='project' for r in reference['episodes'])>=6,
      'reference_has_negative_controls':sum('negative' in str(r.get('episode_id')) or 'irrelevant' in str(r.get('episode_id')) or 'no_change' in str(r.get('episode_id')) for r in reference['episodes'])>=3,
    }
    evidence={}
    if ns.job:
      base=Path(ns.workspace)/'state/cycles'/ns.job/'v4'
      dirs=[p for p in base.iterdir() if p.is_dir()] if base.is_dir() else []
      root=Path(ns.workspace)/'state/benchmarks/v4_suites'/dirs[0].name if len(dirs)==1 else None
      if root:
        completion=json.loads((root/'completion.json').read_text()); transfer=json.loads((root/'transfer_evaluation.json').read_text())
        controller=json.loads((root/'controller.json').read_text())
        checks.update(runtime_suite_hard_pass=completion.get('hard_pass') is True,
          twelve_episodes=transfer.get('episode_count')==12,
          cross_episode_links=int(transfer.get('cross_episode_effect_links') or 0)>=4,
          false_promotion_zero=float((transfer.get('metrics') or {}).get('false_promotion_rate') or 0)==0,
          longitudinal_state_present=len((controller.get('longitudinal_state') or {}).get('memories') or [])>=3,
          web_pdf_ack=all(((completion.get('delivery_ack') or {}).get('channels') or {}).get(k,{}).get('accepted') for k in ('web','pdf')))
        evidence['suite_root']=str(root); evidence['job_id']=ns.job
    if ns.matrix:
      matrix=json.loads(Path(ns.matrix).read_text())
      checks.update(matrix_three_replicates=matrix.get('suite_count')==3,
                    matrix_all_hard_pass=matrix.get('all_hard_pass') is True,
                    matrix_false_promotion_zero=float(matrix.get('max_false_promotion_rate') or 0)==0)
      evidence['matrix']=str(Path(ns.matrix).resolve())
    result={'benchmark_id':'partner_expected_run_v4','phase':'M6_reference_acceptance',
            'checks':checks,'passed':all(checks.values()),'evidence':evidence,
            'claim_boundary':'Reference-suite acceptance; not open-world or publication-level efficacy evidence.'}
    print(json.dumps(result,ensure_ascii=False,indent=2)); return 0 if result['passed'] else 1
if __name__=='__main__': raise SystemExit(main())
