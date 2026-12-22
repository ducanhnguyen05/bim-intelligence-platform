# Service management: short guide

For owners, facility managers and service technicians. Rules behind it: [ADR-006](../adr/006-service-management.md),
[ADR-007](../adr/007-service-documents.md) for documents. Status: v0.6.0 in development (CP2: recurring maintenance,
location confirmation, 3D service colours; CP3.1: service documents).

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

## Documents (owners and facility managers)

**Service → Documents** holds the building's manuals, data sheets, warranty certificates, inspection records and other
PDFs. The cards on top count published documents, revisions in review, drafts, and files that need attention.

1. **Upload.** Choose *Upload a document*, pick a PDF (at most 100 MB) and fill in the title, category, language and *Who
   may see it*. *Also technicians with related work* lets technicians see it once it is published and linked to their
   work; a combined O&M package is always for owners and facility managers only. The text is read in the background;
   the page updates itself. Nobody else sees the document yet.
2. **Link it.** Under *Applies to*, add a link to the whole building, an equipment type, an asset or a work order. Links
   are always set by a person: nothing is guessed from names or the model.
3. **Publish.** Open *Publish*, check *I have checked that this document applies to everything it is linked to*, and
   publish. For a later revision you also confirm that it is the same product. You may instead *Send for review*, so that
   another owner or facility manager publishes it.
4. **A new revision** of a document is uploaded on its page (*Upload a new revision*). The published revision stays in
   force until you publish the new one; the old one is then shown as superseded under *All revisions*.
5. **Withdraw** removes the current revision from use (copies already downloaded cannot be recalled). **Archive** also
   freezes the document. Nothing is ever deleted; every step is in the document's history with a reason.

A scanned PDF can be published and opened, but its pages have no searchable text. An encrypted or password-protected
PDF is refused: upload a copy without protection as a new revision.

**Search** looks through the text of the current published revisions you may see. Every word must be found; codes match
with or without dashes (`AHU-01`, `ahu01`). Results show the page and the words marked; *Open at page N* opens the PDF in
the browser at that page, *Show the text* shows what the search read.

**Equipment types** (*Service → Equipment types*) describe one product: manufacturer and model designation as on the
nameplate. A manual linked to a type applies to every asset of that type. Set an asset's type on its page under
*Equipment type*, after checking the nameplate.

**Warranty.** On an asset's page, *Change the warranty* records the start and end date, who gives the warranty, the
contact, and the published warranty certificate it comes from. If that certificate is later superseded, withdrawn or
unlinked, the asset shows *Check the warranty* with the reason; the dates are not changed until someone does.

Documents of an asset, its type or the building are listed on the asset's page, on its work orders and in the 3D model's
**Service** tab when the asset is selected.

## Technicians: the My work tab

1. Open an order and choose *Start work*. *Show in 3D* opens the model at the element and draws the rest see-through;
   *Show normally* ends that. Orders from a maintenance plan show the date they are *Scheduled for*.
2. If you cannot continue, choose *Report blocked* and give the reason. Choose *Resume work* when you can.
3. To report a defect or ask a question, open *Report a defect or ask a question* on the order. Answers appear under **My requests**.
4. Fill in *Complete and submit the work*: date, work done, condition, checklist. Parts are noted as text and do not change
   the stock.
5. If the work is sent back, the reason is shown on the order. Submit it again when it is done.

**Documents** lists the published documents for your unfinished work: those linked to the order, its asset, the asset's
equipment type or the building. They also appear on the order. You can search them, open them and download them. They
leave the list when the work is done or reassigned.

You see an asset only while you have unfinished work on it. Your own submitted records stay under **My completed records**.
In the 3D model, *My service work* colours only the equipment of your own unfinished orders.

## Messages you may see

| Message | Meaning |
|---|---|
| *Someone else changed this meanwhile* | Another person saved first, so nothing was saved. Your text stays on the page until you choose *Discard my input and show the latest*. |
| *Location uncertain* | A newer model version removed the element or made it ambiguous. Check on site; work can continue. |
| *Next date needed* | An *after completion* plan lost its order (cancelled). A manager chooses the next date. |
| *The maintenance scheduler last ran … Is the worker running?* | No orders are created while the worker is stopped. |
| *Check the warranty: …* | The certificate the warranty dates came from is no longer in force. Check the dates and choose the current certificate. |
| *A published document needs at least one link* | Add the right link first, then remove the wrong one; or withdraw the document. |
| *The PDF is encrypted or password-protected* | Upload a copy without protection as a new revision. |
| *The server is short of storage (or database) space* | The server keeps a reserve on its disks. Uploads are refused and text reading waits until an administrator frees space. |
| *This is not available to you* | The work was reassigned, or your role changed. |
