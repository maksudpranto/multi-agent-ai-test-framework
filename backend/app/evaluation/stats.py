"""Statistics for the fault-based comparison — standard-library only.

The thesis claim is not "multi-agent looks better"; it is "multi-agent detects
significantly more faults than the baseline." That requires a paired significance
test. We use the **Wilcoxon signed-rank test** (non-parametric, paired by
benchmark item — appropriate for bounded mutation scores over a small sample)
with an exact p-value for small samples (the full sign-flip distribution of
W+, ties included) and a tie- and continuity-corrected normal approximation
above that, plus paired effect sizes (Cohen's dz, rank-biserial). No scipy /
numpy — deliberately, to stay robust on this Python 3.14 venv.
"""
from __future__ import annotations

import math
import random
from statistics import fmean, median, pstdev, stdev
from typing import Any

# Bootstrap resamples are seeded so every reported confidence interval is
# reproducible — re-running the aggregation yields the identical CI.
_BOOTSTRAP_ITERS = 5000
_BOOTSTRAP_SEED = 20260829

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.evaluation import metrics as M
from app.evaluation.conditions import BASELINE_KEY, CONDITIONS
from app.models import ExperimentMetric, PipelineRun, RunStatus


# ---------------------------------------------------------------------------
# Pure statistics (operate on plain lists)
# ---------------------------------------------------------------------------


def _phi(z: float) -> float:
    """Standard-normal CDF via the error function."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def describe(values: list[float]) -> dict[str, float]:
    """n / mean / sample-std / median / min / max for a metric column."""
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": 0.0, "std": 0.0, "median": 0.0, "min": 0.0, "max": 0.0}
    return {
        "n": n,
        "mean": round(fmean(values), 4),
        "std": round(stdev(values), 4) if n > 1 else 0.0,
        "median": round(median(values), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
    }


def _ranks(values: list[float]) -> list[float]:
    """Average ('fractional') ranks, so tied magnitudes share their mean rank."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0  # ranks are 1-based
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


# Up to this many non-zero pairs the p-value is exact; the benchmark has 16.
EXACT_MAX_N = 25


def _exact_wilcoxon_p(ranks: list[float], w_plus: float) -> float:
    """Exact two-sided p-value of W+ under H0, where each rank's sign is +/-
    with probability 1/2. Counts the W+ distribution over all 2^n sign flips
    with a dynamic programme on doubled ranks (mid-ranks of ties are halves),
    so ties are handled exactly rather than approximated."""
    doubled = [int(round(2 * r)) for r in ranks]
    total = sum(doubled)
    counts = [0] * (total + 1)
    counts[0] = 1
    for r in doubled:
        for s in range(total, r - 1, -1):
            counts[s] += counts[s - r]
    n_flips = 2 ** len(doubled)
    w = int(round(2 * w_plus))
    lower = sum(counts[: w + 1]) / n_flips
    upper = sum(counts[w:]) / n_flips
    return min(1.0, 2.0 * min(lower, upper))


def wilcoxon_signed_rank(x: list[float], y: list[float]) -> dict[str, Any]:
    """Paired Wilcoxon signed-rank test, two-sided.

    ``x`` and ``y`` are paired samples (x[i], y[i] the same benchmark item under
    two conditions). Returns the W+ statistic, z, two-sided p-value, the method
    used for it ("exact" up to ``EXACT_MAX_N`` non-zero pairs, else "normal"),
    and the number of non-zero pairs the test is based on. All-zero differences
    (the two conditions tied on every item) yield p=1.0. The normal-approximation
    p-value is always returned too (``p_value_normal``) for comparison."""
    diffs = [a - b for a, b in zip(x, y)]
    nonzero = [d for d in diffs if d != 0.0]
    n = len(nonzero)
    if n == 0:
        return {"statistic": 0.0, "z": 0.0, "p_value": 1.0, "n": 0}

    ranks = _ranks([abs(d) for d in nonzero])
    w_plus = sum(r for d, r in zip(nonzero, ranks) if d > 0)
    w_minus = sum(r for d, r in zip(nonzero, ranks) if d < 0)

    mean_w = n * (n + 1) / 4.0
    var_w = n * (n + 1) * (2 * n + 1) / 24.0

    # Tie correction: subtract sum((t^3 - t) / 48) over groups of tied |d|.
    counts: dict[float, int] = {}
    for d in nonzero:
        counts[abs(d)] = counts.get(abs(d), 0) + 1
    var_w -= sum((t**3 - t) for t in counts.values() if t > 1) / 48.0

    if var_w <= 0:
        return {"statistic": round(w_plus, 4), "z": 0.0, "p_value": 1.0, "n": n}

    # Continuity correction pulls the numerator toward 0 by 0.5.
    num = w_plus - mean_w
    num -= math.copysign(0.5, num) if num != 0 else 0.0
    z = num / math.sqrt(var_w)
    p_normal = max(0.0, min(1.0, 2.0 * (1.0 - _phi(abs(z)))))
    exact = n <= EXACT_MAX_N
    p = _exact_wilcoxon_p(ranks, w_plus) if exact else p_normal
    return {
        "statistic": round(w_plus, 4),
        "w_minus": round(w_minus, 4),
        "z": round(z, 4),
        "p_value": round(p, 5),
        "p_value_normal": round(p_normal, 5),
        "method": "exact" if exact else "normal",
        "n": n,
    }


def cohens_dz(x: list[float], y: list[float]) -> float | None:
    """Paired effect size: mean difference over the SD of the differences."""
    diffs = [a - b for a, b in zip(x, y)]
    if len(diffs) < 2:
        return None
    sd = stdev(diffs)
    if sd == 0.0:
        return 0.0 if fmean(diffs) == 0.0 else math.copysign(float("inf"), fmean(diffs))
    return round(fmean(diffs) / sd, 4)


def rank_biserial(x: list[float], y: list[float]) -> float | None:
    """Rank-biserial correlation for the paired Wilcoxon: (W+ - W-)/(W+ + W-),
    in [-1, 1]. Positive means x tends to exceed y."""
    diffs = [a - b for a, b in zip(x, y)]
    nonzero = [d for d in diffs if d != 0.0]
    if not nonzero:
        return 0.0
    ranks = _ranks([abs(d) for d in nonzero])
    w_plus = sum(r for d, r in zip(nonzero, ranks) if d > 0)
    w_minus = sum(r for d, r in zip(nonzero, ranks) if d < 0)
    total = w_plus + w_minus
    return round((w_plus - w_minus) / total, 4) if total else 0.0


def bootstrap_ci_mean(
    values: list[float], *, alpha: float = 0.05, iters: int = _BOOTSTRAP_ITERS
) -> dict[str, float] | None:
    """Percentile bootstrap 95% CI for the mean of ``values``.

    A non-parametric interval appropriate for the small, bounded mutation-score
    samples here — it makes no normality assumption. Seeded, so the interval is
    reproducible. Returns None for fewer than 2 values (a CI is undefined)."""
    n = len(values)
    if n < 2:
        return None
    rng = random.Random(_BOOTSTRAP_SEED)
    means = []
    for _ in range(iters):
        means.append(fmean(values[rng.randrange(n)] for _ in range(n)))
    means.sort()
    lo = means[max(0, int((alpha / 2.0) * iters))]
    hi = means[min(iters - 1, int((1.0 - alpha / 2.0) * iters))]
    return {"low": round(lo, 4), "high": round(hi, 4), "point": round(fmean(values), 4)}


def bootstrap_ci_paired_delta(
    x: list[float], y: list[float], *, alpha: float = 0.05
) -> dict[str, float] | None:
    """Percentile bootstrap 95% CI for the paired mean difference (x - y),
    resampling pairs — the interval around the improvement over the baseline."""
    diffs = [a - b for a, b in zip(x, y)]
    return bootstrap_ci_mean(diffs, alpha=alpha)


def holm_bonferroni(pvalues: list[float]) -> list[float]:
    """Holm-Bonferroni step-down adjustment for a family of p-values.

    Controls the family-wise error rate across the several condition-vs-baseline
    comparisons, so a single '< 0.05' is not read off an uncorrected multiple
    test. Returns adjusted p-values aligned to the input order."""
    m = len(pvalues)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: pvalues[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, (m - rank) * pvalues[idx])
        adjusted[idx] = min(1.0, running)
    return adjusted


# ---------------------------------------------------------------------------
# Experiment-level aggregation (reads the DB)
# ---------------------------------------------------------------------------

# Metrics summarised per condition on the results screen.
_SUMMARY_METRICS = [
    M.MUTATION_SCORE,
    M.REF_LINE_COVERAGE,
    M.REF_BRANCH_COVERAGE,
    M.COVERAGE_PCT,
    M.QUALITY_SCORE,
    M.DUPLICATE_RATE,
    M.N_TEST_CASES,
    M.ROUNDS_TO_CONSENSUS,
    M.TOKENS_TOTAL,
    M.LATENCY_MS_TOTAL,
    M.FAULTS_PER_1K_TOKENS,
]


def _cells(
    db: Session, experiment_id: int
) -> dict[tuple[str, int, int], dict[str, float]]:
    """Map (condition_key, requirement_id, repetition) -> {metric: value} for the
    latest completed run of each cell."""
    runs = list(
        db.scalars(
            select(PipelineRun)
            .where(
                PipelineRun.experiment_id == experiment_id,
                PipelineRun.status == RunStatus.completed,
                PipelineRun.experiment_condition.is_not(None),
            )
            .order_by(PipelineRun.id)
        )
    )
    run_by_cell: dict[tuple[str, int, int], PipelineRun] = {}
    for run in runs:
        run_by_cell[
            (run.experiment_condition, run.requirement_id, run.repetition or 1)
        ] = run

    if not run_by_cell:
        return {}

    run_ids = [r.id for r in run_by_cell.values()]
    metric_rows = list(
        db.scalars(
            select(ExperimentMetric).where(
                ExperimentMetric.pipeline_run_id.in_(run_ids)
            )
        )
    )
    by_run: dict[int, dict[str, float]] = {}
    for row in metric_rows:
        by_run.setdefault(row.pipeline_run_id, {})[row.metric_name] = row.metric_value

    return {cell: by_run.get(run.id, {}) for cell, run in run_by_cell.items()}


def fault_type_breakdown(db: Session, experiment_id: int) -> dict[str, Any]:
    """Fault detection broken down by fault class, per condition.

    Reads each completed run's ``eval_detail['by_fault_type']`` (killed/total per
    fault class, written by the harness) and sums it over every item and
    repetition of each condition. The result answers a sharper question than the
    single mutation score: *which kinds of bug* does each arm catch — e.g. does
    the multi-agent suite close the boundary/edge-case gap the baseline leaves
    open?"""
    from app.benchmark.corpus import FAULT_TAXONOMY  # local: avoid import cycle

    runs = list(
        db.scalars(
            select(PipelineRun).where(
                PipelineRun.experiment_id == experiment_id,
                PipelineRun.status == RunStatus.completed,
                PipelineRun.experiment_condition.is_not(None),
            )
        )
    )
    # condition -> fault_type -> {killed, total}
    agg: dict[str, dict[str, dict[str, int]]] = {}
    for run in runs:
        detail = run.eval_detail or {}
        # Only count cells where the oracle actually ran.
        if not detail.get("suite_valid"):
            continue
        by_ft = detail.get("by_fault_type") or {}
        cond = agg.setdefault(run.experiment_condition, {})
        for ft, cnt in by_ft.items():
            bucket = cond.setdefault(ft, {"killed": 0, "total": 0})
            bucket["killed"] += int(cnt.get("killed", 0))
            bucket["total"] += int(cnt.get("total", 0))

    by_condition: dict[str, dict[str, Any]] = {}
    for cond_key, per_ft in agg.items():
        rows = {}
        for ft, c in per_ft.items():
            total = c["total"]
            rows[ft] = {
                "killed": c["killed"],
                "total": total,
                "rate": round(c["killed"] / total, 4) if total else None,
            }
        by_condition[cond_key] = rows

    return {
        "legend": [dict(f) for f in FAULT_TAXONOMY],
        "by_condition": by_condition,
    }


def _valid_score(values: dict[str, float]) -> bool:
    """A cell counts toward fault-detection stats only if the reference oracle
    ran on at least one harvested input (suite_valid == 1)."""
    return values.get(M.SUITE_VALID, 0.0) >= 1.0


def _item_mean(
    cells: dict, key: str, rid: int, reps: list[int], metric: str, valid_only: bool
) -> float | None:
    """Mean of a metric for one (condition, item) cell across its repetitions.
    Averaging across repeats is what makes the comparison robust to LLM
    run-to-run noise."""
    vals = []
    for rep in reps:
        v = cells.get((key, rid, rep))
        if v is None or metric not in v:
            continue
        if valid_only and not _valid_score(v):
            continue
        vals.append(v[metric])
    return fmean(vals) if vals else None


def aggregate_experiment(db: Session, experiment_id: int) -> dict[str, Any]:
    """Per-condition summaries + pairwise significance vs the baseline, averaged
    across repetitions with a reported run-to-run spread.

    Each (condition, item) score is first averaged over the experiment's
    repetitions (robust to LLM non-determinism); the paired Wilcoxon test then
    runs on those per-item means. Per condition we also report the standard
    deviation of the whole-suite score across repetitions — the reproducibility
    measure."""
    cells = _cells(db, experiment_id)
    conditions_present = sorted({key for (key, _r, _rep) in cells})
    requirement_ids = sorted({rid for (_k, rid, _rep) in cells})
    reps_present = sorted({rep for (_k, _r, rep) in cells})

    condition_out: list[dict[str, Any]] = []
    for key in conditions_present:
        cond = CONDITIONS.get(key)
        # Per-item mean fault score across repetitions (valid cells only).
        item_scores = [
            m for rid in requirement_ids
            if (m := _item_mean(cells, key, rid, reps_present, M.MUTATION_SCORE, True)) is not None
        ]
        summary: dict[str, dict] = {M.MUTATION_SCORE: describe(item_scores)}
        for name in _SUMMARY_METRICS:
            if name == M.MUTATION_SCORE:
                continue
            col = [
                m for rid in requirement_ids
                if (m := _item_mean(cells, key, rid, reps_present, name, False)) is not None
            ]
            if col:
                summary[name] = describe(col)

        # Run-to-run spread: whole-suite mean per repetition, std across reps.
        rep_means = []
        for rep in reps_present:
            per_rep = [
                v[M.MUTATION_SCORE]
                for rid in requirement_ids
                if (v := cells.get((key, rid, rep))) is not None
                and _valid_score(v) and M.MUTATION_SCORE in v
            ]
            if per_rep:
                rep_means.append(fmean(per_rep))
        run_to_run_std = round(stdev(rep_means), 4) if len(rep_means) > 1 else 0.0

        n_runs = sum(1 for (k, _r, _rep) in cells if k == key)
        condition_out.append({
            "key": key,
            "label": cond.label if cond else key,
            "description": cond.description if cond else "",
            "is_baseline": bool(cond and cond.is_baseline),
            "n_runs": n_runs,
            "n_valid": len(item_scores),
            "n_reps": len(rep_means),
            "run_to_run_std": run_to_run_std,
            "rep_means": [round(x, 4) for x in rep_means],
            # Bootstrap 95% CI on the mean fault-detection score across items —
            # the interval the results screen shows around each bar.
            "mutation_score_ci95": bootstrap_ci_mean(item_scores),
            "metrics": summary,
        })

    # Pairwise comparisons vs the baseline, on the per-item means.
    comparisons: list[dict[str, Any]] = []
    baseline_present = BASELINE_KEY in conditions_present
    for key in conditions_present:
        if key == BASELINE_KEY or not baseline_present:
            continue
        paired_base, paired_cond, wins, losses, ties = [], [], 0, 0, 0
        for rid in requirement_ids:
            bs = _item_mean(cells, BASELINE_KEY, rid, reps_present, M.MUTATION_SCORE, True)
            cs = _item_mean(cells, key, rid, reps_present, M.MUTATION_SCORE, True)
            if bs is None or cs is None:
                continue
            paired_base.append(bs)
            paired_cond.append(cs)
            if cs > bs:
                wins += 1
            elif cs < bs:
                losses += 1
            else:
                ties += 1

        n_pairs = len(paired_base)
        if n_pairs == 0:
            comparisons.append({
                "condition": key, "baseline": BASELINE_KEY,
                "metric": M.MUTATION_SCORE, "n_pairs": 0, "insufficient_data": True,
            })
            continue

        base_mean = fmean(paired_base)
        cond_mean = fmean(paired_cond)
        delta = cond_mean - base_mean
        wil = wilcoxon_signed_rank(paired_cond, paired_base)
        comparisons.append({
            "condition": key,
            "condition_label": CONDITIONS[key].label if key in CONDITIONS else key,
            "baseline": BASELINE_KEY,
            "metric": M.MUTATION_SCORE,
            "n_pairs": n_pairs,
            "baseline_mean": round(base_mean, 4),
            "condition_mean": round(cond_mean, 4),
            "mean_delta": round(delta, 4),
            "pct_improvement": round(100.0 * delta / base_mean, 1) if base_mean else None,
            "wins": wins,
            "losses": losses,
            "ties": ties,
            "wilcoxon": wil,
            "p_value": wil["p_value"],
            "significant": wil["p_value"] < 0.05 and n_pairs > 0,
            "cohens_dz": cohens_dz(paired_cond, paired_base),
            "rank_biserial": rank_biserial(paired_cond, paired_base),
            # Bootstrap 95% CI on the improvement over the baseline. An interval
            # straddling 0 flags a delta indistinguishable from no effect.
            "delta_ci95": bootstrap_ci_paired_delta(paired_cond, paired_base),
        })

    # Family-wise correction across every condition-vs-baseline comparison, so a
    # bare p < 0.05 is not read off an uncorrected multiple test. The Holm-
    # adjusted p-value is the one the write-up should cite as significant.
    testable = [c for c in comparisons if "p_value" in c]
    adjusted = holm_bonferroni([c["p_value"] for c in testable])
    for c, p_adj in zip(testable, adjusted):
        c["p_value_holm"] = round(p_adj, 5)
        c["significant_holm"] = p_adj < 0.05 and c.get("n_pairs", 0) > 0

    headline = _headline(condition_out, comparisons)

    return {
        "experiment_id": experiment_id,
        "n_items": len(requirement_ids),
        "n_reps": len(reps_present),
        # The programs that actually ran (a quick run covers only a subset), so
        # the drill-down lists exactly what was evaluated.
        "ran_requirement_ids": requirement_ids,
        "conditions": condition_out,
        "comparisons": comparisons,
        "headline": headline,
        "fault_types": fault_type_breakdown(db, experiment_id),
    }


def _headline(conditions: list[dict], comparisons: list[dict]) -> dict[str, Any]:
    """Pick the winning condition by mean mutation score and attach its
    baseline comparison — the single sentence the dashboard leads with."""
    scored = [
        (c["metrics"].get(M.MUTATION_SCORE, {}).get("mean", 0.0), c)
        for c in conditions
        if c["metrics"].get(M.MUTATION_SCORE, {}).get("n", 0) > 0
    ]
    if not scored:
        return {"available": False}
    scored.sort(key=lambda t: t[0], reverse=True)
    best_mean, best = scored[0]
    comp = next((c for c in comparisons if c["condition"] == best["key"]), None)
    return {
        "available": True,
        "winner": best["key"],
        "winner_label": best["label"],
        "winner_mutation_score": round(best_mean, 4),
        "comparison": comp,
    }
