#!/bin/bash
# Comp-Bench LLVM Build Script
#
# Builds LLVM/Clang from source inside a Docker container.
# Uses a "precise build" strategy: only the components required by the
# given test cases are compiled, keeping build times manageable.
#
# Usage:
#   ./build_llvm.sh \
#       --repo-dir REPO_DIR \
#       --build-dir BUILD_DIR \
#       --install-dir INSTALL_DIR \
#       [--log-file LOG_FILE] \
#       [--components-file COMPONENTS_FILE] \
#       [--incremental] \
#       [--test-cases TEST_FILE1 TEST_FILE2 ...]
#
# Arguments:
#   --repo-dir         (required) Path to the llvm-project source tree
#   --build-dir        (required) Path to the CMake build directory
#   --install-dir      (required) Path where LLVM will be installed
#   --log-file         (optional) Log file path
#   --components-file  (optional) File to persist built component names (for resume)
#   --incremental      (optional) Skip CMake configure, reuse existing cache
#   --test-cases       (optional) Test file paths to drive precise component builds
#
# Environment variables (override auto-detection):
#   LLVM_ENABLE_EXTRA=1|0      Enable/disable extended project detection (default: 1)
#   LLVM_ENABLE_LLD=1|0        Force enable/disable lld
#   LLVM_ENABLE_LLDB=1|0       Force enable/disable lldb
#   LLVM_ENABLE_COMPILER_RT=1|0
#   LLVM_ENABLE_LIBCXX=1|0
#   LLVM_ENABLE_OPENMP=1|0
#   LLVM_ENABLE_MLIR=1|0
#   LLVM_ENABLE_POLLY=1|0
#   LLVM_ENABLE_FLANG=1|0

COLOR_GREEN='\033[0;32m'; COLOR_RED='\033[0;31m'; COLOR_YELLOW='\033[0;33m'; COLOR_RESET='\033[0m'
print_msg(){ echo -e "${1}[INFO] ${2}${COLOR_RESET}"; }
print_error(){ echo -e "${COLOR_RED}[ERROR] ${1}${COLOR_RESET}" >&2; }

log_msg(){
  local color="$1" message="$2"
  print_msg "$color" "$message"
  echo "$message" >> "$LOG_FILE"
}

log_error(){
  local message="$1"
  print_error "$message"
  echo "[ERROR] $message" >> "$LOG_FILE"
}

declare -A BUILT_COMPONENTS
BUILT_COMPONENTS_FILE=""

usage(){
cat >&2 <<'USAGE'
Usage:
  ./build_llvm.sh --repo-dir REPO_DIR --build-dir BUILD_DIR --install-dir INSTALL_DIR \
                  [--log-file LOG_FILE] [--components-file FILE] [--incremental] \
                  [--components C1 C2 ...] [--test-cases TEST1 TEST2 ...]

See script header for full documentation.
USAGE
}

run_cmd(){
  local restore_errexit=0
  case "$-" in *e*) restore_errexit=1 ;; esac
  set +e; "$@"; local rc=$?
  if [[ $restore_errexit -eq 1 ]]; then set -e; else set +e; fi
  return $rc
}

have_prog(){ command -v "$1" >/dev/null 2>&1; }

record_built_components(){
  for c in "$@"; do BUILT_COMPONENTS["$c"]=1; done
}

save_built_components(){
  if [[ -n "$BUILT_COMPONENTS_FILE" ]]; then
    log_msg "$COLOR_GREEN" "Saving built components to: $BUILT_COMPONENTS_FILE"
    > "$BUILT_COMPONENTS_FILE"
    for c in "${!BUILT_COMPONENTS[@]}"; do echo "$c" >> "$BUILT_COMPONENTS_FILE"; done
    log_msg "$COLOR_GREEN" "Recorded ${#BUILT_COMPONENTS[@]} built component(s)"
  fi
}

load_built_components(){
  local loaded=()
  if [[ -n "$BUILT_COMPONENTS_FILE" && -f "$BUILT_COMPONENTS_FILE" ]]; then
    print_msg "$COLOR_GREEN" "Loading built components from: $BUILT_COMPONENTS_FILE" >&2
    while IFS= read -r c; do
      [[ -n "$c" ]] && BUILT_COMPONENTS["$c"]=1 && loaded+=("$c")
    done < "$BUILT_COMPONENTS_FILE"
    print_msg "$COLOR_GREEN" "Loaded ${#loaded[@]} component(s)" >&2
  fi
  printf '%s\n' "${loaded[@]}" | grep -v "^all$"
}

# ninja with retry and unknown-target pruning
ninja_with_retry(){
  local max_retries=5 retry_count=0
  local components=("$@")

  while [[ $retry_count -lt $max_retries ]]; do
    retry_count=$((retry_count + 1))
    [[ $retry_count -gt 1 ]] && log_msg "$COLOR_YELLOW" "ninja retry $retry_count/$max_retries ..."

    local njobs="${COMP_BENCH_NINJA_JOBS:-$(nproc)}"
    log_msg "$COLOR_GREEN" "Running: ninja -j${njobs} ${components[*]}"
    local ninja_output ninja_exit_code
    set -o pipefail
    if ninja_output=$(ninja -j32 "${components[@]}" 2>&1 | tee -a "$LOG_FILE"); then
      ninja_exit_code=0
    else
      ninja_exit_code=$?
    fi
    set +o pipefail

    if [[ $ninja_exit_code -eq 0 ]]; then
      log_msg "$COLOR_GREEN" "ninja build succeeded"
      record_built_components "${components[@]}"
      return 0
    fi

    if echo "$ninja_output" | grep -q "ninja: error: unknown target"; then
      log_msg "$COLOR_YELLOW" "Removing unknown targets from component list ..."
      local new_components=()
      while IFS= read -r line; do
        if [[ "$line" =~ unknown\ target\ \'([^\']+)\' ]]; then
          local bad="${BASH_REMATCH[1]}"
          for c in "${components[@]}"; do
            [[ "$c" != "$bad" ]] && new_components+=("$c")
          done
          components=("${new_components[@]}")
          new_components=()
        fi
      done <<< "$ninja_output"
      [[ ${#components[@]} -eq 0 ]] && { log_msg "$COLOR_GREEN" "All targets unknown — skipping"; return 0; }
    fi
  done

  log_error "ninja failed after $max_retries attempts"
  return 1
}

# Iterate llvm-lit --no-execute to find and build missing components
build_components_for_test(){
  local repo_dir="$1" build_dir="$2" test_case="$3"
  local test_abs_path="${repo_dir}/${test_case}"

  [[ ! -e "$test_abs_path" ]] && { log_msg "$COLOR_YELLOW" "Test path not found, skipping: $test_abs_path"; return 0; }

  local max_iter=10 iter=0
  while [[ $iter -lt $max_iter ]]; do
    iter=$((iter + 1))
    log_msg "$COLOR_GREEN" "  Iteration $iter: checking missing components ..."

    local lit_output lit_rc
    lit_output=$(run_cmd "$build_dir/bin/llvm-lit" --no-execute -v "$test_abs_path" 2>&1)
    lit_rc=$?
    echo "$lit_output" >> "$LOG_FILE"

    local missing=()
    while IFS= read -r line; do
      if [[ "$line" =~ Did\ not\ find\ ([^[:space:]]+)\ in ]]; then
        local c="${BASH_REMATCH[1]}"
        [[ "$c" == "llc_dwarf" ]] && c="llc"
        [[ "$c" == "ld.lld"    ]] && c="lld"
        missing+=("$c")
      elif [[ "$line" =~ fatal:\ couldn\'t\ find\ \'([^\']+)\'\ program ]]; then
        missing+=("${BASH_REMATCH[1]}")
      fi
    done <<< "$lit_output"

    # Deduplicate
    local -A uniq=()
    for c in "${missing[@]}"; do uniq["$c"]=1; done
    missing=("${!uniq[@]}")

    if [[ ${#missing[@]} -eq 0 ]]; then
      [[ $lit_rc -eq 0 ]] && { log_msg "$COLOR_GREEN" "  No missing components — test ready"; break; }
      log_error "  Test failed for reasons other than missing components (lit rc=$lit_rc)"
      return 0
    fi

    log_msg "$COLOR_YELLOW" "  Missing: ${missing[*]}"
    ninja_with_retry "${missing[@]}" || { log_error "  Component build failed"; return 1; }
  done

  log_msg "$COLOR_GREEN" "  Test case $test_case ready"
  return 0
}

# Parse arguments
REPO_DIR=""; BUILD_DIR=""; INSTALL_DIR=""; LOG_FILE=""; INCREMENTAL=false; COVERAGE=false; TEST_CASES=(); INITIAL_COMPONENTS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-dir)        REPO_DIR="${2:-}";            shift 2 ;;
    --build-dir)       BUILD_DIR="${2:-}";           shift 2 ;;
    --install-dir)     INSTALL_DIR="${2:-}";         shift 2 ;;
    --log-file)        LOG_FILE="${2:-}";            shift 2 ;;
    --components-file) BUILT_COMPONENTS_FILE="${2:-}"; shift 2 ;;
    --incremental)     INCREMENTAL=true;             shift   ;;
    --coverage)        COVERAGE=true;               shift   ;;
    --test-cases)
      shift
      while [[ $# -gt 0 && ! "$1" =~ ^-- ]]; do TEST_CASES+=("$1"); shift; done ;;
    --components)
      shift
      while [[ $# -gt 0 && ! "$1" =~ ^-- ]]; do INITIAL_COMPONENTS+=("$1"); shift; done ;;
    -h|--help) usage; exit 0 ;;
    *) print_error "Unknown argument: $1"; usage; exit 2 ;;
  esac
done

[[ -z "$REPO_DIR" || -z "$BUILD_DIR" || -z "$INSTALL_DIR" ]] && { print_error "Missing required arguments"; usage; exit 2; }
[[ -z "$LOG_FILE" ]] && LOG_FILE="$BUILD_DIR/build_llvm.log"
[[ ! -d "$REPO_DIR" ]]       && { print_error "Source directory not found: $REPO_DIR"; exit 1; }
[[ ! -d "$REPO_DIR/llvm" ]]  && { print_error "llvm subdirectory not found in: $REPO_DIR"; exit 1; }

LLVM_ENABLE_EXTRA="${LLVM_ENABLE_EXTRA:-1}"

print_msg "$COLOR_GREEN" "============ LLVM Build Process ============"
print_msg "$COLOR_GREEN" "Source      : $REPO_DIR"
print_msg "$COLOR_GREEN" "Build       : $BUILD_DIR"
print_msg "$COLOR_GREEN" "Install     : $INSTALL_DIR"
print_msg "$COLOR_GREEN" "Log         : $LOG_FILE"
print_msg "$COLOR_GREEN" "Incremental : $INCREMENTAL"
print_msg "$COLOR_GREEN" "Coverage    : $COVERAGE"
print_msg "$COLOR_GREEN" "Test cases  : ${TEST_CASES[*]:-<none>}"
print_msg "$COLOR_GREEN" "Components  : ${INITIAL_COMPONENTS[*]:-<none>}"

mkdir -p "$BUILD_DIR" "$INSTALL_DIR"
PREVIOUS_COMPONENTS=($(load_built_components))

if [[ "$INCREMENTAL" != "true" ]]; then
  rm -rf "$BUILD_DIR"/* "$INSTALL_DIR"/* 2>/dev/null
  print_msg "$COLOR_YELLOW" "Full build: cleaned directories"
else
  print_msg "$COLOR_YELLOW" "Incremental: keeping directories"
fi

cd "$BUILD_DIR" || { print_error "Cannot enter build dir: $BUILD_DIR"; exit 1; }

NEED_CONFIGURE=true
# In incremental mode, re-configure only when the coverage mode has changed.
if [[ -f "CMakeCache.txt" && "$INCREMENTAL" == "true" ]]; then
  if grep -q "ftest-coverage" CMakeCache.txt 2>/dev/null \
  && grep -q "fprofile-arcs" CMakeCache.txt 2>/dev/null; then
    CURRENT_COVERAGE=true
  else
    CURRENT_COVERAGE=false
  fi

  if [[ "$COVERAGE" != "$CURRENT_COVERAGE" ]]; then
    log_msg "$COLOR_YELLOW" \
      "Coverage mode changed ($CURRENT_COVERAGE -> $COVERAGE); cleaning and re-configuring"
    rm -rf "$BUILD_DIR"/* "$INSTALL_DIR"/* 2>/dev/null
    NEED_CONFIGURE=true
  else
    NEED_CONFIGURE=false
  fi
fi

# Determine which projects/runtimes to enable
enable_if_unset(){ local var="$1" def="$2"; [[ -z "${!var+x}" ]] && eval "$var=$def"; }
PROJECTS=("clang" "clang-tools-extra")
RUNTIMES=()

[[ -f "$REPO_DIR/clang/utils/CIR/CMakeLists.txt" ]] && PROJECTS+=("cir")

if [[ "$LLVM_ENABLE_EXTRA" == "1" ]]; then
  enable_if_unset LLVM_ENABLE_LLD 1
  enable_if_unset LLVM_ENABLE_COMPILER_RT 1
  enable_if_unset LLVM_ENABLE_LIBCXX 1
  enable_if_unset LLVM_ENABLE_OPENMP 1
  enable_if_unset LLVM_ENABLE_MLIR 1
  enable_if_unset LLVM_ENABLE_POLLY 1
  enable_if_unset LLVM_ENABLE_FLANG 1
fi

add_project(){ PROJECTS+=("$1"); }
add_runtime(){ RUNTIMES+=("$1"); }

maybe_add(){
  local flag="$1" kind="$2" name="$3"
  if [[ "${flag}" == "1" ]]; then
    [[ "$kind" == "project" ]] && add_project "$name" || add_runtime "$name"
    print_msg "$COLOR_GREEN" "Enabling $kind: $name"
  else
    print_msg "$COLOR_YELLOW" "Skipping $name"
  fi
}

enable_if_unset LLVM_ENABLE_LLDB 1
maybe_add "$LLVM_ENABLE_LLD"         project "lld"
maybe_add "$LLVM_ENABLE_COMPILER_RT" project "compiler-rt"
maybe_add "$LLVM_ENABLE_MLIR"        project "mlir"
maybe_add "$LLVM_ENABLE_POLLY"       project "polly"
maybe_add "$LLVM_ENABLE_FLANG"       project "flang"
maybe_add "$LLVM_ENABLE_LLDB"        project "lldb"

if [[ "$LLVM_ENABLE_LIBCXX" == "1" ]]; then
  maybe_add 1 runtime "libcxx"
  maybe_add 1 runtime "libcxxabi"
  maybe_add 1 runtime "libunwind"
fi

if command -v gcc &>/dev/null && echo | gcc -fopenmp -xc - -o /dev/null &>/dev/null; then
  maybe_add "$LLVM_ENABLE_OPENMP" project "openmp"
else
  print_msg "$COLOR_YELLOW" "OpenMP not supported by host gcc — skipping"
fi

PROJECTS_STR="$(IFS=';'; echo "${PROJECTS[*]}")"
RUNTIMES_STR="$(IFS=';'; echo "${RUNTIMES[*]}")"

CMAKE_EXTRA_OPTS=(
  -DCMAKE_BUILD_TYPE=Release
  -DLLVM_ENABLE_ASSERTIONS=ON
  -DCMAKE_INSTALL_PREFIX="$INSTALL_DIR"
  -DLLVM_TARGETS_TO_BUILD="X86;AArch64;ARM;PowerPC;SystemZ"
  -DCMAKE_C_COMPILER_LAUNCHER=ccache
  -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
)

# Coverage instrumentation: add gcov flags to cmake.  This is the only
# difference between a regular build and a coverage build.
if [[ "$COVERAGE" == "true" ]]; then
  CMAKE_EXTRA_OPTS+=(
    -DCMAKE_C_FLAGS="-g -O0 -fprofile-arcs -ftest-coverage"
    -DCMAKE_CXX_FLAGS="-g -O0 -fprofile-arcs -ftest-coverage"
    -DCMAKE_EXE_LINKER_FLAGS="-g -fprofile-arcs -ftest-coverage -lgcov"
    -DLLVM_PARALLEL_LINK_JOBS=16
  )
  log_msg "$COLOR_GREEN" "Coverage flags added to cmake"
fi

# Early LLVM (< 6) code has lambda captures that shadow parameters — a hard
# error in GCC 8+ (DR applied retroactively to all -std modes).
# Patch the source to remove redundant captures that shadow lambda parameters.
if ! grep -q 'LLVM_ENABLE_PROJECTS' "$REPO_DIR/llvm/CMakeLists.txt" 2>/dev/null; then
  _omp_rt="$REPO_DIR/clang/lib/CodeGen/CGOpenMPRuntime.cpp"
  if [[ -f "$_omp_rt" ]] && grep -q '&CGF' "$_omp_rt" 2>/dev/null; then
    if python3 - "$_omp_rt" <<'PYEOF'
import re, sys
path = sys.argv[1]
with open(path) as f:
    src = f.read()

# Find all lambdas where &CGF is captured AND CodeGenFunction &CGF is a param.
# Process from end to start so string offsets remain valid after each edit.
matches = list(re.finditer(
    r'\[([^\]]*)\]\s*\(\s*CodeGenFunction\s*&\s*CGF\b', src))

patched = 0
for m in reversed(matches):
    capture = m.group(1)
    if '&CGF' not in capture:
        continue
    new_cap = re.sub(r'\s*,\s*&CGF\b', '', capture)
    new_cap = re.sub(r'&CGF\b\s*,\s*', '', new_cap)
    new_cap = re.sub(r'&CGF\b', '', new_cap)
    if new_cap != capture:
        src = src[:m.start(1)] + new_cap + src[m.end(1):]
        patched += 1

if patched:
    with open(path, 'w') as f:
        f.write(src)
    print(f'Patched {patched} lambda capture(s)')
PYEOF
    then
      log_msg "$COLOR_YELLOW" "Early LLVM: patched CGOpenMPRuntime.cpp lambda capture shadowing"
    fi
  fi

  # Early LLVM clang may not detect GCC 10+ (two-digit major versions).
  # Create a symlink with a version number the old driver can parse.
  _gcc_dir="/usr/lib/gcc/x86_64-linux-gnu"
  if [[ -d "$_gcc_dir" ]] && ! ls "$_gcc_dir"/4.* 2>/dev/null | head -1 | grep -q .; then
    for _gv in "$_gcc_dir"/[0-9]*; do
      [[ -d "$_gv" ]] || continue
      _gv_name="$(basename "$_gv")"
      # If the version is >=10 (two digits), create a 4.9.0 symlink
      if [[ ${#_gv_name} -ge 2 && "$_gv_name" =~ ^[0-9]+$ ]]; then
        ln -sfn "$_gv" "$_gcc_dir/4.9.0"
        log_msg "$COLOR_YELLOW" "Early LLVM: created GCC symlink 4.9.0 -> $_gv_name for driver detection"
        break
      fi
    done
  fi
fi

# Allow extra cmake args via environment variable (e.g. old-llvm disables tests)
if [[ -n "${LLVM_EXTRA_CMAKE_ARGS:-}" ]]; then
  read -ra _extra_cmake <<< "$LLVM_EXTRA_CMAKE_ARGS"
  CMAKE_EXTRA_OPTS+=("${_extra_cmake[@]}")
  log_msg "$COLOR_GREEN" "Extra cmake args: ${LLVM_EXTRA_CMAKE_ARGS}"
fi

if [[ " ${PROJECTS[*]} " == *" lldb "* ]]; then
  CMAKE_EXTRA_OPTS+=(
    -DLLDB_ENABLE_PYTHON=ON
    -DPYTHON_EXECUTABLE="$(command -v python3 || echo /usr/bin/python3)"
  )
fi

if $NEED_CONFIGURE; then
  log_msg "$COLOR_GREEN" "1. CMake configure"

  # Early LLVM (<6) does not support LLVM_ENABLE_PROJECTS.
  # Create symlinks under llvm/tools/ so cmake discovers sub-projects the old way.
  if ! grep -q 'LLVM_ENABLE_PROJECTS' "$REPO_DIR/llvm/CMakeLists.txt" 2>/dev/null; then
    log_msg "$COLOR_YELLOW" "Early LLVM detected — using symlinks instead of LLVM_ENABLE_PROJECTS"
    IFS=';' read -ra _projects <<< "$PROJECTS_STR"
    for _proj in "${_projects[@]}"; do
      if [[ -d "$REPO_DIR/$_proj" && ! -e "$REPO_DIR/llvm/tools/$_proj" ]]; then
        ln -sfn "$REPO_DIR/$_proj" "$REPO_DIR/llvm/tools/$_proj"
        log_msg "$COLOR_YELLOW" "  Symlinked: llvm/tools/$_proj -> $REPO_DIR/$_proj"
      fi
    done
  fi

  {
    echo "=== LLVM Configure ==="
    echo "Date: $(date)"
    echo "Source: $REPO_DIR"
    echo "Build:  $BUILD_DIR"
    echo "Projects:  $PROJECTS_STR"
    echo "Runtimes:  $RUNTIMES_STR"
    echo "Test cases: ${TEST_CASES[*]}"
  } > "$LOG_FILE"

  CMAKE_CMD=(cmake -G Ninja "$REPO_DIR/llvm"
    -DLLVM_ENABLE_PROJECTS="$PROJECTS_STR"
    -DLLVM_ENABLE_RUNTIMES="$RUNTIMES_STR"
    "${CMAKE_EXTRA_OPTS[@]}"
  )

  if run_cmd "${CMAKE_CMD[@]}" >> "$LOG_FILE" 2>&1; then
    log_msg "$COLOR_GREEN" "Configure succeeded"
  else
    print_error "Configure failed — see log: $LOG_FILE"; exit 1
  fi
else
  log_msg "$COLOR_GREEN" "1. Skipping configure (incremental)"
  echo "=== Incremental Build — Skipping Configure ===" > "$LOG_FILE"
fi

# Precise build mode: only build components needed by the given test cases.
# Both coverage and normal builds use this mode — the only difference between
# the two is the cmake flags set above via --coverage.
if [[ ${#TEST_CASES[@]} -eq 0 && ${#INITIAL_COMPONENTS[@]} -eq 0 ]]; then
  log_error "No test cases or components provided — use --test-cases or --components"
  exit 1
fi

log_msg "$COLOR_GREEN" "============ Precise Build Mode ============"
[[ ${#TEST_CASES[@]} -gt 0 ]]         && log_msg "$COLOR_GREEN" "Test cases : ${TEST_CASES[*]}"
[[ ${#INITIAL_COMPONENTS[@]} -gt 0 ]] && log_msg "$COLOR_GREEN" "Components : ${INITIAL_COMPONENTS[*]}"

# Step 1: build baseline tools always needed by llvm-lit
log_msg "$COLOR_GREEN" "2. Building baseline tools (FileCheck count not llvm-config)"
ninja_with_retry FileCheck count not llvm-config || { log_error "Baseline build failed"; exit 1; }

# Step 2: rebuild any previously built components (resume scenario)
if [[ ${#PREVIOUS_COMPONENTS[@]} -gt 0 ]]; then
  log_msg "$COLOR_GREEN" "Rebuilding ${#PREVIOUS_COMPONENTS[@]} previously built component(s)"
  ninja_with_retry "${PREVIOUS_COMPONENTS[@]}" || { log_error "Previous component rebuild failed"; exit 1; }
fi

# Step 3: pre-build initial components from instance_info.json (reduces precise-loop iterations)
if [[ ${#INITIAL_COMPONENTS[@]} -gt 0 ]]; then
  log_msg "$COLOR_GREEN" "3. Pre-building ${#INITIAL_COMPONENTS[@]} initial component(s): ${INITIAL_COMPONENTS[*]}"
  ninja_with_retry "${INITIAL_COMPONENTS[@]}" || { log_error "Initial component build failed"; exit 1; }
fi

# Step 4: for each test case, iterate until all missing components are built
if [[ ${#TEST_CASES[@]} -eq 0 ]]; then
  log_msg "$COLOR_GREEN" "No test cases — component pre-build complete"
  save_built_components
  print_msg "$COLOR_GREEN" "============ LLVM Build Completed ============"
  exit 0
fi

all_failed=true
for test_case in "${TEST_CASES[@]}"; do
  log_msg "$COLOR_GREEN" "Processing test case: $test_case"
  if build_components_for_test "$REPO_DIR" "$BUILD_DIR" "$test_case"; then
    all_failed=false
    log_msg "$COLOR_GREEN" "  Test case $test_case: OK"
  else
    log_error "  Test case $test_case: FAILED"
  fi
done

if [[ "$all_failed" == "true" ]]; then
  log_error "All test cases failed to build"
  exit 1
fi

save_built_components
print_msg "$COLOR_GREEN" "============ LLVM Build Completed ============"
