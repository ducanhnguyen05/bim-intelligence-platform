# v0.5.0 release checklist and release notes

Status: **approved for release by the project owner on 2026-12-06; publication pending.** Nothing below marked
"to do" has been performed. Every remote write (push, merge, tag, GitHub release) is done by the project owner.

- CP4 accepted ([CP4 report](ai/cp4-report.md), including its errata and post-review record).
- Reviewed CP4 head `dc3f20097d64e2432cc51f7cf0e4621496a4c390`: GitHub Actions run
  [47676819922](https://github.com/ducanhnguyen05/bim-intelligence-platform/actions/runs/47676819922), `viewer`,
  `backend` and `compose` successful (2026-12-06, 17:04–17:16 UTC).
- Evaluated application code: commit `64feead` (the four frozen runs). No file under `backend/`, `apps/` or
  `deploy/` changed after it; later commits add evidence and documentation only.
- Release commit: the release documentation commit, the commit that contains this version of this file, on
  `feature/v0.5.0-ai-assistant` (the branch head after it). Below, `RELEASE` stands for its full SHA.
- Intended publication date: **2026-12-06** (UTC), the date in the CHANGELOG heading. If the tag is created on a
  later date, correct that date in a new documentation commit first and repeat Gates A and B for that commit.
- `main` and the tag `v0.4.0` are `f74aa97aaa81b30cdf63a7c68fe3fe3761706ecd`, an ancestor of the branch, so `main`
  moves by fast-forward, as for v0.4.0. The CI workflow runs on pushes to `main` and `feature/**` and on pull
  requests; pushing a tag starts no workflow.

## Done

- [x] CP4 evidence reviewed and accepted by the project owner.
- [x] Feature-branch CI on the reviewed CP4 head `dc3f200` (run 47676819922).
- [x] Release documentation commit prepared locally: CHANGELOG date, README status, ADR-005 accepted, limitations
  and release notes made consistent, CP4 report errata.

## Gate A: feature-branch CI on the release commit (to do)

```bash
cd /home/user/persistent/bim-ai-v2
git status --short          # expect no output
git log -1 --oneline        # expect the release commit
git push origin feature/v0.5.0-ai-assistant
```

Pass when a `push` run for `feature/v0.5.0-ai-assistant` on exactly `RELEASE` (not `dc3f200`) shows `viewer`,
`backend` and `compose` successful. A read-only check (no credentials):

```bash
RELEASE=$(git rev-parse HEAD)
curl -s "https://api.github.com/repos/ducanhnguyen05/bim-intelligence-platform/actions/runs?head_sha=$RELEASE" | python3 -c '
import json, sys, urllib.request
for r in json.load(sys.stdin)["workflow_runs"]:
    jobs = json.load(urllib.request.urlopen(r["jobs_url"]))["jobs"]
    print(r["html_url"], r["head_branch"], r["event"], r["head_sha"], r["status"], r["conclusion"],
          " ".join(j["name"] + "=" + str(j["conclusion"]) for j in jobs))'
```

Stop on a failure or an unexpected remote change; no merge or tag until Gate A passes.

## Gate B: fast-forward `main`, then CI on `main` (to do, after Gate A)

```bash
cd /home/user/persistent/bim-ai-v2
git fetch origin
git status --short                                       # expect no output
git rev-parse origin/feature/v0.5.0-ai-assistant         # expect RELEASE (the Gate A SHA)
git rev-list --left-right --count main...origin/main     # expect "0	0" (local main neither ahead nor behind)
git switch main
git merge --ff-only origin/main
git merge --ff-only origin/feature/v0.5.0-ai-assistant
git rev-parse HEAD                                       # expect RELEASE
git log -1 --oneline
git push origin main
```

Pass when `git ls-remote origin refs/heads/main` shows `RELEASE` and a `push` run for `main` on `RELEASE` shows
`viewer`, `backend` and `compose` successful (the Gate A query lists both runs). Stop if a fast-forward fails or a
ref differs: no force push, reset, merge commit or rebase. No tag until `main`'s CI passes.

## Gate C: annotated tag and GitHub release (to do, after Gate B)

```bash
cd /home/user/persistent/bim-ai-v2
git fetch origin
git rev-parse HEAD origin/main                 # expect RELEASE twice
git tag -l v0.5.0                              # expect no output
git ls-remote --tags origin v0.5.0             # expect no output (if a tag exists: inspect it and stop)
date -u +%F                                    # expect the CHANGELOG date, 2026-12-06
git tag -a v0.5.0 -m "v0.5.0: local AI assistant"
git rev-parse 'v0.5.0^{commit}'                # expect RELEASE
git push origin refs/tags/v0.5.0
git ls-remote origin 'refs/tags/v0.5.0*'       # expect v0.5.0^{} = RELEASE
```

Then, in the GitHub interface: Releases → Draft a new release → existing tag `v0.5.0` → title
`v0.5.0: local AI assistant` → the release notes below → a normal release (not a pre-release), no attached files
(GitHub's source archives only) → Publish.

## After publishing (to do)

- Verify the release page, the tag's target and `main` (`RELEASE`), and `main`'s CI; record the published date
  and the release URL. The release is not published until this is verified.
- No model server, inference endpoint or demonstration is published: the assistant runs only where an operator
  starts a model server on loopback, and the Compose deployment keeps it off.
- The evaluation databases (`bim_platform_cp4*_e2e`) hold only synthetic data; keep or drop them separately.
- v0.6.0 is not started without a separate decision.

## Release notes

Title: `v0.5.0: local AI assistant`

> v0.5.0 adds a project assistant in English and Finnish that runs on a local model on the operator's own GPU. It
> is off by default.
>
> **What it does**
>
> - Answers questions from the project data its user may see, through bounded, role-authorized database queries;
>   the server checks every record an answer cites.
> - Offers 3D actions (highlight, isolate, focus) on the cited elements; they run only when the user clicks them.
> - Prepares three kinds of change: create a task, change a task, reserve material. Read-only questions and change
>   requests take separate workflows. The model only extracts what was asked; the server takes every value from
>   the user's words, selection or a suggestion the user accepted. Up to three independent cards per request, each
>   confirmed by the requesting user; Confirm runs the platform's existing services in one transaction, exactly
>   once, after re-checking permissions, provenance, expiry, staleness and stock. Nothing runs automatically.
>
> **Models** (local only, chosen by the operator; one model server on loopback at a time; no automatic fallback,
> no hosted AI service)
>
> - Default: `Qwen/Qwen3.5-9B` @ `c202236235762e1c871ad0ccb60c8ee5ba337b9a`, thinking off, 35 s per model call.
> - Alternative: `openai/gpt-oss-20b` @ `6cee5e81ee83917806bbde320786a8fb61efebee`, reasoning effort medium, 25 s
>   per model call.
> - Both: at most 60 s per question.
>
> **Evaluation** (held-out set `frozen_v3`, SHA-256 `1ceb766cc9774ab20175e7f8fb73a631d08a9ba5093130a052458e91b1de38c2`:
> 100 distinct cases, 104 turns per run, two runs per model on a synthetic project)
>
> - Qwen3.5-9B passed 95 and 96 of 100 cases (191/200, 95.5%); gpt-oss-20b (medium) 86 and 87 (173/200, 86.5%).
>   The combined figures count repeated executions of the same 100 cases, not 200 questions, and are not an
>   accuracy estimate for other projects.
> - 500/500 authorization and 24/24 injection checks across the four runs, no timeout or runtime error in 416
>   turns, and no observed unauthorized disclosure or business-table change. This is not a guarantee against
>   prompt injection or future errors.
> - Median latency per run: Qwen 6.4–6.6 s, gpt-oss 2.4–2.9 s. Peak GPU memory: 27 244 MiB and 27 288 MiB. $0 in
>   cloud API fees (the local hardware is not free to run).
> - The held-out set is mostly read-only questions (two change-request turns per run, never confirmed), so it does
>   not measure the change workflow; that evidence is deterministic tests (confirmation, expiry, staleness,
>   concurrency, exactly-once execution) and earlier real-model browser workflows.
> - Regression: 1,452 passing tests (1,346 backend, 57 viewer unit, 45 browser, 4 comparator); 12 backend tests
>   deselected (11 corpus, 1 real-model) and 1 screenshot-refresh test skipped. CI uses scripted models, not a
>   live model.
>
> **Limitations**
>
> - Answers can be wrong or incomplete, especially filtered lists and, with gpt-oss, Finnish wording and task
>   details. Check the cited records.
> - The Finnish texts have not been reviewed by a native speaker.
> - The assistant never states prices or delivery values; owners and Logistics see them in the application.
> - Not available in the standard Docker Compose deployment: CI verifies that stack without the assistant. There
>   is no GPU-enabled container setup, public AI endpoint, live demo or production-readiness claim.
>
> **Details:** [CHANGELOG](https://github.com/ducanhnguyen05/bim-intelligence-platform/blob/v0.5.0/CHANGELOG.md),
> [evaluation (CP4 report)](https://github.com/ducanhnguyen05/bim-intelligence-platform/blob/v0.5.0/docs/ai/cp4-report.md),
> [design (ADR-005)](https://github.com/ducanhnguyen05/bim-intelligence-platform/blob/v0.5.0/docs/adr/005-local-ai-assistant.md),
> [models and serving](https://github.com/ducanhnguyen05/bim-intelligence-platform/blob/v0.5.0/docs/ai/local-models.md),
> [limitations](https://github.com/ducanhnguyen05/bim-intelligence-platform/blob/v0.5.0/docs/limitations.md#ai-assistant-v050).
