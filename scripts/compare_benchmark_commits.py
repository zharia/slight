#!/usr/bin/env python3
"""Compare Core or targeted Hot-path performance between Git revisions on one runner."""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from .collect_benchmark_data import parse_samples
except ImportError:
    from collect_benchmark_data import parse_samples

CORE_EXPECTED = {
    "connect_overhead",
    "execute_single_insert",
    "execute_batch",
    "statement_prepare",
    "statement_bind_positional",
    "query_raw_rows",
    "transaction_commit",
}

HOT_PATH_EXPECTED = {
    "connection": {"connect_overhead"},
    "execute": {"execute_single_insert", "execute_batch"},
    "statement": {
        "statement_prepare",
        "statement_bind_positional",
        "statement_bind_named",
        "statement_reset_and_rebind",
    },
    "query": {
        "query_raw_rows",
        "query_mapped",
        "query_typed_reflection",
        "query_one_row",
    },
    "transaction": {
        "transaction_commit",
        "transaction_rollback",
        "savepoint_nested",
    },
    "functions": {
        "udf_registration",
        "scalar_udf",
        "aggregate_udf",
        "window_udf",
    },
    "vtab": {
        "csvtab_connect",
        "csvtab_count",
        "csvtab_filter",
        "csvtab_full_scan",
    },
}


def run(command: list[str], cwd: Path, timeout: int = 900) -> str:
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(command)}\n"
            f"stdout:\n{result.stdout[-6000:]}\nstderr:\n{result.stderr[-6000:]}"
        )
    return result.stdout


def checkout_revision(repo: Path, revision: str, destination: Path) -> None:
    run(["git", "worktree", "add", "--detach", str(destination), revision], repo)


def benchmark(
    repo: Path, label: str, revision: str, root: Path, group: str | None, expected: set[str]
) -> dict[str, list[float]]:
    worktree = root / label
    checkout_revision(repo, revision, worktree)
    command = ["pixi", "run", "benchmarks-core"] if group is None else [
        "pixi", "run", "benchmarks-hot-path", "--group", group
    ]
    output = run(command, worktree)
    samples = parse_samples(output)
    grouped: dict[str, list[float]] = {}
    for sample in samples:
        grouped.setdefault(sample["benchmark"], []).append(sample["mean_ms"])
    if set(grouped) != expected:
        raise RuntimeError(
            f"{label} ({revision}) workload mismatch: "
            f"missing={sorted(expected - set(grouped))}, "
            f"unexpected={sorted(set(grouped) - expected)}"
        )
    bad_counts = {name: len(values) for name, values in grouped.items() if len(values) < 5}
    if bad_counts:
        raise RuntimeError(f"{label} did not produce five repetitions per workload: {bad_counts}")
    return grouped


def median(values: list[float]) -> float:
    return statistics.median(values)


def classify_comparison(
    changes: list[float],
    absolute_changes: list[float],
    threshold_percent: float,
    minimum_absolute_ms: float,
) -> tuple[str, float, float, float]:
    median_change = median(changes)
    median_absolute_change = median(absolute_changes)
    pair_spread = max(changes) - min(changes)
    if (
        median_change > threshold_percent
        and median_absolute_change > minimum_absolute_ms
    ):
        status = "regression"
    elif (
        median_change > threshold_percent / 2
        and median_absolute_change > minimum_absolute_ms
    ):
        status = "advisory"
    else:
        status = "pass"
    return status, median_change, median_absolute_change, pair_spread


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="Git revision to use as the baseline")
    parser.add_argument("--candidate", required=True, help="Git revision to test")
    parser.add_argument("--group", choices=sorted(HOT_PATH_EXPECTED))
    parser.add_argument("--threshold-percent", type=float, default=10.0)
    parser.add_argument("--minimum-absolute-ms", type=float, default=0.0005)
    parser.add_argument("--output", type=Path, default=Path("benchmark-regression.json"))
    args = parser.parse_args()

    repo = Path.cwd().resolve()
    expected = CORE_EXPECTED if args.group is None else HOT_PATH_EXPECTED[args.group]
    with tempfile.TemporaryDirectory(prefix="slight-benchmark-") as temporary:
        root = Path(temporary)
        worktrees = [
            root / "baseline-1",
            root / "candidate-1",
            root / "candidate-2",
            root / "baseline-2",
            root / "baseline-3",
            root / "candidate-3",
        ]
        try:
            # Three paired comparisons alternate the revision order. Each
            # invocation supplies five repetitions; the median pair change
            # tolerates one noisy cloud-runner observation.
            b1 = benchmark(repo, "baseline-1", args.baseline, root, args.group, expected)
            c1 = benchmark(repo, "candidate-1", args.candidate, root, args.group, expected)
            c2 = benchmark(repo, "candidate-2", args.candidate, root, args.group, expected)
            b2 = benchmark(repo, "baseline-2", args.baseline, root, args.group, expected)
            b3 = benchmark(repo, "baseline-3", args.baseline, root, args.group, expected)
            c3 = benchmark(repo, "candidate-3", args.candidate, root, args.group, expected)
        finally:
            for worktree in worktrees:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(worktree)],
                    cwd=repo,
                    check=False,
                    capture_output=True,
                    text=True,
                )

    comparisons = []
    regression = False
    for name in sorted(expected):
        baseline_pair = [median(b1[name]), median(b2[name]), median(b3[name])]
        candidate_pair = [median(c1[name]), median(c2[name]), median(c3[name])]
        changes = [
            (candidate_pair[i] - baseline_pair[i]) / baseline_pair[i] * 100.0
            for i in range(3)
        ]
        absolute_changes = [
            candidate_pair[i] - baseline_pair[i] for i in range(3)
        ]
        status, median_change, median_absolute_change, pair_spread = classify_comparison(
            changes,
            absolute_changes,
            args.threshold_percent,
            args.minimum_absolute_ms,
        )
        if status == "regression":
            regression = True
        comparisons.append({
            "benchmark": name,
            "baseline_median_ms": baseline_pair,
            "candidate_median_ms": candidate_pair,
            "change_percent_by_pair": changes,
            "median_change_percent": median_change,
            "pair_spread_percent": pair_spread,
            "status": status,
        })
        print(
            f"{name:32} {changes[0]:+8.2f}% {changes[1]:+8.2f}% "
            f"{changes[2]:+8.2f}% median {median_change:+7.2f}%  {status}"
        )
        if status == "advisory" and os.environ.get("GITHUB_ACTIONS") == "true":
            print(
                f"::warning title=Possible performance slowdown::"
                f"{name} median slowdown is {median_change:.2f}%."
            )

    result = {
        "schema_version": 1,
        "baseline": args.baseline,
        "candidate": args.candidate,
        "runner": {
            "os": os.environ.get("RUNNER_OS"),
            "architecture": os.environ.get("RUNNER_ARCH"),
            "name": os.environ.get("RUNNER_NAME"),
        },
        "method": {
            "regime": "core" if args.group is None else "hot-path",
            "group": args.group,
            "order": [
                "baseline", "candidate", "candidate",
                "baseline", "baseline", "candidate",
            ],
            "paired_comparisons": 3,
            "repetitions_per_invocation": 5,
            "regression_threshold_percent": args.threshold_percent,
            "minimum_absolute_change_ms": args.minimum_absolute_ms,
        },
        "comparisons": comparisons,
        "overall": "regression" if regression else "pass",
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(f"\nComparison report: {args.output}")
    if regression:
        print("Confirmed performance regression candidate.")
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.SubprocessError, OSError) as error:
        print(f"Benchmark comparison failed: {error}", file=sys.stderr)
        raise SystemExit(2)
