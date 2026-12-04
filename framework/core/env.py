"""Implementation of the ``comp-bench env`` command."""

from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path

from .config import BASE_IMAGES, MEDIAN_COMMITS, PROJECT_ROOT


def _run_quiet(cmd: list[str]) -> str:
    """Run a command and return stripped stdout, or empty string on error."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return result.stdout.strip()
    except FileNotFoundError:
        return ""


def _docker_version() -> str:
    v = _run_quiet(["docker", "--version"])
    return v or "docker not found"


def _image_local_status(image: str) -> str:
    """Return 'LOCAL' if the image exists in the local Docker store, else 'NOT FOUND'."""
    out = _run_quiet(["docker", "images", "-q", image])
    return "LOCAL" if out else "NOT FOUND"


def _comp_bench_commit() -> str:
    """Return the current git commit SHA of the comp-bench repo."""
    out = _run_quiet(["git", "-C", str(PROJECT_ROOT), "rev-parse", "--short", "HEAD"])
    return out or "unknown"


def run_env() -> None:
    """Print environment information for comp-bench executions."""
    lines = [
        ("OS",             platform.platform()),
        ("Python",         sys.version.split()[0]),
        ("Docker",         _docker_version()),
        ("comp-bench SHA", _comp_bench_commit()),
    ]

    # Base image availability
    for project, image in sorted(BASE_IMAGES.items()):
        status = _image_local_status(image)
        lines.append((f"Base image [{project}]", f"{image}  [{status}]"))

    # Configured median commits
    for project, commit in sorted(MEDIAN_COMMITS.items()):
        lines.append((
            f"Median commit [{project}]",
            commit[:12] if commit else "(not set — run build_base.sh --write-config)",
        ))

    # Pretty-print as aligned key: value
    max_key = max(len(k) for k, _ in lines)
    print()
    print("=" * 60)
    print("comp-bench environment")
    print("=" * 60)
    for key, val in lines:
        print(f"  {key:<{max_key}}  {val}")
    print("=" * 60)
