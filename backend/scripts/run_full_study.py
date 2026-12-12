"""Launch the full thesis study: 16 programs x 4 conditions on Gemini Flash-Lite.

Run from backend/ with the backend venv. Creates the experiment in the app DB
(owned by the demo account, so it shows in the Experiments page) and runs it
with the same runner the UI uses. Resumable: re-running with the printed id
only does the missing cells.

usage: python run_full_study.py [--resume EXPERIMENT_ID] [--reps N]
"""
import argparse
import logging
import sys
import time

sys.path.insert(0, ".")

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.evaluation.runner import experiment_progress, run_experiment_task  # noqa: E402
from app.models import Dataset, Experiment, ExperimentMode, RunStatus  # noqa: E402
from app.prompts.seed import seed_prompts  # noqa: E402

OWNER_ID = 10  # matfdemo2026@example.com
CONDITIONS = ["single_llm", "ablation_no_debate", "full_pipeline", "grounded_debate"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

ap = argparse.ArgumentParser()
ap.add_argument("--resume", type=int)
ap.add_argument("--reps", type=int, default=1)
ap.add_argument("--provider", default="groq")
ap.add_argument("--model", default="openai/gpt-oss-120b")
ap.add_argument("--items", nargs="*", help="benchmark slugs for a quick smoke run")
ap.add_argument("--name")
args = ap.parse_args()
PROVIDER, MODEL = args.provider, args.model

db = SessionLocal()
added = seed_prompts(db)
print(f"prompts seeded: {added}", flush=True)

if args.resume:
    exp = db.get(Experiment, args.resume)
else:
    dataset = db.scalar(
        select(Dataset).where(Dataset.owner_id == OWNER_ID, Dataset.name == "Benchmark Suite")
    )
    item_ids = None
    if args.items:
        from app.models import BenchmarkItem
        item_ids = list(db.scalars(select(BenchmarkItem.id).where(
            BenchmarkItem.dataset_id == dataset.id, BenchmarkItem.slug.in_(args.items))))
    exp = Experiment(
        owner_id=OWNER_ID,
        name=args.name or f"Thesis full study — 16 programs x 4 conditions ({MODEL}, post-leakage-fix)",
        dataset_id=dataset.id,
        mode=ExperimentMode.multi_agent,
        conditions=CONDITIONS,
        repetitions=args.reps,
        scope="quick" if args.items else "full",
        item_ids=item_ids,
        status=RunStatus.pending,
    )
    db.add(exp)
    db.commit()
    db.refresh(exp)
exp_id = exp.id
print(f"EXPERIMENT_ID={exp_id}", flush=True)
exp.status = RunStatus.running
exp.completed_at = None
db.commit()
db.close()

start = time.time()
summary = run_experiment_task(exp_id, PROVIDER, MODEL)
print(f"SUMMARY {summary}", flush=True)
db = SessionLocal()
print(f"PROGRESS {experiment_progress(db, exp_id)}", flush=True)
print(f"elapsed {time.time() - start:.0f}s", flush=True)
