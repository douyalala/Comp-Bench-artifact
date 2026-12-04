#!/bin/bash
# Comp-Bench LLVM Test Script
#
# Runs a set of LLVM test cases via llvm-lit inside a Docker container.
# Parameterized version: accepts build dir and test case paths as CLI arguments
# so the same script works for both the standard build (/home/build) and the
# coverage-instrumented build (/home/build-cov).
#
# Usage:
#   ./test.sh --build-dir BUILD_DIR --test-cases CASES \
#             [--repo-dir REPO_DIR] [--log-dir LOG_DIR] \
#             [--mutant-file MUTANT_FILE] [--optimization-options OPTIONS]
#
# Arguments:
#   --build-dir           BUILD_DIR   Required. LLVM CMake build directory.
#   --test-cases          CASES       Required. Comma-separated repo-relative test paths.
#                                     Example: llvm/test/CodeGen/X86/foo.ll,clang/test/bar.c
#   --repo-dir            REPO_DIR    Optional. LLVM source directory (default: /home/llvm-project).
#   --log-dir             LOG_DIR     Optional. Log output directory (default: /home/test_log).
#   --mutant-file         MUTANT_FILE Optional. Path to a mutant file; its content replaces
#                                     the test source file before each test run and is restored
#                                     afterwards.
#   --optimization-options OPTIONS    Optional. Optimization options (e.g. -O2) to inject into
#                                     every RUN: line that invokes llc/clang/opt.
#
# Exit codes:
#   0 – all tests passed
#   1 – one or more tests failed
#   2 – bad arguments / pre-condition failure

COLOR_GREEN='\033[0;32m'
COLOR_RED='\033[0;31m'
COLOR_YELLOW='\033[0;33m'
COLOR_RESET='\033[0m'

print_msg()   { echo -e "${1}[INFO] ${2}${COLOR_RESET}"; }
print_error() { echo -e "${COLOR_RED}[ERROR] ${1}${COLOR_RESET}" >&2; }

usage() {
    cat >&2 <<'USAGE'
Usage:
    ./test.sh --build-dir BUILD_DIR --test-cases CASES \
              [--repo-dir REPO_DIR] [--log-dir LOG_DIR] \
              [--mutant-file MUTANT_FILE] [--optimization-options OPTIONS]

Arguments:
    --build-dir           BUILD_DIR    Required. LLVM CMake build directory.
    --test-cases          CASES        Required. Comma-separated repo-relative test paths.
    --repo-dir            REPO_DIR     Optional. LLVM source dir (default: /home/llvm-project).
    --log-dir             LOG_DIR      Optional. Log output dir (default: /home/test_log).
    --mutant-file         MUTANT_FILE  Optional. Mutant file whose content replaces the test
                                       source file before each run; restored afterwards.
    --optimization-options OPTIONS     Optional. Optimization options (e.g. -O2) injected into
                                       RUN: lines that use llc/clang/opt; use = syntax when
                                       value starts with '-' (--optimization-options=-O2).
    --help, -h                         Show this help.
USAGE
}

# ── Argument parsing ─────────────────────────────────────────────────────────
REPO_DIR="/home/llvm-project"
BUILD_DIR=""
LOG_DIR="/home/test_log"
TEST_CASES=""
MUTANT_FILE=""
OPTIMIZATION_OPTIONS=""
TIMEOUT=""
REF_BUILD_DIR=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo-dir)              REPO_DIR="${2:-}";             shift 2 ;;
        --build-dir)             BUILD_DIR="${2:-}";            shift 2 ;;
        --test-cases)            TEST_CASES="${2:-}";           shift 2 ;;
        --log-dir)               LOG_DIR="${2:-}";              shift 2 ;;
        --mutant-file)           MUTANT_FILE="${2:-}";          shift 2 ;;
        --optimization-options)  OPTIMIZATION_OPTIONS="${2:-}"; shift 2 ;;
        --timeout)               TIMEOUT="${2:-}";              shift 2 ;;
        --ref-build-dir)         REF_BUILD_DIR="${2:-}";        shift 2 ;;
        -h|--help)               usage; exit 0 ;;
        *) echo "[ERROR] Unknown argument: $1" >&2; usage; exit 2 ;;
    esac
done

if [[ -z "$BUILD_DIR" || -z "$TEST_CASES" ]]; then
    echo "[ERROR] --build-dir and --test-cases are required" >&2
    usage; exit 2
fi

mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/test.log"

# ── Pre-condition checks ──────────────────────────────────────────────────────

# Ensure "python" is available (early LLVM llvm-lit uses #!/usr/bin/env python)
if ! command -v python &>/dev/null && command -v python3 &>/dev/null; then
    ln -sf "$(command -v python3)" /usr/bin/python
fi

# Early llvm-lit only recognises "lit.cfg", not "lit.cfg.py".
# If comp-bench test dirs have lit.cfg.py but no lit.cfg, copy it so
# the old discovery code finds the standalone config before walking up
# to the parent clang/test/lit.cfg (which needs a full site config).
for _tc in ${TEST_CASES//,/ }; do
    _tc_dir="$REPO_DIR/$(dirname "$_tc")"
    while [[ "$_tc_dir" != "$REPO_DIR" && "$_tc_dir" != "/" ]]; do
        if [[ -f "$_tc_dir/lit.cfg.py" && ! -f "$_tc_dir/lit.cfg" ]]; then
            cp "$_tc_dir/lit.cfg.py" "$_tc_dir/lit.cfg"
        fi
        _tc_dir="$(dirname "$_tc_dir")"
    done
done

if [[ ! -d "$BUILD_DIR" ]]; then
    print_error "Build directory does not exist: $BUILD_DIR"
    exit 1
fi

# ── Helper functions ──────────────────────────────────────────────────────────

# Choose lit invocation: prefer built binary, fall back to python3 -m lit
choose_lit_invocation() {
    local lit_bin="$BUILD_DIR/bin/llvm-lit"
    if [[ -x "$lit_bin" ]]; then
        echo "$lit_bin"
    else
        echo "python3 -m lit"
    fi
}

# Resolve test path: use file if it exists, else parent dir, else repo root
ensure_lit_target_path() {
    local testsuite_rel="$1"
    local p="$REPO_DIR/$testsuite_rel"
    if [[ -e "$p" ]]; then
        echo "$p"
    else
        local parent
        parent="$(dirname "$p")"
        if [[ -n "$parent" && -e "$parent" ]]; then
            echo "$parent"
        else
            echo "$REPO_DIR"
        fi
    fi
}

# Parse lit output to determine PASS/FAIL/UNKNOWN
parse_lit_status() {
    local log_file="$1"

    if [[ ! -f "$log_file" ]]; then
        echo "UNKNOWN"
        return
    fi

    local content
    content=$(cat "$log_file")

    # 1) Per-test result lines
    if echo "$content" | grep -qiE '^\s*(FAIL|XPASS)\s*:'; then
        echo "FAIL"
        return
    fi

    if echo "$content" | grep -qiE '^\s*(PASS|XFAIL|UNSUPPORTED|SKIPPED)\s*:'; then
        echo "PASS"
        return
    fi

    # 2) Summary keywords
    local sl
    sl=$(echo "$content" | tr '[:upper:]' '[:lower:]')

    if echo "$sl"      | grep -q "failing tests:"          || \
       echo "$sl"      | grep -q "unexpected failures"      || \
       echo "$content" | grep -qiE '^\s*fail:\s'           || \
       echo "$content" | grep -qiE 'failed tests\s*\([0-9]+\)\s*:' || \
       echo "$content" | grep -qiE '^\s*failed\s*:\s*[0-9]+' || \
       echo "$content" | grep -qiE 'unexpected passes\s*:\s*[0-9]+'; then
        echo "FAIL"
        return
    fi

    if echo "$sl"      | grep -q "all tests passed" || \
       echo "$content" | grep -qiE '^\s*passed\s*:\s*[0-9]+'; then
        echo "PASS"
        return
    fi

    # 3) RET_CODE marker written by run_one_lit_test
    local ret_code
    ret_code=$(echo "$content" | grep -oE 'RET_CODE=[0-9]+' | head -1 | cut -d= -f2)
    if [[ -n "$ret_code" ]]; then
        [[ "$ret_code" == "0" ]] && echo "PASS" || echo "FAIL"
        return
    fi

    # 4) Obvious error patterns
    if echo "$sl" | grep -qE '(error:|exception|traceback|no such file or directory)'; then
        echo "FAIL"
        return
    fi

    echo "UNKNOWN"
}

# ── Mutant / optimization helpers ────────────────────────────────────────────

# Backup target_file and replace its content with mutant_file.
# Prints the backup path (caller must capture and pass to restore_test_file).
replace_with_mutant_content() {
    local target_file="$1"
    local mutant_file="$2"
    local backup_file="${target_file}.cb_backup_$$"
    cp "$target_file" "$backup_file"
    cp "$mutant_file" "$target_file"
    echo "$backup_file"
}

# Restore target_file from backup and remove the backup.
restore_test_file() {
    local target_file="$1"
    local backup_file="$2"
    mv "$backup_file" "$target_file"
}

# Rewrite RUN: lines in test_file to replace or inject the given -O options.
# Targets: llc, clang, clang++, opt, and %clang* substitutions.
# mlir-opt and FileCheck are left unchanged.
inject_optimization_into_run_lines() {
    local test_file="$1"
    local opt_options="$2"

    python3 - "$test_file" "$opt_options" <<'PYEOF'
import sys, re

test_file   = sys.argv[1]
opt_options = sys.argv[2]

# Tools that accept -O flags
opt_tools_re = re.compile(r'\b(llc|clang\+{0,2}|opt|%clang(?:_cc1|_cl|_cpp|_as)?)\b')
o_flag_re    = re.compile(r'-O[0-9sSzg]\b')

with open(test_file, encoding='utf-8') as f:
    lines = f.readlines()

new_lines = []
for line in lines:
    # Match RUN: directive (handles ; // # comment styles)
    run_match = re.match(r'^([;#/]*\s*RUN:\s*)(.*)', line)
    if run_match and opt_tools_re.search(run_match.group(2)):
        prefix = run_match.group(1)
        body   = run_match.group(2)
        if o_flag_re.search(body):
            # Replace the first -O flag; remove any subsequent duplicates
            replaced = [False]
            def replace_o(m):
                if not replaced[0]:
                    replaced[0] = True
                    return opt_options
                return ''
            body = o_flag_re.sub(replace_o, body)
        else:
            # No -O flag: inject immediately after the first matching tool
            body = opt_tools_re.sub(
                lambda m: m.group(0) + ' ' + opt_options, body, count=1
            )
        line = prefix + body
    new_lines.append(line)

with open(test_file, 'w', encoding='utf-8') as f:
    f.writelines(new_lines)
PYEOF
}

# Run a single lit test and write output to log_file
run_one_lit_test() {
    local testsuite_rel="$1"
    local out_log="$2"

    # Ensure build tools (llvm-config, FileCheck, etc.) are in PATH.
    # Early LLVM lit.cfg looks up llvm-config to find the build tree.
    export PATH="$BUILD_DIR/bin:$PATH"

    local lit_inv
    lit_inv=$(choose_lit_invocation)

    local target_path
    target_path=$(ensure_lit_target_path "$testsuite_rel")

    # Build lit flags — older versions may not support --show-skipped
    local lit_flags="-v -j 8 -q --show-unsupported --show-xfail"
    if $lit_inv --help 2>&1 | grep -q -- '--show-skipped'; then
        lit_flags="$lit_flags --show-skipped"
    fi
    local cmd="$lit_inv $lit_flags \"$target_path\""

    # Wrap with timeout if --timeout was specified
    if [[ -n "$TIMEOUT" ]]; then
        cmd="timeout --foreground --signal=KILL --kill-after=5 $TIMEOUT $cmd"
    fi

    {
        echo "=== LIT ==="
        echo "$cmd"
        echo ""
    } > "$out_log"

    local tmp_stdout tmp_stderr
    tmp_stdout=$(mktemp)
    tmp_stderr=$(mktemp)

    local ret_code
    set +e
    (cd "$BUILD_DIR" && eval "$cmd" > "$tmp_stdout" 2> "$tmp_stderr")
    ret_code=$?
    set -e

    cat "$tmp_stdout" >> "$out_log"
    if [[ -s "$tmp_stderr" ]]; then
        echo "" >> "$out_log"
        echo "=== STDERR ===" >> "$out_log"
        cat "$tmp_stderr" >> "$out_log"
    fi
    echo "" >> "$out_log"
    echo "RET_CODE=$ret_code" >> "$out_log"

    rm -f "$tmp_stdout" "$tmp_stderr"
    return $ret_code
}

# ── Run tests ─────────────────────────────────────────────────────────────────
print_msg "$COLOR_GREEN" "============ LLVM Test Process ============"
print_msg "$COLOR_GREEN" "Source dir : $REPO_DIR"
print_msg "$COLOR_GREEN" "Build dir  : $BUILD_DIR"
print_msg "$COLOR_GREEN" "Log dir    : $LOG_DIR"
[[ -n "$MUTANT_FILE" ]]          && print_msg "$COLOR_YELLOW" "Mutant file         : $MUTANT_FILE"
[[ -n "$OPTIMIZATION_OPTIONS" ]] && print_msg "$COLOR_YELLOW" "Optimization options: $OPTIMIZATION_OPTIONS"
[[ -n "$TIMEOUT" ]]              && print_msg "$COLOR_YELLOW" "Timeout             : ${TIMEOUT}s"
[[ -n "$REF_BUILD_DIR" ]]        && print_msg "$COLOR_YELLOW" "Ref build dir       : $REF_BUILD_DIR"

# Export env vars for diff test runner (_comp_bench_diff_test.sh)
export COMP_BENCH_BUILD_DIR="$BUILD_DIR"
if [[ -n "$REF_BUILD_DIR" ]]; then
    export COMP_BENCH_REF_DIR="$REF_BUILD_DIR"

    # lit sanitises the subprocess environment — env vars set here are NOT
    # automatically visible to test scripts.  Append config.environment
    # entries to every lit.cfg.py / lit.cfg that contains %diff_run so
    # _comp_bench_diff_test.sh can read the build directories.
    _env_snippet=$(cat <<'LITEOF'

# [comp-bench] pass build dirs to diff test scripts
import os as _os
for _v in ('COMP_BENCH_BUILD_DIR', 'COMP_BENCH_REF_DIR'):
    if _v in _os.environ:
        config.environment[_v] = _os.environ[_v]
LITEOF
)
    for _tc in ${TEST_CASES//,/ }; do
        _tc_dir="$REPO_DIR/$(dirname "$_tc")"
        while [[ "$_tc_dir" != "$REPO_DIR" && "$_tc_dir" != "/" ]]; do
            for _cfg in "$_tc_dir/lit.cfg.py" "$_tc_dir/lit.cfg"; do
                if [[ -f "$_cfg" ]] && grep -q 'diff_run' "$_cfg" && ! grep -q 'COMP_BENCH_BUILD_DIR' "$_cfg"; then
                    echo "$_env_snippet" >> "$_cfg"
                    print_msg "$COLOR_YELLOW" "Injected env passthrough into $_cfg"
                fi
            done
            _tc_dir="$(dirname "$_tc_dir")"
        done
    done
fi

# Convert comma-separated string to array
IFS=',' read -ra TEST_CASES_ARRAY <<< "$TEST_CASES"

print_msg "$COLOR_GREEN" "Test cases : ${#TEST_CASES_ARRAY[@]}"

# Initialise summary log
> "$LOG_FILE"

overall_status="PASS"
passed_count=0
failed_count=0

print_msg "$COLOR_GREEN" "Starting test case execution ..."

for test_case in "${TEST_CASES_ARRAY[@]}"; do
    # Trim whitespace
    test_case="${test_case#"${test_case%%[![:space:]]*}"}"
    test_case="${test_case%"${test_case##*[![:space:]]}"}"
    [[ -z "$test_case" ]] && continue

    print_msg "$COLOR_GREEN" "Test: $test_case"

    safe_name="$(echo "$test_case" | tr '/' '_' | tr ' ' '_' | tr '.' '_')"
    test_log="$LOG_DIR/test_${safe_name}.log"

    # ── Recover from interrupted previous run ─────────────────────────────────
    actual_test_file="$REPO_DIR/$test_case"
    original_backup=""
    stale_backup="${actual_test_file}.original_backup"
    if [[ -f "$stale_backup" ]]; then
        print_msg "$COLOR_YELLOW" "Restoring test file from stale backup (previous run was interrupted): $stale_backup"
        mv "$stale_backup" "$actual_test_file"
    fi

    # ── Mutant / optimization preprocessing ──────────────────────────────────
    if [[ -n "$MUTANT_FILE" ]]; then
        if [[ ! -f "$actual_test_file" ]]; then
            print_error "Test file not found for mutant substitution: $actual_test_file"
            failed_count=$((failed_count + 1))
            overall_status="FAIL"
            continue
        fi
        original_backup=$(replace_with_mutant_content "$actual_test_file" "$MUTANT_FILE")
    elif [[ -n "$OPTIMIZATION_OPTIONS" ]]; then
        # No mutant but optimization injection still needs a backup to restore from
        if [[ ! -f "$actual_test_file" ]]; then
            print_error "Test file not found for optimization injection: $actual_test_file"
            failed_count=$((failed_count + 1))
            overall_status="FAIL"
            continue
        fi
        original_backup="${actual_test_file}.cb_backup_$$"
        cp "$actual_test_file" "$original_backup"
    fi

    if [[ -n "$OPTIMIZATION_OPTIONS" && -n "$original_backup" ]]; then
        inject_optimization_into_run_lines "$actual_test_file" "$OPTIMIZATION_OPTIONS"
    fi
    # ─────────────────────────────────────────────────────────────────────────

    run_one_lit_test "$test_case" "$test_log" || true
    lit_rc=$?

    # ── Detect timeout ────────────────────────────────────────────────────────
    # timeout(1) returns 124 on expiry; with --signal=KILL it may return 137.
    if [[ -n "$TIMEOUT" && ($lit_rc -eq 124 || $lit_rc -eq 137) ]]; then
        print_msg "$COLOR_YELLOW" "  Test timed out (exit code $lit_rc)"
    fi

    # ── Restore original test file ────────────────────────────────────────────
    if [[ -n "$original_backup" ]]; then
        restore_test_file "$actual_test_file" "$original_backup"
        original_backup=""
    fi
    # ─────────────────────────────────────────────────────────────────────────

    status=$(parse_lit_status "$test_log")

    {
        echo "========================================"
        echo "TEST: $test_case"
        echo "STATUS: $status"
        echo "========================================"
        cat "$test_log"
        echo ""
    } >> "$LOG_FILE"

    rm -f "$test_log"

    if [[ "$status" == "PASS" ]]; then
        print_msg "$COLOR_GREEN" "  Result: PASS"
        passed_count=$((passed_count + 1))
    else
        print_msg "$COLOR_RED"   "  Result: $status"
        failed_count=$((failed_count + 1))
        overall_status="FAIL"
    fi
done

print_msg "$COLOR_GREEN" "============ Test Completed ============"
print_msg "$COLOR_GREEN" "Passed: $passed_count / ${#TEST_CASES_ARRAY[@]}"
print_msg "$COLOR_GREEN" "Failed: $failed_count / ${#TEST_CASES_ARRAY[@]}"

if [[ "$overall_status" == "FAIL" ]]; then
    echo "TEST FAILED: One or more tests failed" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 1
else
    echo "TEST SUCCESS: All tests passed" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 0
fi
