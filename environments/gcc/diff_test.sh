#!/bin/bash
# GCC differential test runner for comp-bench.
#
# Compares buggy vs reference compiler on test source files.
# Parses dg directives from each test file to determine compilation flags.
#
# Arguments (from test.py):
#   --repo-dir        GCC source root (e.g. /home/gcc)
#   --build-dir       Buggy compiler build (e.g. /home/build)
#   --test-cases      Comma-separated repo-relative test paths
#   --ref-build-dir   Reference compiler build (e.g. /home/build-ref)
#   --mutant-file     Replacement test source (optional)
#   --optimization-options  Override -O flags (optional)
#   --timeout         Per-test timeout in seconds (optional, default 30)
#
# Exit 0 = same behavior (PASS = bug not detected)
# Exit 1 = different behavior (FAIL = bug detected)

set -u

REPO_DIR=""
BUILD_DIR=""
TEST_CASES=""
REF_BUILD_DIR=""
MUTANT_FILE=""
OPT_OPTIONS=""
TIMEOUT=30

while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo-dir)    REPO_DIR="$2"; shift 2 ;;
        --build-dir)   BUILD_DIR="$2"; shift 2 ;;
        --test-cases)  TEST_CASES="$2"; shift 2 ;;
        --ref-build-dir) REF_BUILD_DIR="$2"; shift 2 ;;
        --mutant-file) MUTANT_FILE="$2"; shift 2 ;;
        --optimization-options) OPT_OPTIONS="$2"; shift 2 ;;
        --timeout)     TIMEOUT="$2"; shift 2 ;;
        *) echo "[diff_test] WARNING: unknown arg: $1" >&2; shift ;;
    esac
done

: "${REPO_DIR:=/home/gcc}"
: "${BUILD_DIR:=/home/build}"
: "${REF_BUILD_DIR:=/home/build-ref}"

BUGGY_CC="$BUILD_DIR/gcc/xgcc"
BUGGY_CXX="$BUILD_DIR/gcc/xg++"
REF_CC="$REF_BUILD_DIR/gcc/xgcc"
REF_CXX="$REF_BUILD_DIR/gcc/xg++"

if [[ ! -x "$BUGGY_CC" ]]; then
    echo "[diff_test] ERROR: buggy compiler not found: $BUGGY_CC" >&2
    exit 2
fi
if [[ ! -x "$REF_CC" ]]; then
    echo "[diff_test] ERROR: reference compiler not found: $REF_CC" >&2
    exit 2
fi

WORKDIR=$(mktemp -d)
trap "rm -rf $WORKDIR" EXIT

# ── C++ include path helper ──────────────────────────────────────────────────
get_cxx_flags() {
    local bdir="$1" repo="$2"
    local version=$("$bdir/gcc/xgcc" -dumpversion 2>/dev/null || echo "")
    local target=$("$bdir/gcc/xgcc" -dumpmachine 2>/dev/null || echo "x86_64-pc-linux-gnu")
    local flags="-nostdinc++"
    for d in \
        "$bdir/../include/c++/$version/$target" \
        "$bdir/../include/c++/$version" \
        "$bdir/../$target/libstdc++-v3/include/$target" \
        "$bdir/../$target/libstdc++-v3/include" \
        "$repo/libstdc++-v3/include" \
        "$repo/libstdc++-v3/include/backward" \
        "$repo/libstdc++-v3/libsupc++"; do
        [ -d "$d" ] && flags="$flags -isystem $d"
    done
    echo "$flags"
}

BUGGY_CXX_FLAGS=$(get_cxx_flags "$BUILD_DIR" "$REPO_DIR")
REF_CXX_FLAGS=$(get_cxx_flags "$REF_BUILD_DIR" "$REPO_DIR")

# ── Parse dg directives from a source file ───────────────────────────────────
parse_dg_do() {
    grep -oP 'dg-do\s+\K(compile|run|link|assemble|preprocess)' "$1" 2>/dev/null | head -1
}

parse_dg_options() {
    local opts=""
    local val
    val=$(grep -oP 'dg-options\s+"\K[^"]+' "$1" 2>/dev/null | head -1)
    [[ -n "$val" ]] && opts="$val"
    # Parse dg-additional-options, filtering out non-x86 target-specific ones
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        local full_line
        full_line=$(grep -F "$line" "$1" 2>/dev/null | head -1)
        if echo "$full_line" | grep -qP '\{\s*target\s' 2>/dev/null; then
            if echo "$full_line" | grep -qP 'target\s+.*\b(x86_64|i.86)\b' 2>/dev/null; then
                opts="$opts $line"
            fi
        else
            opts="$opts $line"
        fi
    done <<< "$(grep -oP 'dg-additional-options\s+"\K[^"]+' "$1" 2>/dev/null)"
    # Handle dg-require-effective-target c++NN
    local cxx_std
    cxx_std=$(grep -oP 'dg-require-effective-target\s+c\+\+\K\d+' "$1" 2>/dev/null | head -1)
    if [[ -n "$cxx_std" ]] && ! echo "$opts" | grep -q -- "-std="; then
        opts="$opts -std=c++$cxx_std"
    fi
    # Handle dg-do ... { target c++NN }
    if ! echo "$opts" | grep -q -- "-std="; then
        local target_std
        target_std=$(grep -oP 'dg-do\s+\w+\s*\{[^}]*target\s+c\+\+\K\d+' "$1" 2>/dev/null | head -1)
        [[ -n "$target_std" ]] && opts="$opts -std=c++$target_std"
    fi
    echo "$opts"
}

detect_language() {
    local ext="${1##*.}"
    case "$ext" in
        c|h)                echo "c" ;;
        C|cc|cpp|cxx|hh|H)  echo "c++" ;;
        f|f90|f95|f03|f08|F90) echo "fortran" ;;
        *)                  echo "c" ;;
    esac
}

apply_optimization_override() {
    local flags="$1" override="$2"
    echo "$flags" | sed -E "s/-O[0-3sg]?/$override/g"
}

# ── Main test loop ───────────────────────────────────────────────────────────
FOUND_DIFF=0
IFS=',' read -ra CASES <<< "$TEST_CASES"
test_idx=0

for tc in "${CASES[@]}"; do
    tc=$(echo "$tc" | xargs)  # trim whitespace
    [[ -z "$tc" ]] && continue

    src_path="$REPO_DIR/$tc"
    if [[ ! -f "$src_path" ]]; then
        echo "[test$test_idx] ERROR: source file not found: $src_path" >&2
        test_idx=$((test_idx + 1))
        continue
    fi

    # Use mutant file if provided, but parse dg directives from the original
    compile_src="$src_path"
    if [[ -n "$MUTANT_FILE" && -f "$MUTANT_FILE" ]]; then
        compile_src="$WORKDIR/mutant_${test_idx}.src"
        cp "$MUTANT_FILE" "$compile_src"
    fi

    # Parse dg directives
    dg_do=$(parse_dg_do "$src_path")
    : "${dg_do:=compile}"
    flags=$(parse_dg_options "$src_path")

    # Apply optimization override
    if [[ -n "$OPT_OPTIONS" ]]; then
        flags=$(apply_optimization_override "$flags" "$OPT_OPTIONS")
    fi

    # Determine language and compiler
    lang=$(detect_language "$tc")
    if [[ "$lang" == "c++" ]]; then
        buggy_compiler="\"$BUGGY_CXX\" -B\"$BUILD_DIR/gcc\" $BUGGY_CXX_FLAGS"
        ref_compiler="\"$REF_CXX\" -B\"$REF_BUILD_DIR/gcc\" $REF_CXX_FLAGS"
    elif [[ "$lang" == "fortran" ]]; then
        buggy_compiler="\"$BUILD_DIR/gcc/gfortran\" -B\"$BUILD_DIR/gcc\""
        ref_compiler="\"$REF_BUILD_DIR/gcc/gfortran\" -B\"$REF_BUILD_DIR/gcc\""
    else
        buggy_compiler="\"$BUGGY_CC\" -B\"$BUILD_DIR/gcc\""
        ref_compiler="\"$REF_CC\" -B\"$REF_BUILD_DIR/gcc\""
    fi

    # Determine output mode and adjust flags
    case "$dg_do" in
        run)
            flags=$(echo "$flags" | sed 's/-S//g; s/-c//g')
            out_ext="exe"
            ;;
        link)
            flags=$(echo "$flags" | sed 's/-S//g; s/-c//g')
            out_ext="exe"
            ;;
        assemble)
            flags=$(echo "$flags" | sed 's/-S//g')
            echo "$flags" | grep -q -- '-c' || flags="$flags -c"
            out_ext="o"
            ;;
        *)  # compile
            flags=$(echo "$flags" | sed 's/-S//g')
            echo "$flags" | grep -q -- '-c' || flags="$flags -c"
            out_ext="o"
            ;;
    esac
    flags=$(echo "$flags" | xargs)  # normalize whitespace

    # Compile with both compilers
    set +e
    eval $buggy_compiler $flags "\"$compile_src\"" -o "$WORKDIR/buggy${test_idx}.$out_ext" \
        > "$WORKDIR/buggy${test_idx}.stdout" 2> "$WORKDIR/buggy${test_idx}.stderr"
    BUGGY_RC=$?
    eval $ref_compiler $flags "\"$compile_src\"" -o "$WORKDIR/ref${test_idx}.$out_ext" \
        > "$WORKDIR/ref${test_idx}.stdout" 2> "$WORKDIR/ref${test_idx}.stderr"
    REF_RC=$?
    set -e

    # 5-level comparison
    if [[ $BUGGY_RC -ne $REF_RC ]]; then
        echo "[test$test_idx] DIFF: compile exit code (buggy=$BUGGY_RC ref=$REF_RC)"
        FOUND_DIFF=1
    elif ! diff -q "$WORKDIR/buggy${test_idx}.stdout" "$WORKDIR/ref${test_idx}.stdout" >/dev/null 2>&1; then
        echo "[test$test_idx] DIFF: compile stdout"
        FOUND_DIFF=1
    elif ! diff -q "$WORKDIR/buggy${test_idx}.stderr" "$WORKDIR/ref${test_idx}.stderr" >/dev/null 2>&1; then
        echo "[test$test_idx] DIFF: compile stderr"
        FOUND_DIFF=1
    elif [[ -f "$WORKDIR/buggy${test_idx}.$out_ext" && -f "$WORKDIR/ref${test_idx}.$out_ext" ]] && \
         ! diff -q "$WORKDIR/buggy${test_idx}.$out_ext" "$WORKDIR/ref${test_idx}.$out_ext" >/dev/null 2>&1; then
        echo "[test$test_idx] DIFF: output file"
        FOUND_DIFF=1
    elif [[ "$dg_do" == "run" && -x "$WORKDIR/buggy${test_idx}.$out_ext" && -x "$WORKDIR/ref${test_idx}.$out_ext" ]]; then
        set +e
        timeout "$TIMEOUT" "$WORKDIR/buggy${test_idx}.$out_ext" \
            > "$WORKDIR/buggy${test_idx}_run.stdout" 2> "$WORKDIR/buggy${test_idx}_run.stderr"
        BUGGY_RUN_RC=$?
        timeout "$TIMEOUT" "$WORKDIR/ref${test_idx}.$out_ext" \
            > "$WORKDIR/ref${test_idx}_run.stdout" 2> "$WORKDIR/ref${test_idx}_run.stderr"
        REF_RUN_RC=$?
        set -e
        if [[ $BUGGY_RUN_RC -ne $REF_RUN_RC ]]; then
            echo "[test$test_idx] DIFF: runtime exit code (buggy=$BUGGY_RUN_RC ref=$REF_RUN_RC)"
            FOUND_DIFF=1
        elif ! diff -q "$WORKDIR/buggy${test_idx}_run.stdout" "$WORKDIR/ref${test_idx}_run.stdout" >/dev/null 2>&1; then
            echo "[test$test_idx] DIFF: runtime stdout"
            FOUND_DIFF=1
        elif ! diff -q "$WORKDIR/buggy${test_idx}_run.stderr" "$WORKDIR/ref${test_idx}_run.stderr" >/dev/null 2>&1; then
            echo "[test$test_idx] DIFF: runtime stderr"
            FOUND_DIFF=1
        else
            echo "[test$test_idx] SAME"
        fi
    else
        echo "[test$test_idx] SAME"
    fi

    test_idx=$((test_idx + 1))
done

if [[ $FOUND_DIFF -eq 1 ]]; then
    exit 1
fi
exit 0
