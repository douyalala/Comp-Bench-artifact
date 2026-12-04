"""Implementation of the ``comp-bench test`` command."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

from .config import (
    COVERAGE_BUILD_DIR,
    DIFF_TEST_SCRIPT,
    DIFF_TEST_SCRIPT_CONTAINER,
    INSTANCE_INFO_FILE,
    REF_BUILD_DIR,
    REF_COV_BUILD_DIR,
    REPO_MOUNT,
    STANDARD_BUILD_DIR,
    TEST_SCRIPT_CONTAINER,
    TEST_SCRIPTS,
    WRAPPER_SCRIPTS,
    WRAPPER_SCRIPT_CONTAINER,
)
from .docker_utils import container_running, docker_exec


def _load_metadata(work_dir: str) -> dict:
    """Load instance metadata written by the checkout step."""
    info_path = Path(work_dir) / INSTANCE_INFO_FILE
    if not info_path.exists():
        raise SystemExit(
            f"Metadata file not found: {info_path}\n"
            "Did you run 'comp-bench checkout' first?"
        )
    return json.loads(info_path.read_text(encoding="utf-8"))


def run_test(
    work_dir: str,
    test_cases_arg: str | None = None,
    coverage: bool = False,
    mutant_file: str | None = None,
    optimization_options: str | None = None,
    timeout: int | None = None,
    diff_test: bool = False,
) -> None:
    """Run tests inside the Docker container via the parameterised test script.

    Test cases
        If ``--test`` is omitted (or the keyword ``recurrence`` is given), the
        bug-triggering test cases stored in ``instance_info.json`` are used.
        These are populated by ``comp-bench checkout`` from the dataset's
        ``test_script`` field (GCC) or ``test_patch`` (LLVM).

        To run specific tests, pass comma-separated repo-relative paths::

            comp-bench test -w <dir> --test gcc/testsuite/gcc.dg/pr121398.c

    Build directory
        Without ``--coverage``: standard build at ``/home/build``.
        With ``--coverage``: coverage-instrumented build at ``/home/build-cov``.
        A prior ``comp-bench compile --coverage`` run is required for the latter.

    Mutant file (GCC only)
        When ``--mutant-file`` is given, the content of the host-side file
        replaces each test source file inside the container before running the
        test; the original is restored after each test case.  Typically used
        with a single ``--test`` case.

    Optimization options (GCC only)
        When ``--mutant-option`` is given, the options (e.g. ``-O2``) are
        injected into every gcc invocation during ``make check`` via the
        optimization wrapper (``environments/gcc/optimize_wrapper_gcc.sh``).

    The script ``environments/<project>/test.sh`` is copied into the container
    and invoked with ``--repo-dir``, ``--build-dir``, and ``--test-cases``.
    """
    meta = _load_metadata(work_dir)
    cname = meta["container_name"]
    project = meta["project"]
    instance_id = meta["instance_id"]
    mount_target = REPO_MOUNT[project]

    print(f"Testing instance '{instance_id}' in container '{cname}' ...")

    if not container_running(cname):
        raise SystemExit(
            f"Container '{cname}' is not running.\n"
            "Re-run 'comp-bench checkout' to start it."
        )

    # ── Determine build directory ─────────────────────────────────────────────
    if coverage:
        build_dir = meta.get("coverage_build_dir") or COVERAGE_BUILD_DIR
        check = docker_exec(cname, f"test -d {build_dir}", check=False)
        if check.returncode != 0:
            raise SystemExit(
                f"Coverage build directory '{build_dir}' not found in container '{cname}'.\n"
                "Run 'comp-bench compile --coverage' first."
            )
    else:
        build_dir = STANDARD_BUILD_DIR
        # Fall back to coverage build when standard build has no compiler
        clang_check = docker_exec(
            cname, f"test -x {STANDARD_BUILD_DIR}/bin/clang", check=False,
        )
        if clang_check.returncode != 0:
            cov_dir = meta.get("coverage_build_dir") or COVERAGE_BUILD_DIR
            cov_check = docker_exec(
                cname, f"test -x {cov_dir}/bin/clang", check=False,
            )
            if cov_check.returncode == 0:
                build_dir = cov_dir
                print(
                    f"Standard build not available, using coverage build: {build_dir}"
                )

    # ── Determine test cases ──────────────────────────────────────────────────
    if diff_test:
        if test_cases_arg is not None:
            test_cases = [tc.strip() for tc in test_cases_arg.split(",") if tc.strip()]
        else:
            test_cases = meta.get("diff_test_cases", [])
        if not test_cases:
            raise SystemExit(
                "No diff_test_cases found. This instance may not support diff testing.\n"
                "Check that diff_test_patch was applied during checkout."
            )
    elif test_cases_arg is None or test_cases_arg.strip().lower() in ("", "recurrence"):
        test_cases = meta.get("test_cases", [])
        if not test_cases:
            raise SystemExit(
                "No test_cases found in instance metadata.\n"
                "Re-run 'comp-bench checkout' to populate test_cases from the dataset."
            )
    else:
        test_cases = [tc.strip() for tc in test_cases_arg.split(",") if tc.strip()]
        if not test_cases:
            raise SystemExit("--test argument produced no valid paths.")

    # ── Copy and run parameterised test script ────────────────────────────────
    script_src = TEST_SCRIPTS.get(project)
    if script_src is None or not script_src.exists():
        raise SystemExit(
            f"Test script not found: {script_src}\n"
            f"Expected at: environments/{project}/test.sh"
        )

    subprocess.run(
        ["docker", "cp", str(script_src), f"{cname}:{TEST_SCRIPT_CONTAINER}"],
        check=True,
    )
    docker_exec(cname, f"chmod +x {TEST_SCRIPT_CONTAINER}")

    # ── Copy diff test script + resolve ref build dir (diff testing) ─────────
    ref_build_dir = None
    if diff_test:
        diff_script_src = DIFF_TEST_SCRIPT.get(project)
        if diff_script_src is None or not diff_script_src.exists():
            raise SystemExit(
                f"Diff test script not found for project '{project}'.\n"
                "Diff testing is supported for LLVM and GCC."
            )
        subprocess.run(
            ["docker", "cp", str(diff_script_src), f"{cname}:{DIFF_TEST_SCRIPT_CONTAINER}"],
            check=True,
        )
        docker_exec(cname, f"chmod +x {DIFF_TEST_SCRIPT_CONTAINER}")

        if coverage:
            ref_build_dir = meta.get("ref_cov_build_dir") or REF_COV_BUILD_DIR
        else:
            ref_build_dir = meta.get("ref_build_dir") or REF_BUILD_DIR
        if project in ("gcc", "old-gcc"):
            check = docker_exec(cname, f"test -x {ref_build_dir}/gcc/xgcc", check=False)
        else:
            check = docker_exec(cname, f"test -d {ref_build_dir}/bin", check=False)
        if check.returncode != 0:
            raise SystemExit(
                f"Reference compiler not found at '{ref_build_dir}'.\n"
                "Run 'comp-bench compile' first to build the reference compiler."
            )

    # ── Copy optimization wrapper into container (GCC only) ───────────────────
    wrapper_src = WRAPPER_SCRIPTS.get(project)
    if wrapper_src is not None and wrapper_src.exists():
        subprocess.run(
            ["docker", "cp", str(wrapper_src), f"{cname}:{WRAPPER_SCRIPT_CONTAINER}"],
            check=True,
        )
        docker_exec(cname, f"chmod +x {WRAPPER_SCRIPT_CONTAINER}")

    # ── Copy mutant file into container (if provided) ─────────────────────────
    container_mutant_path = None
    if mutant_file is not None:
        host_mutant = Path(mutant_file).resolve()
        if not host_mutant.exists():
            raise SystemExit(f"Mutant file not found: {host_mutant}")
        suffix = host_mutant.suffix or ""
        container_mutant_path = f"/tmp/_comp_bench_mutant{suffix}"
        subprocess.run(
            ["docker", "cp", str(host_mutant), f"{cname}:{container_mutant_path}"],
            check=True,
        )
        print(f"Mutant file copied to container: {container_mutant_path}")

    # ── Build and run test command ────────────────────────────────────────────
    test_cases_str = ",".join(test_cases)
    # GCC diff tests: call diff_test.sh directly (bypasses DejaGNU/test.sh)
    if diff_test and project in ("gcc", "old-gcc"):
        script_to_run = DIFF_TEST_SCRIPT_CONTAINER
    else:
        script_to_run = TEST_SCRIPT_CONTAINER
    test_cmd = (
        f"bash {script_to_run}"
        f" --repo-dir {mount_target}"
        f" --build-dir {build_dir}"
        f" --test-cases {shlex.quote(test_cases_str)}"
    )
    if container_mutant_path is not None:
        test_cmd += f" --mutant-file {shlex.quote(container_mutant_path)}"
    if optimization_options is not None:
        test_cmd += f" --optimization-options {shlex.quote(optimization_options)}"
    if timeout is not None:
        test_cmd += f" --timeout {timeout}"
    if ref_build_dir is not None:
        test_cmd += f" --ref-build-dir {shlex.quote(ref_build_dir)}"

    print(f"Running: {test_cmd}")
    # Host-side timeout as a safety net: generous margin beyond script-side timeout.
    host_timeout = (timeout + 30) if timeout is not None else None
    result = docker_exec(cname, test_cmd, check=False, timeout=host_timeout)

    if result.returncode == 0:
        print("Test: PASS")
    else:
        print(f"Test: FAIL (exit code {result.returncode})", file=sys.stderr)
        sys.exit(result.returncode)
