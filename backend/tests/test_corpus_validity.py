"""Benchmark-quality gates — the corpus is a research instrument, so validate it.

These are the properties a reviewer will ask about the benchmark itself, asserted
in code so they cannot silently regress:

  * **No equivalent mutants.** Every seeded bug is killed by the canonical input
    set — an unkillable (equivalent) mutant would cap every condition's ceiling
    and bias the comparison. (Complements test_harness's kill check with an
    explicit per-mutant survivor report.)
  * **The canonical inputs are a complete structural probe.** They drive the
    reference to 100% line and branch coverage (coverage.py), so the benchmark's
    own reference set exercises every path a suite could need to hit.
  * **Fault taxonomy is complete and honest.** Every mutant is classified, every
    declared fault class is actually used, and no unknown class leaks in — this
    is what lets the evaluation report detection *by fault type*.
  * **Structural integrity.** Four distinct mutants per program, each differing
    from the reference; the Quick subset is real and spans the fault classes.

All deterministic — no LLM, no network.
"""
from app.benchmark.corpus import (
    FAULT_TAXONOMY,
    FAULT_TYPE_KEYS,
    FAULT_TYPES,
    PROGRAMS,
    QUICK_SLUGS,
    fault_type_for,
)
from app.evaluation.harness import reference_coverage, score_suite


def _mutants(prog: dict) -> list[dict]:
    return [
        {"key": m["key"], "code": m["code"],
         "fault_type": fault_type_for(prog["slug"], m["key"])}
        for m in prog["mutants"]
    ]


# --- No equivalent mutants ---------------------------------------------------


def test_no_equivalent_mutants_in_corpus():
    """Every mutant is non-equivalent: the canonical inputs kill all of them.
    An equivalent mutant (behaviourally identical to the reference) is unkillable
    and would depress every condition's achievable score."""
    survivors: dict[str, list[str]] = {}
    for prog in PROGRAMS:
        result = score_suite(
            reference_code=prog["reference"],
            mutants=_mutants(prog),
            entrypoint=prog["entrypoint"],
            inputs=prog["canonical_inputs"],
        )
        alive = [m["key"] for m in result.per_mutant if not m["killed"]]
        if alive:
            survivors[prog["slug"]] = alive
    assert not survivors, f"equivalent/uncaught mutants: {survivors}"


# --- Canonical inputs are a complete structural probe ------------------------


def test_canonical_inputs_fully_cover_every_reference():
    """The canonical input set drives each reference to 100% line and branch
    coverage — proof the benchmark's own probe exercises every path, so a suite
    that matches it is not held back by an unreachable branch."""
    gaps: dict[str, dict] = {}
    for prog in PROGRAMS:
        cov = reference_coverage(
            prog["reference"], prog["entrypoint"], prog["canonical_inputs"]
        )
        assert cov is not None, prog["slug"]
        line = cov.get("line_pct")
        branch = cov.get("branch_pct")
        if line != 100.0 or (branch is not None and branch != 100.0):
            gaps[prog["slug"]] = cov
    assert not gaps, f"references not fully covered by canonical inputs: {gaps}"


# --- Fault taxonomy ----------------------------------------------------------


def test_every_mutant_has_a_known_fault_type():
    """No mutant is unclassified, and no fault type outside the declared taxonomy
    leaks in — the by-fault-type breakdown depends on a total, closed mapping."""
    unclassified: list[str] = []
    unknown: list[str] = []
    for prog in PROGRAMS:
        for m in prog["mutants"]:
            ft = fault_type_for(prog["slug"], m["key"])
            if ft is None:
                unclassified.append(f"{prog['slug']}/{m['key']}")
            elif ft not in FAULT_TYPE_KEYS:
                unknown.append(f"{prog['slug']}/{m['key']}={ft}")
    assert not unclassified, f"unclassified mutants: {unclassified}"
    assert not unknown, f"mutants with unknown fault type: {unknown}"


def test_every_declared_fault_class_is_actually_used():
    """Each fault class in the taxonomy is exercised by at least one mutant, so
    the taxonomy describes the corpus rather than over-claiming coverage."""
    used = {ft for per in FAULT_TYPES.values() for ft in per.values()}
    declared = {f["key"] for f in FAULT_TAXONOMY}
    assert declared == FAULT_TYPE_KEYS
    unused = declared - used
    assert not unused, f"fault classes declared but never used: {unused}"


# --- Structural integrity ----------------------------------------------------


def test_each_program_has_four_distinct_nonreference_mutants():
    for prog in PROGRAMS:
        mutant_codes = [m["code"] for m in prog["mutants"]]
        assert len(prog["mutants"]) == 4, prog["slug"]
        assert len(set(mutant_codes)) == 4, f"duplicate mutants in {prog['slug']}"
        assert prog["reference"] not in mutant_codes, (
            f"a mutant equals the reference in {prog['slug']}"
        )
        keys = [m["key"] for m in prog["mutants"]]
        assert keys == ["m1", "m2", "m3", "m4"], prog["slug"]


def test_slugs_are_unique():
    slugs = [p["slug"] for p in PROGRAMS]
    assert len(slugs) == len(set(slugs))


def test_quick_subset_is_real_and_spans_fault_classes():
    """The Quick subset references only real programs and, between them, touches
    every fault class — so a Quick run is a fair (if lower-powered) preview."""
    slugs = {p["slug"] for p in PROGRAMS}
    assert set(QUICK_SLUGS) <= slugs, "Quick subset references unknown slugs"
    covered = {
        ft
        for slug in QUICK_SLUGS
        for ft in FAULT_TYPES.get(slug, {}).values()
    }
    assert covered == FAULT_TYPE_KEYS, (
        f"Quick subset misses fault classes: {FAULT_TYPE_KEYS - covered}"
    )
