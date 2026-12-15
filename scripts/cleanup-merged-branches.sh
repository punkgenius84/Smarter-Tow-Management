#!/usr/bin/env bash
# List (and with --apply, delete) remote branches that are fully done:
#   - every commit is already in main, or
#   - a merged pull request was merged at exactly this branch's current commit (squash merge).
# Never touches main, preview/wayne-test, or any branch that an open pull request uses.
# Run from the repo root in Codespaces:  bash scripts/cleanup-merged-branches.sh
# Then, after checking the list:          bash scripts/cleanup-merged-branches.sh --apply
set -euo pipefail
REPO="punkgenius84/Smarter-Tow-Management"
git fetch -q origin '+refs/heads/*:refs/remotes/origin/*' --prune
prs="$(for page in 1 2 3; do gh api "repos/$REPO/pulls?state=all&per_page=100&page=$page" \
  --jq '.[] | "\(.state)\t\(.merged_at // "-")\t\(.head.ref)\t\(.head.sha)\t\(.base.ref)"'; done)"
open_refs="$(printf '%s\n' "$prs" | awk -F'\t' '$1=="open"{print $3; print $5}' | sort -u)"
merged_heads="$(printf '%s\n' "$prs" | awk -F'\t' '$2!="-"{print $3"\t"$4}')"
delete=()
while read -r sha ref; do
  name="${ref#refs/remotes/origin/}"
  case "$name" in main|preview/wayne-test|HEAD) continue;; esac
  if printf '%s\n' "$open_refs" | grep -qxF "$name"; then continue; fi
  if git merge-base --is-ancestor "$sha" origin/main \
     || printf '%s\n' "$merged_heads" | grep -qxF "$name"$'\t'"$sha"; then
    delete+=("$name")
  fi
done < <(git for-each-ref --format='%(objectname) %(refname)' refs/remotes/origin)
echo "${#delete[@]} branches are done and safe to delete:"
printf '  %s\n' "${delete[@]}"
if [[ "${1:-}" == "--apply" && ${#delete[@]} -gt 0 ]]; then
  git push origin --delete "${delete[@]}"
  echo "Deleted ${#delete[@]} branches."
else
  echo "Nothing deleted. Run again with --apply to delete these."
fi
