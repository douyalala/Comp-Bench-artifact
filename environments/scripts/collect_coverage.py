#!/usr/bin/env python3
"""Container-side coverage collection script.

Run inside a Docker container after tests have been executed with a
coverage-instrumented build.  Reads all .gcda files from the build directory,
invokes ``gcov -j`` on each one, parses the resulting .gcov.json.gz files, and
writes a compact JSON coverage report to stdout.

Output schema
-------------
{
  "gcda_count": <int>,
  "covered_source_files": <int>,
  "total_covered_lines": <int>,
  "coverage": {
    "<repo-relative-path>": {
      "<function-name>": [<line>, ...]   # with --function
      "": [<line>, ...]                  # without --function (sentinel key)
    },
    ...
  },
  "counts": {                            # only with --count
    "<repo-relative-path>": [[<line>, <count>], ...],
    ...
  }
}

Usage
-----
python3 collect_coverage.py
    --build-dir /home/build-cov
    --repo-dir /home/gcc          (or /home/llvm-project)
    --project gcc                 (gcc | llvm)
    [--function]
    [--count]
"""

from __future__ import annotations

import argparse
import collections
import gzip
import json
import os
import subprocess
import sys
import tempfile


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Collect gcov coverage from .gcda files")
    p.add_argument("--build-dir", required=True, help="Coverage build directory (e.g. /home/build-cov)")
    p.add_argument("--repo-dir",  required=True, help="Source repository root (e.g. /home/gcc)")
    p.add_argument("--project",   required=True, choices=["gcc", "llvm", "old-gcc", "old-llvm"], help="Project name")
    p.add_argument("--function",  action="store_true", default=False,
                   help="Group covered lines by function name (sentinel '' when off)")
    p.add_argument("--count",     action="store_true", default=False,
                   help="Include per-line execution counts in a separate 'counts' section")
    return p.parse_args()


def _testsuite_filter(project: str) -> str:
    return "/testsuite/" if project in ("gcc", "old-gcc") else "/test/"  # llvm & old-llvm use /test/


def _find_gcda_files(build_dir: str, testsuite_token: str) -> list[str]:
    """Return all .gcda files under build_dir, excluding testsuite paths."""
    result = []
    for root, _dirs, files in os.walk(build_dir):
        if testsuite_token in root:
            continue
        for fname in files:
            if fname.endswith(".gcda"):
                result.append(os.path.join(root, fname))
    return result


def _run_gcov(gcda_path: str, work_dir: str) -> list[str]:
    """Run ``gcov -j -p`` on a single .gcda file; return list of generated .gcov.json.gz paths."""
    r = subprocess.run(
        ["gcov", "-j", "-p", gcda_path],
        cwd=work_dir,
        capture_output=True,
    )
    # Ignore errors (some gcda files may be stale / unreadable)
    return [os.path.join(work_dir, f) for f in os.listdir(work_dir) if f.endswith(".gcov.json.gz")]


def _parse_gcov_json(gz_path: str, repo_prefix: str, testsuite_token: str,
                     use_function: bool) -> tuple[
                         dict[str, dict[str, list[int]]],  # coverage
                         dict[str, dict[int, int]],        # raw counts per (file, line)
                     ]:
    """Parse a single .gcov.json.gz and return coverage + count data."""
    cov: dict[str, dict[str, list[int]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    cnts: dict[str, dict[int, int]] = collections.defaultdict(dict)

    try:
        with gzip.open(gz_path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return cov, cnts

    for file_info in data.get("files", []):
        src = file_info.get("file", "")
        # Only keep files inside the repo directory; skip system headers
        if not src.startswith(repo_prefix):
            continue
        if testsuite_token in src:
            continue
        rel = src[len(repo_prefix):]
        if rel.startswith("/"):
            rel = rel[1:]

        for line in file_info.get("lines", []):
            count = line.get("count", 0)
            if count <= 0:
                continue
            lineno = line["line_number"]
            fn = line.get("function_name", "") if use_function else ""
            cov[rel][fn].append(lineno)
            # For counts: keep maximum observed execution count per (file, line)
            # (multiple gcda files referencing the same line accumulate counts)
            if lineno not in cnts[rel] or cnts[rel][lineno] < count:
                cnts[rel][lineno] = count

    return cov, cnts


def main() -> None:
    args = _parse_args()
    build_dir    = args.build_dir
    repo_dir     = args.repo_dir.rstrip("/") + "/"
    project      = args.project
    use_function = args.function
    use_count    = args.count

    testsuite_token = _testsuite_filter(project)

    # Accumulate coverage across all gcda files
    # coverage: {rel_path -> {fn_name -> set(line_numbers)}}
    # counts:   {rel_path -> {line_number -> max_count}}
    coverage: dict[str, dict[str, set[int]]] = collections.defaultdict(lambda: collections.defaultdict(set))
    counts:   dict[str, dict[int, int]]      = collections.defaultdict(dict)

    gcda_files = _find_gcda_files(build_dir, testsuite_token)
    gcda_count = len(gcda_files)

    print(f"[collect_coverage] Found {gcda_count} gcda files", file=sys.stderr)

    with tempfile.TemporaryDirectory(prefix="comp_bench_gcov_") as work_dir:
        for i, gcda in enumerate(gcda_files, 1):
            if i % 100 == 0:
                print(f"[collect_coverage] Processing {i}/{gcda_count} ...", file=sys.stderr)

            # Clean work_dir between gcda files to avoid stale .gcov.json.gz
            for f in os.listdir(work_dir):
                os.unlink(os.path.join(work_dir, f))

            # Run gcov; collect generated gz files
            subprocess.run(
                ["gcov", "-j", "-p", gcda],
                cwd=work_dir,
                capture_output=True,
            )
            gz_files = [os.path.join(work_dir, f)
                        for f in os.listdir(work_dir)
                        if f.endswith(".gcov.json.gz")]

            for gz in gz_files:
                file_cov, file_cnts = _parse_gcov_json(gz, repo_dir, testsuite_token, use_function)
                # Merge into global accumulator
                for rel, fn_lines in file_cov.items():
                    for fn, lines in fn_lines.items():
                        coverage[rel][fn].update(lines)
                for rel, line_cnts in file_cnts.items():
                    for lineno, cnt in line_cnts.items():
                        if lineno not in counts[rel] or counts[rel][lineno] < cnt:
                            counts[rel][lineno] = cnt

    print(f"[collect_coverage] Done. Covered source files: {len(coverage)}", file=sys.stderr)

    # Serialize coverage section: {file -> {fn -> sorted(lines)}}
    cov_out: dict[str, dict[str, list[int]]] = {}
    total_covered_lines = 0
    for rel in sorted(coverage):
        fn_map = {}
        seen_lines: set[int] = set()
        for fn in sorted(coverage[rel]):
            lines = sorted(coverage[rel][fn])
            fn_map[fn] = lines
            seen_lines.update(lines)
        cov_out[rel] = fn_map
        total_covered_lines += len(seen_lines)

    result: dict = {
        "gcda_count":           gcda_count,
        "covered_source_files": len(cov_out),
        "total_covered_lines":  total_covered_lines,
        "coverage":             cov_out,
    }

    # Optional counts section
    if use_count:
        cnts_out: dict[str, list[list[int]]] = {}
        for rel in sorted(counts):
            if rel in cov_out:  # only include files that appear in coverage
                cnts_out[rel] = sorted([ln, cnt] for ln, cnt in counts[rel].items())
        result["counts"] = cnts_out

    json.dump(result, sys.stdout, ensure_ascii=False)
    print()  # trailing newline


if __name__ == "__main__":
    main()
