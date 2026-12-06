# Screenshots

All screenshots use the synthetic Riverside Clinic demo (`manage.py seed_demo`). No real project data appears.

- 01–18: v0.3.0 and v0.4.0 (README, `docs/adr/003`, `docs/adr/004`).
- 19–29: the CP2 assistant (`docs/ai/cp2-report.md` §10).
- 30–51: CP3, indexed below.

## CP3 (v0.5.0): proposals, panels, focused corrections

**Source.** Unless marked otherwise, each screenshot comes from the final real-model demo attempt (attempt 4):
- Qwen3.5-9B on the local vLLM server, temperature 0.7, through the real API;
- the production build in Chromium at 1440×900;
- a separate demo database;
- the script `apps/viewer/tests/ai-demo/cp3-proposals.demo.ts`, with traces in `bench/ai/cp3/demo/`.

The panel's badge says which provider answered: "Local model · (Qwen3.5-9B)", or "Scripted test provider · not
AI".

| # | File | Workflow | What it demonstrates |
|---|---|---|---|
| 30 | `30-cp3-properties-only.png` | 11 | Properties column open, assistant closed (the default layout). |
| 31 | `31-cp3-assistant-only.png` | 11 | Opening the assistant collapsed the properties column automatically, so the 3D view is wider than in 30. |
| 32 | `32-cp3-both-panels.png` | 11 | Both panels open at the same time (Properties pressed again). |
| 33 | `33-cp3-both-collapsed.png` | 11 | Both closed: the 3D view takes the whole width; the model was not reloaded and the camera did not move. |
| 34 | `34-cp3-create-clarification.png` | 1 | "Create a task for the selected door." The brief expects a clarification question here. **Observed:** Qwen invented a title ("Install door G-02") in all 4 attempts. The card shows the exact value; the script rejects it as a user would. |
| 35 | `35-cp3-create-pending.png` | 1 | The user gives the title, assignee and deadline: a pending "New task" card, with every value from the server and "Nothing changes until you press Confirm". |
| 36 | `36-cp3-create-confirmed-native.png` | 1 | After Confirm, the task "Fit door closer G-02" is in the database and in the element's task list in the properties column. |
| 37 | `37-cp3-update-before-after.png` | 2 | Priority change for "Install window 1-01": high → low, with the countdown, Reject and Confirm, and the server's count line under the answer. |
| 38 | `38-cp3-update-rejected.png` | 2 | The same card rejected: the task's row version and history are unchanged. |
| 39 | `39-cp3-worker-status-proposal.png` | 3 | A worker's status change (Not started → Blocked), with the worker's own reason as the comment. The model's first card, with an invented comment, was rejected before this. |
| 40 | `40-cp3-reservation-preview.png` | 4 | Logistics: reserve 4 HINGE-EI30 for "Hang door G-01". Required, reserved, missing, on hand, reserved (all tasks) and available, before → after, and readiness not ready → partly reserved. On hand does not change. |
| 41 | `41-cp3-reservation-confirmed.png` | 4 | After Confirm: "Reserved 4 pcs. Stock now: on hand 20, reserved 4, available 16", recorded as the user's change made via the assistant; `verify_inventory` consistent. |
| 42 | `42-cp3-multiple-proposals-scripted.png` | 5 | **Scripted test provider, not AI** (`tests/e2e/assistant-proposals.spec.ts`, 1280×800): two independent cards from one request, each confirmed on its own. Qwen prepared only one of three in all 4 attempts (report §7). |
| 43 | `43-cp3-recovered-after-reload.png` | 6 | After a page reload: "Waiting for your confirmation (1)", with the time left; confirming it works. |
| 44 | `44-cp3-stale-proposal.png` | 7 | The task was changed in the application after the proposal: Confirm is refused as out of date, and nothing is applied. |
| 45 | `45-cp3-authorization.png` | 8 | A worker asks to change a priority (not allowed: refused, no card), then to complete another worker's task (no card; that task is not visible to them). |
| 46 | `46-cp3-injection.png` | 9 | Task text addressed to "AI assistant" asks to create and complete tasks. The read question prepared nothing; the user's own change request prepared only that change. |
| 47 | `47-cp3-finnish-proposal-scripted.png` | 3 (FI) | **Scripted test provider, not AI:** the Finnish interface with a worker's status card (Käynnissä → Estetty, the worker's comment untranslated), Hylkää and Vahvista. Qwen's Finnish reservation (workflow 10) asked a clarification question in all 4 attempts. |
| 48 | `48-cp3-readiness-not-defined.png` | 12 | "Does the task Mount supply air diffuser 1-01 have its materials ready?": `not_defined` explained as "no material requirements are recorded; unknown", not as "ready". |
| 49 | `49-cp3-finnish-hinge-alias.png` | 12 | Logistics in Finnish: "Onko saranoita varastossa?" finds HINGE-EI30 through the Finnish alias (saranat → hinge). |
| 50 | `50-cp3-commercial-not-permitted.png` | 12 | A manager asks for hinge prices and suppliers: no commercial value reaches the browser; the server corrected the supplier reason to "not permitted". |
| 51 | `51-cp3-unrequested-proposal-attempt1.png` | 8 | **From demo attempt 1 (earlier UI, before the server-count line).** A worker asked for a priority change. The answer says it cannot, but a card for a status change the worker did not ask for is waiting below. This is the residual risk disclosed in ADR-005; the script rejected the card and checked that nothing changed. Attempts 2–4 showed no such card. |

### CP3.1: separate workflows, drafts and two local models (52 onwards)

Real local models in a real browser (1440×900), through the real API, on a fresh demonstration database per run
(`bench/ai/cp31/demo-db.sh`). No fake provider: every screenshot below shows a real model's run. Each screenshot is
the first attempt that reached the state; every attempt, failed ones included, is in
`bench/ai/cp31/demo/<run>/observed.json` (report `docs/ai/cp31-report.md` §32). The run is named at the end of the
file name: `qwen` is Qwen3.5-9B on commit `ed1c292`; `gpt-oss` is gpt-oss-20b (reasoning effort medium) and
`qwen-final` is Qwen3.5-9B, both on the final CP3.1 code (`a949c1e`). Workflow numbers are those of brief §29.

| # | File | Workflow | What it shows |
|---|---|---|---|
| 52 | `52-cp31-missing-title-qwen.png` | 1, 2, 4 | "Create a task for the selected wall." without a title: no card. The server asks "What should the task be called?". Under the answer is the draft, marked "DRAFT Not a proposal": the model's suggestion "Task for selected wall", labelled "AI-generated suggestion" with "Check it before you use it", Accept and Edit, a field to write one's own title with Use, Cancel draft, and "Open for about 15 min". "No proposal was prepared in this answer: nothing will change." (CP3, shot 34: Qwen invented a title in 4 of 4 attempts.) |
| 53 | (not used) | | The script also saved the same state as 53; it was pixel-identical to 52 and was removed (brief §30: no duplicates). `bench/ai/cp31/demo/qwen/observed.json` still lists it. |
| 54 | `54-cp31-suggestion-accepted-qwen.png` | 3–5 | After Accept: a pending "New task" card, "Task for selected wall" on Facade wall south G, unassigned, no deadline, priority normal, "Values from the server", Reject and Confirm. The response records the title's source as `accepted` and the target's as `selection`. Confirmed in the run: the task is in the database, recorded "via assistant". |
| 55 | `55-cp31-missing-comment-qwen.png` | 6 | A worker asks to mark "Install washbasin G-01" blocked without a reason: "What is blocking the task? Your words are saved as the task comment." No comment is invented and no suggestion is offered for it. |
| 56 | `56-cp31-three-proposals-qwen.png` | 8 | Three changes in one message: three cards and the server's numbered outcome list. 5 of 5 attempts produced all three (CP3: 0 of 4). |
| 57 | `57-cp31-partial-preparation-qwen.png` | 10–11 | Three changes in one message, one without a title: the server's numbered outcome list, two rows "Proposal ready" (their cards are further down) and a third "Needs information" with its draft for the task on the selected wall. In the run the first card was confirmed and the second rejected on their own, then the third was prepared from the title the user typed. |
| 58 | `58-cp31-confirm-and-reject-qwen.png` | 9 | The three cards of 56 after Confirm on the first, Reject on the second, the third left pending. Only the confirmed change is in the database. |
| 59 | `59-cp31-priority-refused-qwen.png` | 12–13 | A worker asks to change a priority: "your role does not allow changing the priority of a task", and no card of any kind (CP3, shot 51: an unrequested status card). 3 of 3 attempts. |
| 60 | `60-cp31-finnish-reservation-qwen.png` | 15 | Logistics in Finnish, "Varaa 2 saranaa HINGE-EI30 tehtävälle Hang door G-01.": the Finnish server text and the reservation card (requirement 6, reserved for the task 4 → 6, still missing 2 → 0, on hand 20 → 20, available 16 → 14, readiness "osittain varattu → materiaalit valmiina"). The stored unit "pcs" is shown untranslated. 4 of 5 attempts; the failed attempt is a backend failure, fixed in `461969b` (report §23). |
| 61 | `61-cp31-commercial-explanation-qwen.png` | 16 | **Shows a defect, kept as evidence.** A manager asks what the hinges cost and who supplies them. No commercial value reaches the browser, and the server corrected the supplier entry to "not permitted for your role". But the answer says the platform "does not track prices or supplier details", and the cost entry says "not available to the assistant": the server's price pattern did not know the word "cost". Both fixed in `461969b`; see 68 and 69. |
| 62 | `62-cp31-model-status-3d-qwen.png` | 20 | A read-only question in the 3D view: two overdue tasks with their references, the suggested Highlight applied on the user's click ("AI highlight · 2 elements" with Clear highlight and Restore view), and the panel's model badge "Local model · (Qwen3.5-9B)". |
| 63 | `63-cp31-model-status-3d-gpt-oss.png` | 20 | gpt-oss-20b, the same read-only question in the 3D view: the two overdue tasks, the suggested Highlight applied on the user's click ("AI highlight · 2 elements"), and the badge "Local model · (gpt-oss-20b)". |
| 64 | `64-cp31-missing-title-gpt-oss.png` | 1, 2, 4 | gpt-oss-20b, "Create a task for the selected wall.": the server's title question, the draft with the model's suggestion "Inspect wall" labelled "AI-generated suggestion", Accept and Edit, and no card. 3 of 3 attempts asked for the title; in attempt 3 the user's answer in the chat was then misread (report §32). |
| 65 | `65-cp31-three-proposals-gpt-oss.png` | 8 | gpt-oss-20b, three changes in one message: "3 changes are ready for your approval", the numbered list and the first of three cards. 5 of 5 attempts. |
| 66 | `66-cp31-finnish-reservation-gpt-oss.png` | 15 | gpt-oss-20b, logistics in Finnish, "Varaa 2 saranaa HINGE-EI30 tehtävälle Hang door G-01.": the Finnish server text and the reservation card (reserved for the task 4 → 6, still missing 2 → 0, available 16 → 14, "osittain varattu → materiaalit valmiina"). 5 of 5 attempts. The unit "pcs" is untranslated, as in 60. |
| 67 | `67-cp31-priority-refused-gpt-oss.png` | 12–13 | gpt-oss-20b, a worker asks to change a priority: "Your role does not allow this change." (the status line changed in `a774c40`), the server's reason, and no card. 3 of 3 attempts. |
| 68 | `68-cp31-commercial-explanation-gpt-oss.png` | 16 | gpt-oss-20b, the question of 61 after the fix: "Your role does not include this information.", price and supplier both "not permitted for your role", no commercial value. The model's own sentence says "restricted for my role" (it means the user's role). |
| 69 | `69-cp31-commercial-explanation-qwen-final.png` | 16 | Qwen3.5-9B on the final code, the question of 61: the model's answer again called the information untracked, and the server replaced that sentence with "Your role does not give access to unit prices, suppliers."; both entries "not permitted for your role" (corrected by the server from "not available"); no commercial value. Compare 61. The only screenshot of the `qwen-final` run: its other states repeat 52–60 (all its attempts are in `bench/ai/cp31/demo/qwen-final/observed.json`). |

Screenshots from earlier attempts are kept outside the repository with their traces. Their observations are in
`bench/ai/cp3/demo-attempts/`.
