# Service management, v0.6.0 CP1

Synthetic data only: the project *Riverside Clinic service (demo)* from `manage.py seed_service_demo`, on the synthetic
Riverside Clinic building, in a test database. Taken by `apps/viewer/tests/e2e/service-screenshots.spec.ts`
(`SERVICE_SCREENSHOTS=<folder>`), 1440 × 900.

| File | Shows |
|---|---|
| `01-manager-assets.png` | Facility manager: the asset register with status, condition, active orders and overdue work |
| `02-manager-work-orders.png` | Work orders: blocked, awaiting review, in progress, assigned, open; one overdue |
| `03-manager-request-board.png` | The request board: to decide, waiting for the technician, decided (with its corrective order) |
| `04-manager-defect-to-order.png` | Accepting a defect: the form for the one corrective order it creates |
| `05-manager-review.png` | Review of an inspection: approve or send back, the submitted record, the history |
| `06-record-with-correction.png` | An approved record that cannot be changed, with a correction below it |
| `07-manager-asset.png` | An asset: entered data, element, its work orders and service history |
| `08-manager-3d-service-tab.png` | 3D model: the selected door's Service tab with its asset and active work |
| `09-manager-3d-register.png` | 3D model: registering a selected window as an asset |
| `10-technician-my-work.png` | Technician: only their own work, with their completed order below |
| `11-technician-submission.png` | Technician: the completion form with the checklist |
| `12-owner-all-tabs.png` | Owner: the property tabs IFC, Tasks, Materials and Service |
| `13-worker-no-service.png` | Construction worker: tabs IFC, Tasks and Materials, no Service tab and no Service page |
