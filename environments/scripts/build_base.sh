#!/bin/bash
# build_base.sh -- Build a comp-bench base Docker image for GCC or LLVM
#
# Usage:
#   bash environments/scripts/build_base.sh \
#       --project gcc|llvm \
#       --base-commit <sha> \
#       [--push] \
#       [--dockerhub-user USER]   # default: michaelchennju
#       [--write-config]          # update framework/core/config.py with the commit
#
# Run from the repo root:
#   bash environments/scripts/build_base.sh --project gcc --base-commit abc1234 --push
#
# What it does:
#   1. Validates inputs and resolves the commit SHA (if short)
#   2. Builds the Dockerfile.base image with the chosen commit baked in
#   3. Optionally pushes to Docker Hub as  <user>/comp-bench:<project>-base
#   4. Optionally patches MEDIAN_COMMITS in framework/core/config.py
#
# Tip: to find the median commit for a project run:
#   python3 environments/scripts/find_median_commit.py --project gcc

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

COLOR_GREEN='\033[0;32m'; COLOR_RED='\033[0;31m'; COLOR_YELLOW='\033[0;33m'; COLOR_RESET='\033[0m'
info()  { echo -e "${COLOR_GREEN}[build_base] $*${COLOR_RESET}"; }
warn()  { echo -e "${COLOR_YELLOW}[build_base] $*${COLOR_RESET}"; }
error() { echo -e "${COLOR_RED}[build_base] $*${COLOR_RESET}" >&2; }

PROJECT=""
BASE_COMMIT=""
PUSH=false
DOCKERHUB_USER="michaelchennju"
WRITE_CONFIG=false
LOCAL_REPO=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --project)        PROJECT="${2:-}";        shift 2 ;;
        --base-commit)    BASE_COMMIT="${2:-}";    shift 2 ;;
        --push)           PUSH=true;               shift   ;;
        --dockerhub-user) DOCKERHUB_USER="${2:-}"; shift 2 ;;
        --write-config)   WRITE_CONFIG=true;       shift   ;;
        --local-repo)     LOCAL_REPO="${2:-}";     shift 2 ;;
        -h|--help)
            sed -n '2,30p' "$0" | grep '^#' | sed 's/^# \?//'
            exit 0 ;;
        *) error "Unknown argument: $1"; exit 2 ;;
    esac
done

[[ -z "$PROJECT" ]]     && { error "--project is required (gcc|llvm)"; exit 2; }
[[ -z "$BASE_COMMIT" ]] && { error "--base-commit is required"; exit 2; }
[[ "$PROJECT" != "gcc" && "$PROJECT" != "llvm" ]] && { error "Unknown project '$PROJECT'"; exit 2; }

# ── Resolve commit SHA ────────────────────────────────────────────────────────
# If the user has the source repo locally, resolve to the full SHA; otherwise use as-is.
FULL_SHA="$BASE_COMMIT"

# ── Determine paths ───────────────────────────────────────────────────────────
DOCKERFILE="$REPO_ROOT/environments/$PROJECT/Dockerfile.base"
[[ -f "$DOCKERFILE" ]] || { error "Dockerfile.base not found: $DOCKERFILE"; exit 1; }

if [[ "$PROJECT" == "gcc" ]]; then
    BUILD_ARG_NAME="GCC_MEDIAN_COMMIT"
    LOCAL_TAG="comp-bench-gcc:base"
else
    BUILD_ARG_NAME="LLVM_MEDIAN_COMMIT"
    LOCAL_TAG="comp-bench-llvm:base"
fi

HUB_TAG="${DOCKERHUB_USER}/comp-bench:${PROJECT}-base"

info "Project      : $PROJECT"
info "Base commit  : $FULL_SHA"
info "Dockerfile   : $DOCKERFILE"
info "Local tag    : $LOCAL_TAG"
info "Hub tag      : $HUB_TAG (push=$PUSH)"
info "Write config : $WRITE_CONFIG"
[[ -n "$LOCAL_REPO" ]] && info "Local repo   : $LOCAL_REPO (docker cp mode)"
echo

# ── Build ─────────────────────────────────────────────────────────────────────
if [[ -n "$LOCAL_REPO" ]]; then
    LOCAL_REPO="$(realpath "$LOCAL_REPO")"
    [[ -d "$LOCAL_REPO/.git" ]] || { error "Not a git repo: $LOCAL_REPO"; exit 1; }

    DEPS_TAG="${LOCAL_TAG}-deps-$$"
    SRC_TAG="${LOCAL_TAG}-with-src-$$"
    CTMP="_comp_bench_${PROJECT}_$$"
    WRAPFILE="$(mktemp --suffix=.dockerfile)"

    cleanup_local() {
        docker rm   "$CTMP"     2>/dev/null || true
        docker rmi  "$DEPS_TAG" 2>/dev/null || true
        docker rmi  "$SRC_TAG"  2>/dev/null || true
        rm -f "$WRAPFILE"
    }
    trap cleanup_local EXIT

    # Step 1: build the deps stage (apt + ccache + empty dirs) — usually cached
    info "Building deps stage ..."
    docker build --target deps \
        -t "$DEPS_TAG" \
        -f "$DOCKERFILE" \
        "$REPO_ROOT"

    # Step 2: docker cp the local repo directly into a container — no git protocol
    info "Copying local repo into image via docker cp ..."
    docker create --name "$CTMP" "$DEPS_TAG"
    docker cp "$LOCAL_REPO/." "${CTMP}:/home/llvm-project/"
    # Checkout the right commit inside the container
    docker start "$CTMP"
    docker exec  "$CTMP" git -C /home/llvm-project checkout "$FULL_SHA"
    docker stop  "$CTMP"
    docker commit "$CTMP" "$SRC_TAG"
    docker rm "$CTMP"

    # Step 3: generate a wrapper Dockerfile that starts FROM the image-with-source
    # and runs all steps after "# ── POST-SOURCE"
    POST_SOURCE_LINE=$(grep -n 'POST-SOURCE' "$DOCKERFILE" | head -1 | cut -d: -f1)
    {
        echo "FROM $SRC_TAG"
        echo "ARG LLVM_MEDIAN_COMMIT=$FULL_SHA"
        tail -n +"$((POST_SOURCE_LINE + 1))" "$DOCKERFILE"
    } > "$WRAPFILE"

    info "Starting docker build (cmake + ninja) ..."
    docker build \
        -t "$LOCAL_TAG" \
        -f "$WRAPFILE" \
        "$REPO_ROOT"

    cleanup_local
    trap - EXIT
else
    info "Starting docker build (this will take a while for the first run) ..."
    docker build \
        --build-arg "${BUILD_ARG_NAME}=${FULL_SHA}" \
        -t "$LOCAL_TAG" \
        -f "$DOCKERFILE" \
        "$REPO_ROOT"
fi

info "Build complete: $LOCAL_TAG"

# ── Push ──────────────────────────────────────────────────────────────────────
if [[ "$PUSH" == "true" ]]; then
    info "Tagging and pushing to Docker Hub ..."
    docker tag "$LOCAL_TAG" "$HUB_TAG"
    docker push "$HUB_TAG"
    info "Pushed: $HUB_TAG"
fi

# ── Update config.py ─────────────────────────────────────────────────────────
if [[ "$WRITE_CONFIG" == "true" ]]; then
    CONFIG="$REPO_ROOT/framework/core/config.py"
    [[ -f "$CONFIG" ]] || { warn "config.py not found, skipping --write-config"; }
    if [[ -f "$CONFIG" ]]; then
        info "Patching MEDIAN_COMMITS['$PROJECT'] in $CONFIG ..."
        # Replace the placeholder line e.g.:  "gcc":  "",
        python3 - <<PYEOF
import re, pathlib
path = pathlib.Path("$CONFIG")
text = path.read_text()
text = re.sub(
    r'("$PROJECT"\s*:\s*)"[^"]*"',
    r'\1"$FULL_SHA"',
    text,
)
path.write_text(text)
print("config.py updated")
PYEOF
    fi
fi

info "Done."
