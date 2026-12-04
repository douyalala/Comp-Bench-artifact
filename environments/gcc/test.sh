#!/bin/bash
# Comp-Bench GCC Test Script
#
# Runs a set of GCC test cases via DejaGNU inside a Docker container.
# Parameterized version of test_for_json.sh: accepts build dir and test case
# paths as CLI arguments so the same script works for both the standard build
# (/home/build) and the coverage-instrumented build (/home/build-cov).
#
# Usage:
#   ./test.sh --build-dir BUILD_DIR --test-cases CASES \
#             [--repo-dir REPO_DIR] [--log-dir LOG_DIR] \
#             [--mutant-file MUTANT_FILE] [--optimization-options OPTIONS]
#
# Arguments:
#   --build-dir  BUILD_DIR         Required. GCC out-of-tree build directory.
#   --test-cases CASES             Required. Comma-separated repo-relative test paths.
#                                  Example: gcc/testsuite/gcc.dg/pr121398.c
#   --repo-dir   REPO_DIR          Optional. GCC source directory (default: /home/gcc).
#   --log-dir    LOG_DIR           Optional. Log output directory (default: /home/test_log).
#   --mutant-file MUTANT_FILE      Optional. Path to a mutant file whose content replaces
#                                  each test source file before running. Restored after.
#   --optimization-options OPTIONS Optional. Optimization flags (e.g. "-O2") injected
#                                  into every gcc invocation via the optimization wrapper.
#
# Exit codes:
#   0 – all tests passed
#   1 – one or more tests failed
#   2 – bad arguments / pre-condition failure

# Log functions
log_info() {
    echo "[INFO] $1" >> "$LOG_FILE"
}

log_error() {
    echo "[ERROR] $1" >> "$LOG_FILE"
}

# Safe command execution in set -e environment
run_cmd() {
    local restore_errexit=0
    case "$-" in *e*) restore_errexit=1 ;; esac
    set +e
    "$@"
    local rc=$?
    if [[ $restore_errexit -eq 1 ]]; then set -e; else set +e; fi
    return $rc
}

usage() {
    cat >&2 <<'USAGE'
Usage:
    ./test.sh --build-dir BUILD_DIR --test-cases CASES \
              [--repo-dir REPO_DIR] [--log-dir LOG_DIR] \
              [--mutant-file MUTANT_FILE] [--optimization-options OPTIONS]

Arguments:
    --build-dir  BUILD_DIR         Required. GCC out-of-tree build directory.
    --test-cases CASES             Required. Comma-separated repo-relative test paths.
    --repo-dir   REPO_DIR          Optional. GCC source directory (default: /home/gcc).
    --log-dir    LOG_DIR           Optional. Log output directory (default: /home/test_log).
    --mutant-file MUTANT_FILE      Optional. Mutant file content replaces each test source
                                   file before running; original is restored after.
    --optimization-options OPTIONS Optional. Optimization flags injected via gcc wrapper
                                   (e.g. "-O2" or "-O2 -fdump-tree-optimized").
    --help, -h                     Show this help.
USAGE
}

# ── Argument parsing ─────────────────────────────────────────────────────────
REPO_DIR="/home/gcc"
BUILD_DIR=""
LOG_DIR="/home/test_log"
TEST_CASES=""
MUTANT_FILE=""
OPTIMIZATION_OPTIONS=""
TIMEOUT=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo-dir)            REPO_DIR="${2:-}";             shift 2 ;;
        --build-dir)           BUILD_DIR="${2:-}";            shift 2 ;;
        --test-cases)          TEST_CASES="${2:-}";           shift 2 ;;
        --log-dir)             LOG_DIR="${2:-}";              shift 2 ;;
        --mutant-file)         MUTANT_FILE="${2:-}";          shift 2 ;;
        --optimization-options) OPTIMIZATION_OPTIONS="${2:-}"; shift 2 ;;
        --timeout)             TIMEOUT="${2:-}";              shift 2 ;;
        -h|--help)    usage; exit 0 ;;
        *) echo "[ERROR] Unknown argument: $1" >&2; usage; exit 2 ;;
    esac
done

if [[ -z "$BUILD_DIR" || -z "$TEST_CASES" ]]; then
    echo "[ERROR] --build-dir and --test-cases are required" >&2
    usage; exit 2
fi

mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/test.log"

# Initialize log file
{
    echo "=== GCC Test Process Started ==="
    echo "Time: $(date)"
    echo "Source directory: $REPO_DIR"
    echo "Build directory: $BUILD_DIR"
    echo "Log directory: $LOG_DIR"
    echo "Test cases: $TEST_CASES"
    echo "Mutant file: ${MUTANT_FILE:-<none>}"
    echo "Optimization options: ${OPTIMIZATION_OPTIONS:-<none>}"
    echo ""
} > "$LOG_FILE"

# ── Pre-condition checks ──────────────────────────────────────────────────────
if [[ ! -d "$BUILD_DIR" ]]; then
    log_error "Build directory does not exist: $BUILD_DIR"
    echo "TEST FAILED: Build directory not found" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 1
fi

if [[ ! -x "$BUILD_DIR/gcc/xgcc" ]]; then
    log_error "GCC executable not found in build directory: $BUILD_DIR/gcc/xgcc"
    echo "TEST FAILED: GCC executable not found" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 1
fi

# ── Helper functions ──────────────────────────────────────────────────────────

parse_test_result() {
    local sum_file="$1"

    if [[ ! -f "$sum_file" ]]; then
        echo "UNKNOWN:0:0:0:0:0:0"
        return
    fi

    local unexpected_failures=0
    local expected_failures=0
    local expected_passes=0
    local unexpected_passes=0
    local unsupported=0
    local unresolved=0

    while IFS= read -r line; do
        line=$(echo "$line" | xargs)
        case "$line" in
            "# of unexpected failures"*)
                unexpected_failures=$(echo "$line" | awk '{print $NF}') ;;
            "# of expected failures"*)
                expected_failures=$(echo "$line" | awk '{print $NF}') ;;
            "# of expected passes"*)
                expected_passes=$(echo "$line" | awk '{print $NF}') ;;
            "# of unexpected passes"*)
                unexpected_passes=$(echo "$line" | awk '{print $NF}') ;;
            "# of unsupported tests"*)
                unsupported=$(echo "$line" | awk '{print $NF}') ;;
            "# of unresolved testcases"*)
                unresolved=$(echo "$line" | awk '{print $NF}') ;;
        esac
    done < "$sum_file"

    local total_tests=$((expected_passes + unexpected_passes + expected_failures + unexpected_failures))
    local status="UNKNOWN"

    if [[ $total_tests -eq 0 ]]; then
        status="UNKNOWN"
    elif [[ $unexpected_failures -gt 0 || $unexpected_passes -gt 0 ]]; then
        status="FAIL"
    else
        status="PASS"
    fi

    echo "${status}:${expected_passes}:${unexpected_passes}:${expected_failures}:${unexpected_failures}:${unsupported}:${unresolved}"
}

get_target_alias() {
    local build_dir="$1"
    if [[ -x "$build_dir/gcc/xgcc" ]]; then
        "$build_dir/gcc/xgcc" -dumpmachine 2>/dev/null
    else
        gcc -dumpmachine 2>/dev/null
    fi
}

find_upward_exp() {
    local repo_rel="$1"
    local cur="$REPO_DIR/$(dirname "$repo_rel")"
    while [[ "$cur" != "." && "$cur" != "/" && "$cur" != "$REPO_DIR" ]]; do
        local f
        f=$(find "$cur" -maxdepth 1 -type f -name "*.exp" | head -n 1)
        if [[ -n "$f" ]]; then
            basename "$f"
            return 0
        fi
        cur=$(dirname "$cur")
    done
    echo ""
    return 1
}

detect_component_and_tool() {
    local build_dir="$1"
    local repo_rel="$2"

    local -A gcc_testsuite_configs=(
        ["g++.dg"]="g++:check-gcc-c++:g++/g++.sum"
        ["g++.target"]="g++:check-gcc-c++:g++/g++.sum"
        ["g++.old-deja"]="g++:check-gcc-c++:g++/g++.sum"
        ["gm2"]="gm2:check-m2:gm2/gm2.sum"
        ["gm2.dg"]="gm2:check-m2:gm2/gm2.sum"
        ["ada"]="gnat:check-ada:ada/ada.sum"
        ["gnat.dg"]="gnat:check-ada:gnat/gnat.sum"
        ["gfortran.dg"]="gfortran:check-gcc-fortran:gfortran/gfortran.sum"
        ["gfortran.target"]="gfortran:check-gcc-fortran:gfortran/gfortran.sum"
        ["gfortran.fortran-torture"]="gfortran:check-gcc-fortran:gfortran/gfortran.sum"
        ["go"]="gccgo:check-gcc-go:go/go.sum"
        ["go.dg"]="gccgo:check-gcc-go:go/go.sum"
        ["go.go-torture"]="gccgo:check-gcc-go:go/go.sum"
        ["go.test"]="gccgo:check-gcc-go:go/go.sum"
        ["d"]="gdc:check-d:d/d.sum"
        ["gdc.dg"]="gdc:check-d:gdc/gdc.sum"
        ["gdc.test"]="gdc:check-d:gdc/gdc.sum"
        ["rust"]="gccrs:check-rust:rust/rust.sum"
        ["cobol"]="gcobol:check-cobol:cobol/cobol.sum"
        ["cobol.dg"]="gcobol:check-cobol:cobol/cobol.sum"
        ["objc"]="gcc:check-objc:objc/objc.sum"
        ["objc.dg"]="gcc:check-objc:objc/objc.sum"
        ["objc-obj-c++-shared"]="gcc:check-objc:objc/objc.sum"
        ["obj-c++"]="g++:check-obj-c++:obj-c++/obj-c++.sum"
        ["obj-c++.dg"]="g++:check-obj-c++:obj-c++/obj-c++.sum"
        ["jit"]="gcc:check-jit:jit/jit.sum"
        ["jit.dg"]="gcc:check-jit:jit/jit.sum"
        ["gomp"]="gcc:check-gcc:gcc/gcc.sum"
        ["goacc"]="gcc:check-gcc:gcc/gcc.sum"
        ["gcc.dg"]="gcc:check-gcc:gcc/gcc.sum"
        ["gcc.target"]="gcc:check-gcc:gcc/gcc.sum"
        ["gcc.c-torture"]="gcc:check-gcc:gcc/gcc.sum"
        ["gcc.misc-tests"]="gcc:check-gcc:gcc/gcc.sum"
        ["gcc.src"]="gcc:check-gcc:gcc/gcc.sum"
        ["gcc.dg-selftests"]="gcc:check-gcc:gcc/gcc.sum"
        ["c-c++-common"]="gcc:check-gcc:gcc/gcc.sum"
        ["selftests"]="gcc:check-gcc:gcc/gcc.sum"
        ["sarif-replay.dg"]="gcc:check-gcc:gcc/gcc.sum"
        ["libgdiagnostics.dg"]="gcc:check-gcc:gcc/gcc.sum"
    )

    local -A runtime_lib_configs=(
        ["libgomp"]="libgomp:check-target-libgomp:libgomp/libgomp.sum"
        ["libgm2"]="libgm2:check-target-libgm2:libgm2/libgm2.sum"
        ["libgfortran"]="libgfortran:check-target-libgfortran:libgfortran/libgfortran.sum"
        ["libstdc++-v3"]="libstdc++:check-target-libstdc++-v3:libstdc++-v3/libstdc++.sum"
        ["libgo"]="libgo:check-target-libgo:libgo/libgo.sum"
        ["libphobos"]="libphobos:check-target-libphobos:libphobos/libphobos.sum"
        ["libgrust"]="libgrust:check-target-libgrust:libgrust/libgrust.sum"
        ["libada"]="libada:check-target-libada:libada/libada.sum"
        ["libatomic"]="libatomic:check-target-libatomic:libatomic/libatomic.sum"
        ["libbacktrace"]="libbacktrace:check-target-libbacktrace:libbacktrace/libbacktrace.sum"
        ["libffi"]="libffi:check-target-libffi:libffi/libffi.sum"
        ["libgcobol"]="libgcobol:check-target-libgcobol:libgcobol/libgcobol.sum"
        ["libobjc"]="libobjc:check-target-libobjc:libobjc/libobjc.sum"
        ["libquadmath"]="libquadmath:check-target-libquadmath:libquadmath/libquadmath.sum"
        ["libsanitizer"]="libsanitizer:check-target-libsanitizer:libsanitizer/libsanitizer.sum"
        ["libssp"]="libssp:check-target-libssp:libssp/libssp.sum"
        ["libtermcap"]="libtermcap:check-target-libtermcap:libtermcap/libtermcap.sum"
        ["libvtv"]="libvtv:check-target-libvtv:libvtv/libvtv.sum"
        ["libitm"]="libitm:check-target-libitm:libitm/libitm.sum"
        ["libgcc"]="libgcc:check-target-libgcc:libgcc/libgcc.sum"
        ["libgccjit"]="libgccjit:check-target-libgccjit:libgccjit/libgccjit.sum"
        ["libgccjit-tests"]="libgccjit:check-target-libgccjit:libgccjit/libgccjit.sum"
        ["libgccjit-testsuite"]="libgccjit:check-target-libgccjit:libgccjit/libgccjit.sum"
    )

    local -A toolchain_configs=(
        ["bfd"]="bfd:check-bfd:bfd/bfd.sum"
        ["binutils"]="binutils:check-binutils:binutils/binutils.sum"
        ["gas"]="gas:check-gas:gas/gas.sum"
        ["gold"]="gold:check-gold:gold/gold.sum"
        ["ld"]="ld:check-ld:ld/ld.sum"
        ["gprof"]="gprof:check-gprof:gprof/gprof.sum"
        ["opcodes"]="opcodes:check-opcodes:opcodes/opcodes.sum"
        ["sim"]="sim:check-sim:sim/sim.sum"
        ["gdb"]="gdb:check-gdb:gdb/gdb.sum"
    )

    if [[ "$repo_rel" == gcc/testsuite/* ]]; then
        COMPONENT="gcc"
        local tpath="${repo_rel#gcc/testsuite/}"

        local found_config=""
        for pattern in "${!gcc_testsuite_configs[@]}"; do
            if [[ "$tpath" == ${pattern}/* ]]; then
                found_config="${gcc_testsuite_configs[$pattern]}"
                break
            fi
        done

        if [[ -n "$found_config" ]]; then
            IFS=':' read -r TOOL MAKE_TARGET sum_suffix <<< "$found_config"
            SUM_PATH="$build_dir/gcc/testsuite/$sum_suffix"
        else
            TOOL="gcc"
            MAKE_TARGET="check-gcc"
            SUM_PATH="$build_dir/gcc/testsuite/gcc/gcc.sum"
        fi

    elif [[ "$repo_rel" == */testsuite/* ]]; then
        local component="${repo_rel%%/testsuite/*}"
        component="${component##*/}"

        if [[ -n "${runtime_lib_configs[$component]}" ]]; then
            IFS=':' read -r TOOL MAKE_TARGET sum_suffix <<< "${runtime_lib_configs[$component]}"
            COMPONENT="$component"

            local tgt_alias
            tgt_alias="$(get_target_alias "$build_dir")"
            if [[ -n "$tgt_alias" && -d "$build_dir/$tgt_alias/$sum_suffix" ]]; then
                SUM_PATH="$build_dir/$tgt_alias/$sum_suffix"
            else
                SUM_PATH="$build_dir/$sum_suffix"
            fi

        elif [[ -n "${toolchain_configs[$component]}" ]]; then
            IFS=':' read -r TOOL MAKE_TARGET sum_suffix <<< "${toolchain_configs[$component]}"
            COMPONENT="$component"
            SUM_PATH="$build_dir/$sum_suffix"

        else
            COMPONENT="gcc"
            TOOL="gcc"
            MAKE_TARGET="check-gcc"
            SUM_PATH="$build_dir/gcc/testsuite/gcc/gcc.sum"
        fi

    else
        COMPONENT="gcc"
        TOOL="gcc"
        MAKE_TARGET="check-gcc"
        SUM_PATH="$build_dir/gcc/testsuite/gcc/gcc.sum"
    fi
}

get_test_file_type() {
    local repo_rel="$1"
    local ext="${repo_rel##*.}"
    case "$ext" in
        "c")                    echo "c" ;;
        "cc"|"cpp"|"cxx"|"c++") echo "c++" ;;
        "mod")                  echo "gm2" ;;
        "adb"|"ads")            echo "ada" ;;
        "f"|"f90"|"f95"|"f03"|"f08") echo "fortran" ;;
        "go")                   echo "go" ;;
        "d")                    echo "d" ;;
        "rs")                   echo "rust" ;;
        "cob"|"cbl")            echo "cobol" ;;
        "m")                    echo "objc" ;;
        "mm")                   echo "obj-c++" ;;
        *)                      echo "unknown" ;;
    esac
}

compute_exp_and_arg() {
    local repo_rel="$1"
    local troot="${repo_rel#*/testsuite/}"
    local base="$(basename "$troot")"

    EXP_NAME=""
    EXP_ARG_MAIN=""
    EXP_ARG_ALT=""

    case "$COMPONENT" in
        "gcc")
            local -A gcc_harness_map=(
                ["gomp"]="gomp.exp"
                ["goacc"]="goacc.exp"
                ["gm2"]="gm2.exp"
                ["ada"]="ada.exp"
                ["gfortran"]="gfortran.exp"
                ["go"]="go.exp"
                ["d"]="d.exp"
                ["rust"]="rust.exp"
                ["cobol"]="cobol.exp"
                ["objc"]="objc.exp"
                ["obj-c++"]="obj-c++.exp"
                ["jit"]="jit.exp"
            )

            for pattern in "${!gcc_harness_map[@]}"; do
                if [[ "$troot" == *"/$pattern/"* ]]; then
                    EXP_NAME="${gcc_harness_map[$pattern]}"
                    EXP_ARG_MAIN="$base"
                    return
                fi
            done

            local uexp
            uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" ]]; then
                EXP_NAME="$uexp"
                EXP_ARG_MAIN="$base"
                return
            fi

            EXP_NAME="dg.exp"
            case "$troot" in
                gcc.dg/*)       EXP_ARG_MAIN="${troot#gcc.dg/}" ;;
                g++.dg/*)       EXP_ARG_MAIN="${troot#g++.dg/}" ;;
                c-c++-common/*) EXP_ARG_MAIN="$troot" ;;
                *)              EXP_ARG_MAIN="$troot" ;;
            esac
            return
            ;;

        "libgomp")
            local uexp
            uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "libgomp.exp" ]]; then
                EXP_NAME="$uexp"
                if [[ "$uexp" == "oacc-c-c++.exp" ]]; then
                    EXP_ARG_MAIN="$base"; EXP_ARG_ALT="$troot"
                else
                    EXP_ARG_MAIN="$base"
                fi
                return
            fi
            case "$troot" in
                libgomp.oacc-c++/*)          EXP_NAME="c++.exp";        EXP_ARG_MAIN="$base"; return ;;
                libgomp.c++/*)               EXP_NAME="c++.exp";        EXP_ARG_MAIN="$base"; return ;;
                libgomp.oacc-c-c++-common/*) EXP_NAME="oacc-c-c++.exp"; EXP_ARG_MAIN="$base"; EXP_ARG_ALT="$troot"; return ;;
                libgomp.fortran/*)           EXP_NAME="fortran.exp";    EXP_ARG_MAIN="$base"; return ;;
                libgomp.c/*)                 EXP_NAME="c.exp";          EXP_ARG_MAIN="$base"; return ;;
            esac
            EXP_NAME="libgomp.exp"; EXP_ARG_MAIN="$troot"; return
            ;;

        "libgm2")
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "libgm2.exp" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            case "$troot" in
                libgm2.c++/*)     EXP_NAME="c++.exp";      EXP_ARG_MAIN="$base"; return ;;
                libgm2.c/*)       EXP_NAME="c.exp";        EXP_ARG_MAIN="$base"; return ;;
                libgm2.fortran/*) EXP_NAME="fortran.exp";  EXP_ARG_MAIN="$base"; return ;;
                libgm2.gm2/*)     EXP_NAME="gm2.exp";      EXP_ARG_MAIN="$base"; EXP_ARG_ALT="$troot"; return ;;
            esac
            EXP_NAME="libgm2.exp"; EXP_ARG_MAIN="$troot"; return
            ;;

        "libgfortran")
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "libgfortran.exp" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            case "$troot" in
                libgfortran.fortran/*) EXP_NAME="fortran.exp"; EXP_ARG_MAIN="$base"; return ;;
            esac
            EXP_NAME="libgfortran.exp"; EXP_ARG_MAIN="$troot"; return
            ;;

        "libstdc++")
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "libstdc++.exp" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            EXP_NAME="libstdc++.exp"; EXP_ARG_MAIN="$troot"; return
            ;;

        "libgo"|"libphobos"|"libgrust")
            local lib_exp="${COMPONENT}.exp"
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "$lib_exp" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            EXP_NAME="$lib_exp"; EXP_ARG_MAIN="$troot"; return
            ;;

        "libada"|"libatomic"|"libbacktrace"|"libffi"|"libgcobol"|"libobjc"|"libquadmath"|"libsanitizer"|"libssp"|"libtermcap"|"libvtv"|"libitm")
            local -A generic_harness_map=(
                ["libada"]="ada.exp"       ["libatomic"]="atomic.exp"
                ["libbacktrace"]="backtrace.exp" ["libffi"]="ffi.exp"
                ["libgcobol"]="cobol.exp"  ["libobjc"]="objc.exp"
                ["libquadmath"]="quadmath.exp" ["libsanitizer"]="sanitizer.exp"
                ["libssp"]="ssp.exp"       ["libtermcap"]="termcap.exp"
                ["libvtv"]="vtv.exp"       ["libitm"]="itm.exp"
            )
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "${generic_harness_map[$COMPONENT]}" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            EXP_NAME="${generic_harness_map[$COMPONENT]}"; EXP_ARG_MAIN="$troot"; return
            ;;

        "bfd"|"binutils"|"gas"|"gold"|"ld"|"gprof")
            local -A toolchain_harness_map=(
                ["bfd"]="bfd.exp"    ["binutils"]="binutils.exp"
                ["gas"]="gas.exp"    ["gold"]="gold.exp"
                ["ld"]="ld.exp"      ["gprof"]="gprof.exp"
            )
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" && "$uexp" != "${toolchain_harness_map[$COMPONENT]}" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            EXP_NAME="${toolchain_harness_map[$COMPONENT]}"; EXP_ARG_MAIN="$troot"; return
            ;;

        *)
            local uexp; uexp="$(find_upward_exp "$repo_rel")"
            if [[ -n "$uexp" ]]; then
                EXP_NAME="$uexp"; EXP_ARG_MAIN="$base"; return
            fi
            EXP_NAME="dg.exp"; EXP_ARG_MAIN="$troot"; return
            ;;
    esac
}

make_runtestflags() {
    local flags=""
    if [[ -n "$EXP_NAME" && -n "$EXP_ARG_MAIN" ]]; then
        flags+="$EXP_NAME=$EXP_ARG_MAIN"
    fi
    if [[ -n "$EXP_NAME" && -n "$EXP_ARG_ALT" ]]; then
        flags+=" $EXP_NAME=$EXP_ARG_ALT"
    fi
    printf '%s' "$flags"
}

# ── Mutant file helpers ───────────────────────────────────────────────────────

# Path where the optimization wrapper is shipped into the container by test.py
WRAPPER_SCRIPT="/home/_comp_bench_wrapper.sh"

# Replace test_file content with mutant_file content; save a backup.
# Prints the backup path to stdout; returns 1 on error.
replace_with_mutant_content() {
    local test_file="$1"
    local mutant_file="$2"
    local backup="${test_file}.original_backup"
    if [[ ! -f "$mutant_file" ]]; then
        log_error "Mutant file not found: $mutant_file"
        return 1
    fi
    cp "$test_file" "$backup"
    cp "$mutant_file" "$test_file"
    echo "$backup"
}

# Restore test_file from backup; remove the backup file.
restore_test_file() {
    local test_file="$1"
    local backup="$2"
    if [[ -f "$backup" ]]; then
        mv "$backup" "$test_file"
    fi
}

# ── Run tests ─────────────────────────────────────────────────────────────────
cd "$BUILD_DIR" || {
    log_error "Cannot change to build directory: $BUILD_DIR"
    echo "TEST FAILED: Cannot access build directory" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 1
}

log_info "1. Starting test case execution"

IFS=',' read -ra TEST_CASES_ARRAY <<< "$TEST_CASES"

overall_status="PASS"

for repo_rel in "${TEST_CASES_ARRAY[@]}"; do
    # Trim whitespace
    repo_rel="${repo_rel#"${repo_rel%%[![:space:]]*}"}"
    repo_rel="${repo_rel%"${repo_rel##*[![:space:]]}"}"
    [[ -z "$repo_rel" ]] && continue

    testsuite_rel="${repo_rel#*/testsuite/}"

    log_info "Running test: $testsuite_rel"

    # ── Recover from interrupted previous run ─────────────────────────────────
    actual_test_file="$REPO_DIR/$repo_rel"
    original_backup_file=""
    stale_backup="${actual_test_file}.original_backup"
    if [[ -f "$stale_backup" ]]; then
        log_info "Restoring test file from stale backup (previous run was interrupted): $stale_backup"
        mv "$stale_backup" "$actual_test_file"
    fi

    # ── Mutant substitution ───────────────────────────────────────────────────
    if [[ -n "$MUTANT_FILE" ]]; then
        if [[ ! -f "$actual_test_file" ]]; then
            log_error "Test file not found for mutant substitution: $actual_test_file"
            overall_status="FAIL"
            continue
        fi
        original_backup_file=$(replace_with_mutant_content "$actual_test_file" "$MUTANT_FILE")
        if [[ $? -ne 0 ]]; then
            log_error "Mutant substitution failed for: $actual_test_file"
            overall_status="FAIL"
            continue
        fi
        log_info "Mutant applied: $MUTANT_FILE -> $actual_test_file (backup: $original_backup_file)"
    fi

    detect_component_and_tool "$BUILD_DIR" "$repo_rel"
    compute_exp_and_arg "$repo_rel"
    RUNTESTFLAGS_VAL="$(make_runtestflags)"

    safe_name="$(echo "$testsuite_rel" | tr '/' '_' | tr '.' '_' | tr ' ' '_')"
    log="$LOG_DIR/test_${safe_name}.log"
    sum="$SUM_PATH"
    rm -f "$log" "$sum"

    {
        echo "=== Test invocation context ==="
        echo "TOOL=$TOOL"
        echo "COMPONENT=$COMPONENT"
        echo "HARNESS=$EXP_NAME"
        echo "MAKE_TARGET=$MAKE_TARGET"
        echo "RUNTESTFLAGS=$RUNTESTFLAGS_VAL"
        echo "SUM_PATH=$SUM_PATH"
        echo "TEST=$testsuite_rel"
        [[ -n "$MUTANT_FILE" ]] && echo "MUTANT_FILE=$MUTANT_FILE"
        [[ -n "$OPTIMIZATION_OPTIONS" ]] && echo "OPTIMIZATION_OPTIONS=$OPTIMIZATION_OPTIONS"
        echo
    } > "$log"

    log_info "Running test ($TOOL): $testsuite_rel [harness=$EXP_NAME flags=$RUNTESTFLAGS_VAL]"

    # ── Invoke make check ─────────────────────────────────────────────────────
    # Build timeout prefix (empty if no --timeout given).
    # --foreground: let timeout monitor the entire foreground process group,
    # so child processes spawned by make (e.g. compiled test binaries) are
    # also killed on expiry, preventing process leaks.
    timeout_cmd=""
    if [[ -n "$TIMEOUT" ]]; then
        timeout_cmd="timeout --foreground --signal=KILL --kill-after=5 $TIMEOUT"
    fi

    if [[ -n "$OPTIMIZATION_OPTIONS" && -f "$WRAPPER_SCRIPT" ]]; then
        # Pass optimization options to the wrapper via a temp file to avoid
        # env var length limits; export COMP_BENCH_BUILD_DIR so the wrapper
        # can locate REAL_GCC and EXTRA_FLAGS for this build directory.
        OPT_FILE="/tmp/_comp_bench_opt_$$.txt"
        echo "$OPTIMIZATION_OPTIONS" > "$OPT_FILE"
        export TARGET_OPTIMIZATION_LEVEL_FILE="$OPT_FILE"
        export COMP_BENCH_BUILD_DIR="$BUILD_DIR"
        export COMP_BENCH_REPO_DIR="$REPO_DIR"
        log_info "Using optimization wrapper: OPTIONS=$OPTIMIZATION_OPTIONS"

        run_cmd $timeout_cmd make -k "$MAKE_TARGET" \
            RUNTESTFLAGS="--tool_exec=$WRAPPER_SCRIPT $RUNTESTFLAGS_VAL" \
            TORTURE_OPTIONS='{ -O3 }' \
            LTO_TORTURE_OPTIONS='' \
            >> "$log" 2>&1
        make_rc=$?
        if [[ $make_rc -ne 0 ]]; then
            log_info "($TOOL) make check exited with code $make_rc. Collecting results..."
        fi

        rm -f "$OPT_FILE"
        unset TARGET_OPTIMIZATION_LEVEL_FILE COMP_BENCH_BUILD_DIR COMP_BENCH_REPO_DIR
    else
        if [[ -n "$OPTIMIZATION_OPTIONS" ]]; then
            log_info "Warning: --optimization-options specified but wrapper not found at $WRAPPER_SCRIPT; running without wrapper"
        fi
        run_cmd $timeout_cmd make -k "$MAKE_TARGET" RUNTESTFLAGS="$RUNTESTFLAGS_VAL" >> "$log" 2>&1
        make_rc=$?
        if [[ $make_rc -ne 0 ]]; then
            log_info "($TOOL) make check exited with code $make_rc. Collecting results..."
        fi
    fi

    # ── Clean up orphaned test processes after make check ─────────────────────
    # When timeout kills make, child processes (compiled test binaries like
    # old_bench_pass/fail) may survive. Kill anything still running from the
    # testsuite build directory to prevent process leaks.
    if [[ -n "$TIMEOUT" ]]; then
        pkill -9 -f "$BUILD_DIR/gcc/testsuite/" 2>/dev/null || true
    fi

    # ── Detect timeout ───────────────────────────────────────────────────────
    # timeout(1) returns 124 on expiry; with --signal=KILL it may return 137.
    if [[ $make_rc -eq 124 || $make_rc -eq 137 ]]; then
        log_info "Test timed out for $testsuite_rel (make exit code $make_rc)"
        overall_status="TIMEOUT"
    fi

    if [[ -f "$sum" ]]; then
        {
            echo
            echo "=== Raw sum file ($sum) ==="
            cat "$sum"
        } >> "$log" 2>/dev/null || log_error "Cannot write test results to $log"
    else
        log_error "Test result file $sum does not exist (tool: $TOOL, test: $testsuite_rel)"
    fi

    test_result=$(parse_test_result "$sum")
    IFS=':' read -r status expected_passes unexpected_passes expected_failures unexpected_failures unsupported unresolved <<< "$test_result"

    log_info "Test result for $testsuite_rel: $test_result"

    if [[ "$status" == "FAIL" ]]; then
        overall_status="FAIL"
        log_error "Test $testsuite_rel failed: $test_result"
    fi

    log_info "Test completed: $testsuite_rel -> $log"

    # ── Restore original test file after mutant run ───────────────────────────
    if [[ -n "$original_backup_file" ]]; then
        restore_test_file "$actual_test_file" "$original_backup_file"
        log_info "Restored original test file: $actual_test_file"
        original_backup_file=""
    fi
done

log_info "============ Test Process Completed ============"
log_info "Build directory: $BUILD_DIR"
log_info "Log directory: $LOG_DIR"
log_info "Test cases count: ${#TEST_CASES_ARRAY[@]}"
log_info "Overall test status: $overall_status"

if [[ "$overall_status" == "TIMEOUT" ]]; then
    echo "TEST TIMEOUT: Test execution timed out" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 124
elif [[ "$overall_status" == "FAIL" ]]; then
    echo "TEST FAILED: One or more tests failed" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 1
else
    echo "TEST SUCCESS: All tests passed" >&2
    echo "Log file: $LOG_FILE" >&2
    exit 0
fi
