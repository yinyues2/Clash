#!/usr/bin/env bash
# Publish validated outputs; only rebase over disjoint generated files.
set -euo pipefail
mode=${1:?mode required}
family=${2:?family required}
case "$family" in AI|Google|Meta|Finance) ;; *) echo 'Invalid family' >&2; exit 2;; esac
case "$mode" in
  clash)
    outputs=("${family}_No_Resolve.yaml" "Surge/${family}.list")
    message="chore: update $family rules"
    ;;
  surge)
    outputs=("${family}.list")
    message="chore: sync $family rules from Clash"
    ;;
  *) echo 'Invalid mode' >&2; exit 2;;
esac
# No other paths are eligible for an automatic rebase.
other_paths=()
for other in AI Google Meta Finance; do
  [[ "$other" == "$family" ]] && continue
  if [[ "$mode" == clash ]]; then
    other_paths+=(":(exclude)${other}_No_Resolve.yaml" ":(exclude)Surge/${other}.list")
  else
    other_paths+=(":(exclude)${other}.list")
  fi
done
summary() { printf '%s\n' "$*"; if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then printf '%s\n' "$*" >> "$GITHUB_STEP_SUMMARY"; fi; }
base=$(git rev-parse HEAD)
git add -- "${outputs[@]}"
if git diff --cached --quiet -- "${outputs[@]}"; then
  summary "$family rules unchanged."
  exit 0
fi
git diff --cached --check -- "${outputs[@]}"
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
git commit --only -m "$message" -- "${outputs[@]}"
for attempt in 1 2 3 4 5; do
  git fetch --no-tags origin refs/heads/main
  latest=$(git rev-parse FETCH_HEAD)
  if [[ "$base" != "$latest" ]]; then
    if ! git merge-base --is-ancestor "$base" "$latest" || ! git diff --quiet "$base" "$latest" -- . "${other_paths[@]}"; then
      echo '::error::main changed inputs or this rule family; rerun against latest main.' >&2
      exit 1
    fi
    echo "Only other rule families changed; rebasing the local bot commit (attempt $attempt)."
    git rebase --onto "$latest" "$base"
    base=$latest
  fi
  if git push origin HEAD:refs/heads/main; then
    summary "Published $family rules."
    exit 0
  fi
  if [[ "$attempt" != 5 ]]; then sleep "$attempt"; fi
done
echo '::error::Unable to publish after five normal push attempts.' >&2
exit 1
