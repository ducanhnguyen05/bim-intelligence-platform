# Service management: short guide

For owners, facility managers and service technicians. Rules behind it: [ADR-006](../adr/006-service-management.md).
Status: v0.6.0 in development (CP1).

## Who does what

| Role | Can |
|---|---|
| Owner | Everything below, and add members under **Members** |
| Facility Manager | Register assets, plan and assign work, decide requests, review work |
| Service Technician | Do the work assigned to them, report defects, ask questions |

Work that needs a review must be approved by someone who neither did it nor submitted it. A project therefore needs at least
one technician and one other owner or facility manager.

## Owners and facility managers: the Service tab

**Register an asset.** Open the 3D model, select an element, open its **Service** tab and choose *Register this element as
an asset*. Enter a code and a name; the rest is optional. For several elements, go to **Service → Assets → Register several
elements**, choose them, check the preview, then confirm. If one item is refused, none is registered.

**Create work.** Open the asset and choose *New work order*. Choose inspection, corrective or preventive. Add instructions, a
checklist, a due date and a technician. Corrective work and inspections always need a review.

**Decide requests.** The **Requests** board has three columns: to decide, waiting for the technician, decided. Accepting a
defect creates one corrective work order. A question is answered in writing.

**Review.** Open **Work orders → Awaiting review**. *Approve* completes the order and can update the asset's condition. *Send
back* needs a reason and returns the order to the technician; the first submission stays in the history.

**Correct a record.** Submitted records cannot be changed. Open the record under **History** and choose *Add a correction*.

**Retire or replace.** Both are on the asset's page. Finish or cancel its orders and decide its requests first.

## Technicians: the My work tab

1. Open an order and choose *Start work*. *Show in 3D* opens the model at the element.
2. If you cannot continue, choose *Report blocked* and give the reason. Choose *Resume work* when you can.
3. To report a defect or ask a question, open *Report a defect or ask a question* on the order. Answers appear under **My requests**.
4. Fill in *Complete and submit the work*: date, work done, condition, checklist. Parts are noted as text and do not change
   the stock.
5. If the work is sent back, the reason is shown on the order. Submit it again when it is done.

You see an asset only while you have unfinished work on it. Your own submitted records stay under **My completed records**.

## Messages you may see

| Message | Meaning |
|---|---|
| *Someone else changed this meanwhile* | Another person saved first, so nothing was saved. Your text stays on the page until you choose *Discard my input and show the latest*. |
| *Location uncertain* | A newer model version removed the element or made it ambiguous. Check on site; work can continue. |
| *This is not available to you* | The work was reassigned, or your role changed. |
