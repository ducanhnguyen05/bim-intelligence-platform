# Recurring maintenance and 3D service colours, v0.6.0 CP2

Synthetic data only: the project *Harbour Workshop (demo)* from `manage.py seed_harbour_demo`, on the synthetic Harbour
Workshop building (three model versions), in a test database. Dates are relative to the day of seeding (21 December
2026). Taken by `apps/viewer/tests/e2e/service-cp2-screenshots.spec.ts` (`SERVICE_CP2_SCREENSHOTS=<folder>`),
1440 × 900, in this order (the run changes the demo: it confirms one location). No AI model is involved in any of
them; the assistant is not shown.

| File | Role | Shows |
|---|---|---|
| `01-owner-construction-layer.png` | Owner | The whole building, 3D panel on *Construction tasks*: the four construction tasks in their colours, spatial tree with the equipment classes |
| `02-owner-service-layer.png` | Owner | Same building and camera, *Service*: one asset in each state, the rest of the building see-through; the legend with counts and the two assets whose location is uncertain (listed, not coloured) |
| `03-owner-no-colours.png` | Owner | Same building and camera, *None*: the model's own appearance |
| `04-owner-service-selection.png` | Owner | *Service* with the air handling unit selected: the selection colour on top of its service colour |
| `05-manager-due-list.png` | Facility Manager | The due list: summary with scheduler status, every group with its count, overdue rows in red, orders and technicians, *Show in 3D* |
| `06-manager-due-missed-dates.png` | Facility Manager | Due list, group *Skipped dates*: a monthly test whose earlier missed dates were recorded as skipped |
| `07-manager-plans.png` | Facility Manager | All plans, retired included: schedule, next due date, technician, state and groups |
| `08-manager-plan.png` | Facility Manager | One plan: schedule, lead time, next dates with the day each order appears, actions, its orders |
| `09-manager-plan-form-preview.png` | Facility Manager | A new plan on an asset after *Check dates*: the server's dates, then *Create plan* |
| `10-manager-generated-order.png` | Facility Manager | An order created by the scheduler: *Scheduled for* date and a link to its plan |
| `11-technician-my-work.png` | Technician A | Only their own orders |
| `12-technician-focus-3d.png` | Technician A | *Show in 3D* from an order: the pump selected, everything else see-through, the note to show normally |
| `13-technician-own-overlay.png` | Technician A | *My service work*: colours only on the equipment of their own unfinished orders |
| `14-manager-completion-plan-moved.png` | Facility Manager | A plan counted from completion: the accepted filter change moved the next date |
| `15-manager-identity-review-first.png` | Facility Manager | EL-02 changed class: the location waits for an owner or manager to resolve the identity review |
| `16-manager-held-location-confirm.png` | Facility Manager | SD-02 came back in v3: still held, plan still due; confirming the location with a note |
| `17-manager-location-confirmed.png` | Facility Manager | After the confirmation: no warning, *Show in 3D* available, the event in the asset's history |
| `18-worker-construction-only.png` | Construction worker | Their own tasks; no Service layer, tab or page |
| `19-manager-due-list-fi.png` | Facility Manager | The due list in Finnish (not reviewed by a native speaker; parts of the header are still English) |

CP1 findings addressed: identifiers and user names no longer wrap (05, 07); the equipment and the selected element are
visible through walls and roofs (02, 04, 12). Long pages scroll to every action: checked by
`service-plans.spec.ts` on a 1280 × 560 window, with the keyboard.
