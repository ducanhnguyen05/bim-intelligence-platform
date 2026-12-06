#!/usr/bin/env bash
# CP4 final regression (brief §9), at the repository's HEAD. Each step's output goes to its own file here; the exit
# codes to summary.txt. No model server runs (the assistant's tests use scripted providers).
set -uo pipefail
OUT=/home/user/persistent/llm/cp4/regression
REPO=/home/user/persistent/bim-ai-v2
cd "$REPO"
echo "head $(git rev-parse HEAD) $(date -u +%FT%TZ)" > "$OUT/summary.txt"
git status --porcelain >> "$OUT/summary.txt"
step() { local name=$1; shift; local t0=$(date +%s); "$@" > "$OUT/$name.txt" 2>&1; local rc=$?; echo "$name exit $rc ($(( $(date +%s) - t0 )) s)" | tee -a "$OUT/summary.txt"; }

backend() (
  cd "$REPO/backend" && set -a && . ./.env && set +a && unset STORAGE_ROOT && "$@"
)
step backend-pytest backend .venv/bin/pytest -q -p no:cacheprovider
step backend-deselected-corpus backend .venv/bin/pytest -q -p no:cacheprovider --collect-only -m corpus
step backend-deselected-ai-eval backend .venv/bin/pytest -q -p no:cacheprovider --collect-only -m ai_eval
step backend-ruff backend sh -c '.venv/bin/ruff check . && .venv/bin/ruff format --check .'
step backend-migrations backend .venv/bin/python manage.py makemigrations --check --dry-run
step backend-check-deploy backend env BIM_ENV=prod DJANGO_SECRET_KEY=ci-only-not-a-real-secret-0123456789-abcdefghijklmnopqrstuvwxyz \
  DJANGO_CSRF_TRUSTED_ORIGINS=https://bim.example.test .venv/bin/python manage.py check --deploy --fail-level WARNING

viewer() ( cd "$REPO/apps/viewer" && source /home/user/persistent/tools/env.sh && "$@" )
step viewer-typecheck viewer npm run typecheck
step viewer-typecheck-ai-demo viewer npx tsc --noEmit -p tests/ai-demo/tsconfig.json
step viewer-vitest viewer npx vitest run
step comparator-tests bash -c "cd '$REPO' && source /home/user/persistent/tools/env.sh && node --test bench/compare.test.mjs"
step viewer-playwright viewer npx playwright test
echo "done $(date -u +%FT%TZ)" >> "$OUT/summary.txt"
