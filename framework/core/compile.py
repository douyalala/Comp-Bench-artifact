"""Implementation of the ``comp-bench compile`` command."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from .config import (
    BUILD_SCRIPT_CONTAINER,
    BUILD_SCRIPTS,
    COVERAGE_BUILD_DIR,
    COVERAGE_COMPILER,
    COVERAGE_INSTALL_DIR,
    INSTANCE_INFO_FILE,
    PROJECT_ROOT,
    REF_BUILD_DIR,
    REF_COV_BUILD_DIR,
    REPO_MOUNT,
    STANDARD_BUILD_DIR,
    STANDARD_INSTALL_DIR,
)
from .docker_utils import container_running, docker_exec

# Script to fix C++ template partial specialization syntax in old GCC sources
_TEMPLATE_FIX_SCRIPT = PROJECT_ROOT / "environments" / "scripts" / "fix_template_specialization.py"
_TEMPLATE_FIX_CONTAINER = "/tmp/_fix_template_specialization.py"


def _load_metadata(work_dir: str) -> dict:
    """Load instance metadata written by the checkout step."""
    info_path = Path(work_dir) / INSTANCE_INFO_FILE
    if not info_path.exists():
        raise SystemExit(
            f"Metadata file not found: {info_path}\n"
            "Did you run 'comp-bench checkout' first?"
        )
    return json.loads(info_path.read_text(encoding="utf-8"))


def _save_metadata(work_dir: str, meta: dict) -> None:
    """Persist updated instance metadata."""
    info_path = Path(work_dir) / INSTANCE_INFO_FILE
    info_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _build_ref_compiler(
    cname: str,
    work_dir: str,
    mount_target: str,
    build_dir: str,
    ref_dir: str,
    components: list[str],
    meta: dict,
    meta_key: str,
) -> None:
    """Build a reference (fixed) compiler for diff testing.

    Applies the gold fix patch, incrementally rebuilds the affected components,
    copies the resulting binaries into *ref_dir*, then reverts the fix and
    rebuilds to restore the buggy compiler.
    """
    fix_patch_path = Path(work_dir) / "fix.patch"
    if not fix_patch_path.exists():
        print("  No fix.patch found — skipping reference compiler build.")
        return

    container_fix_patch = "/tmp/_comp_bench_fix.patch"
    print(f"Building reference compiler into {ref_dir} ...")

    subprocess.run(
        ["docker", "cp", str(fix_patch_path), f"{cname}:{container_fix_patch}"],
        check=True,
    )
    apply_result = docker_exec(
        cname,
        f"git apply {container_fix_patch}",
        workdir=mount_target,
        check=False,
    )
    if apply_result.returncode != 0:
        print(
            f"  WARNING: git apply fix.patch failed (exit {apply_result.returncode}). "
            "Skipping reference compiler build."
        )
        return

    ninja_targets = " ".join(shlex.quote(c) for c in components)
    rebuild_result = docker_exec(
        cname,
        f"ninja -j32 -C {build_dir} {ninja_targets}",
        check=False,
    )
    if rebuild_result.returncode != 0:
        print(f"  WARNING: Reference compiler build failed (exit {rebuild_result.returncode}).")
        docker_exec(cname, f"git apply -R {container_fix_patch}", workdir=mount_target, check=False)
        return

    docker_exec(cname, f"mkdir -p {ref_dir}/bin")
    for comp in components:
        docker_exec(
            cname,
            f"cp -L {build_dir}/bin/{comp} {ref_dir}/bin/ 2>/dev/null || true",
        )
    if "clang" in components:
        docker_exec(cname, f"ln -sf clang {ref_dir}/bin/clang++")
    docker_exec(cname, f"ln -sf {build_dir}/lib {ref_dir}/lib")

    print("  Reverting fix and rebuilding buggy compiler ...")
    docker_exec(cname, f"git apply -R {container_fix_patch}", workdir=mount_target)
    docker_exec(cname, f"ninja -j32 -C {build_dir} {ninja_targets}", check=False)

    meta[meta_key] = ref_dir
    _save_metadata(work_dir, meta)
    print(f"  Reference compiler ready at {ref_dir}")


def _build_gcc_ref_compiler(
    cname: str,
    work_dir: str,
    mount_target: str,
    build_dir: str,
    ref_dir: str,
    meta: dict,
    meta_key: str,
) -> None:
    """Build a GCC reference (fixed) compiler for diff testing.

    Uses hard-link copy + incremental make to avoid full rebuilds:
      1. cp -al build → build-ref  (hard-link snapshot of buggy build)
      2. git apply fix.patch
      3. make -j  (incremental rebuild → fixed compiler)
      4. mv build → build-fixed, mv build-ref → build, mv build-fixed → build-ref
    Result: build/ = buggy (original), build-ref/ = fixed.
    """
    fix_patch_path = Path(work_dir) / "fix.patch"
    if not fix_patch_path.exists():
        print("  No fix.patch found — skipping reference compiler build.")
        return

    container_fix_patch = "/tmp/_comp_bench_fix.patch"
    print(f"Building GCC reference compiler into {ref_dir} ...")

    subprocess.run(
        ["docker", "cp", str(fix_patch_path), f"{cname}:{container_fix_patch}"],
        check=True,
    )

    # 1. Hard-link copy of buggy build tree
    docker_exec(cname, f"rm -rf {ref_dir}")
    hl_result = docker_exec(
        cname, f"cp -al {build_dir} {ref_dir}", check=False,
    )
    if hl_result.returncode != 0:
        print(f"  WARNING: cp -al failed (exit {hl_result.returncode}), trying regular copy...")
        docker_exec(cname, f"cp -a {build_dir} {ref_dir}", check=False)

    # 2. Apply fix patch
    apply_result = docker_exec(
        cname, f"git apply {container_fix_patch}",
        workdir=mount_target, check=False,
    )
    if apply_result.returncode != 0:
        print(
            f"  WARNING: git apply fix.patch failed (exit {apply_result.returncode}). "
            "Skipping reference compiler build."
        )
        docker_exec(cname, f"rm -rf {ref_dir}")
        return

    # 3. Incremental rebuild (now builds the fixed compiler)
    rebuild_result = docker_exec(
        cname, f"make -j$(nproc) -C {build_dir}", check=False,
    )
    if rebuild_result.returncode != 0:
        print(f"  WARNING: Reference compiler build failed (exit {rebuild_result.returncode}).")
        docker_exec(cname, f"git apply -R {container_fix_patch}", workdir=mount_target, check=False)
        docker_exec(cname, f"rm -rf {ref_dir}")
        return

    # 4. Swap: build/ has fixed compiler, ref/ has buggy snapshot
    #    Move build/ → build-fixed, ref/ → build/ (restore buggy), build-fixed → ref/
    tmp_fixed = f"{build_dir}-fixed-tmp"
    docker_exec(cname, f"mv {build_dir} {tmp_fixed}")
    docker_exec(cname, f"mv {ref_dir} {build_dir}")
    docker_exec(cname, f"mv {tmp_fixed} {ref_dir}")

    # 5. Revert fix and rebuild buggy compiler (to make sure build/ is exactly buggy)
    print("  Reverting fix and rebuilding buggy compiler ...")
    docker_exec(cname, f"git apply -R {container_fix_patch}", workdir=mount_target)
    docker_exec(cname, f"make -j$(nproc) -C {build_dir}", check=False)

    meta[meta_key] = ref_dir
    _save_metadata(work_dir, meta)
    print(f"  GCC reference compiler ready at {ref_dir}")


def run_compile(work_dir: str, coverage: bool = False, incremental: bool = True, add_components: list[str] | None = None) -> None:
    """Compile the compiler inside the Docker container.

    Builds are incremental by default (``--incremental`` is passed to build.sh),
    reusing an existing build directory and skipping configure when possible.
    Pass ``incremental=False`` (CLI: ``--no-incremental``) for a full rebuild.

    Without ``--coverage``
        Copies ``environments/<project>/build.sh`` into the container and runs it
        with ``--incremental`` (unless ``--no-incremental`` was specified).
        For GCC this reuses the pre-built state in the base image; for LLVM it
        skips cmake configure when a prior build already exists.

    With ``--coverage``
        Same script, same incremental logic, but adds ``--coverage`` which injects
        ``-fprofile-arcs -ftest-coverage`` at configure time.  The coverage build
        lands in ``/home/build-cov`` so it can coexist with a standard build in
        ``/home/build``.

        On success, ``coverage_build_dir`` and ``coverage_compiler`` are written
        back to ``instance_info.json`` for use by the forthcoming ``coverage``
        and ``exec-test --coverage`` commands.
    """
    meta = _load_metadata(work_dir)
    cname = meta["container_name"]
    project = meta["project"]
    instance_id = meta["instance_id"]
    mount_target = REPO_MOUNT[project]

    if not container_running(cname):
        raise SystemExit(
            f"Container '{cname}' is not running.\n"
            "Re-run 'comp-bench checkout' to start it."
        )

    if not coverage:
        # ── Standard build ─────────────────────────────────────────────────
        print(f"Compiling instance '{instance_id}' in container '{cname}' ...")

        script_src = BUILD_SCRIPTS.get(project)
        if script_src is None or not script_src.exists():
            raise SystemExit(f"Build script not found: {script_src}")

        subprocess.run(
            ["docker", "cp", str(script_src), f"{cname}:{BUILD_SCRIPT_CONTAINER}"],
            check=True,
        )
        docker_exec(cname, f"chmod +x {BUILD_SCRIPT_CONTAINER}")

        build_cmd = (
            f"bash {BUILD_SCRIPT_CONTAINER}"
            f" --repo-dir {mount_target}"
            f" --build-dir {STANDARD_BUILD_DIR}"
            f" --install-dir {STANDARD_INSTALL_DIR}"
        )
        if incremental:
            build_cmd += " --incremental"

        # Old GCC sources require C++14; modern g++ defaults to C++17 which
        # forbids constructs like bool++ used in these vintage codebases.
        # CXXFLAGS_FOR_TARGET="" prevents the flag from leaking to xgcc
        # when building target runtime libraries.
        # --make-target all-gcc: only build the compiler, skip target libraries
        # (which would fail because xgcc doesn't understand -std=c++14).
        #
        # GCC 5.x era sources also have non-standard template partial
        # specialization syntax in wide-int.h / tree.h that g++ 11+ rejects.
        # We fix this by running fix_template_specialization.py before build.
        if project == "old-gcc":
            if _TEMPLATE_FIX_SCRIPT.exists():
                subprocess.run(
                    ["docker", "cp", str(_TEMPLATE_FIX_SCRIPT), f"{cname}:{_TEMPLATE_FIX_CONTAINER}"],
                    check=True,
                )
                print("Fixing template partial specialization syntax ...")
                docker_exec(cname, f"python3 {_TEMPLATE_FIX_CONTAINER} {mount_target}/gcc")
            # Set CXXFLAGS via env var prefix to avoid shell quoting issues.
            # -std=c++14: allows bool++ used in GCC 4.x-5.x sources
            # -fpermissive: tolerates pointer/integer comparison in ubsan.c
            build_cmd = (
                f"CXXFLAGS='-std=c++14 -fpermissive' CXXFLAGS_FOR_TARGET='' "
                f"bash {BUILD_SCRIPT_CONTAINER}"
                f" --repo-dir {mount_target}"
                f" --build-dir {STANDARD_BUILD_DIR}"
                f" --install-dir {STANDARD_INSTALL_DIR}"
                f" --extra-configure-args '--without-isl'"
                f" --make-target 'all-gcc all-target-libgcc'"
            )
            if incremental:
                build_cmd += " --incremental"

        if project in ("llvm", "old-llvm"):
            llvm_components = list(meta.get("llvm_components", []))
            if add_components:
                # Merge user-requested extra components; preserve order, deduplicate
                existing = set(llvm_components)
                llvm_components += [c for c in add_components if c not in existing]
            if llvm_components:
                build_cmd += " --components " + " ".join(shlex.quote(c) for c in llvm_components)
            test_cases = meta.get("test_cases", [])
            if test_cases:
                build_cmd += " --test-cases " + " ".join(shlex.quote(tc) for tc in test_cases)

        # old-llvm: disable extra projects that may not exist in older LLVM revisions,
        # and disable test targets to avoid duplicate CMake target name conflicts.
        if project == "old-llvm":
            ninja_jobs_env = ""
            ninja_jobs = os.environ.get("COMP_BENCH_NINJA_JOBS")
            if ninja_jobs:
                ninja_jobs_env = f"COMP_BENCH_NINJA_JOBS={ninja_jobs} "
            build_cmd = (
                f"{ninja_jobs_env}"
                "LLVM_ENABLE_EXTRA=0 LLVM_ENABLE_LLDB=0 "
                "LLVM_EXTRA_CMAKE_ARGS='-DLLVM_INCLUDE_TESTS=OFF -DCLANG_INCLUDE_TESTS=OFF' "
                + build_cmd
            )

        print(f"Running: {build_cmd}")
        result = docker_exec(cname, build_cmd, check=False)

        if result.returncode == 0:
            print("Compile: SUCCESS")
            if project == "llvm":
                diff_components = meta.get("diff_required_components", [])
                if diff_components:
                    _build_ref_compiler(
                        cname, work_dir, mount_target,
                        STANDARD_BUILD_DIR, REF_BUILD_DIR,
                        diff_components, meta, "ref_build_dir",
                    )
            if project in ("gcc", "old-gcc"):
                diff_test_cases = meta.get("diff_test_cases", [])
                if diff_test_cases:
                    _build_gcc_ref_compiler(
                        cname, work_dir, mount_target,
                        STANDARD_BUILD_DIR, REF_BUILD_DIR,
                        meta, "ref_build_dir",
                    )
        else:
            print(f"Compile: FAILED (exit code {result.returncode})", file=sys.stderr)
            sys.exit(result.returncode)

    else:
        # ── Coverage build (same script, --coverage flag) ──────────────────
        print(
            f"Compiling instance '{instance_id}' with coverage instrumentation "
            f"in container '{cname}' ..."
        )

        script_src = BUILD_SCRIPTS.get(project)
        if script_src is None:
            raise SystemExit(
                f"No build script defined for project '{project}'.\n"
                f"Supported projects: {list(BUILD_SCRIPTS)}"
            )
        if not script_src.exists():
            raise SystemExit(f"Build script not found: {script_src}")

        # Copy the unified build script into the container and run with --coverage
        subprocess.run(
            ["docker", "cp", str(script_src), f"{cname}:{BUILD_SCRIPT_CONTAINER}"],
            check=True,
        )
        docker_exec(cname, f"chmod +x {BUILD_SCRIPT_CONTAINER}")

        build_cmd = (
            f"bash {BUILD_SCRIPT_CONTAINER}"
            f" --repo-dir {mount_target}"
            f" --build-dir {COVERAGE_BUILD_DIR}"
            f" --install-dir {COVERAGE_INSTALL_DIR}"
            f" --coverage"
        )
        if incremental:
            build_cmd += " --incremental"

        # old-gcc needs the same special treatment as the standard build
        if project == "old-gcc":
            if _TEMPLATE_FIX_SCRIPT.exists():
                subprocess.run(
                    ["docker", "cp", str(_TEMPLATE_FIX_SCRIPT), f"{cname}:{_TEMPLATE_FIX_CONTAINER}"],
                    check=True,
                )
                print("Fixing template partial specialization syntax ...")
                docker_exec(cname, f"python3 {_TEMPLATE_FIX_CONTAINER} {mount_target}/gcc")
            build_cmd = (
                f"CXXFLAGS='-std=c++14 -fpermissive' CXXFLAGS_FOR_TARGET='' "
                f"bash {BUILD_SCRIPT_CONTAINER}"
                f" --repo-dir {mount_target}"
                f" --build-dir {COVERAGE_BUILD_DIR}"
                f" --install-dir {COVERAGE_INSTALL_DIR}"
                f" --coverage"
                f" --extra-configure-args '--without-isl'"
                f" --make-target 'all-gcc all-target-libgcc'"
            )
            if incremental:
                build_cmd += " --incremental"

        # LLVM's build.sh uses component pre-build + test-case-driven (precise) build.
        if project in ("llvm", "old-llvm"):
            llvm_components = list(meta.get("llvm_components", []))
            if add_components:
                existing = set(llvm_components)
                llvm_components += [c for c in add_components if c not in existing]
            if llvm_components:
                build_cmd += " --components " + " ".join(shlex.quote(c) for c in llvm_components)
            test_cases = meta.get("test_cases", [])
            if not test_cases:
                raise SystemExit(
                    "No test_cases found in instance_info.json for this LLVM instance.\n"
                    "Re-run 'comp-bench checkout' to populate test_cases from test_patch."
                )
            build_cmd += " --test-cases " + " ".join(shlex.quote(tc) for tc in test_cases)

        # old-llvm: disable extra projects that may not exist in older LLVM revisions,
        # and disable test targets to avoid duplicate CMake target name conflicts.
        if project == "old-llvm":
            ninja_jobs_env = ""
            ninja_jobs = os.environ.get("COMP_BENCH_NINJA_JOBS")
            if ninja_jobs:
                ninja_jobs_env = f"COMP_BENCH_NINJA_JOBS={ninja_jobs} "
            build_cmd = (
                f"{ninja_jobs_env}"
                "LLVM_ENABLE_EXTRA=0 LLVM_ENABLE_LLDB=0 "
                "LLVM_EXTRA_CMAKE_ARGS='-DLLVM_INCLUDE_TESTS=OFF -DCLANG_INCLUDE_TESTS=OFF' "
                + build_cmd
            )

        print(f"Running: {build_cmd}")
        result = docker_exec(cname, build_cmd, check=False)

        if result.returncode != 0:
            print(
                f"Compile --coverage: FAILED (exit code {result.returncode})",
                file=sys.stderr,
            )
            sys.exit(result.returncode)

        print("Compile --coverage: SUCCESS")

        # Persist coverage metadata back to instance_info.json
        meta["coverage_build_dir"]   = COVERAGE_BUILD_DIR
        meta["coverage_install_dir"] = COVERAGE_INSTALL_DIR
        meta["coverage_compiler"]    = COVERAGE_COMPILER[project]
        _save_metadata(work_dir, meta)
        print(f"Coverage metadata written to {Path(work_dir) / INSTANCE_INFO_FILE}")
        print(f"  coverage_compiler : {COVERAGE_COMPILER[project]}")
        print(f"  coverage_build_dir: {COVERAGE_BUILD_DIR}")

        if project == "llvm":
            diff_components = meta.get("diff_required_components", [])
            if diff_components:
                _build_ref_compiler(
                    cname, work_dir, mount_target,
                    COVERAGE_BUILD_DIR, REF_COV_BUILD_DIR,
                    diff_components, meta, "ref_cov_build_dir",
                )
        if project in ("gcc", "old-gcc"):
            diff_test_cases = meta.get("diff_test_cases", [])
            if diff_test_cases:
                _build_gcc_ref_compiler(
                    cname, work_dir, mount_target,
                    COVERAGE_BUILD_DIR, REF_COV_BUILD_DIR,
                    meta, "ref_cov_build_dir",
                )
