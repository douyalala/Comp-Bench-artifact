#!/bin/bash
# Diff test runner for comp-bench.
# Called by lit via %diff_run substitution.
#
# Usage: _comp_bench_diff_test.sh <tool> [args...]
#
# Environment variables (set by test.sh):
#   COMP_BENCH_BUILD_DIR  - Path to buggy compiler build directory
#   COMP_BENCH_REF_DIR    - Path to reference (fixed) compiler build directory
#
# Exit 0 = same behavior (PASS in lit = bug not detected)
# Exit 1 = different behavior (FAIL in lit = bug detected)
#
# Comparison strategy:
#   1. Run both compilers with identical arguments
#   2. Compare exit codes and stdout
#   3. If both succeed and produce an executable (-o flag), run both
#      executables and compare their exit codes and stdout (codegen diff)

set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "[diff_test] ERROR: no tool specified" >&2
    exit 2
fi

TOOL="$1"
shift

BUILD_DIR="${COMP_BENCH_BUILD_DIR:-/home/build}"
REF_DIR="${COMP_BENCH_REF_DIR:-/home/build-ref}"

BUGGY_TOOL="$BUILD_DIR/bin/$TOOL"
REF_TOOL="$REF_DIR/bin/$TOOL"

# Fallback: try alternative names (flang-new ↔ flang, versioned variants)
_try_alternatives() {
    local dir="$1" tool="$2"
    for alt in "$tool" "${tool%-new}" "${tool}-new"; do
        [[ -x "$dir/bin/$alt" ]] && echo "$dir/bin/$alt" && return
    done
    echo "$dir/bin/$tool"
}

if [[ ! -x "$BUGGY_TOOL" ]]; then
    BUGGY_TOOL=$(_try_alternatives "$BUILD_DIR" "$TOOL")
fi
if [[ ! -x "$REF_TOOL" ]]; then
    REF_TOOL=$(_try_alternatives "$REF_DIR" "$TOOL")
fi

if [[ ! -x "$BUGGY_TOOL" ]]; then
    echo "[diff_test] ERROR: buggy tool not found: $BUGGY_TOOL" >&2
    exit 2
fi

if [[ ! -x "$REF_TOOL" ]]; then
    echo "[diff_test] ERROR: ref tool not found: $REF_TOOL" >&2
    exit 2
fi

TMPDIR_DIFF=$(mktemp -d)
trap 'rm -rf "$TMPDIR_DIFF"' EXIT

BUGGY_STDOUT="$TMPDIR_DIFF/buggy.stdout"
BUGGY_STDERR="$TMPDIR_DIFF/buggy.stderr"
REF_STDOUT="$TMPDIR_DIFF/ref.stdout"
REF_STDERR="$TMPDIR_DIFF/ref.stderr"

# ── Extract -o target from arguments (for codegen diff) ──────────────────────
OUTPUT_FILE=""
BUGGY_OUTPUT="$TMPDIR_DIFF/buggy.out"
REF_OUTPUT="$TMPDIR_DIFF/ref.out"

BUGGY_ARGS=()
REF_ARGS=()
skip_next=false
for arg in "$@"; do
    if $skip_next; then
        OUTPUT_FILE="$arg"
        BUGGY_ARGS+=("$BUGGY_OUTPUT")
        REF_ARGS+=("$REF_OUTPUT")
        skip_next=false
        continue
    fi
    if [[ "$arg" == "-o" ]]; then
        BUGGY_ARGS+=("$arg")
        REF_ARGS+=("$arg")
        skip_next=true
        continue
    fi
    BUGGY_ARGS+=("$arg")
    REF_ARGS+=("$arg")
done

# ── Run both compilers ───────────────────────────────────────────────────────
set +e
"$BUGGY_TOOL" "${BUGGY_ARGS[@]}" > "$BUGGY_STDOUT" 2> "$BUGGY_STDERR"
BUGGY_RC=$?
set -e

set +e
GCOV_PREFIX="$TMPDIR_DIFF/ref_gcov" GCOV_PREFIX_STRIP=0 "$REF_TOOL" "${REF_ARGS[@]}" > "$REF_STDOUT" 2> "$REF_STDERR"
REF_RC=$?
set -e

# ── Compare compiler outputs ────────────────────────────────────────────────
if [[ $BUGGY_RC -ne $REF_RC ]]; then
    echo "[diff_test] COMPILER EXIT CODE DIFFERS: buggy=$BUGGY_RC ref=$REF_RC" >&2
    # Copy buggy output to the original -o path so lit doesn't complain
    [[ -n "$OUTPUT_FILE" && -f "$BUGGY_OUTPUT" ]] && cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
    exit 1
fi

if ! diff -q "$BUGGY_STDOUT" "$REF_STDOUT" > /dev/null 2>&1; then
    echo "[diff_test] COMPILER STDOUT DIFFERS" >&2
    [[ -n "$OUTPUT_FILE" && -f "$BUGGY_OUTPUT" ]] && cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
    exit 1
fi

if [[ "${COMP_BENCH_IGNORE_STDERR:-0}" != "1" ]]; then
    if ! diff -q "$BUGGY_STDERR" "$REF_STDERR" > /dev/null 2>&1; then
        echo "[diff_test] COMPILER STDERR DIFFERS" >&2
        [[ -n "$OUTPUT_FILE" && -f "$BUGGY_OUTPUT" ]] && cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
        exit 1
    fi
fi

# ── Output file diff: compare -o outputs (assembly, object, bitcode, etc.) ───
if [[ -n "$OUTPUT_FILE" && -f "$BUGGY_OUTPUT" && -f "$REF_OUTPUT" ]]; then
    if ! diff -q "$BUGGY_OUTPUT" "$REF_OUTPUT" > /dev/null 2>&1; then
        echo "[diff_test] OUTPUT FILE DIFFERS" >&2
        cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
        exit 1
    fi
fi

# ── Codegen diff: if both produced executables, run and compare ──────────────
if [[ -n "$OUTPUT_FILE" && -x "$BUGGY_OUTPUT" && -x "$REF_OUTPUT" ]]; then
    BUGGY_RUN_STDOUT="$TMPDIR_DIFF/buggy_run.stdout"
    REF_RUN_STDOUT="$TMPDIR_DIFF/ref_run.stdout"

    set +e
    timeout 30 "$BUGGY_OUTPUT" > "$BUGGY_RUN_STDOUT" 2>/dev/null
    BUGGY_RUN_RC=$?
    set -e

    set +e
    timeout 30 "$REF_OUTPUT" > "$REF_RUN_STDOUT" 2>/dev/null
    REF_RUN_RC=$?
    set -e

    if [[ $BUGGY_RUN_RC -ne $REF_RUN_RC ]]; then
        echo "[diff_test] RUNTIME EXIT CODE DIFFERS: buggy=$BUGGY_RUN_RC ref=$REF_RUN_RC" >&2
        cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
        exit 1
    fi

    if ! diff -q "$BUGGY_RUN_STDOUT" "$REF_RUN_STDOUT" > /dev/null 2>&1; then
        echo "[diff_test] RUNTIME STDOUT DIFFERS" >&2
        cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
        exit 1
    fi
fi

# Same behavior — copy buggy output to expected location
[[ -n "$OUTPUT_FILE" && -f "$BUGGY_OUTPUT" ]] && cp "$BUGGY_OUTPUT" "$OUTPUT_FILE"
exit 0
