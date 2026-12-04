"""Implementation of the ``comp-bench init`` command."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import DATA_DIR, LOCAL_BASE_IMAGES, MEDIAN_COMMITS, PROJECT_ROOT

_FIND_MEDIAN_SCRIPT = PROJECT_ROOT / "environments" / "scripts" / "find_median_commit.py"

_DOCKERFILE_BASE = {
    "gcc":  PROJECT_ROOT / "environments" / "gcc" / "Dockerfile.base",
    "llvm": PROJECT_ROOT / "environments" / "llvm" / "Dockerfile.base",
    "old-llvm": PROJECT_ROOT / "environments" / "llvm" / "Dockerfile.base",
}

_BUILD_ARG_NAME = {
    "gcc":  "GCC_MEDIAN_COMMIT",
    "llvm": "LLVM_MEDIAN_COMMIT",
    "old-llvm": "LLVM_MEDIAN_COMMIT",
}

_REPO_MOUNT_TARGET = {
    "gcc":  "/home/gcc",
    "llvm": "/home/llvm-project",
    "old-llvm": "/home/llvm-project",
}

# old-gcc uses SVN checkout at runtime (no local tarballs needed)


def _build_old_gcc() -> None:
    """Build the old-gcc base image: deps stage only.

    The old-gcc workflow uses SVN checkout at ``comp-bench checkout`` time,
    so the base image only needs build dependencies (including subversion).
    No source tarballs are embedded in the image.
    """
    dockerfile = _DOCKERFILE_BASE["gcc"]
    local_tag = LOCAL_BASE_IMAGES["old-gcc"]

    print(f"Building old-gcc base image '{local_tag}' (deps only) ...")
    subprocess.run(
        [
            "docker", "build",
            "--target", "deps",
            "-t", local_tag,
            "-f", str(dockerfile),
            str(PROJECT_ROOT),
        ],
        check=True,
    )


def _compute_median_from_repo(project: str, repo_path: str) -> str:
    """Run find_median_commit.py against a local repo and return the SHA."""
    print(f"Computing median commit from local repo: {repo_path} ...")
    result = subprocess.run(
        [
            sys.executable, str(_FIND_MEDIAN_SCRIPT),
            "--project", project,
            "--repo-dir", repo_path,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise SystemExit(f"find_median_commit.py failed (rc={result.returncode})")
    sha = result.stdout.strip()
    if not sha:
        raise SystemExit("find_median_commit.py returned empty output")
    print(f"  Median commit: {sha[:12]}")
    return sha


def _compute_median_from_jsonl(project: str) -> str:
    """Pick the middle unique commit from JSONL files (by appearance order).

    Used when no local repo is available.  Not guaranteed to be the true
    temporal median, but is a reasonable approximation for shallow-clone builds.
    """
    project_dir = DATA_DIR
    if not project_dir.is_dir():
        raise SystemExit(f"Data directory not found: {project_dir}")

    seen: dict[str, None] = {}  # ordered dict to preserve insertion order
    for jf in [project_dir / f"{project}.jsonl"]:
        with open(jf, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rec = json.loads(line)
                    c = rec.get("base_commit", "")
                    if c:
                        seen[c] = None

    unique = list(seen.keys())
    if not unique:
        raise SystemExit(f"No commits found in {project_dir}")

    sha = unique[len(unique) // 2]
    print(f"  Heuristic median commit (no local repo): {sha[:12]}")
    return sha


def _find_test_cases_for_commit(project: str, commit: str) -> list[str]:
    """Return test file paths (from test_patch diffs) for instances at *commit*.

    Reads every JSONL file for *project*, collects instances whose
    ``base_commit`` matches, then parses their ``test_patch`` diffs to extract
    the paths of test files (lines starting with ``+++ b/`` that contain
    ``/test/``).  Duplicate paths are deduplicated while preserving order.
    """
    project_dir = DATA_DIR
    seen: dict[str, None] = {}

    for jf in [project_dir / f"{project}.jsonl"]:
        with open(jf, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                if rec.get("base_commit") != commit:
                    continue
                for diff_line in rec.get("test_patch", "").splitlines():
                    if diff_line.startswith("+++ b/"):
                        path = diff_line[6:]
                        if "/test/" in path and path != "/dev/null":
                            seen[path] = None

    result = list(seen.keys())
    if not result:
        print(
            f"  Warning: no test files found for commit {commit[:12]} in JSONL data",
            file=sys.stderr,
        )
    else:
        print(f"  Found {len(result)} test file(s) for commit {commit[:12]}")
    return result


def _patch_median_commit_in_config(project: str, sha: str) -> None:
    """Update MEDIAN_COMMITS[project] in config.py."""
    config_path = PROJECT_ROOT / "framework" / "core" / "config.py"
    text = config_path.read_text(encoding="utf-8")
    # Anchor the match to inside the MEDIAN_COMMITS dict so we don't
    # accidentally clobber DOCKER_IMAGES, LOCAL_BASE_IMAGES, or REPO_MOUNT.
    new_text = re.sub(
        rf'(MEDIAN_COMMITS\s*=\s*\{{[^}}]*"{project}"\s*:\s*)"[^"]*"',
        rf'\1"{sha}"',
        text,
    )
    if new_text == text:
        print(
            f"  Warning: could not patch MEDIAN_COMMITS['{project}'] in config.py",
            file=sys.stderr,
        )
    else:
        config_path.write_text(new_text, encoding="utf-8")
        print(f"  Updated MEDIAN_COMMITS['{project}'] in config.py")


def _build_standard(project: str, median_commit: str, test_cases: list[str], no_build: bool = False, coverage: bool = False) -> None:
    """Standard build: git clone happens inside Dockerfile.base."""
    dockerfile = _DOCKERFILE_BASE[project]
    local_tag = LOCAL_BASE_IMAGES[project]

    cmd = [
        "docker", "build",
        "--build-arg", f"{_BUILD_ARG_NAME[project]}={median_commit}",
    ]
    # LLVM-like projects use precise build mode (--test-cases); GCC always does a full make.
    if project in ("llvm", "old-llvm") and test_cases:
        cmd += ["--build-arg", f"LLVM_TEST_CASES={' '.join(test_cases)}"]

    if no_build:
        cmd += ["--build-arg", "SKIP_BUILD=true"]
    if coverage:
        cmd += ["--build-arg", "BUILD_COVERAGE=true"]

    cmd += ["-t", local_tag, "-f", str(dockerfile), str(PROJECT_ROOT)]

    print(f"Building base image '{local_tag}' via docker build (network clone mode) ...")
    print("  This will take a while on the first run (clone + cmake/configure + build)")
    subprocess.run(cmd, check=True)


def _build_local_repo(project: str, median_commit: str, repo_path: str, test_cases: list[str], no_build: bool = False, coverage: bool = False) -> None:
    """Local-repo build: docker cp the repo into a container, then build.

    Steps:
        1. Build the ``deps`` stage (apt packages only) — benefits from cache.
        2. Create a temporary container, ``docker cp`` the local repo into it,
           ``git checkout`` the median commit, then commit to a new image.
        3. Generate a wrapper Dockerfile that starts FROM the image-with-source
           and runs all steps after the ``# ── POST-SOURCE`` marker.
        4. Build the final image with cmake + ninja.
    """
    dockerfile = _DOCKERFILE_BASE[project]
    local_tag = LOCAL_BASE_IMAGES[project]
    deps_tag = f"{local_tag}-deps-init"
    src_tag = f"{local_tag}-with-src-init"
    cname = f"comp-bench-{project}-init"
    mount_target = _REPO_MOUNT_TARGET[project]
    wrapper_path: str | None = None

    try:
        # 1. Build deps stage (usually cached from previous runs)
        print("Building deps stage ...")
        subprocess.run(
            [
                "docker", "build",
                "--target", "deps",
                "-t", deps_tag,
                "-f", str(dockerfile),
                str(PROJECT_ROOT),
            ],
            check=True,
        )

        # 2. Copy local repo into a container and checkout the median commit
        print(f"Copying local repo '{repo_path}' into image via docker cp ...")
        subprocess.run(
            ["docker", "create", "--name", cname, deps_tag, "sleep", "infinity"],
            check=True,
        )
        subprocess.run(
            ["docker", "cp", f"{repo_path}/.", f"{cname}:{mount_target}/"],
            check=True,
        )
        subprocess.run(["docker", "start", cname], check=True)
        subprocess.run(
            ["docker", "exec", cname, "git", "-C", mount_target, "checkout", median_commit],
            check=True,
        )
        subprocess.run(["docker", "stop", cname], check=True)
        subprocess.run(["docker", "commit", cname, src_tag], check=True)
        subprocess.run(["docker", "rm", cname], check=True)
        cname = ""  # already removed

        # 3. Build a wrapper Dockerfile: FROM <src_tag>, run post-source steps
        post_source_marker = "# ── POST-SOURCE"
        dockerfile_text = dockerfile.read_text(encoding="utf-8")
        lines = dockerfile_text.splitlines()
        post_idx = next(
            (i for i, ln in enumerate(lines) if post_source_marker in ln),
            None,
        )
        if post_idx is None:
            raise SystemExit(
                f"Could not find '{post_source_marker}' marker in {dockerfile}\n"
                "The Dockerfile.base must contain this comment to support local-repo builds."
            )
        wrapper = (
            f"FROM {src_tag}\n"
            f"ARG {_BUILD_ARG_NAME[project]}={median_commit}\n"
            + (f"ARG LLVM_TEST_CASES\n" if project in ("llvm", "old-llvm") else "")
            + "\n".join(lines[post_idx + 1:]) + "\n"
        )
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".dockerfile", delete=False, dir="/tmp"
        ) as tmp:
            tmp.write(wrapper)
            wrapper_path = tmp.name

        # 4. Final build: cmake/configure + compiler build
        print(f"Building base image '{local_tag}' (build stage) ...")
        build_cmd = ["docker", "build"]
        if project in ("llvm", "old-llvm") and test_cases:
            build_cmd += ["--build-arg", f"LLVM_TEST_CASES={' '.join(test_cases)}"]
        if no_build:
            build_cmd += ["--build-arg", "SKIP_BUILD=true"]
        if coverage:
            build_cmd += ["--build-arg", "BUILD_COVERAGE=true"]
        build_cmd += ["-t", local_tag, "-f", wrapper_path, str(PROJECT_ROOT)]
        subprocess.run(build_cmd, check=True)

    finally:
        if cname:
            subprocess.run(["docker", "rm", "-f", cname], check=False)
        subprocess.run(["docker", "rmi", "-f", deps_tag], check=False, capture_output=True)
        subprocess.run(["docker", "rmi", "-f", src_tag], check=False, capture_output=True)
        if wrapper_path:
            try:
                os.unlink(wrapper_path)
            except OSError:
                pass

def run_init(project: str, repo_path: str | None = None, no_build: bool = False, coverage: bool = False) -> None:
    """Build the base Docker image for *project*.

    Args:
        project:   ``"gcc"`` or ``"llvm"``
        repo_path: Path to a local compiler source repo on the host (optional).
                   - Provided: repo is copied into the image via ``docker cp``
                     (no network clone; median commit computed via git log).
                   - Omitted: Dockerfile.base clones the repo with
                     ``--filter=blob:none``; median commit is estimated from
                     the JSONL dataset (by appearance order).
        no_build:  Skip the build step entirely (source-only image).
        coverage:  Build the compiler with gcov instrumentation.
    """
    print(f"=== comp-bench init (project={project}) ===")

    # old-gcc: dedicated build path (no git repo, no median commit)
    if project == "old-gcc":
        _build_old_gcc()
        local_tag = LOCAL_BASE_IMAGES[project]
        print(f"\nBase image ready: {local_tag}")
        print(f"Next: comp-bench checkout -p {project} -i <instance_id> -w <work_dir>")
        return

    # old-llvm: always uses --no-build (source-only image, build at compile time)
    if project == "old-llvm":
        no_build = True

    # For computing median commit and finding test cases, old-llvm uses its own
    # data directory but shares the llvm build infrastructure.
    llvm_like = project in ("llvm", "old-llvm")

    # 1. Determine median commit
    if no_build and MEDIAN_COMMITS.get(project):
        # --no-build: no compiler build happens, so the exact median commit
        # is not critical.  Reuse the existing config value to avoid the
        # expensive find_median_commit.py traversal (3 000+ commits via git
        # cat-file on a network filesystem can take many minutes).
        median_commit = MEDIAN_COMMITS[project]
        print(f"Reusing cached median commit from config.py: {median_commit[:12]}")
    elif repo_path is not None:
        repo_path = str(Path(repo_path).resolve())
        if not (Path(repo_path) / ".git").is_dir():
            raise SystemExit(f"Not a git repo: {repo_path}")
        median_commit = _compute_median_from_repo(project, repo_path)
    else:
        print("No --repo-path provided; computing heuristic median from dataset ...")
        median_commit = _compute_median_from_jsonl(project)

    print(f"Median commit: {median_commit}")

    # 2. Look up test cases — LLVM-like projects only (uses precise build per test file).
    #    GCC always runs a full configure + make, so test cases don't apply.
    #    When --no-build is set, test cases are not passed to Docker at all.
    test_cases: list[str] = []
    if llvm_like and not no_build:
        test_cases = _find_test_cases_for_commit(project, median_commit)
        if not test_cases:
            raise SystemExit(
                f"No test files found for median commit {median_commit[:12]}.\n"
                "Make sure the JSONL data contains instances with this base_commit."
            )

    # 3. Build the Docker image
    if repo_path is not None:
        _build_local_repo(project, median_commit, repo_path, test_cases, no_build=no_build, coverage=coverage)
    else:
        _build_standard(project, median_commit, test_cases, no_build=no_build, coverage=coverage)

    # 4. Record the median commit in config.py so checkout can use it
    _patch_median_commit_in_config(project, median_commit)

    local_tag = LOCAL_BASE_IMAGES[project]
    print(f"\nBase image ready: {local_tag}")
    print(f"Next: comp-bench checkout -p {project} -i <instance_id> -w <work_dir>")
