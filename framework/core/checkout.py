"""Implementation of the ``comp-bench checkout`` command."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from .config import INCREMENTAL_CHECKOUT_SCRIPT, INSTANCE_INFO_FILE, PROJECT_ROOT, REPO_MOUNT
from .dataset import find_instance
from .docker_utils import container_name, docker_exec, ensure_container

# Path to the incremental_checkout.sh script in this repo
_CHECKOUT_SCRIPT_SRC = (
    PROJECT_ROOT / "environments" / "scripts" / "incremental_checkout.sh"
)

# old-gcc: SVN repository URL for old GCC revisions
_OLD_GCC_SVN_URL = "svn://gcc.gnu.org/svn/gcc/trunk"

# Extra JSONL fields specific to old-gcc that should be written to instance_info.json
_OLD_GCC_EXTRA_FIELDS = [
    "svn_revision", "pass_opt", "fail_opt", "bug_type",
    "test_type", "source_tarball", "buggy_functions",
]

# Extra JSONL fields specific to old-llvm that should be written to instance_info.json
_OLD_LLVM_EXTRA_FIELDS = [
    "pass_opt", "fail_opt", "bug_type", "test_type",
    "language", "cov_test_cases", "buggy_functions", "buggy_files", "fail_c",
]

_LLVM_EXTRA_FIELDS = ["diff_test_cases", "diff_required_components"]

_GCC_EXTRA_FIELDS = ["diff_test_cases"]


def _checkout_old_gcc(
    instance: dict,
    project: str,
    work_dir: str,
) -> None:
    """Checkout an old-gcc instance: svn checkout the matching revision into /home/gcc.

    Steps:
        1. Create / start the Docker container from the old-gcc base image.
        2. SVN checkout the instance's source revision into /home/gcc.
        3. Apply test_patch (if any).
        4. Save instance metadata (including old-gcc extra fields) to work_dir.
    """
    instance_id = instance["instance_id"]
    svn_revision = instance["svn_revision"]  # e.g. "r198967"
    rev_number = svn_revision.lstrip("r")    # "198967"

    # 1. Create / start container
    cname = ensure_container(instance_id, project)
    mount_target = REPO_MOUNT[project]  # /home/gcc

    # 2. SVN checkout into /home/gcc
    print(f"Checking out GCC {svn_revision} from SVN into {mount_target} ...")
    docker_exec(cname, f"rm -rf {mount_target}/* {mount_target}/.* 2>/dev/null; true")
    docker_exec(
        cname,
        f"svn checkout -r {rev_number} {_OLD_GCC_SVN_URL} {mount_target}",
        timeout=1800,
    )
    # Verify checkout
    result = docker_exec(cname, f"ls {mount_target}/gcc/", capture=True, check=False)
    if result.returncode != 0:
        raise SystemExit(
            f"SVN checkout failed: {mount_target}/gcc/ does not exist.\n"
            f"Check that revision {svn_revision} is valid and SVN is accessible."
        )
    print("  Source tree checked out successfully.")

    # 3. Apply test_patch (if any)
    test_patch = instance.get("test_patch", "")
    if test_patch:
        print("Applying test_patch ...")
        with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
            tmp.write(test_patch)
            tmp_path = tmp.name
        try:
            container_patch_path = "/tmp/_comp_bench_test.patch"
            subprocess.run(
                ["docker", "cp", tmp_path, f"{cname}:{container_patch_path}"],
                check=True,
            )
            # old-gcc has no git repo; use patch(1) instead of git apply
            docker_exec(
                cname,
                f"patch -p1 < {container_patch_path}",
                workdir=mount_target,
            )
        finally:
            os.unlink(tmp_path)

    # 4. Save metadata
    instance_dir = Path(work_dir) / instance_id
    instance_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "instance_id": instance["instance_id"],
        "project": project,
        "repo_path": None,
        "base_commit": instance["base_commit"],
        "container_name": cname,
        "tests": instance.get("tests", []),
        "test_cases": instance.get("test_cases", []),
    }
    # Include old-gcc specific fields
    for field in _OLD_GCC_EXTRA_FIELDS:
        if field in instance:
            meta[field] = instance[field]

    info_path = instance_dir / INSTANCE_INFO_FILE
    info_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"Metadata written to {info_path}")
    print("Checkout complete.")


def run_checkout(
    project: str,
    instance_id: str,
    work_dir: str,
    repo_path: str | None = None,
) -> None:
    """Checkout a specific instance into a Docker container.

    Steps:
        1. Look up the instance in the JSONL dataset.
        2. Create / start the Docker container.
           - Default (repo_path=None): uses the pre-built base image (repo inside).
           - Override (repo_path provided): bind-mounts the host repo.
        3. Incrementally switch the source tree to ``base_commit``.
           Only files that differ from the previous HEAD have their mtime updated,
           so Make / Ninja rebuild only the affected translation units.
        4. Apply ``test_patch`` (writes test files into the source tree).
        5. Save instance metadata to ``<work_dir>/<instance_id>/instance_info.json``.
           Reads ``test_cases`` and (LLVM) ``required_components`` directly from
           the pre-extracted JSONL fields — no runtime script parsing needed.
    """
    # ── 1. Load instance data ─────────────────────────────────────────────────
    print(f"Looking up instance '{instance_id}' in project '{project}' ...")
    instance = find_instance(project, instance_id)
    base_commit = instance["base_commit"]
    print(f"  Found: {instance['instance_id']} (base_commit={base_commit})")

    # old-gcc: dedicated checkout path (tarball-based, no git repo)
    if project == "old-gcc":
        _checkout_old_gcc(instance, project, work_dir)
        return

    # ── 2. Validate optional repo_path ───────────────────────────────────────
    if repo_path is not None:
        repo_path = os.path.abspath(repo_path)
        if not os.path.isdir(repo_path):
            raise SystemExit(f"Repository path does not exist: {repo_path}")

    # ── 3. Create / start container ───────────────────────────────────────────
    cname = ensure_container(instance_id, project, repo_path)
    mount_target = REPO_MOUNT[project]

    # ── 4. Determine FROM_COMMIT for incremental checkout ────────────────────
    # Read the commit baked into the base image (/home/.base_commit).
    # This is the starting point; we only touch files that changed since then.
    from_commit_result = docker_exec(
        cname, "cat /home/.base_commit 2>/dev/null || echo ''",
        capture=True, check=False,
    )
    from_commit = from_commit_result.stdout.strip()

    if not from_commit:
        # Fallback: use current HEAD (e.g. hand-built image without .base_commit)
        head_result = docker_exec(cname, "git rev-parse HEAD", workdir=mount_target,
                                  capture=True, check=False)
        from_commit = head_result.stdout.strip() or base_commit
        print(f"  /home/.base_commit not found; using HEAD={from_commit[:12]} as from_commit")
    else:
        print(f"  Base image commit: {from_commit[:12]}")

    # ── 5. Clean untracked files (test patches + scripts from previous runs) ──
    print("Cleaning untracked files ...")
    docker_exec(cname, "git clean -fd", workdir=mount_target)
    # Unstage anything that was staged (e.g. by git apply) but not committed
    docker_exec(cname, "git diff --cached --quiet || git reset --mixed HEAD",
                workdir=mount_target)

    # ── 6. Incremental checkout ───────────────────────────────────────────────
    if not _CHECKOUT_SCRIPT_SRC.exists():
        raise SystemExit(
            f"incremental_checkout.sh not found at {_CHECKOUT_SCRIPT_SRC}.\n"
            "Make sure the comp-bench repo is complete."
        )
    print(f"Incremental checkout: {from_commit[:12]} → {base_commit[:12]} ...")
    subprocess.run(
        ["docker", "cp", str(_CHECKOUT_SCRIPT_SRC), f"{cname}:{INCREMENTAL_CHECKOUT_SCRIPT}"],
        check=True,
    )
    docker_exec(
        cname,
        f"bash {INCREMENTAL_CHECKOUT_SCRIPT} {from_commit} {base_commit} {mount_target}",
    )

    # ── 7. Apply test_patch ───────────────────────────────────────────────────
    test_patch = instance.get("test_patch", "")
    if test_patch:
        print("Applying test_patch ...")
        with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
            tmp.write(test_patch)
            tmp_path = tmp.name
        try:
            container_patch_path = "/tmp/_comp_bench_test.patch"
            subprocess.run(
                ["docker", "cp", tmp_path, f"{cname}:{container_patch_path}"],
                check=True,
            )
            docker_exec(
                cname,
                f"git apply {container_patch_path}",
                workdir=mount_target,
            )
        finally:
            os.unlink(tmp_path)

    # ── 7a. Apply diff_test_patch (diff testing) ──────────────────────────────
    diff_test_patch = instance.get("diff_test_patch", "")
    if diff_test_patch and project in ("llvm", "gcc", "old-llvm", "old-gcc"):
        print("Applying diff_test_patch ...")
        with tempfile.NamedTemporaryFile(mode="w", suffix=".patch", delete=False) as tmp:
            tmp.write(diff_test_patch)
            tmp_path = tmp.name
        try:
            container_patch_path = "/tmp/_comp_bench_diff_test.patch"
            subprocess.run(
                ["docker", "cp", tmp_path, f"{cname}:{container_patch_path}"],
                check=True,
            )
            docker_exec(
                cname,
                f"git apply {container_patch_path}",
                workdir=mount_target,
            )
        finally:
            os.unlink(tmp_path)

    # ── 7a-ii. Save fix patch for reference compiler build ───────────────────
    fix_patch = instance.get("patch", "")
    if fix_patch and project in ("llvm", "gcc", "old-llvm", "old-gcc"):
        instance_dir_early = Path(work_dir) / instance_id
        instance_dir_early.mkdir(parents=True, exist_ok=True)
        fix_patch_path = instance_dir_early / "fix.patch"
        fix_patch_path.write_text(fix_patch, encoding="utf-8")
        print(f"Fix patch saved to {fix_patch_path}")

    # ── 7b. Create standalone lit.cfg.py for old-llvm tests ──────────────────
    # old-llvm builds use -DLLVM_INCLUDE_TESTS=OFF which skips cmake's
    # lit.site.cfg.py generation.  We drop a minimal lit.cfg.py into the
    # comp-bench test directory so llvm-lit can still run our tests.
    if project == "old-llvm":
        lit_cfg_content = (
            "import lit.formats, os\n"
            "config.name = 'comp-bench'\n"
            "config.test_format = lit.formats.ShTest(True)\n"
            "config.suffixes = ['.c', '.cpp', '.ll']\n"
            "config.test_source_root = os.path.dirname(__file__)\n"
            "# test.sh cd's into BUILD_DIR before running lit\n"
            "build_dir = os.getcwd()\n"
            "clang = os.path.join(build_dir, 'bin', 'clang')\n"
            "if not os.path.isfile(clang):\n"
            "    clang = 'clang'\n"
            "config.substitutions.append(('%clang', clang))\n"
        )
        lit_cfg_dir = f"{mount_target}/clang/test/comp-bench"
        docker_exec(cname, f"mkdir -p {lit_cfg_dir}")
        docker_exec(
            cname,
            f"cat > {lit_cfg_dir}/lit.cfg.py << 'LITEOF'\n{lit_cfg_content}LITEOF",
        )
        print(f"Created standalone lit.cfg.py at {lit_cfg_dir}/lit.cfg.py")

    # ── 8. Save metadata to work_dir/<instance_id>/ ───────────────────────────
    # test_cases and required_components are now pre-extracted fields in the
    # JSONL dataset — no runtime parsing of install_script/test_script needed.
    instance_dir = Path(work_dir) / instance_id
    instance_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "instance_id": instance["instance_id"],
        "project": project,
        "repo_path": repo_path,          # None if using base-image mode
        "base_commit": base_commit,
        "base_image_commit": from_commit, # for chaining future incremental checkouts
        "container_name": cname,
        "tests": instance.get("tests", []),
        "test_cases": instance.get("test_cases", []),
    }
    if project in ("llvm", "old-llvm"):
        meta["llvm_components"] = instance.get("required_components", [])
    if project == "llvm":
        for field in _LLVM_EXTRA_FIELDS:
            if field in instance:
                meta[field] = instance[field]
    if project in ("gcc", "old-gcc"):
        for field in _GCC_EXTRA_FIELDS:
            if field in instance:
                meta[field] = instance[field]
    # Include old-llvm specific fields
    if project == "old-llvm":
        for field in _OLD_LLVM_EXTRA_FIELDS:
            if field in instance:
                meta[field] = instance[field]
    info_path = instance_dir / INSTANCE_INFO_FILE
    info_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"Metadata written to {info_path}")
    print("Checkout complete.")
