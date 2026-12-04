#!/usr/bin/env python3
"""RecBi on comp-bench — main entry point.

Orchestrates the full RecBi pipeline:
  1. Setup:   checkout instance, compile (standard + coverage)
  2. Search:  run A2C-guided mutation search for N loops
  3. Rank:    SBFL fault localization from collected coverage
  4. Report:  output ranked file list and evaluation metrics

Usage::

    # Basic usage (requires prior comp-bench init)
    python -m examples.RecBi.run \\
        --project gcc \\
        --instance-id gcc-121398 \\
        --work-dir /tmp/work \\
        --output-dir /tmp/recbi_output

    # With config file
    python -m examples.RecBi.run --config examples/RecBi/config.ini \\
        --instance-id gcc-121398
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import subprocess
import sys
from pathlib import Path

# Project root for comp-bench CLI
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Default paths for mutation tools
_EXAMPLES_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_MUTATOR_DIR = str(_EXAMPLES_DIR / "mutator" / "exefile")
# Action definitions are per-technique, not shared
_DEFAULT_ACTION_FILE = str(
    Path(__file__).resolve().parent / "ini_actions.txt"
)


def _comp_bench_cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", "framework.core.cli", *args]


def _run_comp_bench(*args: str, timeout: int = 3600) -> int:
    """Run a comp-bench CLI command, return exit code."""
    cmd = _comp_bench_cmd(*args)
    result = subprocess.run(cmd, timeout=timeout, cwd=str(_PROJECT_ROOT))
    return result.returncode


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="RecBi fault localization on comp-bench",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--config", help="Path to config.ini")
    p.add_argument("--test-id", help="Stable ID of the ordinary seed test")
    p.add_argument("-p", "--project", default="gcc", help="Project: gcc or llvm")
    p.add_argument("-i", "--instance-id", required=True, help="Bug instance ID")
    p.add_argument("-w", "--work-dir", help="comp-bench work directory")
    p.add_argument("-o", "--output-dir", help="Output directory for RecBi results")
    p.add_argument(
        "--mutator-dir",
        default=_DEFAULT_MUTATOR_DIR,
        help="Path to mutation tool binaries (exefile directory)",
    )
    p.add_argument(
        "--action-file",
        default=_DEFAULT_ACTION_FILE,
        help="Path to mutation action definitions (ini_actions.txt)",
    )
    p.add_argument("--loops", type=int, default=3, help="Number of search loops")
    p.add_argument("--start-loop", type=int, default=1, help="Starting loop number (to resume from a specific loop)")
    p.add_argument("--max-passing", type=int, default=500, help="Max passing tests per loop")
    p.add_argument("--timeout", type=int, default=3600, help="Timeout per loop in seconds")
    p.add_argument("--alpha", type=float, default=0.8, help="Diversity vs similarity weight")
    p.add_argument("--beta", type=float, default=0.01, help="Learning rate")
    p.add_argument("--gamma", type=float, default=0.9, help="Discount factor")
    p.add_argument("--miu", type=int, default=5, help="A2C batch size")
    p.add_argument(
        "--skip-setup", action="store_true",
        help="Skip checkout/compile (assume already done)",
    )
    return p.parse_args(argv)


def load_config(args: argparse.Namespace) -> argparse.Namespace:
    """Overlay config.ini values onto argparse defaults."""
    if not args.config:
        return args

    cp = configparser.ConfigParser(inline_comment_prefixes=("#",))
    cp.read(args.config)

    if cp.has_section("params"):
        for key in ("alpha", "beta", "gamma"):
            if not getattr(args, key, None):
                val = cp.get("params", key, fallback=None)
                if val:
                    setattr(args, key, float(val))
        for key in ("miu", "loops", "max_passing", "timeout"):
            if not getattr(args, key, None):
                val = cp.get("params", key, fallback=None)
                if val:
                    setattr(args, key, int(val))

    if cp.has_section("paths"):
        for key in ("mutator_dir", "action_file", "work_dir", "output_dir"):
            if not getattr(args, key.replace("-", "_"), None):
                val = cp.get("paths", key, fallback=None)
                if val:
                    setattr(args, key.replace("-", "_"), val)

    if cp.has_section("project"):
        if not args.project or args.project == "gcc":
            args.project = cp.get("project", "name", fallback=args.project)

    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    args = load_config(args)

    instance_id = args.instance_id
    project = args.project

    # Resolve directories
    work_dir = args.work_dir or "/tmp/comp-bench-work"
    output_dir = args.output_dir or f"/tmp/recbi-output/{instance_id}"
    instance_work_dir = os.path.join(work_dir, instance_id)

    os.makedirs(output_dir, exist_ok=True)

    print(f"{'='*60}")
    print(f"RecBi on comp-bench")
    print(f"  Instance   : {instance_id}")
    print(f"  Project    : {project}")
    print(f"  Work dir   : {instance_work_dir}")
    print(f"  Output     : {output_dir}")
    print(f"  Loops      : {args.loops}")
    print(f"  Mutator    : {args.mutator_dir}")
    print(f"  Actions    : {args.action_file}")
    print(f"{'='*60}")

    # ── Step 1: Setup ────────────────────────────────────────────────────────
    if not args.skip_setup:
        print("\n[1/4] Setting up instance ...")

        # Checkout
        print("[setup] Checking out instance ...")
        rc = _run_comp_bench("checkout", "-p", project, "-i", instance_id, "-w", work_dir)
        if rc != 0:
            print(f"[setup] ERROR: checkout failed (rc={rc})")
            sys.exit(1)

        # Compile (standard build)
        print("[setup] Compiling (standard build) ...")
        rc = _run_comp_bench("compile", "-w", instance_work_dir)
        if rc != 0:
            print(f"[setup] ERROR: compile failed (rc={rc})")
            sys.exit(1)

        # Compile (coverage build)
        print("[setup] Compiling (coverage build) ...")
        rc = _run_comp_bench("compile", "-w", instance_work_dir, "--coverage")
        if rc != 0:
            print(f"[setup] ERROR: coverage compile failed (rc={rc})")
            sys.exit(1)
    else:
        print("\n[1/4] Skipping setup (--skip-setup)")

    # ── Load instance metadata ───────────────────────────────────────────────
    info_path = os.path.join(instance_work_dir, "instance_info.json")
    if not os.path.exists(info_path):
        print(f"ERROR: Instance metadata not found: {info_path}")
        sys.exit(1)

    with open(info_path, encoding="utf-8") as f:
        meta = json.load(f)

    container_name = meta["container_name"]
    test_cases = meta.get("test_cases", [])
    if not test_cases:
        print("ERROR: No test cases found in instance metadata")
        sys.exit(1)

    if args.test_id:
        chosen = next((e for e in meta["tests"] if e["test_id"] == args.test_id
                       and e["kind"] == "ordinary"), None)
        if chosen is None:
            raise SystemExit("Choose an ordinary C/C++ test from this instance.")
        test_case = chosen["path"]
    elif len(test_cases) == 1:
        test_case = test_cases[0]
    else:
        raise SystemExit("Select one ordinary C/C++ seed with --test-id.")
    repo_mount_map = {"gcc": "/home/gcc", "llvm": "/home/llvm-project",
                       "old-gcc": "/home/gcc", "old-llvm": "/home/llvm-project"}
    repo_mount = repo_mount_map.get(project, "/home/gcc")

    # ── Load actions from file ───────────────────────────────────────────────
    from .mutator import load_actions

    if not os.path.exists(args.action_file):
        print(f"ERROR: Action file not found: {args.action_file}")
        sys.exit(1)

    actions = load_actions(args.action_file)
    print(f"[setup] Loaded {len(actions)} actions from {args.action_file}")

    # ── Create mutator ───────────────────────────────────────────────────────
    from .mutator import create_mutator
    mutator = create_mutator(args.mutator_dir)

    # ── Step 2: Search ───────────────────────────────────────────────────────
    print(f"\n[2/4] Running A2C search ({args.loops} loops) ...")
    from .search import run_search

    loop_dirs: list[str] = []
    # Include all loop dirs (1..loops) for aggregation, but only run from start_loop
    all_loop_dirs: list[str] = []
    start_loop = args.start_loop
    for lid in range(1, args.loops + 1):
        all_loop_dirs.append(os.path.join(output_dir, f"loop_{lid}"))
    for loop_id in range(start_loop, args.loops + 1):
        loop_dir = os.path.join(output_dir, f"loop_{loop_id}")
        loop_dirs.append(loop_dir)

        print(f"\n--- Loop {loop_id}/{args.loops} ---")
        run_search(
            instance_id=instance_id,
            project=project,
            work_dir=instance_work_dir,
            test_case=test_case,
            container_name=container_name,
            repo_mount=repo_mount,
            actions=actions,
            mutator=mutator,
            output_dir=loop_dir,
            loop_id=loop_id,
            alpha=args.alpha,
            beta=args.beta,
            gamma=args.gamma,
            miu=args.miu,
            max_passing=args.max_passing,
            timeout=args.timeout,
        )

    # ── Step 3: Rank ─────────────────────────────────────────────────────────
    print(f"\n[3/4] Ranking files ...")
    from .rank import aggregate_rankings, evaluate_ranking, rank_files

    # Rank within each loop (all loops, including previously completed ones)
    for loop_dir in all_loop_dirs:
        fail_cov_path = os.path.join(loop_dir, "fail_coverage.json")
        passcov_dir = os.path.join(loop_dir, "passcov")
        ranking_path = os.path.join(loop_dir, "ranking.csv")

        if os.path.exists(fail_cov_path):
            ranked = rank_files(fail_cov_path, passcov_dir, ranking_path)
            print(f"  {loop_dir}: {len(ranked)} files ranked")
        else:
            print(f"  {loop_dir}: no failing coverage, skipping")

    # Aggregate across loops
    final_ranking_path = os.path.join(output_dir, "final_ranking.csv")
    final_ranked = aggregate_rankings(all_loop_dirs, final_ranking_path)
    print(f"  Final ranking: {len(final_ranked)} files")

    # ── Step 4: Evaluate ─────────────────────────────────────────────────────
    print(f"\n[4/4] Results")

    # Try to get buggy_files from the dataset for evaluation
    try:
        sys.path.insert(0, str(_PROJECT_ROOT))
        from framework.core.dataset import find_instance
        instance_data = find_instance(project, instance_id)
        buggy_files = instance_data.get("buggy_files", [])
    except Exception:
        buggy_files = []

    if buggy_files and final_ranked:
        eval_result = evaluate_ranking(final_ranked, buggy_files)
        print(f"  Buggy files  : {buggy_files}")
        print(f"  First rank   : {eval_result['first_rank']}")
        print(f"  Top-1: {eval_result['top_1']}, Top-3: {eval_result['top_3']}, "
              f"Top-5: {eval_result['top_5']}, Top-10: {eval_result['top_10']}")

        # Save evaluation
        eval_path = os.path.join(output_dir, "evaluation.json")
        with open(eval_path, "w", encoding="utf-8") as f:
            json.dump(eval_result, f, indent=2)
    else:
        print("  (No buggy_files ground truth available for evaluation)")

    # Print top 10 suspicious files
    print(f"\n  Top-10 suspicious files:")
    for i, (filepath, score) in enumerate(final_ranked[:10], 1):
        marker = " <<<" if any(
            filepath.endswith(bf) or bf.endswith(filepath)
            for bf in buggy_files
        ) else ""
        print(f"    {i:3d}. {filepath}  ({score:.4f}){marker}")

    print(f"\n  Results saved to: {output_dir}")
    print(f"  Final ranking  : {final_ranking_path}")


if __name__ == "__main__":
    main()
