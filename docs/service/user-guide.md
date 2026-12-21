# Service management: short guide

For owners, facility managers and service technicians. Rules behind it: [ADR-006](../adr/006-service-management.md).
Status: v0.6.0 in development (CP2: recurring maintenance, location confirmation, 3D service colours).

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

**Retire or replace.** Both are on the asset's page. Finish or cancel its orders and decide its requests first. Its
maintenance plans are retired with it; a replacement starts without plans.

**Plan recurring work.** On the asset's page, open *New maintenance plan*. Choose:

- *Fixed calendar*: dates follow the calendar from the first due date (31 January monthly gives 28 February, 31 March,
  30 April). Finishing early or late does not move later dates.
- *After completion*: the next date is counted from the day the accepted work was done. Only one order is open at a
  time.

Set the interval, the first due date, how many days ahead the order is created (default 14) and, if you like, a default
technician. *Check dates* shows the dates the server will use; only then does the button change to *Create plan*. A first
date in the past (up to a year) is allowed: the preview lists the earlier dates that will be recorded as skipped.

**The Due tab** lists planned and open work by date, in groups: overdue, due soon (30 days), upcoming, awaiting review,
unassigned or blocked, skipped dates, location uncertain, paused, next date needed. A row can be in several groups.
*Show in 3D* opens the model at the equipment.

**Plans tab and plan page.** A plan shows its next dates, its orders and its history. *Pause plan* (with a reason) stops
new orders; *Resume plan* continues at the next date that is not in the past, and the dates in between are recorded as
skipped. *Change the dates* needs a reason. *Edit plan* changes orders created from now on, not the existing ones.
*Retire plan* is final.

**Next date needed.** If an order of an *after completion* plan is cancelled, the plan stops until you choose the next
date on its page.

**The scheduler** creates orders while the platform's worker runs (at start and every 15 minutes). The Service summary
shows when it last ran, with a warning when it is late.

**Location uncertain.** If an element was removed, the asset keeps its plans and orders, but there is no 3D location.
If the element came back in a later version, check on site that it is the same equipment, then use *Confirm location* on
the asset's page with a short note. If the element's identity needs a review, an owner or manager resolves that in the
model first.

## The 3D colours

In the 3D model, the panel on the right switches the colours: *Construction tasks*, *Service* or *None*. Owners have all
three, facility managers and technicians *Service* and *None*. The service colours, first match wins: out of service
(grey), overdue (red), in progress (orange, also blocked or awaiting review), due within 30 days (yellow), up to date
(green), no plan (light grey). Equipment whose location is uncertain is listed, not coloured. *See through other
elements* draws the building faint so the equipment inside is visible. A selection is always drawn on top.

## Technicians: the My work tab

1. Open an order and choose *Start work*. *Show in 3D* opens the model at the element and draws the rest see-through;
   *Show normally* ends that. Orders from a maintenance plan show the date they are *Scheduled for*.
2. If you cannot continue, choose *Report blocked* and give the reason. Choose *Resume work* when you can.
3. To report a defect or ask a question, open *Report a defect or ask a question* on the order. Answers appear under **My requests**.
4. Fill in *Complete and submit the work*: date, work done, condition, checklist. Parts are noted as text and do not change
   the stock.
5. If the work is sent back, the reason is shown on the order. Submit it again when it is done.

You see an asset only while you have unfinished work on it. Your own submitted records stay under **My completed records**.
In the 3D model, *My service work* colours only the equipment of your own unfinished orders.

## Messages you may see

| Message | Meaning |
|---|---|
| *Someone else changed this meanwhile* | Another person saved first, so nothing was saved. Your text stays on the page until you choose *Discard my input and show the latest*. |
| *Location uncertain* | A newer model version removed the element or made it ambiguous. Check on site; work can continue. |
| *Next date needed* | An *after completion* plan lost its order (cancelled). A manager chooses the next date. |
| *The maintenance scheduler last ran … Is the worker running?* | No orders are created while the worker is stopped. |
| *This is not available to you* | The work was reassigned, or your role changed. |
