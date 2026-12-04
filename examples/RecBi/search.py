"""A2C-guided mutation search for generating passing test witnesses.

This is the core loop of RecBi, adapted for the comp-bench framework.
For each bug instance it:
  1. Collects failing coverage (original test on buggy compiler)
  2. Initializes positions and available actions via mutation tools
  3. Iteratively generates mutant test programs using A2C-guided mutation
  4. Checks each mutant against the buggy compiler (pass/fail)
  5. For passing mutants, collects coverage and computes RL reward
  6. Updates the A2C network to favor productive mutation classes
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import torch

from .log import SearchLog
from .mutator import ExternalMutator, load_actions
from .net import N_S, Net, v_wrap
from .utils import (
    compute_diversity,
    compute_reward,
    compute_similarity,
    coverage_to_keyset,
    find_class_no,
    load_coverage_file,
)

# Path to comp-bench CLI
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _comp_bench_cmd(*args: str) -> list[str]:
    """Build a comp-bench CLI command."""
    return [
        sys.executable, "-m", "framework.core.cli", *args,
    ]


def _run_comp_bench(
    *args: str,
    capture: bool = False,
    timeout: int | None = 600,
) -> subprocess.CompletedProcess:
    """Run a comp-bench CLI command."""
    cmd = _comp_bench_cmd(*args)
    return subprocess.run(
        cmd,
        capture_output=capture,
        text=True,
        timeout=timeout,
        cwd=str(_PROJECT_ROOT),
    )


def _extract_test_file(
    container_name: str,
    repo_mount: str,
    test_case: str,
    output_path: str,
) -> bool:
    """Copy the test source file from the container to the host."""
    src = f"{container_name}:{repo_mount}/{test_case}"
    result = subprocess.run(
        ["docker", "cp", src, output_path],
        capture_output=True, text=True,
    )
    return result.returncode == 0


def _files_differ(file_a: str, file_b: str) -> bool:
    """Check if two files have different content."""
    try:
        with open(file_a, encoding="utf-8", errors="replace") as fa:
            content_a = fa.read()
        with open(file_b, encoding="utf-8", errors="replace") as fb:
            content_b = fb.read()
        return content_a != content_b
    except OSError:
        return True


def _diff_with_existing(mainvar_path: str, pass_dir: str, fail_dir: str) -> bool:
    """Check if the mutant differs from all existing pass/fail tests.

    Returns True if the mutant is different from all existing tests.
    """
    for check_dir in [pass_dir, fail_dir]:
        if not os.path.isdir(check_dir):
            continue
        for fname in os.listdir(check_dir):
            if not fname.endswith(".c"):
                continue
            existing = os.path.join(check_dir, fname)
            if not _files_differ(mainvar_path, existing):
                return False
    return True


def run_search(
    instance_id: str,
    project: str,
    work_dir: str,
    test_case: str,
    container_name: str,
    repo_mount: str,
    actions: list[str],
    mutator: ExternalMutator,
    output_dir: str,
    loop_id: int = 1,
    *,
    alpha: float = 0.8,
    beta: float = 0.01,
    gamma: float = 0.9,
    miu: int = 5,
    max_passing: int = 500,
    timeout: int = 3600,
) -> dict:
    """Run one loop of A2C-guided mutation search.

    Args:
        instance_id: Bug instance identifier.
        project: Project name (gcc or llvm).
        work_dir: comp-bench work directory for this instance.
        test_case: Repo-relative path to the test file.
        container_name: Docker container name.
        repo_mount: Repo mount path inside container.
        actions: List of mutation action strings.
        mutator: ExternalMutator instance.
        output_dir: Directory to save results for this loop.
        loop_id: Loop iteration number.
        alpha..timeout: Hyperparameters.

    Returns:
        Dict with search statistics.
    """
    os.makedirs(output_dir, exist_ok=True)
    pass_dir = os.path.join(output_dir, "passtest")
    passcov_dir = os.path.join(output_dir, "passcov")
    fail_dir = os.path.join(output_dir, "stillfailtest")
    os.makedirs(pass_dir, exist_ok=True)
    os.makedirs(passcov_dir, exist_ok=True)
    os.makedirs(fail_dir, exist_ok=True)

    # ── Step 1: Collect failing coverage ─────────────────────────────────────
    fail_cov_path = os.path.join(output_dir, "fail_coverage.json")
    if not os.path.exists(fail_cov_path):
        print(f"[search] Collecting failing coverage for {instance_id} ...")
        try:
            result = _run_comp_bench(
                "get-test-coverage", "-w", work_dir,
                "--test", test_case, "--output", fail_cov_path,
            )
            if result.returncode != 0:
                print(f"[search] Warning: get-test-coverage failed (rc={result.returncode})")
        except subprocess.TimeoutExpired:
            print("[search] Warning: get-test-coverage timed out")

    if not os.path.exists(fail_cov_path):
        print("[search] ERROR: Failed to collect failing coverage. Aborting.")
        return {"passing_count": 0, "error": "no_fail_coverage"}

    fail_cov = load_coverage_file(fail_cov_path)
    fail_keys = coverage_to_keyset(fail_cov)
    print(f"[search] Failing coverage: {sum(len(v) for v in fail_cov.values())} lines "
          f"across {len(fail_cov)} files")

    # ── Step 2: Extract seed test file and setup mutator workdir ────────────
    seed_file = os.path.join(output_dir, "seed.c")
    if not _extract_test_file(container_name, repo_mount, test_case, seed_file):
        print(f"[search] ERROR: Cannot extract test file {test_case}")
        return {"passing_count": 0, "error": "no_seed_file"}

    # Setup mutator working directory
    mutator.setup_workdir(output_dir)
    # Copy seed to main.c in work dir (mutation tools operate on ./main.c)
    main_c = os.path.join(output_dir, "main.c")
    shutil.copy2(seed_file, main_c)

    # ── Step 3: Initialize positions and available actions ──────────────────
    print("[search] Initializing mutable positions ...")
    pos_list = mutator.init_positions(main_c)
    print(f"[search] Found {len(pos_list)} mutable positions")

    if not pos_list:
        print("[search] ERROR: No mutable positions found. Aborting.")
        return {"passing_count": 0, "error": "no_positions"}

    print("[search] Discovering available actions ...")
    mutator_avail, pos_avail = mutator.init_available_actions(actions)

    available_classes = mutator.get_available_classes()
    total_avail_actions = sum(len(s) for s in mutator_avail)
    print(f"[search] Available: {len(available_classes)} classes, "
          f"{total_avail_actions} actions")

    # ── Initialize search log ───────────────────────────────────────────────
    log_path = os.path.join(output_dir, "recordfile.txt")
    log = SearchLog(log_path, pos_list, actions)
    log.record_line(f"=== RecBi Search Loop {loop_id} ===")
    log.record_line(f"instance: {instance_id}")
    log.record_line(f"positions: {len(pos_list)}")
    log.record_line(f"available classes: {len(available_classes)}")
    log.record_line(f"available actions: {total_avail_actions}")
    log.record_line(f"max_passing={max_passing}, timeout={timeout}s")
    log.record_line(f"alpha={alpha}, beta={beta}, gamma={gamma}, miu={miu}")
    log.record_line("")

    if not available_classes:
        print("[search] ERROR: No available mutation actions. Aborting.")
        return {"passing_count": 0, "error": "no_available_actions"}

    # ── Step 4: Initialize A2C network ───────────────────────────────────────
    net = Net()
    optimizer = torch.optim.Adam(net.parameters(), lr=beta)

    state = np.zeros(N_S, dtype=np.float32)
    passing_count = 0
    all_test_count = 0
    prev_score = 0.0
    start_time = time.time()

    # Buffers for A2C batch updates
    buf_states: list[np.ndarray] = []
    buf_actions: list[int] = []
    buf_rewards: list[float] = []
    step_count = 0

    # Track existing passing tests and their coverages
    existing_cov_sets: dict[str, set] = {}   # testname → coverage ∩ failset
    union_cov_fail: dict[str, set] = {}      # testname → coverage ∪ failset
    pass_cov: dict[str, set] = {}            # testname → full coverage
    avg_similarity = 0.0
    avg_diversity = 0.0

    # Historical scores per mutation class
    history_scores = [[0, 0.0] for _ in range(N_S)]  # [count, avg_reward]

    print(f"[search] Starting A2C search (loop {loop_id}, "
          f"max_passing={max_passing}, timeout={timeout}s)")

    # ── Step 5: Main search loop ─────────────────────────────────────────────
    while passing_count < max_passing:
        elapsed = time.time() - start_time
        if elapsed >= timeout:
            print(f"[search] Timeout reached ({elapsed:.0f}s)")
            break

        # 5a. Select mutation class via A2C
        class_no = net.choose_action(v_wrap(state[None, :]), available_classes)

        # 5b. Select random action within the class
        avail_actions = mutator.get_available_actions_for_class(class_no)
        if not avail_actions:
            continue
        action_no = random.choice(avail_actions)

        action_str = actions[action_no]
        tool_name = action_str.split(";")[0]

        # Log the mutation attempt
        log.record_new_mut(action_str)
        log.record_stat_before_mut(
            mutator.pos_ind_available, action_no, mutator.mutator_available_in_class,
        )

        # 5c. Apply mutation (two-phase: position already selected internally)
        success = mutator.mutate(action_no, actions)

        if not success:
            # Mutation didn't produce a change
            log.record_false("mutation_failed", time.time() - start_time)
            continue

        mainvar_path = os.path.join(output_dir, "mainvar.c")

        # 5d. Check if mutant differs from existing pass/fail tests
        if not _diff_with_existing(mainvar_path, pass_dir, fail_dir):
            log.record_false("duplicate_mutant", time.time() - start_time)
            continue

        # 5e. Test the mutant via comp-bench
        log.record_line(f"Testing mutant ...")
        test_begin = time.time()
        try:
            test_result = _run_comp_bench(
                "test", "-w", work_dir,
                "--mutant-file", mainvar_path,
                "--test", test_case,
                "--timeout", "60",
                capture=True,
                timeout=120,
            )
            passed = (test_result.returncode == 0)
        except subprocess.TimeoutExpired:
            log.record_false("test_timeout", time.time() - start_time)
            continue
        log.record_time("Test", time.time() - test_begin)
        log.record_line(f"Get: {'pass' if passed else 'fail'}")

        if not passed:
            # Test still fails — discard (like original RecBi)
            log.record_false("still_fail", time.time() - start_time)
            continue

        # 5f. Mutant passes — collect coverage
        all_test_count += 1
        pos = mutator.pos_list[random.choice(list(mutator.pos_ind_available[action_no]))] if mutator.pos_ind_available[action_no] else "unk"
        testname = f"{tool_name}_{action_no}_{pos}_{all_test_count}"

        mutant_cov_path = os.path.join(passcov_dir, f"coverage_{testname}.json")
        begin_cov_time = time.time()
        try:
            _run_comp_bench(
                "get-test-coverage", "-w", work_dir,
                "--mutant-file", mainvar_path,
                "--test", test_case,
                "--output", mutant_cov_path,
                capture=True,
                timeout=600,
            )
        except subprocess.TimeoutExpired:
            log.record_false("coverage_timeout", time.time() - start_time)
            continue
        log.record_time("Collect cov Gap", time.time() - begin_cov_time)

        if not os.path.exists(mutant_cov_path):
            log.record_false("no_coverage", time.time() - start_time)
            continue

        mutant_cov = load_coverage_file(mutant_cov_path)
        mutant_keyset = coverage_to_keyset(mutant_cov)

        # 5g. Check for duplicate coverage
        this_intersect = mutant_keyset & fail_keys
        this_union = mutant_keyset | fail_keys

        is_dup_cov = False
        for existing_name, existing_set in existing_cov_sets.items():
            joint = existing_set | this_intersect
            if joint and len(existing_set & this_intersect) / len(joint) == 1.0:
                is_dup_cov = True
                break

        if is_dup_cov:
            os.remove(mutant_cov_path)
            log.record_false("duplicate_coverage", time.time() - start_time)
            continue

        # 5h. Save passing test
        passing_count += 1
        pass_file = os.path.join(pass_dir, f"{testname}.c")
        shutil.copy2(mainvar_path, pass_file)

        existing_cov_sets[testname] = this_intersect
        union_cov_fail[testname] = this_union
        pass_cov[testname] = mutant_keyset

        # 5i. Compute reward (matching original RecBi formula)
        does_generate = True

        # A2C state/action recording
        buf_states.append(state.copy())
        state[class_no] += 1
        buf_actions.append(class_no)

        # Similarity & diversity (original RecBi style)
        similarity = len(this_intersect) / len(this_union) if this_union else 0.0
        avg_similarity = (
            (similarity + avg_similarity * (passing_count - 1)) / passing_count
        )

        if passing_count == 1:
            avg_diversity = 0.0
        else:
            temp_val = 0.0
            for key in pass_cov:
                if key == testname:
                    continue
                joint = pass_cov[key] | mutant_keyset
                if joint:
                    temp_val += len(pass_cov[key] & mutant_keyset) / len(joint)
            n = passing_count
            denom_prev = (1 + n - 2) * (n - 2) / 2 if n > 2 else 0
            denom_curr = (1 + n - 1) * (n - 1) / 2
            avg_diversity = (
                (avg_diversity * denom_prev + temp_val) / denom_curr
                if denom_curr > 0 else 0.0
            )

        instant_score = passing_count * (
            alpha * avg_diversity + (1 - alpha) * avg_similarity
        )
        instant_reward = instant_score - prev_score

        # If negative reward, discard the test
        if instant_reward < 0:
            log.record_false(
                f"negative_reward ({instant_reward:.4f})",
                time.time() - start_time,
            )
            os.remove(pass_file)
            os.remove(mutant_cov_path)
            passing_count -= 1
            del existing_cov_sets[testname]
            del union_cov_fail[testname]
            del pass_cov[testname]
            # Don't update prev_score
            buf_states.pop()
            state[class_no] -= 1
            continue

        log.record_true(instant_reward, time.time() - start_time)
        prev_score = instant_score

        # Update historical scores
        history_scores[class_no][1] = (
            (instant_reward + history_scores[class_no][1] * history_scores[class_no][0])
            / (history_scores[class_no][0] + 1)
        )
        history_scores[class_no][0] += 1
        buf_rewards.append(history_scores[class_no][1])

        # 5j. Update A2C network
        step_count += 1
        if step_count >= miu:
            _update_network(net, optimizer, buf_states, buf_actions, buf_rewards, gamma, state)
            buf_states.clear()
            buf_actions.clear()
            buf_rewards.clear()
            step_count = 0

        elapsed = time.time() - start_time
        if passing_count % 10 == 0 or passing_count <= 5:
            print(f"[search] pass={passing_count}, iter={all_test_count}, "
                  f"sim={avg_similarity:.3f}, div={avg_diversity:.3f}, "
                  f"reward={instant_reward:.3f}, time={elapsed:.0f}s")

    # ── Step 6: Save results ─────────────────────────────────────────────────
    elapsed = time.time() - start_time
    log.record_line("")
    log.record_line(f"=== Search complete ===")
    log.record_line(f"passing: {passing_count}, iterations: {all_test_count}, "
                    f"time: {elapsed:.0f}s")
    log.close()
    stats = {
        "instance_id": instance_id,
        "loop_id": loop_id,
        "passing_count": passing_count,
        "total_iterations": all_test_count,
        "elapsed_seconds": elapsed,
        "history_scores": {
            str(i): {"count": hs[0], "avg_reward": hs[1]}
            for i, hs in enumerate(history_scores)
        },
    }
    stats_path = os.path.join(output_dir, "search_stats.json")
    with open(stats_path, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2)

    print(f"[search] Done: {passing_count} passing tests in {all_test_count} iterations "
          f"({elapsed:.0f}s)")
    return stats


def _update_network(
    net: Net,
    optimizer: torch.optim.Optimizer,
    buf_states: list[np.ndarray],
    buf_actions: list[int],
    buf_rewards: list[float],
    gamma: float,
    current_state: np.ndarray,
) -> None:
    """Update the A2C network from the accumulated buffer."""
    if not buf_states:
        return

    # Bootstrap value from current state
    with torch.no_grad():
        _, v_last = net(v_wrap(current_state[None, :]))
    v_s = v_last.data.numpy()[0, 0]

    # Compute discounted returns (backward)
    buffer_v_target = []
    for r in reversed(buf_rewards):
        v_s = r + gamma * v_s
        buffer_v_target.append(v_s)
    buffer_v_target.reverse()

    # Compute loss and backprop
    loss = net.loss_func(
        v_wrap(np.vstack(buf_states)),
        torch.LongTensor(buf_actions),
        torch.FloatTensor(buffer_v_target),
    )
    optimizer.zero_grad()
    loss.backward()
    optimizer.step()
