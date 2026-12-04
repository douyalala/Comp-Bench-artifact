#!/usr/bin/env python3
"""find_median_commit.py -- Print the median base_commit for a project dataset.

Usage:
    python3 environments/scripts/find_median_commit.py --project gcc
    python3 environments/scripts/find_median_commit.py --project llvm

The script reads all JSONL files under data/<project>/ and collects every
unique base_commit SHA.  It then queries the LOCAL compiler source repo
(which must be cloned on this machine) to sort commits by date and pick the
median one.

This SHA should be passed to build_base.sh as --base-commit.

Options:
    --project  gcc|llvm             (required)
    --repo-dir PATH                 Path to the local GCC or LLVM source repo.
                                    If omitted, a heuristic is used:
                                      GCC:  /home/gcc  or  ~/gcc
                                      LLVM: /home/llvm-project  or  ~/llvm-project
    --data-dir PATH                 Root data directory (default: data/)
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def load_commits(data_dir: Path, project: str) -> list[str]:
    project_dir = data_dir / project
    if not project_dir.is_dir():
        sys.exit(f"Project directory not found: {project_dir}")
    commits: list[str] = []
    for jf in sorted(project_dir.glob("*.jsonl")):
        with open(jf, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rec = json.loads(line)
                    c = rec.get("base_commit", "")
                    if c:
                        commits.append(c)
    return commits


def filter_existing_commits(commits: list[str], repo_dir: Path) -> list[str]:
    """Return only commits that actually exist in the local repo."""
    input_data = "\n".join(commits) + "\n"
    result = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input=input_data,
        cwd=repo_dir,
        capture_output=True,
        text=True,
    )
    existing = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == "commit":
            existing.append(parts[0])
    return existing


def sort_commits_by_date(commits: list[str], repo_dir: Path) -> list[str]:
    """Return commits sorted oldest-first using git log."""
    # Build a set for O(1) lookup
    commit_set = set(commits)
    # Filter to only commits that exist locally (avoids git log fatal errors)
    existing = filter_existing_commits(commits, repo_dir)
    existing_set = set(existing)
    missing = len(commit_set) - len(existing_set)
    if missing:
        print(f"  Warning: {missing} commits not found in local repo, skipping them.", file=sys.stderr)
    if not existing:
        return []
    # Ask git for the topo+date order of all these commits
    result = subprocess.run(
        ["git", "log", "--topo-order", "--format=%H", "--no-walk=unsorted"]
        + existing,
        cwd=repo_dir,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # Fallback: use git log across all refs
        result = subprocess.run(
            ["git", "log", "--format=%H"] + existing,
            cwd=repo_dir,
            capture_output=True,
            text=True,
        )
    ordered = [
        sha for sha in result.stdout.splitlines()
        if sha.strip() in existing_set
    ]
    # git log prints newest-first; reverse to get oldest-first
    return list(reversed(ordered))


def find_repo(project: str) -> Path:
    candidates = {
        "gcc":  [Path("/home/gcc"), Path.home() / "gcc"],
        "llvm": [Path("/home/llvm-project"), Path.home() / "llvm-project"],
    }
    for p in candidates.get(project, []):
        if (p / ".git").is_dir():
            return p
    sys.exit(
        f"Cannot find a local {project} repository.  "
        f"Pass --repo-dir /path/to/{project}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, choices=["gcc", "llvm"])
    parser.add_argument("--repo-dir", type=Path, default=None)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent.parent / "data",
    )
    args = parser.parse_args()

    repo_dir = args.repo_dir or find_repo(args.project)
    if not (repo_dir / ".git").is_dir():
        sys.exit(f"Not a git repo: {repo_dir}")

    print(f"Loading commits from {args.data_dir / args.project} ...", file=sys.stderr)
    commits = load_commits(args.data_dir, args.project)
    unique = list(dict.fromkeys(commits))  # deduplicate, preserve order
    print(f"  {len(commits)} total commits, {len(unique)} unique", file=sys.stderr)

    print(f"Sorting by date using repo {repo_dir} ...", file=sys.stderr)
    sorted_commits = sort_commits_by_date(unique, repo_dir)

    if not sorted_commits:
        sys.exit("No commits found in git log.  Make sure the repo is fetched.")

    mid = len(sorted_commits) // 2
    median_sha = sorted_commits[mid]

    print(f"  Sorted {len(sorted_commits)} commits; median index {mid}", file=sys.stderr)
    print(median_sha)


if __name__ == "__main__":
    main()
