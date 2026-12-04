#!/usr/bin/env python3
"""comp-bench CLI -- Interface for compiler bug benchmarking.

Usage:
    comp-bench env
    comp-bench pids
    comp-bench bids  -p <project>
    comp-bench info  -p <project> -i <instance_id>
    comp-bench init  -p <project> [--repo-path <path>]
    comp-bench checkout -p <project> -i <instance_id> -w <work_dir> [--repo-path <path>]
    comp-bench compile  -w <work_dir>
    comp-bench test     -w <work_dir>
"""

from __future__ import annotations

import argparse
import sys


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="comp-bench",
        description="Compiler bug benchmark framework",
    )
    parser.add_argument(
        "--format", "-f",
        choices=["text", "json"],
        default="text",
        metavar="FORMAT",
        help=(
            "Output format: 'text' (default, human-readable) or 'json' "
            "(structured JSON envelope for programmatic use)."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # ── env ───────────────────────────────────────────────────────────────────
    subparsers.add_parser(
        "env",
        help="Print the comp-bench execution environment (Docker, images, Python)",
    )

    # ── pids ──────────────────────────────────────────────────────────
    subparsers.add_parser(
        "pids",
        help="Print a list of available project IDs",
    )

    # ── bids ──────────────────────────────────────────────────────────
    p_bids = subparsers.add_parser(
        "bids",
        help="Print the list of bug (instance) IDs for a specific project",
    )
    p_bids.add_argument(
        "-p", "--project",
        required=True,
        help="Project name (e.g. gcc, llvm)",
    )

    # ── info ──────────────────────────────────────────────────────────
    p_info = subparsers.add_parser(
        "info",
        help="View metadata of a specific bug instance",
    )
    p_info.add_argument(
        "-p", "--project",
        required=True,
        help="Project name (e.g. gcc, llvm)",
    )
    p_info.add_argument(
        "-i", "--instance-id",
        required=True,
        help="Instance ID (e.g. gcc-121398)",
    )

    # ── init ──────────────────────────────────────────────────────────
    p_init = subparsers.add_parser(
        "init",
        help="Build the base Docker image for a project (one-time setup)",
    )
    p_init.add_argument(
        "-p", "--project",
        required=True,
        choices=["gcc", "llvm"],
        help="Project name (gcc or llvm)",
    )
    p_init.add_argument(
        "--repo-path",
        default=None,
        help=(
            "Path to a local compiler source repo on the host. "
            "If provided, the repo is copied into the image (no network clone). "
            "If omitted, Dockerfile.base clones the repo with --filter=blob:none."
        ),
    )
    p_init.add_argument(
        "--no-build",
        action="store_true",
        default=False,
        help=(
            "Skip the compiler build step. Creates a source-only base image "
            "with the repo checked out but without running build.sh."
        ),
    )
    p_init.add_argument(
        "--coverage",
        action="store_true",
        default=False,
        help=(
            "Build the compiler with gcov coverage instrumentation "
            "(-fprofile-arcs -ftest-coverage). Cannot be combined with --no-build."
        ),
    )

    # ── checkout ──────────────────────────────────────────────────────
    p_checkout = subparsers.add_parser(
        "checkout",
        help="Checkout a bug instance into a Docker container",
    )
    p_checkout.add_argument(
        "-p", "--project",
        required=True,
        choices=["gcc", "llvm"],
        help="Project name (gcc or llvm)",
    )
    p_checkout.add_argument(
        "-i", "--instance-id",
        required=True,
        help="Instance ID (e.g. gcc-121398)",
    )
    p_checkout.add_argument(
        "-w", "--work-dir",
        required=True,
        help=(
            "Host directory where checkout creates <instance_id>/instance_info.json. "
            "Pass <work_dir>/<instance_id> to compile and test."
        ),
    )
    p_checkout.add_argument(
        "--repo-path",
        default=None,
        help=(
            "Path to the compiler source repo on the host (bind-mount mode). "
            "Omit to use the repo baked into the base image (default)."
        ),
    )

    # ── compile ───────────────────────────────────────────────────────
    p_compile = subparsers.add_parser(
        "compile",
        help="Compile the compiler inside the Docker container",
    )
    p_compile.add_argument(
        "-w", "--work-dir",
        required=True,
        help="Work directory from checkout; reads instance_info.json to locate the container.",
    )
    p_compile.add_argument(
        "--coverage",
        action="store_true",
        default=False,
        help=(
            "Build the compiler with gcov instrumentation (-fprofile-arcs -ftest-coverage). "
            "Stores the build in /home/build-cov inside the container. "
            "Coverage metadata (compiler path, build dir) is written back to instance_info.json."
        ),
    )
    p_compile.add_argument(
        "--no-incremental",
        action="store_true",
        default=False,
        dest="no_incremental",
        help=(
            "Force a full rebuild: remove the existing build directory and re-run configure. "
            "By default, builds are incremental (--incremental is passed to build.sh), "
            "which reuses an existing build directory and skips configure when possible."
        ),
    )
    p_compile.add_argument(
        "--add-components",
        nargs="+",
        default=[],
        metavar="COMPONENT",
        dest="add_components",
        help=(
            "LLVM only. Extra ninja build targets to compile in addition to those "
            "stored in instance_info.json (e.g. clang opt). Useful when planning "
            "to run mutant tests that require components not needed by the bug's "
            "own test case."
        ),
    )

    # ── test ──────────────────────────────────────────────────────────
    p_test = subparsers.add_parser(
        "test",
        help="Run the test script inside the Docker container",
    )
    p_test.add_argument(
        "-w", "--work-dir",
        required=True,
        help="Work directory from checkout; reads instance_info.json to locate the container.",
    )
    p_test.add_argument(
        "--test",
        default=None,
        dest="test_cases",
        metavar="CASES",
        help=(
            "Comma-separated repo-relative test paths to run "
            "(e.g. gcc/testsuite/gcc.dg/pr121398.c). "
            "Use 'recurrence' or omit to automatically use the bug-triggering "
            "test cases from the dataset (default behaviour)."
        ),
    )
    p_test.add_argument(
        "--coverage",
        action="store_true",
        default=False,
        help=(
            "Run tests using the coverage-instrumented build (/home/build-cov). "
            "Requires a prior 'comp-bench compile --coverage' run."
        ),
    )
    p_test.add_argument(
        "--mutant-file",
        default=None,
        metavar="PATH",
        help=(
            "Path to a mutant file on the host. Its content replaces the test "
            "source file(s) in the container before running the test, and the "
            "original is restored after each test case. "
            "Typically used together with a single --test case (GCC only)."
        ),
    )
    p_test.add_argument(
        "--mutant-option",
        default=None,
        metavar="OPTIONS",
        dest="optimization_options",
        help=(
            "Optimization options to inject into every gcc invocation during "
            "make check (e.g. --mutant-option=-O2 or "
            "--mutant-option=\"-O2 -fdump-tree-optimized\"). "
            "Note: use = syntax when the value starts with '-'. "
            "Requires environments/gcc/optimize_wrapper_gcc.sh (GCC only)."
        ),
    )
    p_test.add_argument(
        "--timeout",
        type=int,
        default=None,
        metavar="SECONDS",
        help=(
            "Timeout in seconds for the test execution inside the container. "
            "When set, the container-side process tree is killed on expiry, "
            "preventing orphaned test processes."
        ),
    )
    p_test.add_argument(
        "--diff-test",
        action="store_true",
        default=False,
        dest="diff_test",
        help=(
            "Run differential testing: compare buggy vs reference (fixed) compiler. "
            "Uses diff_test_cases from the dataset and requires a reference compiler "
            "built by 'comp-bench compile'. Supported for LLVM and GCC."
        ),
    )

    # ── clear-coverage ────────────────────────────────────────────────
    p_clear_cov = subparsers.add_parser(
        "clear-coverage",
        help="Delete all .gcda files from the coverage build inside the container",
    )
    p_clear_cov.add_argument(
        "-w", "--work-dir",
        required=True,
        help="Work directory from checkout; reads instance_info.json to locate the container.",
    )

    # ── get-coverage ──────────────────────────────────────────────────
    p_get_cov = subparsers.add_parser(
        "get-coverage",
        help="Collect coverage from current .gcda files and write a JSON report",
    )
    p_get_cov.add_argument(
        "-w", "--work-dir",
        required=True,
        help="Work directory from checkout; reads instance_info.json to locate the container.",
    )
    p_get_cov.add_argument(
        "--output",
        default=None,
        metavar="PATH",
        help=(
            "Path on the host to write the coverage JSON. "
            "Defaults to <work_dir>/coverage.json."
        ),
    )
    p_get_cov.add_argument(
        "--function",
        action="store_true",
        default=False,
        help=(
            "Group covered lines by function name within each file. "
            "When omitted, all lines are placed under the sentinel key \"\" "
            "so that the coverage structure is always {file → {fn → [lines]}}."
        ),
    )
    p_get_cov.add_argument(
        "--count",
        action="store_true",
        default=False,
        help=(
            "Include a 'counts' section with per-line execution counts. "
            "Each entry is [line_number, execution_count], sorted by line."
        ),
    )

    # ── get-test-coverage ─────────────────────────────────────────────
    p_gtc = subparsers.add_parser(
        "get-test-coverage",
        help=(
            "clear-coverage → test --coverage → get-coverage in one step. "
            "Accepts all arguments that 'test' accepts (--coverage is implied)."
        ),
    )
    p_gtc.add_argument(
        "-w", "--work-dir",
        required=True,
        help="Work directory from checkout; reads instance_info.json to locate the container.",
    )
    p_gtc.add_argument(
        "--test",
        default=None,
        dest="test_cases",
        metavar="CASES",
        help="Comma-separated repo-relative test paths (same as 'comp-bench test --test').",
    )
    p_gtc.add_argument(
        "--mutant-file",
        default=None,
        metavar="PATH",
        help="Path to a mutant file on the host (same as 'comp-bench test --mutant-file').",
    )
    p_gtc.add_argument(
        "--mutant-option",
        default=None,
        metavar="OPTIONS",
        dest="optimization_options",
        help="Optimization options to inject (same as 'comp-bench test --mutant-option').",
    )
    p_gtc.add_argument(
        "--output",
        default=None,
        metavar="PATH",
        help="Path on the host to write the coverage JSON (same as 'get-coverage --output').",
    )
    p_gtc.add_argument(
        "--function",
        action="store_true",
        default=False,
        help="Group covered lines by function name (same as 'get-coverage --function').",
    )
    p_gtc.add_argument(
        "--count",
        action="store_true",
        default=False,
        help="Include per-line execution counts (same as 'get-coverage --count').",
    )
    p_gtc.add_argument(
        "--diff-test",
        action="store_true",
        default=False,
        dest="diff_test",
        help=(
            "Run differential testing for coverage collection. "
            "Uses diff_test_cases and the coverage-instrumented reference compiler. "
            "Supported for LLVM and GCC."
        ),
    )

    for command in (p_test, p_gtc):
        command.add_argument("--test-id", help="Run one released test by its stable ID")
    return parser


def _pop_format(argv: list[str]) -> tuple[str, list[str]]:
    """Remove ``--format <val>`` / ``-f <val>`` from *argv*.

    Returns ``(format_value, remaining_argv)``.  Handled here (before
    argparse) so that no subcommand parser needs to know about ``--format``.
    """
    clean: list[str] = []
    fmt = "text"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--format", "-f") and i + 1 < len(argv):
            fmt = argv[i + 1]
            i += 2
            continue
        if a.startswith("--format="):
            fmt = a.split("=", 1)[1]
            i += 1
            continue
        clean.append(a)
        i += 1
    return fmt, clean


def main(argv: list[str] | None = None) -> None:
    if argv is None:
        argv = sys.argv[1:]

    fmt, clean_argv = _pop_format(argv)
    if fmt == "json":
        from .json_output import run_json_mode
        run_json_mode(clean_argv)
        return

    parser = _build_parser()
    args = parser.parse_args(clean_argv)

    if getattr(args, "test_id", None):
        import json
        from pathlib import Path
        meta = json.loads((Path(args.work_dir) / "instance_info.json").read_text())
        selected = next((t for t in meta["tests"] if t["test_id"] == args.test_id), None)
        if selected is None:
            parser.error("The test ID is outside this instance.")
        if args.test_cases or (args.diff_test and selected["kind"] != "diff"):
            parser.error("Use --test-id alone to select the test path and oracle.")
        args.test_cases = selected["path"]
        args.diff_test = selected["kind"] == "diff"
    if args.command == "env":
        from .env import run_env
        run_env()

    elif args.command == "pids":
        from .dataset import get_pids
        for pid in get_pids():
            print(pid)

    elif args.command == "bids":
        from .dataset import get_bids
        for bid in get_bids(args.project):
            print(bid)

    elif args.command == "info":
        from .dataset import find_instance
        rec = find_instance(args.project, args.instance_id)
        # Display a concise summary (mirrors `defects4j info -p X -b N`)
        _print_info(rec)

    elif args.command == "init":
        from .init import run_init
        if args.project == "old-gcc":
            if args.repo_path or args.no_build or args.coverage:
                parser.error("--repo-path, --no-build, and --coverage are not supported for old-gcc")
        elif args.project == "old-llvm":
            if args.coverage:
                parser.error("--coverage is not supported for old-llvm init (use compile --coverage instead)")
        elif args.no_build and args.coverage:
            parser.error("--no-build and --coverage are mutually exclusive")
        run_init(project=args.project, repo_path=args.repo_path, no_build=args.no_build, coverage=args.coverage)

    elif args.command == "checkout":
        from .checkout import run_checkout
        if args.project in ("old-gcc", "old-llvm") and args.repo_path:
            parser.error(f"--repo-path is not supported for {args.project}")
        run_checkout(
            project=args.project,
            instance_id=args.instance_id,
            work_dir=args.work_dir,
            repo_path=args.repo_path,
        )
    elif args.command == "compile":
        from .compile import run_compile
        run_compile(work_dir=args.work_dir, coverage=args.coverage, incremental=not args.no_incremental, add_components=args.add_components)
    elif args.command == "test":
        from .test import run_test
        run_test(
            work_dir=args.work_dir,
            test_cases_arg=args.test_cases,
            coverage=args.coverage,
            mutant_file=args.mutant_file,
            optimization_options=args.optimization_options,
            timeout=args.timeout,
            diff_test=args.diff_test,
        )
    elif args.command == "clear-coverage":
        from .coverage import run_clear_coverage
        run_clear_coverage(work_dir=args.work_dir)
    elif args.command == "get-coverage":
        from .coverage import run_get_coverage
        run_get_coverage(
            work_dir=args.work_dir,
            output=args.output,
            use_function=args.function,
            use_count=args.count,
        )
    elif args.command == "get-test-coverage":
        from .coverage import run_get_test_coverage
        run_get_test_coverage(
            work_dir=args.work_dir,
            test_cases_arg=args.test_cases,
            mutant_file=args.mutant_file,
            optimization_options=args.optimization_options,
            output=args.output,
            use_function=args.function,
            use_count=args.count,
            diff_test=args.diff_test,
        )
    else:
        parser.print_help()
        sys.exit(1)


def _print_info(rec: dict) -> None:
    """Print a human-readable summary of an instance record."""
    SUMMARY_FIELDS = [
        ("instance_id",     "Instance ID"),
        ("repo",            "Repository"),
        ("base_commit",     "Base commit"),
        ("issue_url",       "Issue URL"),
        ("buggy_files",     "Buggy files"),
        ("test_cases",      "Test cases"),
    ]
    for key, label in SUMMARY_FIELDS:
        value = rec.get(key)
        if value is None:
            continue
        if isinstance(value, list):
            print(f"{label}:")
            for item in value:
                print(f"  - {item}")
        else:
            print(f"{label}: {value}")


if __name__ == "__main__":
    main()
