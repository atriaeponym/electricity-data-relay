#!/bin/bash
# Commits docs/ and pushes it. Another run's publish, or a code push, may land on main meanwhile: the push is then
# rejected (« fetch first »), so the run rebases on it and tries again, up to 3 times. The data files are rewritten
# whole by each run, so on a conflict this run's files win (it read the sources last): `-X theirs` keeps the commit
# being replayed. Usage (from the repo root): ./publish.sh
set -euo pipefail
git config user.name "Atria.Eponym"
git config user.email "noreply@atriaeponym.com"
git add docs
if git diff --cached --quiet; then echo "nothing new"; exit 0; fi
git commit -q -m "data: $(date -u +%Y-%m-%dT%H:%MZ)"
for attempt in 1 2 3; do
  if git push -q; then echo "published (attempt $attempt)"; exit 0; fi
  echo "push rejected, rebasing on the new main (attempt $attempt)"
  git pull -q --rebase -X theirs
done
echo "push failed 3 times" >&2
exit 1
