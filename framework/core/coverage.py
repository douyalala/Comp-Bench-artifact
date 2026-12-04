"""Implementation of comp-bench coverage commands.

Commands
--------
clear-coverage
    Delete all .gcda files from /home/build-cov inside the container.
    Resets the coverage state so the next test run starts clean.

get-coverage
    Collect coverage from the current .gcda files in /home/build-cov.
    Invokes the container-side collect_coverage.py script via docker exec
    and writes a compact JSON report to <work_dir>/coverage.json (or --output).

get-test-coverage
    Convenience wrapper: clear-coverage → test --coverage → get-coverage.
    Accepts all arguments that comp-bench test accepts (except --coverage,
    which is always implied).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from .config import (
    COVERAGE_BUILD_DIR,
    COVERAGE_COLLECT_SCRIPT,
    COVERAGE_COLLECT_SCRIPT_CONTAINER,
    COVERAGE_OUTPUT_FILE,
    INSTANCE_INFO_FILE,
    PROJECT_ROOT,
    REPO_MOUNT,
)
from .docker_utils import container_running, docker_exec

# old-bench-cov.exp: coverage-only harness that skips pass_opt (oracle) compilation
_OLD_BENCH_COV_EXP = PROJECT_ROOT / "environments" / "gcc" / "old-bench-cov.exp"
_OLD_BENCH_EXP_CONTAINER = "/home/gcc/gcc/testsuite/gcc.dg/old-bench/old-bench.exp"


def _load_metadata(work_dir: str) -> dict:
    info_path = Path(work_dir) / INSTANCE_INFO_FILE
    if not info_path.exists():
        raise SystemExit(
            f"Metadata file not found: {info_path}\n"
            "Did you run 'comp-bench checkout' first?"
        )
    return json.loads(info_path.read_text(encoding="utf-8"))


def _check_container(cname: str) -> None:
    if not container_running(cname):
        raise SystemExit(
            f"Container '{cname}' is not running.\n"
            "Re-run 'comp-bench checkout' to start it."
        )


def run_clear_coverage(work_dir: str) -> None:
    """Delete all .gcda files from /home/build-cov inside the container."""
    meta  = _load_metadata(work_dir)
    cname = meta["container_name"]
    _check_container(cname)

    print(f"Clearing coverage data in container '{cname}' ...")
    result = docker_exec(
        cname,
        f"bash -c 'find {COVERAGE_BUILD_DIR} -name \"*.gcda\" -delete'",
        check=False,
    )
    if result.returncode != 0:
        print(f"Warning: clear-coverage returned exit code {result.returncode}", file=sys.stderr)
    else:
        print("Coverage data cleared.")


def run_get_coverage(
    work_dir: str,
    output: str | None = None,
    use_function: bool = False,
    use_count: bool = False,
) -> None:
    """Collect coverage from current .gcda files and write a JSON report.

    Parameters
    ----------
    work_dir:
        Instance work directory (contains instance_info.json).
    output:
        Path to write coverage.json on the host.  Defaults to
        ``<work_dir>/coverage.json``.
    use_function:
        Group covered lines by function name within each file.
        When False, all lines are placed under the sentinel key ``""``.
    use_count:
        Include a ``counts`` section with per-line execution counts.
    """
    meta    = _load_metadata(work_dir)
    cname   = meta["container_name"]
    project = meta["project"]
    _check_container(cname)

    # Verify that a coverage build exists
    check = docker_exec(cname, f"test -d {COVERAGE_BUILD_DIR}", check=False)
    if check.returncode != 0:
        raise SystemExit(
            f"Coverage build directory '{COVERAGE_BUILD_DIR}' not found in container '{cname}'.\n"
            "Run 'comp-bench compile --coverage' first."
        )

    if not COVERAGE_COLLECT_SCRIPT.exists():
        raise SystemExit(f"Coverage collection script not found: {COVERAGE_COLLECT_SCRIPT}")

    output_path = Path(output) if output else Path(work_dir) / COVERAGE_OUTPUT_FILE

    print(f"Collecting coverage from container '{cname}' ...")
    print(f"  build dir : {COVERAGE_BUILD_DIR}")
    print(f"  repo dir  : {REPO_MOUNT[project]}")
    print(f"  output    : {output_path}")

    # Copy the collection script into the container
    subprocess.run(
        ["docker", "cp",
         str(COVERAGE_COLLECT_SCRIPT),
         f"{cname}:{COVERAGE_COLLECT_SCRIPT_CONTAINER}"],
        check=True,
    )

    # Build the command for the container-side script
    cmd = (
        f"python3 {COVERAGE_COLLECT_SCRIPT_CONTAINER}"
        f" --build-dir {COVERAGE_BUILD_DIR}"
        f" --repo-dir {REPO_MOUNT[project]}"
        f" --project {project}"
    )
    if use_function:
        cmd += " --function"
    if use_count:
        cmd += " --count"

    # Run the script, capturing stdout (the JSON output)
    result = docker_exec(cname, cmd, capture=True, check=False)

    if result.returncode != 0:
        print(f"Coverage collection failed (exit code {result.returncode})", file=sys.stderr)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        sys.exit(result.returncode)

    raw = result.stdout.strip()
    if not raw:
        raise SystemExit("Coverage collection script produced no output.")

    # Parse and re-pretty-print for readability
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Failed to parse coverage JSON: {exc}\nOutput: {raw[:500]}")

    # Add instance metadata fields
    data["instance_id"] = meta["instance_id"]
    data["project"]     = project

    # Write output (instance_id and project first for readability)
    ordered = {
        "instance_id":           data.pop("instance_id"),
        "project":               data.pop("project"),
        "gcda_count":            data.pop("gcda_count", None),
        "covered_source_files":  data.pop("covered_source_files", None),
        "total_covered_lines":   data.pop("total_covered_lines", None),
        **data,
    }
    output_path.write_text(json.dumps(ordered, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"Coverage report written to {output_path}\n"
        f"  gcda files       : {ordered.get('gcda_count', '?')}\n"
        f"  source files     : {ordered.get('covered_source_files', '?')}\n"
        f"  total cov. lines : {ordered.get('total_covered_lines', '?')}"
    )


def run_get_test_coverage(
    work_dir: str,
    test_cases_arg: str | None = None,
    mutant_file: str | None = None,
    optimization_options: str | None = None,
    output: str | None = None,
    use_function: bool = False,
    use_count: bool = False,
    diff_test: bool = False,
) -> None:
    """Run clear-coverage → test --coverage → get-coverage in sequence.

    All test arguments are forwarded to ``run_test``; ``--coverage`` is
    always implied and must not be passed again.

    For old-gcc wrongcode (differential) bugs the pass_opt compilation is
    merely the test oracle.  To collect only fail_opt coverage, a dedicated
    ``old-bench-cov.exp`` harness is temporarily deployed in place of the
    regular ``old-bench.exp`` before running the test, and restored after.
    """
    meta  = _load_metadata(work_dir)
    cname = meta["container_name"]
    project = meta.get("project", "")

    _check_container(cname)

    # Step 1: clear
    run_clear_coverage(work_dir)

    # old-gcc: swap old-bench.exp with old-bench-cov.exp (fail_opt only)
    _swapped_exp = False
    if project == "old-gcc" and _OLD_BENCH_COV_EXP.exists():
        # Back up the original exp
        docker_exec(cname, f"cp {_OLD_BENCH_EXP_CONTAINER} {_OLD_BENCH_EXP_CONTAINER}.bak", check=False)
        subprocess.run(
            ["docker", "cp", str(_OLD_BENCH_COV_EXP), f"{cname}:{_OLD_BENCH_EXP_CONTAINER}"],
            check=True,
        )
        _swapped_exp = True
        print("[get-test-coverage] old-gcc: deployed old-bench-cov.exp (fail_opt only)")

    # llvm/old-llvm: use cov_test_cases (fail_opt only) instead of test_cases (differential)
    if project in ("llvm", "old-llvm") and not test_cases_arg and not diff_test:
        cov_cases = meta.get("cov_test_cases", [])
        if cov_cases:
            test_cases_arg = ",".join(cov_cases)
            print(f"[get-test-coverage] {project}: using cov_test_cases (fail_opt only)")

    # Step 2: test --coverage (coverage is still useful even when the test fails)
    from .test import run_test
    try:
        run_test(
            work_dir=work_dir,
            test_cases_arg=test_cases_arg,
            coverage=True,
            mutant_file=mutant_file,
            optimization_options=optimization_options,
            diff_test=diff_test,
        )
    except SystemExit as exc:
        if exc.code != 0:
            print(
                f"[get-test-coverage] Test exited with code {exc.code}; "
                "continuing to collect coverage.",
                file=sys.stderr,
            )
    finally:
        # Restore original old-bench.exp
        if _swapped_exp:
            docker_exec(cname, f"mv {_OLD_BENCH_EXP_CONTAINER}.bak {_OLD_BENCH_EXP_CONTAINER}", check=False)
            print("[get-test-coverage] old-gcc: restored original old-bench.exp")

    # Step 3: collect coverage
    run_get_coverage(
        work_dir=work_dir,
        output=output,
        use_function=use_function,
        use_count=use_count,
    )
