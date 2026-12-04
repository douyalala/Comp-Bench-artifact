#!/bin/bash
# incremental_checkout.sh -- timestamp-preserving git commit switch
#
# Usage:
#   bash incremental_checkout.sh <FROM_COMMIT> <TO_COMMIT> <REPO_DIR>
#
# Switches the working tree from FROM_COMMIT to TO_COMMIT by touching only the
# files that actually changed between the two commits.  Files whose content
# did not change keep their original mtime, so Make / Ninja will NOT rebuild
# them, enabling true incremental builds.
#
# Prerequisites:
#   - REPO_DIR is a valid git working tree currently at (or near) FROM_COMMIT
#   - Both commits are present in the local repo (fetched/cloned)
#
# Exit codes:
#   0  success
#   1  argument error or git failure

set -euo pipefail

FROM_COMMIT="${1:-}"
TO_COMMIT="${2:-}"
REPO_DIR="${3:-}"

# ── Terminal helpers ──────────────────────────────────────────────────────────
COLOR_GREEN='\033[0;32m'
COLOR_YELLOW='\033[0;33m'
COLOR_RED='\033[0;31m'
COLOR_RESET='\033[0m'

info()  { echo -e "${COLOR_GREEN}[checkout] $*${COLOR_RESET}"; }
warn()  { echo -e "${COLOR_YELLOW}[checkout] $*${COLOR_RESET}"; }
error() { echo -e "${COLOR_RED}[checkout] $*${COLOR_RESET}" >&2; }

# _progress <done> <total> <label>
_progress() {
    local done=$1 total=$2 label=${3:-files}
    local bar_width=36
    local pct=$(( total > 0 ? done * 100 / total : 100 ))
    local filled=$(( total > 0 ? done * bar_width / total : bar_width ))
    local bar=""
    for ((j = 0; j < filled;     j++)); do bar+="█"; done
    for ((j = filled; j < bar_width; j++)); do bar+="░"; done
    printf '\r\033[0;32m[checkout]\033[0m [%s] %3d%%  %d/%d %s' \
        "$bar" "$pct" "$done" "$total" "$label"
}


# ── Argument validation ───────────────────────────────────────────────────────
if [[ -z "$FROM_COMMIT" || -z "$TO_COMMIT" || -z "$REPO_DIR" ]]; then
    error "Usage: $0 <FROM_COMMIT> <TO_COMMIT> <REPO_DIR>"
    exit 1
fi

if [[ ! -d "$REPO_DIR/.git" ]]; then
    error "Not a git repository: $REPO_DIR"
    exit 1
fi

cd "$REPO_DIR"

# Suppress git's auto-gc noise ("Auto packing the repository...").
# We're doing many object accesses in bulk; gc can run after if needed.
git config gc.auto 0

# Resolve short SHAs to full 40-char hashes so comparisons are reliable
FROM_FULL=$(git rev-parse "$FROM_COMMIT" 2>/dev/null) || {
    error "Cannot resolve FROM_COMMIT '$FROM_COMMIT'"
    exit 1
}
TO_FULL=$(git rev-parse "$TO_COMMIT" 2>/dev/null) || {
    error "Cannot resolve TO_COMMIT '$TO_COMMIT'"
    exit 1
}

# Already there?
CURRENT=$(git rev-parse HEAD 2>/dev/null || echo "")
if [[ "$CURRENT" == "$TO_FULL" ]]; then
    info "Already at ${TO_FULL:0:12} — nothing to do"
    exit 0
fi

info "Incremental checkout: ${FROM_FULL:0:12} → ${TO_FULL:0:12}"

# ── Step 1: Classify changed files ───────────────────────────────────────────
diff_output=$(git diff --name-status "$FROM_FULL" "$TO_FULL")
total=$(echo "$diff_output" | grep -c . 2>/dev/null || echo 0)

if [[ $total -eq 0 ]]; then
    info "No file changes between the two commits — updating HEAD only"
    git reset --quiet --mixed "$TO_FULL"
    info "Done. HEAD is now $(git rev-parse --short HEAD)"
    exit 0
fi

info "Classifying $total changed path(s) ..."

update_files=()   # M / A / T  →  git checkout TO -- <file>
delete_files=()   # D          →  git rm

while IFS=$'\t' read -r status file rest; do
    prefix="${status:0:1}"
    case "$prefix" in
        M|A|T)
            update_files+=("$file")
            ;;
        D)
            delete_files+=("$file")
            ;;
        R|C)
            # $file = old path, $rest = new path
            update_files+=("$rest")
            [[ "$prefix" == "R" ]] && delete_files+=("$file")
            ;;
        *)
            warn "Unhandled diff status '$status' for '$file' — skipping"
            ;;
    esac
done <<< "$diff_output"

# ── Step 2: Update index, then write changed files in chunks with progress ────
# git read-tree updates the entire index to TO_FULL in a single tree traversal.
# git checkout-index --stdin per chunk writes files from the already-updated
# index — no tree traversal per chunk, just blob writes — so chunk overhead is
# minimal.  Chunking exists solely to drive the progress bar.
CHUNK=500

if [[ ${#update_files[@]} -gt 0 ]]; then
    n_update=${#update_files[@]}
    git read-tree "$TO_FULL"
    processed=0
    _progress 0 "$n_update" "files written"
    for (( i = 0; i < n_update; i += CHUNK )); do
        chunk=("${update_files[@]:i:CHUNK}")
        printf '%s\0' "${chunk[@]}" | git checkout-index -f --stdin -z
        processed=$(( processed + ${#chunk[@]} ))
        _progress "$processed" "$n_update" "files written"
    done
    echo
fi

# ── Step 3: Remove deleted files from working tree ───────────────────────────
# git read-tree already removed these files from the index; we only need to
# delete the actual files on disk.
if [[ ${#delete_files[@]} -gt 0 ]]; then
    info "Removing ${#delete_files[@]} deleted file(s) ..."
    printf '%s\0' "${delete_files[@]}" | xargs -0 rm -f --
fi

# ── Step 4: Move HEAD to TO_FULL ─────────────────────────────────────────────
# The index is already at TO_FULL (from git read-tree above).
# git reset --mixed just moves HEAD without touching the working tree.
git reset --quiet --mixed "$TO_FULL"

info "Done — ${#update_files[@]} updated, ${#delete_files[@]} deleted. HEAD is now $(git rev-parse --short HEAD)"
