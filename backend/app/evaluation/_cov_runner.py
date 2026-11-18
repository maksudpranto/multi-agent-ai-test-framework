"""Sandbox worker: measure structural coverage of a reference over inputs.

Invoked as a separate, isolated interpreter (`python -I _cov_runner.py`) by the
harness — NEVER imported into the API process. It reads a JSON job from stdin and
writes a JSON coverage summary to stdout:

  in : {"code", "entrypoint", "inputs": [[...], ...], "per_input_timeout": 2.0}
  out: {"ok": true, "n_statements", "covered_lines", "line_pct",
        "n_branches", "covered_branches", "branch_pct"}  (branch_* null if none)
       | {"ok": false, "reason": "<message>"}

Coverage is measured with **coverage.py** — the field-standard Python coverage
tool — so the number is a real, executed structural-coverage figure, not an
LLM's self-report. We measure how much of the *reference* implementation's lines
and branches the suite's harvested inputs actually exercise; the same reference
is measured under every experiment condition, so the comparison is fair and only
the harvested inputs (hence the suite behind them) vary.

The reference is written to a real temp file because coverage.py maps executed
lines to a file on disk. Each call is bounded by SIGALRM so one pathological
input cannot wedge the batch; the parent adds a wall-clock backstop.
"""
import json
import os
import signal
import sys
import tempfile


class _Timeout(Exception):
    pass


def _on_alarm(signum, frame):
    raise _Timeout()


def main() -> None:
    try:
        job = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, ValueError) as exc:
        json.dump({"ok": False, "reason": f"bad job: {exc}"}, sys.stdout)
        return

    code = job.get("code", "")
    entrypoint = job.get("entrypoint", "")
    inputs = job.get("inputs", []) or []
    per_input_timeout = float(job.get("per_input_timeout", 2.0))

    if not code or not entrypoint or not inputs:
        json.dump({"ok": False, "reason": "empty job"}, sys.stdout)
        return

    try:
        import coverage
    except ImportError:
        json.dump({"ok": False, "reason": "coverage_not_installed"}, sys.stdout)
        return

    with tempfile.TemporaryDirectory(prefix="covsbx_") as tmp:
        mod_path = os.path.join(tmp, "reference_under_test.py")
        with open(mod_path, "w", encoding="utf-8") as fh:
            fh.write(code)

        data_file = os.path.join(tmp, ".coverage")
        cov = coverage.Coverage(data_file=data_file, branch=True, source=[tmp])
        namespace: dict = {}

        signal.signal(signal.SIGALRM, _on_alarm)
        cov.start()
        try:
            compiled = compile(code, mod_path, "exec")
            exec(compiled, namespace)  # noqa: S102 - our own reference code
            fn = namespace[entrypoint]
            for args in inputs:
                signal.setitimer(signal.ITIMER_REAL, per_input_timeout)
                try:
                    fn(*args)
                except _Timeout:
                    pass
                except Exception:  # noqa: BLE001 - a raised error still executed lines
                    pass
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
        except Exception as exc:  # noqa: BLE001 - load/compile failure -> no coverage
            cov.stop()
            json.dump(
                {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}, sys.stdout
            )
            return
        cov.stop()

        json_path = os.path.join(tmp, "cov.json")
        try:
            cov.json_report(morfs=[mod_path], outfile=json_path)
            with open(json_path, encoding="utf-8") as fh:
                report = json.load(fh)
        except Exception as exc:  # noqa: BLE001 - report failure is a soft miss
            json.dump(
                {"ok": False, "reason": f"report_failed: {exc}"}, sys.stdout
            )
            return

    files = report.get("files", {})
    summary = next(iter(files.values()), {}).get("summary", {}) if files else {}
    n_statements = int(summary.get("num_statements", 0) or 0)
    covered_lines = int(summary.get("covered_lines", 0) or 0)
    n_branches = int(summary.get("num_branches", 0) or 0)
    covered_branches = int(summary.get("covered_branches", 0) or 0)

    line_pct = round(100.0 * covered_lines / n_statements, 2) if n_statements else None
    branch_pct = (
        round(100.0 * covered_branches / n_branches, 2) if n_branches else None
    )
    json.dump(
        {
            "ok": True,
            "n_statements": n_statements,
            "covered_lines": covered_lines,
            "line_pct": line_pct,
            "n_branches": n_branches,
            "covered_branches": covered_branches,
            "branch_pct": branch_pct,
        },
        sys.stdout,
    )


if __name__ == "__main__":
    main()
