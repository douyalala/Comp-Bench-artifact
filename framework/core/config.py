"""Comp-bench framework configuration constants."""

from pathlib import Path

# Project root: two levels up from this file (framework/core/config.py -> comp-bench/)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Data directory containing JSONL datasets
DATA_DIR = PROJECT_ROOT / "dataset" / "1-semantic"

# Docker image names per project (local image names used after pull/build)
DOCKER_IMAGES = {
    "gcc": "comp-bench-gcc",
    "llvm": "comp-bench-llvm",
    "old-gcc": "comp-bench-old-gcc",
    "old-llvm": "comp-bench-old-llvm",
}

# Local base image tags produced by `comp-bench init`
LOCAL_BASE_IMAGES = {
    "gcc":  "comp-bench-gcc:base",
    "llvm": "comp-bench-llvm:base",
    "old-gcc": "comp-bench-old-gcc:base",
    "old-llvm": "comp-bench-old-llvm:base",
}

# Source repo mount paths inside the container
REPO_MOUNT = {
    "gcc": "/home/gcc",
    "llvm": "/home/llvm-project",
    "old-gcc": "/home/gcc",
    "old-llvm": "/home/llvm-project",
}

# Container naming prefix
CONTAINER_PREFIX = "comp-bench"

# Metadata filename stored in the work directory
INSTANCE_INFO_FILE = "instance_info.json"

# ── Base image distribution (future: Docker Hub / GHCR) ──────────────────────

# todo: Docker Hub: single private repo, tags per project
DOCKERHUB_REPO = ""

BASE_IMAGES = {
    "gcc":  f"{DOCKERHUB_REPO}:gcc-base",
    "llvm": f"{DOCKERHUB_REPO}:llvm-base",
}

# Median commit baked into each base image (computed from the dataset).
# Used as FROM_COMMIT in incremental_checkout.sh.
# Populated automatically by `comp-bench init`.
MEDIAN_COMMITS = {
    "gcc":  "96a9355a3d5b24f010fa6ad0b51bba5cc3f334f1",
    "llvm": "de4f283d141ca5d4c7449323354901166c15635e",
    "old-llvm": "408dce82016463dcb5026b2ddfc62174970a88e9",
}

# Path inside the container where the incremental checkout helper is copied
INCREMENTAL_CHECKOUT_SCRIPT = "/home/_incremental_checkout.sh"

# ── Coverage build ────────────────────────────────────────────────────────────

# Host-side build scripts used by both `compile` and `compile --coverage`.
# The same script handles both modes; --coverage is passed as a flag.
BUILD_SCRIPTS = {
    "gcc":  PROJECT_ROOT / "environments" / "gcc"  / "build.sh",
    "llvm": PROJECT_ROOT / "environments" / "llvm" / "build.sh",
    "old-gcc": PROJECT_ROOT / "environments" / "gcc" / "build.sh",
    "old-llvm": PROJECT_ROOT / "environments" / "llvm" / "build.sh",
}

# Path inside the container where the build script is temporarily placed
BUILD_SCRIPT_CONTAINER = "/home/_comp_bench_build.sh"

# Build and install directories used by the coverage compiler (inside container).
# Kept separate from the standard build dir so both builds can coexist.
COVERAGE_BUILD_DIR   = "/home/build-cov"
COVERAGE_INSTALL_DIR = "/home/install-cov"

# Path to the coverage-instrumented compiler binary inside the container
COVERAGE_COMPILER = {
    # GCC: the driver lives in the build tree (no separate install step)
    "gcc":  "/home/build-cov/gcc/xgcc",
    # LLVM: clang binary is in the build tree bin/
    "llvm": "/home/build-cov/bin/clang",
    # old-gcc: same as gcc
    "old-gcc": "/home/build-cov/gcc/xgcc",
    # old-llvm: same as llvm
    "old-llvm": "/home/build-cov/bin/clang",
}

# ── Reference compiler (diff testing) ────────────────────────────────────
REF_BUILD_DIR     = "/home/build-ref"
REF_COV_BUILD_DIR = "/home/build-cov-ref"

DIFF_TEST_SCRIPT = {
    "llvm": PROJECT_ROOT / "environments" / "llvm" / "_comp_bench_diff_test.sh",
    "gcc": PROJECT_ROOT / "environments" / "gcc" / "diff_test.sh",
    "old-gcc": PROJECT_ROOT / "environments" / "gcc" / "diff_test.sh",
}
DIFF_TEST_SCRIPT_CONTAINER = "/home/_comp_bench_diff_test.sh"

# ── Test ──────────────────────────────────────────────────────────────────────

# Host-side test scripts copied into the container at test time.
TEST_SCRIPTS = {
    "gcc":  PROJECT_ROOT / "environments" / "gcc"  / "test.sh",
    "llvm": PROJECT_ROOT / "environments" / "llvm" / "test.sh",
    "old-gcc": PROJECT_ROOT / "environments" / "gcc" / "test.sh",
    "old-llvm": PROJECT_ROOT / "environments" / "llvm" / "test.sh",
}

# Path inside the container where the test script is temporarily placed
TEST_SCRIPT_CONTAINER = "/home/_comp_bench_test.sh"

# Standard (non-coverage) build/install directories inside the container
STANDARD_BUILD_DIR   = "/home/build"
STANDARD_INSTALL_DIR = "/home/install"

# ── Optimization wrapper ──────────────────────────────────────────────────────

# Host-side gcc optimization wrapper shipped into the container at test time.
# Only applicable to GCC; LLVM uses llvm-lit which has native flag injection.
WRAPPER_SCRIPTS = {
    "gcc": PROJECT_ROOT / "environments" / "gcc" / "optimize_wrapper_gcc.sh",
    "old-gcc": PROJECT_ROOT / "environments" / "gcc" / "optimize_wrapper_gcc.sh",
}

# Path inside the container where the wrapper is placed
WRAPPER_SCRIPT_CONTAINER = "/home/_comp_bench_wrapper.sh"

# ── Coverage collection ───────────────────────────────────────────────────────

# Host-side Python script that runs inside the container to collect coverage
COVERAGE_COLLECT_SCRIPT = PROJECT_ROOT / "environments" / "scripts" / "collect_coverage.py"

# Path inside the container where the collection script is temporarily placed
COVERAGE_COLLECT_SCRIPT_CONTAINER = "/home/_comp_bench_collect_coverage.py"

# Default output filename for coverage data (written to work_dir)
COVERAGE_OUTPUT_FILE = "coverage.json"
