"""SBFL-based fault localization ranking for RecBi on comp-bench.

Uses coverage from failing and passing tests to compute per-statement
suspiciousness scores, then aggregates to file-level rankings.

Suspiciousness formula (Ochiai-like, same as original RecBi)::

    score(stmt) = fail(stmt) / sqrt(fail(stmt) * (fail(stmt) + pass(stmt)))

where:
  - fail(stmt) = 1 if the failing test covers stmt, 0 otherwise
  - pass(stmt) = number of passing tests that cover stmt
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

from .utils import coverage_to_keyset, load_coverage_file


def rank_files(
    fail_cov_path: str,
    passcov_dir: str,
    output_path: str,
) -> list[tuple[str, float]]:
    """Rank source files by suspiciousness based on SBFL.

    Args:
        fail_cov_path: Path to the failing test coverage JSON.
        passcov_dir: Directory containing passing test coverage JSONs.
        output_path: Path to write the ranking results.

    Returns:
        Sorted list of (filepath, score) tuples, highest score first.
    """
    # Load failing coverage
    fail_cov = load_coverage_file(fail_cov_path)
    fail_keys = coverage_to_keyset(fail_cov)

    if not fail_keys:
        print("[rank] Warning: failing coverage is empty")
        return []

    # Count how many passing tests cover each failing statement
    pass_count: dict[tuple[str, int], int] = {key: 0 for key in fail_keys}

    # Load all passing coverages
    n_pass = 0
    passcov_path = Path(passcov_dir)
    if passcov_path.is_dir():
        for cov_file in sorted(passcov_path.glob("coverage_*.json")):
            try:
                pass_cov = load_coverage_file(cov_file)
            except (json.JSONDecodeError, OSError):
                continue
            pass_keys = coverage_to_keyset(pass_cov)
            for key in pass_keys:
                if key in pass_count:
                    pass_count[key] += 1
            n_pass += 1

    print(f"[rank] Failing statements: {len(fail_keys)}, "
          f"Passing tests: {n_pass}")

    # Compute per-statement suspiciousness (Ochiai-like)
    stmt_scores: dict[tuple[str, int], float] = {}
    for key in fail_keys:
        fail_stmt = 1  # Always 1 (covered by the single failing test)
        pass_stmt = pass_count[key]
        denominator = math.sqrt(fail_stmt * (fail_stmt + pass_stmt))
        score = fail_stmt / denominator if denominator > 0 else 0.0
        stmt_scores[key] = round(score, 15)

    # Aggregate to file level: average score of all statements in the file
    file_scores: dict[str, list[float]] = {}
    for (filepath, _line), score in stmt_scores.items():
        file_scores.setdefault(filepath, []).append(score)

    file_avg_scores: dict[str, float] = {}
    for filepath, scores in file_scores.items():
        file_avg_scores[filepath] = round(sum(scores) / len(scores), 15)

    # Sort by score descending
    ranked = sorted(file_avg_scores.items(), key=lambda x: -x[1])

    # Write results
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        for filepath, score in ranked:
            f.write(f"{filepath},{score:.15f}\n")

    return ranked


def aggregate_rankings(
    loop_dirs: list[str],
    output_path: str,
) -> list[tuple[str, float]]:
    """Aggregate rankings across multiple loops.

    For each file, sums scores from all loops and produces a final ranking.

    Args:
        loop_dirs: List of loop output directories, each containing ranking.csv.
        output_path: Path to write the aggregated ranking.

    Returns:
        Sorted list of (filepath, aggregated_score) tuples.
    """
    file_total_scores: dict[str, float] = {}

    for loop_dir in loop_dirs:
        ranking_file = os.path.join(loop_dir, "ranking.csv")
        if not os.path.exists(ranking_file):
            continue
        with open(ranking_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                parts = line.split(",")
                if len(parts) < 2:
                    continue
                filepath = parts[0]
                try:
                    score = float(parts[1])
                except ValueError:
                    continue
                file_total_scores[filepath] = round(file_total_scores.get(filepath, 0.0) + score, 15)

    ranked = sorted(file_total_scores.items(), key=lambda x: -x[1])

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        for filepath, score in ranked:
            f.write(f"{filepath},{score:.15f}\n")

    return ranked


def evaluate_ranking(
    ranked_files: list[tuple[str, float]],
    buggy_files: list[str],
) -> dict:
    """Evaluate a ranking against ground truth buggy files.

    Returns a dict with rank position of the first hit and Top-K flags.

    Tie-breaking: if multiple files share the same score, they all get
    the rank of the first file in that tie group (competition ranking).
    """
    ranked_paths = [fp for fp, _ in ranked_files]
    ranked_scores = [sc for _, sc in ranked_files]

    # Build competition ranks: tied scores share the minimum position
    competition_ranks: list[int] = []
    for i, score in enumerate(ranked_scores):
        if i == 0 or score != ranked_scores[i - 1]:
            current_rank = i + 1
        competition_ranks.append(current_rank)

    # Find the rank of the first buggy file
    first_rank = len(ranked_paths) + 1
    for buggy in buggy_files:
        for i, fp in enumerate(ranked_paths):
            # Allow partial path match (buggy_files may use different prefixes)
            if fp.endswith(buggy) or buggy.endswith(fp) or fp == buggy:
                first_rank = min(first_rank, competition_ranks[i])
                break

    return {
        "first_rank": first_rank,
        "top_1": first_rank <= 1,
        "top_3": first_rank <= 3,
        "top_5": first_rank <= 5,
        "top_10": first_rank <= 10,
        "top_20": first_rank <= 20,
        "total_ranked_files": len(ranked_paths),
    }
