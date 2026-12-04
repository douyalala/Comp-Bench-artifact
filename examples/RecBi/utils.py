"""Utility functions for RecBi on comp-bench.

Provides coverage processing, Jaccard similarity/diversity computation,
action class mapping, and evaluation metrics.
"""

from __future__ import annotations

import json
import math
from pathlib import Path


# ── Coverage helpers ─────────────────────────────────────────────────────────


def flatten_coverage(cov_json: dict) -> dict[str, set[int]]:
    """Convert comp-bench coverage JSON to {filepath: set(line_numbers)}.

    comp-bench format::

        {"coverage": {"gcc/cp/foo.cc": {"func": [1,2,3], "": [4,5]}}}

    Returns::

        {"gcc/cp/foo.cc": {1, 2, 3, 4, 5}}
    """
    result: dict[str, set[int]] = {}
    for filepath, funcs in cov_json.get("coverage", {}).items():
        lines: set[int] = set()
        for line_list in funcs.values():
            lines.update(line_list)
        if lines:
            result[filepath] = lines
    return result


def load_coverage_file(path: str | Path) -> dict[str, set[int]]:
    """Load and flatten a comp-bench coverage.json file."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return flatten_coverage(data)


def coverage_to_keyset(cov: dict[str, set[int]]) -> set[tuple[str, int]]:
    """Convert {file: set(lines)} to a set of (file, line) tuples."""
    keys: set[tuple[str, int]] = set()
    for filepath, lines in cov.items():
        for line in lines:
            keys.add((filepath, line))
    return keys


# ── Similarity & Diversity (Jaccard-based) ───────────────────────────────────


def jaccard_similarity(set_a: set, set_b: set) -> float:
    """Jaccard similarity: |A ∩ B| / |A ∪ B|."""
    if not set_a and not set_b:
        return 0.0
    intersection = len(set_a & set_b)
    union = len(set_a | set_b)
    return intersection / union if union > 0 else 0.0


def compute_similarity(
    pass_cov: dict[str, set[int]],
    fail_cov: dict[str, set[int]],
) -> float:
    """Jaccard similarity between a passing test's coverage and failing coverage.

    Higher similarity means the passing test exercises code paths closer to
    the buggy code, which is more useful for fault localization.
    """
    pass_keys = coverage_to_keyset(pass_cov)
    fail_keys = coverage_to_keyset(fail_cov)
    return jaccard_similarity(pass_keys, fail_keys)


def compute_diversity(
    new_cov: dict[str, set[int]],
    existing_covs: list[dict[str, set[int]]],
) -> float:
    """Average Jaccard distance between new coverage and all existing coverages.

    Higher diversity means the new test covers different code paths from
    existing passing tests, increasing information gain.
    """
    if not existing_covs:
        return 1.0
    new_keys = coverage_to_keyset(new_cov)
    total_distance = 0.0
    for cov in existing_covs:
        existing_keys = coverage_to_keyset(cov)
        similarity = jaccard_similarity(new_keys, existing_keys)
        total_distance += 1.0 - similarity
    return total_distance / len(existing_covs)


def compute_reward(
    passing_count: int,
    similarity: float,
    diversity: float,
    alpha: float,
    prev_score: float,
) -> tuple[float, float]:
    """Compute instant reward for the A2C agent.

    Returns (reward, new_score).

    reward = instantScore - prev_score
    instantScore = sqrt(passing_count) * (alpha * diversity + (1-alpha) * similarity)
    """
    instant_score = math.sqrt(passing_count) * (
        alpha * diversity + (1 - alpha) * similarity
    )
    reward = instant_score - prev_score
    return reward, instant_score


# ── Action class mapping ─────────────────────────────────────────────────────

# Maps 11 mutation classes (0-10) to ranges in the action list.
# Class 0: actions 0-2   (3 actions:  addQualifier)
# Class 1: actions 3-6   (4 actions:  addRepModifier)
# Class 2: actions 7-13  (7 actions:  remModifierQualifier)
# Class 3: actions 14-101 (88 actions: repBinaryOp)
# Class 4: actions 102-105 (4 actions: repIntConstant)
# Class 5: actions 106-130 (25 actions: repRemUnaryOp)
# Class 6: action 131     (1 action:  repVarSameScope)
# Class 7: action 132     (1 action:  addIf)
# Class 8: action 133     (1 action:  addWhile)
# Class 9: action 134     (1 action:  addGoto)
# Class 10: action 135    (1 action:  addFunction)

_CLASS_RANGES = [
    (0, 2),     # class 0
    (3, 6),     # class 1
    (7, 13),    # class 2
    (14, 101),  # class 3
    (102, 105), # class 4
    (106, 130), # class 5
    (131, 131), # class 6
    (132, 132), # class 7
    (133, 133), # class 8
    (134, 134), # class 9
    (135, 135), # class 10
]


def map_class_to_action(class_no: int) -> int:
    """Map a mutation class index to a random action index within that class.

    Mirrors ``calActionNo()`` from the original RecBi.
    """
    import random
    lo, hi = _CLASS_RANGES[class_no]
    return random.randint(lo, hi)


def find_class_no(action_no: int) -> int:
    """Find which mutation class an action index belongs to.

    Inverse of ``map_class_to_action``.
    """
    for class_no, (lo, hi) in enumerate(_CLASS_RANGES):
        if lo <= action_no <= hi:
            return class_no
    return -1


# ── Evaluation metrics ───────────────────────────────────────────────────────


def compute_metrics(
    results: list[tuple[str, int]],
) -> dict[str, float]:
    """Compute Top-K hit rates and MFR/MAR from ranking results.

    Args:
        results: List of (instance_id, rank) where rank is the position
                 of the first buggy file in the ranked list (1-based).

    Returns:
        Dict with Top-1, Top-3, Top-5, Top-10, MRR, MFR keys.
    """
    if not results:
        return {}
    n = len(results)
    ranks = [r for _, r in results]

    top_k = {}
    for k in (1, 3, 5, 10):
        hits = sum(1 for r in ranks if r <= k)
        top_k[f"Top-{k}"] = hits / n

    mfr = sum(ranks) / n  # Mean First Rank
    mrr = sum(1.0 / r for r in ranks) / n  # Mean Reciprocal Rank

    return {**top_k, "MFR": mfr, "MRR": mrr}
