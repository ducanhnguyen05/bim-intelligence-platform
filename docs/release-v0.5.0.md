# v0.5.0 release checklist and draft release notes

Status: **release candidate, prepared locally, not published.** Nothing below has been run. Each step that changes
the remote repository (push, merge, tag, release) needs the project owner's explicit approval after reviewing the
CP4 evidence ([CP4 report](ai/cp4-report.md)).

- Branch: `feature/v0.5.0-ai-assistant`. `main` and the tag `v0.4.0` are `f74aa97` and unchanged; `main` is an
  ancestor of the branch, so the merge is a fast-forward, as for v0.4.0.
- Evaluated application code: commit `64feead` (the four frozen runs). Later commits add evidence and documentation
  only (CP4 report §15 lists them and shows that no file under `backend/`, `apps/` or `deploy/` changed after it).

## Before publishing

1. **Owner review** of `docs/ai/cp4-report.md`, `bench/ai/cp4/` and the release-gate assessment (report §14).
2. **Push the feature branch** (suggested; not run):

   ```bash
   cd /home/user/persistent/bim-ai-v2
   git push origin feature/v0.5.0-ai-assistant
   ```

3. **CI on the pushed head**: the `viewer`, `backend` and `compose` jobs of `.github/workflows/ci.yml` must pass.
   The Compose stack (build, health checks, TLS, workflows, backup and restore) is verified only there: the
   development VM has no Docker. CI needs no GPU and runs no model (the assistant is tested with scripted models,
   and the frozen sets' reachability with the oracle).
4. **Optional:** a native Finnish speaker reviews the Finnish interface and answer texts (`apps/viewer/src/i18n/fi.ts`,
   `backend/assistant/outcome.py`, `lexicon.py`). Not required for the technical release; its absence is disclosed.

## Publishing (after approval)

5. **Release documentation commit** on the branch: the CHANGELOG heading `v0.5.0 (release candidate, …)` becomes
   `v0.5.0 (<date>)`; the README row says "Implemented, evaluated and released"; ADR-005's status becomes
   **Accepted**. Push it and wait for CI again.
6. **Fast-forward `main`** and tag, as for v0.4.0:

   ```bash
   git checkout main
   git merge --ff-only feature/v0.5.0-ai-assistant
   git tag -a v0.5.0 -m "v0.5.0: local AI assistant"
   git push origin main v0.5.0
   ```

7. **CI on `main`** passes.
8. **GitHub release** from the tag `v0.5.0` with the notes below (manual, in the GitHub interface).

## After publishing

- No model server, inference endpoint or demonstration is published: the assistant runs only where an operator
  starts a model server on loopback. The Compose deployment keeps the assistant off.
- Keep the evaluation databases (`bim_platform_cp4*_e2e`) or drop them; they hold only synthetic data.
- v0.6.0 is not started without a separate decision.

## Draft release notes

> **v0.5.0: local AI assistant**
>
> A project assistant that runs on a local model on your own GPU. It answers questions from the project data you
> may see, offers 3D actions that you apply with a click, and prepares three kinds of change (create a task, change
> a task, reserve material) that happen only when you press Confirm on the change's card.
>
> - **Local only:** an OpenAI-compatible model server (vLLM) on loopback. Default model Qwen3.5-9B; supported
>   alternative gpt-oss-20b at reasoning effort medium, chosen by the operator. No hosted AI service, no fallback.
> - **Off by default**, per server and per project; not available in the Compose deployment.
> - **Answers from what you may see:** the assistant's tools are the platform's own authorized queries, and the
>   server checks every reference an answer cites.
> - **Nothing changes without your click:** values come from your own words or selection; the platform's own
>   services run once, after re-checking permissions, versions and stock.
> - **English and Finnish** (the Finnish texts have not been reviewed by a native speaker).
> - **Evaluated** on a held-out set of 100 cases, two runs per model: see the CP4 report for the results and the
>   limitations. Answers can still be wrong or incomplete.
>
> Details: CHANGELOG.md, docs/adr/005-local-ai-assistant.md, docs/ai/local-models.md, docs/ai/cp4-report.md.
