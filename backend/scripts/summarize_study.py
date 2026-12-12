"""Print every number Chapter 5 needs for one experiment, straight from the DB.

usage (from backend/): venv/bin/python scripts/summarize_study.py 20 [--json out.json]

Uses the same aggregation the Experiments page uses (exact Wilcoxon, Holm,
bootstrap CIs), plus per-program scores, fault-class rates, suite size, cost and
the count of invalid / failed cells per condition.
"""
import argparse
import json
import sys
from collections import defaultdict

sys.path.insert(0, ".")

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.evaluation.stats import aggregate_experiment, fault_type_breakdown  # noqa: E402
from app.models import BenchmarkItem, ExperimentMetric, PipelineRun  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("experiment_id", type=int)
ap.add_argument("--json")
args = ap.parse_args()

db = SessionLocal()
agg = aggregate_experiment(db, args.experiment_id)
faults = fault_type_breakdown(db, args.experiment_id)

runs = list(db.scalars(select(PipelineRun).where(PipelineRun.experiment_id == args.experiment_id)))
slug_by_req = {i.requirement_id: i.slug for i in db.scalars(select(BenchmarkItem))}
metrics = defaultdict(dict)
for m in db.scalars(select(ExperimentMetric).where(ExperimentMetric.experiment_id == args.experiment_id)):
    if m.pipeline_run_id:
        metrics[m.pipeline_run_id][m.metric_name] = m.metric_value

per_program = defaultdict(dict)
status = defaultdict(lambda: defaultdict(int))
for r in runs:
    cond = r.experiment_condition
    detail = r.eval_detail or {}
    state = r.status.value if hasattr(r.status, "value") else str(r.status)
    if state == "completed" and not detail.get("suite_valid"):
        state = "invalid (" + str(detail.get("reason") or "no usable inputs") + ")"
    status[cond][state] += 1
    if state == "completed":
        per_program[slug_by_req.get(r.requirement_id, r.requirement_id)][cond] = metrics[r.id].get("mutation_score")

conds = ["single_llm", "ablation_no_debate", "full_pipeline", "grounded_debate"]
print("CELL STATUS")
for c in conds:
    print(f"  {c:20s} {dict(status[c])}")

print("\nPER-PROGRAM MUTATION SCORE")
print("  " + "program".ljust(20) + "".join(c[:12].rjust(14) for c in conds))
for slug in sorted(per_program):
    row = per_program[slug]
    print("  " + slug.ljust(20) + "".join(
        (f"{row[c]:.2f}" if row.get(c) is not None else "-").rjust(14) for c in conds))

print("\nCONDITIONS")
for c in agg.get("conditions", []):
    ms = c["metrics"]
    def g(k):
        v = ms.get(k) or {}
        return v.get("mean"), v.get("ci95") or v.get("ci")
    print(f"  {c['key']:20s} valid={c['n_valid']:2d} " + "  ".join(
        f"{k}={g(k)[0]}" for k in ["mutation_score", "n_test_cases", "ref_line_coverage",
                                     "ref_branch_coverage", "coverage_pct", "quality_score",
                                     "duplicate_rate", "tokens_total", "latency_ms_total"]))

print("\nCOMPARISONS VS BASELINE")
for cmp in agg.get("comparisons", []):
    w = cmp.get("wilcoxon", {})
    print(f"  {cmp['condition']:20s} n={cmp['n_pairs']} base={cmp.get('baseline_mean')} "
          f"cond={cmp.get('condition_mean')} delta={cmp.get('mean_delta')} "
          f"W/T/L={cmp.get('wins')}/{cmp.get('ties')}/{cmp.get('losses')} "
          f"W+={w.get('statistic')} W-={w.get('w_minus')} p={w.get('p_value')} ({w.get('method')}) "
          f"holm={cmp.get('p_value_holm')} dz={cmp.get('cohens_dz')} "
          f"r={cmp.get('rank_biserial')} ci={cmp.get('delta_ci95') or cmp.get('ci95')}")

print("\nFAULT CLASSES")
for cond, rows in faults["by_condition"].items():
    print(f"  {cond:20s} " + "  ".join(f"{ft}={r['killed']}/{r['total']}" for ft, r in sorted(rows.items())))

if args.json:
    with open(args.json, "w") as fh:
        json.dump({"aggregate": agg, "faults": faults, "per_program": per_program,
                   "status": {k: dict(v) for k, v in status.items()}}, fh, indent=2, default=str)
    print(f"\nwrote {args.json}")
