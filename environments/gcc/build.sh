#!/bin/bash
# Comp-Bench GCC Build Script
#
# Builds GCC from source inside a Docker container.
# Supports full, incremental, and coverage-instrumented builds.
#
# Usage:
#   ./build.sh --repo-dir REPO_DIR --build-dir BUILD_DIR --install-dir INSTALL_DIR \
#              [--log-file LOG_FILE] [--incremental] [--coverage]
#
# Arguments:
#   --repo-dir    (required) Path to the GCC source tree
#   --build-dir   (required) Path to the out-of-tree build directory
#   --install-dir (required) Path where GCC will be installed
#   --log-file    (optional) Log file path (default: BUILD_DIR/build.log)
#   --incremental (optional) Skip configure and reuse existing Makefile
#   --coverage    (optional) Build with gcov instrumentation for fault localization
#
# When --coverage is supplied, CFLAGS / CXXFLAGS / LDFLAGS are set with
# -fprofile-arcs -ftest-coverage before ./configure runs.  The only
# difference from a regular build is these extra flags; everything else
# (configure options, make invocation, retry logic) is identical.
#
# Example:
#   ./build.sh --repo-dir /home/gcc --build-dir /home/build --install-dir /home/install
#   ./build.sh --repo-dir /home/gcc --build-dir /home/build --install-dir /home/install --coverage
#   ./build.sh --repo-dir /home/gcc --build-dir /home/build --install-dir /home/install --incremental

COLOR_GREEN='\033[0;32m'
COLOR_RED='\033[0;31m'
COLOR_YELLOW='\033[0;33m'
COLOR_RESET='\033[0m'

print_msg() {
    local color="$1"
    local msg="$2"
    echo -e "${color}[INFO] ${msg}${COLOR_RESET}"
    echo "[INFO] ${msg}" >> "$LOG_FILE"
}

print_error() {
    local msg="$1"
    echo -e "${COLOR_RED}[ERROR] ${msg}${COLOR_RESET}" >&2
    echo "[ERROR] ${msg}" >> "$LOG_FILE"
}

usage() {
    cat >&2 <<'USAGE'
Usage:
    ./build.sh --repo-dir REPO_DIR --build-dir BUILD_DIR --install-dir INSTALL_DIR \
               [--log-file LOG_FILE] [--incremental] [--coverage]

Arguments:
    --repo-dir REPO_DIR       Required. GCC source directory.
    --build-dir BUILD_DIR     Required. Out-of-tree build directory.
    --install-dir INSTALL_DIR Required. Install prefix.
    --log-file LOG_FILE       Optional. Build log path (default: BUILD_DIR/build.log).
    --incremental             Optional. Skip configure and reuse existing Makefile.
    --coverage                Optional. Build with gcov instrumentation (-fprofile-arcs -ftest-coverage).
    --help, -h                Show this help message.
USAGE
}

# Safe command execution that preserves -e behavior
run_cmd() {
    local restore_errexit=0
    case "$-" in *e*) restore_errexit=1 ;; esac
    set +e
    "$@"
    local rc=$?
    if [[ $restore_errexit -eq 1 ]]; then set -e; else set +e; fi
    return $rc
}

# Parse arguments
REPO_DIR=""
BUILD_DIR=""
INSTALL_DIR=""
LOG_FILE=""
INCREMENTAL=false
COVERAGE=false
EXTRA_CONFIGURE_ARGS=""
MAKE_TARGET=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo-dir)    REPO_DIR="${2:-}";    shift 2 ;;
        --build-dir)   BUILD_DIR="${2:-}";   shift 2 ;;
        --install-dir) INSTALL_DIR="${2:-}"; shift 2 ;;
        --log-file)    LOG_FILE="${2:-}";    shift 2 ;;
        --incremental) INCREMENTAL=true;     shift   ;;
        --coverage)    COVERAGE=true;        shift   ;;
        --extra-configure-args) EXTRA_CONFIGURE_ARGS="${2:-}"; shift 2 ;;
        --make-target) MAKE_TARGET="${2:-}"; shift 2 ;;
        -h|--help)     usage; exit 0         ;;
        *) print_error "Unknown argument: $1"; usage; exit 2 ;;
    esac
done

# Validate required arguments
if [[ -z "$REPO_DIR" || -z "$BUILD_DIR" || -z "$INSTALL_DIR" ]]; then
    print_error "Missing required arguments"
    usage; exit 2
fi

# Initialise log file before any print_msg call
mkdir -p "$BUILD_DIR"
[[ -z "$LOG_FILE" ]] && LOG_FILE="$BUILD_DIR/build.log"
echo "Date: $(date)" > "$LOG_FILE"

[[ ! -d "$REPO_DIR" ]]         && { print_error "Source directory not found: $REPO_DIR"; exit 1; }
[[ ! -f "$REPO_DIR/configure" ]] && { print_error "configure script not found in $REPO_DIR"; exit 1; }

print_msg "$COLOR_GREEN" "============ GCC Build Process ============"
print_msg "$COLOR_GREEN" "Source dir  : $REPO_DIR"
print_msg "$COLOR_GREEN" "Build dir   : $BUILD_DIR"
print_msg "$COLOR_GREEN" "Install dir : $INSTALL_DIR"
print_msg "$COLOR_GREEN" "Log file    : $LOG_FILE"
print_msg "$COLOR_GREEN" "Incremental : $INCREMENTAL"
print_msg "$COLOR_GREEN" "Coverage    : $COVERAGE"

# Prepare build directory
print_msg "$COLOR_GREEN" "1. Prepare build directory"
mkdir -p "$INSTALL_DIR"

if [[ "$INCREMENTAL" == "true" ]]; then
    print_msg "$COLOR_YELLOW" "Incremental mode: keeping existing build directory"
else
    rm -rf "$BUILD_DIR"/* "$INSTALL_DIR"/*
    print_msg "$COLOR_YELLOW" "Full build mode: cleaned build directory"
fi

cd "$BUILD_DIR" || { print_error "Cannot enter build directory: $BUILD_DIR"; exit 1; }

# Determine whether configure is needed.
# In incremental mode, re-configure only when the coverage mode has changed.
NEED_CONFIGURE=true
if [[ -f "Makefile" && "$INCREMENTAL" == "true" ]]; then
    if [[ -f "config.status" ]]; then
        if grep -q -- "-ftest-coverage" config.status 2>/dev/null \
        && grep -q -- "-fprofile-arcs" config.status 2>/dev/null; then
            CURRENT_COVERAGE=true
        else
            CURRENT_COVERAGE=false
        fi

        if [[ "$COVERAGE" != "$CURRENT_COVERAGE" ]]; then
            print_msg "$COLOR_YELLOW" \
                "Coverage mode changed ($CURRENT_COVERAGE -> $COVERAGE); cleaning and re-configuring"
            rm -rf "$BUILD_DIR"/* "$INSTALL_DIR"/*
            NEED_CONFIGURE=true
        else
            print_msg "$COLOR_YELLOW" "Existing Makefile matches requested mode; skipping configure"
            NEED_CONFIGURE=false
        fi
    else
        print_msg "$COLOR_YELLOW" "Existing Makefile (no config.status); skipping configure"
        NEED_CONFIGURE=false
    fi
fi

# Configure
if [[ "$NEED_CONFIGURE" == "true" ]]; then
    print_msg "$COLOR_GREEN" "2. GCC Configure"

    # Coverage instrumentation: export flags so that ./configure propagates them
    # to every compiled translation unit.  This is the only difference between
    # a regular build and a coverage build.
    if [[ "$COVERAGE" == "true" ]]; then
        export CFLAGS="${CFLAGS:-} -g -O0 -fprofile-arcs -ftest-coverage"
        export CXXFLAGS="${CXXFLAGS:-} -g -O0 -fprofile-arcs -ftest-coverage"
        export LDFLAGS="${LDFLAGS:-} -lgcov --coverage"
        print_msg "$COLOR_GREEN" "Coverage flags: CFLAGS=$CFLAGS"
    fi

    configure_cmd="$REPO_DIR/configure \
        --disable-bootstrap \
        --disable-libsanitizer \
        --disable-libgo \
        --disable-gotools \
        --disable-libgm2 \
        --enable-languages=all \
        --disable-shared \
        --disable-nls \
        --disable-doc \
        --disable-werror \
        --enable-multilib \
        --prefix=$INSTALL_DIR \
        $EXTRA_CONFIGURE_ARGS"

    print_msg "$COLOR_GREEN" "Configure: $configure_cmd"

    if run_cmd $configure_cmd >> "$LOG_FILE" 2>&1; then
        print_msg "$COLOR_GREEN" "Configure succeeded"
    else
        print_error "Configure failed — see log: $LOG_FILE"
        exit 1
    fi
else
    print_msg "$COLOR_GREEN" "2. Skipping configure (incremental)"
fi

# Build
print_msg "$COLOR_GREEN" "3. GCC Compilation"
{
    echo
    echo "=== GCC Compilation ==="
    echo "Date: $(date)"
    echo "Threads: $(nproc)"
    echo "Mode: $([[ "$INCREMENTAL" == "true" ]] && echo "incremental" || echo "full")"
    echo "Coverage: $COVERAGE"
} >> "$LOG_FILE"

max_retries=3
retry_count=0
compile_success=false

while [[ $retry_count -lt $max_retries && "$compile_success" == "false" ]]; do
    if [[ $retry_count -gt 0 ]]; then
        print_msg "$COLOR_YELLOW" "Compilation failed, retry $retry_count of $max_retries ... ($(date))"
        echo "=== Retry $retry_count ===" >> "$LOG_FILE"
        sleep 5
    fi

    if run_cmd make ${MAKE_TARGET} MAKEINFO=/bin/true -j"$(nproc)" >> "$LOG_FILE" 2>&1; then
        print_msg "$COLOR_GREEN" "Compilation succeeded"
        compile_success=true
    else
        retry_count=$((retry_count + 1))
        if [[ $retry_count -eq $max_retries ]]; then
            print_error "Compilation failed after $max_retries attempts — see log: $LOG_FILE"
            exit 1
        fi
    fi
done

print_msg "$COLOR_GREEN" "============ GCC Build Completed Successfully ============"
print_msg "$COLOR_GREEN" "Build dir : $BUILD_DIR"
print_msg "$COLOR_GREEN" "Log file  : $LOG_FILE"
print_msg "$COLOR_GREEN" "Coverage  : $COVERAGE"
