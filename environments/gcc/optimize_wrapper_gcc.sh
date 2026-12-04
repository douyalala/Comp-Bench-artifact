#!/bin/bash
# GCC testsuite optimization wrapper for comp-bench.
#
# This wrapper is invoked by DejaGNU via --tool_exec instead of the real xgcc.
# It intercepts optimization flags and replaces them with the target options
# specified by the caller (comp-bench test --mutant-option).
#
# Environment variables (set by test.sh before invoking make check):
#   COMP_BENCH_BUILD_DIR  - GCC build directory (default: /home/build)
#   COMP_BENCH_REPO_DIR   - GCC source directory (default: /home/gcc)
#   TARGET_OPTIMIZATION_LEVEL_FILE - path to a file containing the target -O* options
#   TARGET_OPTIMIZATION_LEVEL      - fallback: optimization options as a string (legacy)
#   WRAPPER_LOG_FILE               - override log file path

# ── Build-dir-relative paths ──────────────────────────────────────────────────
_BUILD="${COMP_BENCH_BUILD_DIR:-/home/build}"
_REPO="${COMP_BENCH_REPO_DIR:-/home/gcc}"

REAL_GCC="${_BUILD}/gcc/xgcc"

EXTRA_FLAGS=(
  -B"${_BUILD}/gcc/"
  -B"${_BUILD}/x86_64-pc-linux-gnu/libgcc/"
  -B"${_BUILD}/x86_64-pc-linux-gnu/libstdc++-v3/src/"

  -L"${_BUILD}/x86_64-pc-linux-gnu/libgcc"
  -L"${_BUILD}/x86_64-pc-linux-gnu/libstdc++-v3/src/.libs"

  -isystem "${_BUILD}/x86_64-pc-linux-gnu/libstdc++-v3/include"
  -isystem "${_BUILD}/x86_64-pc-linux-gnu/libstdc++-v3/include/x86_64-pc-linux-gnu"
)

# ── Log file ──────────────────────────────────────────────────────────────────
if [ -d "/output" ]; then
    LOG_FILE="${WRAPPER_LOG_FILE:-/output/wrapper.log}"
else
    LOG_FILE="${WRAPPER_LOG_FILE:-/tmp/optimize_wrapper_gcc.log}"
fi
mkdir -p "$(dirname "$LOG_FILE")"

# ── Detect test file in argv (for logging and flag-injection heuristic) ───────
_TESTSUITE_PREFIX="${_REPO}/gcc/testsuite/"
testname_source=""
has_testsuite_path=0
for arg in "$@"; do
    if [[ "$arg" == *"${_TESTSUITE_PREFIX}"* ]]; then
        testname_source="${arg#${_TESTSUITE_PREFIX}}"
        has_testsuite_path=1
        break
    fi
done

[[ -z "$testname_source" ]] && testname_source="$1"
testname=$(echo "$testname_source" | sed 's/[^a-zA-Z0-9]/_/g')-$$

log_debug() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [$testname] $1" >> "$LOG_FILE"
}

# ── Read target optimization level ───────────────────────────────────────────
TARGET_OPTIMIZATION_LEVEL=""
if [[ -n "${TARGET_OPTIMIZATION_LEVEL_FILE:-}" ]] && [[ -f "${TARGET_OPTIMIZATION_LEVEL_FILE}" ]]; then
    TARGET_OPTIMIZATION_LEVEL=$(head -n1 "${TARGET_OPTIMIZATION_LEVEL_FILE}" 2>/dev/null)
    log_debug "Read optimization options from file: ${TARGET_OPTIMIZATION_LEVEL_FILE}"
elif [[ -n "${TARGET_OPTIMIZATION_LEVEL:-}" ]]; then
    log_debug "Read optimization options from env var (legacy)"
else
    log_debug "No optimization options set; keeping original flags"
fi

log_debug "Processing: $testname"
log_debug "has_testsuite_path=$has_testsuite_path testname_source=$testname_source"
log_debug "Original args: $*"

# ── Decide whether to add -lgcov ─────────────────────────────────────────────
# Required for link-mode invocations when using gcov-instrumented builds.
# Must NOT be added for compile-only (-c), preprocess (-E/-S), or info (-v) calls.
add_gcov=1
for arg in "$@"; do
    case "$arg" in
        -c|-S|-E|--version|-v|-shared)
            add_gcov=0
            break
            ;;
    esac
done

# ── Rewrite argv ──────────────────────────────────────────────────────────────
new_args=()
has_target_opt=0

if [[ -n "$TARGET_OPTIMIZATION_LEVEL" ]]; then
    log_debug "Applying target optimization: $TARGET_OPTIMIZATION_LEVEL"

    for i in "$@"; do
        # Replace -O0 / -O1 / -O2 / -O3 / -Os / -Oz / -Og with target options
        if [[ "$i" =~ ^-O[0-9sSzg]$ ]]; then
            if [[ $has_target_opt -eq 0 ]]; then
                log_debug "Replacing $i -> $TARGET_OPTIMIZATION_LEVEL"
                read -ra opt_parts <<< "$TARGET_OPTIMIZATION_LEVEL"
                for opt_part in "${opt_parts[@]}"; do
                    new_args+=("$opt_part")
                done
                has_target_opt=1
            else
                log_debug "Dropping duplicate -O flag: $i"
            fi
            continue
        fi

        # Drop common -f<opt> flags that conflict with a clean optimization level.
        # -fno-* (disable flags) are intentionally kept.
        if [[ "$i" =~ ^-f[a-z0-9-]+$ ]] && [[ ! "$i" =~ ^-fno- ]]; then
            if [[ "$i" =~ ^-f(omit-frame-pointer|unroll-loops|peel-loops|tracer|inline-functions|inline|fast-math|strict-aliasing|strict-overflow|associative-math|reciprocal-math|unsafe-math-optimizations|finite-math-only|no-signed-zeros|no-trapping-math|rounding-math|signaling-nans|cx-limited-range|excess-precision|complex-arithmetic|pcc-struct-return|reg-struct-return|short-enums|short-double|short-wchar|no-common|no-ident|no-builtin|no-exceptions|no-rtti|no-threadsafe-statics|no-use-linker-plugin|no-lto|no-var-tracking|no-var-tracking-assignments|no-var-tracking-assignments-toggle|no-var-tracking-uninit)$ ]]; then
                log_debug "Dropping -f optimization flag: $i"
                continue
            fi
        fi

        # Drop -fno-* disable flags as well
        if [[ "$i" =~ ^-fno- ]]; then
            log_debug "Dropping -fno- flag: $i"
            continue
        fi

        new_args+=("$i")
    done

    # If no -O* was found but we are compiling a real test file, inject the target level
    if [[ $has_target_opt -eq 0 && $has_testsuite_path -eq 1 ]]; then
        log_debug "No -O flag found; injecting target optimization for test file: $TARGET_OPTIMIZATION_LEVEL"
        read -ra opt_parts <<< "$TARGET_OPTIMIZATION_LEVEL"
        for opt_part in "${opt_parts[@]}"; do
            new_args+=("$opt_part")
        done
    elif [[ $has_target_opt -eq 0 ]]; then
        log_debug "No -O flag and no testsuite path; not injecting optimization flags"
    fi
else
    log_debug "No TARGET_OPTIMIZATION_LEVEL; keeping original args unchanged"
    new_args=("$@")
fi

log_debug "Final args: ${new_args[*]}"

# ── Execute real GCC ──────────────────────────────────────────────────────────
if [[ $add_gcov -eq 1 ]]; then
    "$REAL_GCC" "${EXTRA_FLAGS[@]}" "${new_args[@]}" -lgcov
else
    "$REAL_GCC" "${EXTRA_FLAGS[@]}" "${new_args[@]}"
fi
status=$?

log_debug "Exiting with status: $status"
exit $status
