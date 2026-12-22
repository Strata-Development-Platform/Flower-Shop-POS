# Flower Shop POS feature guide

Menu items vary with staff permissions. Select your active location and register before taking payments or changing an order. The public demo allows browsing fictional records. Use a private sample installation to practice changes.

## Home, orders and fulfillment

| Workspace | How to use it |
| --- | --- |
| **Today** | Open orders and assignments for the business day. Use the status and delivery summaries to find work that needs attention. |
| **Search** | Use the search bar or Ctrl+K to find orders by number and text, customers by name or contact information, and products by name or SKU. Customer and order results have separate tabs, totals and page controls. Matches include addresses, company names, recipient details and ordered items; access follows staff permissions. |
| **Orders** | Recipient is shown by default; Taken by and Designer are hidden initially. Use **Choose columns** to save visible fields to your login profile across devices and locations, or **Reset to default**. Order stays visible so tickets can always be opened. Filter by status, type, channel, employee, designer and dates. Open a ticket to see totals, sender, recipient, materials, payments, print options, notes, and audit information. |
| **Production** | Review assigned design work and fulfillment dates. Record design notes and mark eligible orders ready. Selling and fulfillment locations are separate fields for orders transferred between shops in the same business. |

### Take an order

1. Open **Take Order**. The fulfillment date defaults to today in the selected shop’s time zone and remains editable. Select a delivery, pickup, walk-in/taken, or other offered channel. The channel determines which contact and schedule fields are required.
2. Search for an existing buyer or create a customer. Sender and recipient are separate. Search saved recipients and venues, or enter street, city, state, ZIP and country manually. Address suggestions require a configured Places key. Sender name, street address and phone are required. Delivery and Wire Out also require recipient name, street address and phone. Local orders allow a deliberate one-character placeholder; an enabled wire provider still applies its recipient name, structured-address and phone requirements. Pickup permits optional recipient contact details and requires a date and time. Taken omits recipient contact.
3. Add catalog products or custom lines with quantity and price. **Open catalog** beside Find a product opens a searchable, paged catalog with a category filter. Add multiple products without leaving the order; Close or Escape returns to the order. Enter the occasion, card message, instructions, designer, and sympathy acknowledgment when appropriate. Commonly ordered items and shortcuts speed up repeat work.
4. Review merchandise, discounts, delivery or wire-out charges, tax, tips, and any configured credit-card fee. Manager permission controls discounts and delivery overrides. From an authorized order detail, update a pickup schedule with **Save pickup schedule**.
5. Choose whether to record a payment, charge an eligible house account on Net 30, or save the supported unpaid workflow. Review the quoted total before saving. When checkout sends an initial receipt, retries reuse the same checkout or print reference.

The status selector supports routine production and fulfillment updates. Manager permissions apply to corrections, voids, cancellation, and reopening. **Delete order…** opens a server-calculated refund and balance preview. An administrator approves the reason (staff can obtain scoped admin approval). The workflow records each completed original-tender refund or restores spent store credit, then shows the current account balances for **Reverse charge and delete order**. Unpaid House Account charges receive an explicit charge reversal with no cash refund. Posted tickets and original financial/delivery history remain in Accounting; they leave active order lists after completion. Interrupted removals show **Removal pending** and can be resumed without repeating recorded refunds. Imported/provider-paid or conflicting records, cross-branch payments, unresolved linked late fees and write-offs require Accounting review. See [Order removal and refund specification](order-removal-refund-plan.md).

From an order, open **Documents & email → Email invoice** to review or change the customer's email address, preview the invoice, and send it with a matching PDF attachment through the shop's configured email relay. Paid invoices include the confirmed paid date when available. If the recipient or invoice changes after review, review it again before sending.

### Update several order statuses at once

In **Today**, use the arrows to go back or forward one day, pick a fulfillment date, or choose **Today** to return to the shop’s current date. The list, counts, printout and **Master Delivery List** follow that date. Opening a ticket and going back restores the date and filter.

Use the **Status** menu on a row to change just that order. For several orders, check individual rows or use **Select all** in the current filter, choose a status, then click **Update selected**. Review the date, tickets and status before confirming. Changing dates or filters clears the selection. Pickups, deliveries, walk-ins, wire-outs and completed orders can all be updated. A saved delivery record is shown separately as **Delivery logged** and stays intact when you correct the order status.

For open local deliveries, use **Mark delivered** as a shortcut. Completing a routed delivery requires dispatch access. Completion closes assigned stops and queues applicable FSN confirmations. Use the driver app to record proof. If a selected order changes, moves to another date or gets a new delivery record before you save, the POS stops the entire update. Review the refreshed list and select again.

In **Orders**, check individual rows or use the header checkbox to select the current page. **Select all matching orders** selects the current filtered results across every page. Selections survive sorting, paging and column changes; changing the search or filters clears them. The selected count includes orders on other pages. Uncheck any orders you want to leave out, choose **New status**, then use **Update selected orders** and confirm the count and status.

The server freezes the selected IDs and checks every order before changing any of them. A later edit, unavailable record, location/access restriction or outstanding-refund restriction stops the whole batch, with no partial status updates. Use **Refresh selection**, then select the refreshed orders again. Managers still approve cancellation and reopening. Changed orders receive the same audit/version records and existing FSN delivery synchronization as an individual status change; no extra delivery-confirmation fields, payments or refunds are created. Orders already at the chosen saved status are counted separately without another audit/queue action.

Select-all covers the current location and applied filters, not every shop or hidden order. An administrator viewing All locations can select that authorized scope. A batch supports up to 10,000 orders; narrow filters for a larger result. If the connection is lost while saving, refresh and check the current statuses before retrying, since the response may have been lost after a successful save.

### Delivery and mobile proof

On startup the POS repairs missing or Unspecified order types when the shipping method is **Hand Delivery** or **Hand Delivery - Hand Delivery** and there is no conflicting pickup, taken or outgoing wire indicator. Each repair records the original type in the order audit log. The neutral **Imported / Delivery** label preserves the original sales channel, charges and status. Today and dispatch also recognize matching orders imported between restarts.

**Master Delivery List** shows local deliveries scheduled for the selected day. Owners and administrators see a separate master list for every active store, even while working at a specific register. Filter to one store without switching the register. Other dispatchers work in their selected store. The ticket’s fulfillment location determines its list and starting address. If that field is blank, the POS uses the selling location, then the original shop for older tickets with neither field. A fulfillment transfer moves the ticket to the receiving store’s list. Configure each store’s address under **Settings → Store locations**. The starting address appears above its list. The Driver App uses the driver’s current location for directions, even before a route starts. Each store has its own drivers, route count, departure time and starting address. **Delivery History** keeps completed stops and paper records. **Driver App** opens mobile pickup and proof.

A red **Not ready** ticket can be planned in a draft. Production staff can use **Mark ready** to turn it green. A list becomes available for release when all its remaining tickets are ready and valid. Move unfinished tickets to another draft if a driver needs to leave sooner. The POS checks readiness again at claim and departure. Outgoing and delivered stops have separate labels. Earlier unfinished runs stay visible. Open the original date to plan an overdue ticket. Pickups, outgoing wires, draft orders, cancellations and rejected wires are excluded.

1. Use **Set timing** for earliest arrival, arrival deadline and minutes at a stop. Read ticket notes for funeral times, setup and special instructions. Matching addresses travel together, but each ticket keeps its own delivery record.
2. Enter the number of lists and click **Auto-sort deliveries**. Review the suggested stops, then save the drafts. By default this includes unassigned tickets with addresses for this date. Select specific tickets, choose **Ready only**, or include existing drafts with **Re-sort drafts**. Published and active lists stay in place. **Driving time** sends the shop and destination addresses to Google Routes using the shop key. Requests can be billable by origin/destination pair, up to 625 pairs for 24 destinations plus the shop. The planner tries different stop sequences and moves between lists, prioritizing deadlines and then shorter, balanced runs. Estimates include the return trip and exclude live traffic. Missing road data or larger batches use ZIP and street grouping. Choose **ZIP and street** to avoid a road request. Review timing and capacity warnings. Suggestions never change delivery charges.
3. Save drafts, move stops up or down and print each manifest. To split a draft, move selected tickets into a new one. To merge, select tickets and move them into an existing draft. **Make available** lets eligible drivers claim the route. **Assign** reserves it for a specific driver. Withdraw an available route before editing.
4. Drivers sign into **/delivery-log**, claim one route, verify the load and tap **Start route** to mark its tickets Out for Delivery. Use Directions and the existing delivery proof form. **Unable to deliver** records a reason and returns the order to dispatch. The last resolved ticket closes the route. Search Delivery History by route name for completed deliveries.
5. For a handoff, coordinate with the driver, return the remaining tickets to dispatch and create another list. Removed tickets and released assignments appear as driver updates requiring acknowledgment. Check changed tickets before dispatching again. Refresh the board if it reports changes. Driver updates require connectivity.

**Map route** opens Google Maps for every remaining destination on a list. Dispatchers and the assigned driver can use it. **Directions** on each ticket still opens just that address. Matching addresses share one stop. In the Driver App, both buttons let Google Maps use the phone’s current location. If Maps cannot locate the phone, choose a starting point in Maps. Dispatchers can still preview a route from the fulfillment shop before departure.

Mapping can make a billable Google Routes request for up to 24 destinations. It prioritizes delivery windows and estimated driving time to the final stop, using the shop or last recorded delivery as the estimated starting point. It assumes departure now for today's lists and 9 AM for other dates. Without road data it groups by area and deadline. Check the suggested sequence against special instructions. The saved list and assignments stay unchanged, and the map dialog also offers the saved order when different.

For longer trips, return to the map dialog and open the numbered sections in sequence. In the Driver App, each section starts from the phone’s location when opened. Mobile browsers allow fewer stops than the Google Maps app.

**Rollout.** Back up the shop and pilot at one fulfillment location. Route ownership is enforced even in shared mode. Initially drivers can still use the shared schedule for unlisted orders. To limit this, an administrator can select **Require routes for unassigned deliveries** below the lists. Existing individual assignments and paper logging remain available. To return to shared scheduling, finish or return outstanding routed tickets and allow shared unlisted deliveries. Use printed lists when connectivity is unreliable.

Use **View** to open **Day board**, **Calendar** or **Route sheets** to review day and month views, addresses, routes, and driver assignments. Assign eligible drivers at the fulfillment location, add stop instructions, and use the directions button to open a map. Authorized staff can transfer fulfillment between locations subject to the order's restrictions. Street address validation checks the recorded fields. Google Routes can supply mileage and configured local, per-mile, or cutoff rules. Shop settings may also contain ZIP-based delivery charges.

Under **Settings → Delivery**, enable driving-distance pricing and choose **One way (outbound)** or **Round trip (outbound and return)** in **Delivery mileage to charge for**. Locations can override the shop default under **Location settings**. The standard charge includes the configured number of miles, with an extra charge for each started mile beyond that amount. Delivery eligibility uses the outbound miles and the configured cutoff. Existing pricing defaults to one way.

In **Delivery Log** administration, set or replace a driver's private delivery code. Use 4–32 letters or digits in any combination. Codes ignore letter case and preserve leading zeros. Choose a unique code for each driver. Longer codes are harder to guess. The driver visits `/delivery-log` over HTTPS and opens their assignments. They can record delivery or attempt information. The completion form can collect recipient name, notes, photo, signature, and actual miles. Before submitting a delivery or adding proof, drivers choose **Enable location sharing** and allow location access on their phone. The app checks for a current location and shares it with the shop before enabling submission. Drivers can stop sharing from the schedule screen. Updates require an active app session, browser permission, and connectivity. The dispatch view identifies recently shared locations, and mileage reporting separates estimated round trips from driver-reported miles.

### Driver delivery photos and signatures

Before leaving the shop, choose **Add a Paper Ticket Delivery**, enter the shop, delivery date and destination, then tap **Add to master list**. The ticket stays under **Deliveries to complete** on that date’s master list. At the destination, any driver authorized for that shop can use **Mark delivered** to record the delivery and attach proof. Only then does the delivery appear in history.

In the Delivery Log, open **Mark delivered** and choose **Take photo** or **Choose from gallery**. Wait for **Photo ready** and check the preview before saving. The app shrinks the photo on the phone and sends it with the delivery. If a cloud photo is unavailable, download it to the device and choose it again. Use a JPEG, PNG or WebP file up to 24 MB. If needed, save a smaller JPEG copy.

To review delivery proof, choose the delivery date, expand **Delivered** and tap **View photo** or **View signature** on the order or paper ticket. Each button appears only when that item is saved. Use **Zoom in** to inspect details, **Fit photo** or **Fit signature** to see the full image, and **Close** to return to the list. The driver who recorded the delivery can use **Add proof** to attach a missing photo or signature later. The public demo uses sample proof.

## Customers, catalog and recurring work

- **Customers** lists saved buyers, contacts, history, and verified house-account totals. Open a customer and choose **Edit profile** to update name, company, email, primary/home/cell phones, mailing address, and another saved delivery address. Sales staff with account access, administrators, and company bookkeepers can save contact corrections. Changes are audited; existing orders and payments retain their recorded details. A concurrent edit or merge requires reopening the editor before saving. A permitted user can link an unassigned order to the correct buyer. Administrators can link duplicate customer profiles after verification. Direct relationships and archived order numbers remain visible for audit.
- **Catalog** supports searches by name or SKU, category browsing, product creation and updates, pricing and cost, and eligible deletion. Order lines retain the price entered for that order.
- **Standing orders** shows upcoming deliveries and pickups above the complete schedule list. Ended schedules remain visible by default. Filter by status or search by sender, recipient or arrangement.
- **Shortcuts** includes saved venues and addresses, and can show stored message and product suggestions. Manage address shortcuts in Settings. Validate addresses before relying on an imported postal code.
- **Gift cards** supports issuing a code and recording redemption against its balance. It is a local gift-card register. Verify the balance and record the separate sale tender according to shop procedure.
- **Feedback**, **CMS pages**, and **galleries** support local feedback records, simple page content, and image collections with ordering. Gallery uploads are validated and re-encoded as still images. Reference and campaign records are for viewing in the POS. Campaign sending and a public storefront are outside this workflow.

### Standing orders and reminders

Choose **Add schedule**, or open a ticket and choose **More actions → Create standing order**. An existing schedule can load details from a ticket number. Review the sender, recipient, address, product quantities, pricing, message and instructions. Payments and discounts are never copied. Keep staff instructions in internal notes.

Choose the first unprocessed date and an optional inclusive end date. Weekly schedules can include multiple weekdays. Monthly schedules can repeat by date, numbered weekday (such as the second Tuesday), or last occurrence of a weekday. Quarterly, yearly and longer intervals are supported. A short month uses its last available day and preserves the original date for longer months. Older monthly descriptions that explicitly name an ordinal weekday of each month use that rule when the next date agrees.

Staff with standing order access see shared in-POS reminders the day before and on the scheduled date in the store’s time zone. The POS checks every minute while open. **Acknowledge** clears that reminder for the store, records who acknowledged it, and leaves the schedule unchanged. Each day has its own acknowledgment. A ticket prepared early still gets a day-of reminder with a link to the existing ticket.

**Process order** lets staff change a single occurrence and create an unpaid draft. Review and publish the ticket separately. **Skip date** advances without a ticket. **Pause** temporarily suspends a series. **End** retains the schedule and stops reminders. A completed final occurrence stays in history. Historical imports saved as an internal note beginning with `Standing order ended YYYY-MM-DD. ` also appear as read-only references linked to the original ticket. The original references never generate orders.

**Restart an ended order.** An owner or administrator selects the store, opens **Standing orders**, filters to **Ended**, and chooses **Restart**. Choose today or a future date, confirm the repeat pattern and optional end date, and review the recipient and card message. Adjust products, quantities, unit prices and delivery fees before saving. For a historical import, use the original notes to select the repeat pattern. Restart creates one linked active schedule with fresh reminders. It leaves past tickets, payments and acknowledgments intact. If the new schedule later ends, restart that latest entry.

Use **Edit / prices** to change future occurrences on a running schedule. Use **Process order** for a one-time adjustment.

## Events and proposals

Open **Events** and choose a general event or wedding. On the customer form, type a name or phone number and choose a matching customer, or enter a new customer's details. Changes to a selected customer's contact details apply to the proposal without changing the saved customer profile. Enter the event date, venue, description and scope. A proposal can have ordered sections, quantities, pricing, and line descriptions. Review tax and markups before presenting the estimate. In Settings, manage the default templates and editable contract wording.

Use proposal attachments for reference images, captions, and client-visible selection. Use the proposal's print variants for the client contract, itemized detail, internal worksheet, and shopping list. Review which price, contact, and payment fields appear in each version. Record a deposit or later payment only after the tender is handled externally. Payment records distinguish money applied to the proposal from reference-only entries. Verify balances after adjustments.

Open a proposal and choose **Email proposal** to review the customer's address, change it if needed, and preview the proposal before sending. The email contains the proposal and its matching PDF; the shop's email settings must be configured first. The status selector at the top of the proposal saves the selected progress status independently of payments. Sending an email does not change the status automatically.

## Payments and closeout

**Payment types** starts with Cash, Credit, Check, and House Account. Add shop-specific types in Settings and disable custom entries that should no longer appear in checkout. Historical reports retain previous payment types. House Account creates a receivable.

**Order taken by** defaults to your signed-in name on each new order. You can credit any active staff member in the shop, including staff at another location. This choice stays with that order and its draft. The audit log records who actually entered the order. If the employee list is unavailable, you can continue under your own name.

In **Take Order**, Cash, Check, integrated credit, **Credit (Offline / Terminal)** and custom payments all require a positive amount. Enter the amount or select **Use full balance**. If the amount is blank when you complete the order, the POS asks whether to use the full balance, including any applicable card fee and tax. Choose **OK** to continue or **Cancel** to return to the amount field. An entered amount skips that prompt. Check **Due after payment** before completing a partial payment. Reports keep each payment under its original method.

- For cash, enter the amount to apply to the order in **Payment amount**. Enter any larger amount handed over in **Cash received** to calculate change.
- For checks, enter the optional check number. Leading zeros are preserved.
- For credit, enter the amount before any fee. To waive the fee for this order, select **Do not charge credit card fee** below **Payment type**. This works for both integrated credit and **Credit (Offline / Terminal)**. The POS removes the fee and its tax, keeps tax on the sale, and leaves the shop's settings unchanged. If the location has no fee, the checkbox is disabled.
- Integrated cards still require processor approval. For an external terminal, run the displayed total on the terminal and confirm the approved amount in the POS. This records the payment without charging the card again.

To check earlier tickets, open **Orders → Find orders and filters → More filters**. Under **Payment review**, choose **No payment recorded** and select **Apply filters**. These tickets have a payment type and no receipt on file. Some may be intentionally unpaid. Verify the full balance against the original terminal receipt or shop records before using **Record payment / Mark paid**. Select the original payment type, using **Credit (Offline / Terminal)** for a card already charged, and enter the receipt reference in the reason. This records the balance at today’s register and may send an automatic receipt. Leave partial, uncertain or date-sensitive payments for accounting review.

Administrators can open **Settings → Payment repairs** to preview and apply a reviewed file that restores missing historical payment details. The screen shows the exact date, method and check reference before any change, creates a validated safety backup automatically, and records an audit trail. **Review reversal** removes only the added details and preserves newer orders and payments. Original payment amounts and account balances remain unchanged. Repair files are separate from full POS backup/restore.

### House accounts and collection

1. In **House accounts due**, all matching open accounts appear in one list. Sort by name or amount due in either direction. Review invoice detail, known balances, payments, fee history, and issues that need verification. Open an account's printable statement.
2. Open **House accounts due** and choose **Apply payment** for the account. The payment screen retains customer and invoice lookup and confirms the active collecting location and register. Collection staff use the same **House accounts due** entry with balances limited to invoices sold at their active location. Company administrators/bookkeepers can review company receivables. Use the expandable customer lookup for other accounts and zero-balance store-credit work.
3. Expand an open invoice to see its recipient, items, recorded costs, and balance. Enter the amount to apply to invoices before fees and choose the method. Selecting Credit displays the full card-payment total with the configured fee and any fee tax. An account-level payment lists the oldest eligible invoice allocations first and previews the exact total tender, including partial payments. Verify the quote before confirming. Unverified invoices cannot be collected until reviewed.
4. Send the receipt from the collecting staff account and register. The initial receipt uses the saved payment record. A successful receipt retry reports that the request was already sent.
   Click a linked invoice number or its history row to open the actual order and invoice detail. Customer, collection, report, FSN, and linked delivery history retain their own action buttons. Invoice access follows the staff role and active location.
5. For statements by email, configure SMTP first. Preview a single account, selected accounts, or all eligible accounts. Select **Include unpaid invoices** to attach PDF copies of that customer's verified unpaid and partially paid invoices, with their current balances. Review the attachment counts, recipients, and balances before sending. Accounts lacking an eligible address are called out for review.
6. If a checkout, account payment, or proposal payment exceeds its known balance, review the overpayment warning. Confirm the exact excess to retain it as **store credit**, or cancel and correct the payment. Credit is saved to the registered customer separately from invoice charges and appears in receipts, account history, ledgers, and statements. To use it on a later purchase, charge the order to that customer's house account, then select **Store credit** from **House accounts due → Apply payment**. Credit-funded refunds restore credit; cash reports exclude redeemed credit from new money received.

### Refunds and adjustments

Open the order and choose **Issue refund**. Select a checkout payment or house-account collection, review the amount including any fees and tax, and return the funds through the original tender. Enter a reason and record the refund. Owners and administrators can approve refunds at every store. To delegate, open **Administration → Staff & locations**, select the employee, check **Approve and issue refunds (including cards)** under the appropriate store and save. Repeat for each store where needed. Refresh the POS after changing access.

An authorized employee with order access can issue refunds directly. On another employee’s ticket, the approver can sign in for that refund without changing the cashier’s session. The POS checks the collecting store and records who approved the refund. The separate **Record house-account refunds only** permission covers recording returned account payments in Branch Collections. Existing individual grants keep that limited scope. Managers need an explicit grant. The location’s non-admin collection refund limit applies across both paths. Order removal and full multi-invoice card voids still require administrator approval. Write-offs have separate permissions.

An administrator can remove an eligible order after all of its recorded payments are refunded. Branch closeout and payment-type reports keep positive and negative tender on the dates they were posted. Archived payments that lack reliable links or supporting records need accounting review before changes. A credit memo or email-receipt follow-up note is an internal record. It does not issue a refund or send email by itself.

### Accounting reports

| Report | What it shows |
| --- | --- |
| Summary and daily sales | Invoice and credit totals, known tax, payment and refund totals, known amounts due, and items needing review |
| Invoices and payments by invoice | Ticket-level totals and recorded tender linked to the invoice |
| Payment types | Date presets including daily, weekly, monthly, yearly and custom. Filter or compare standard and shop-specific tender, payments, refunds, charges, and adjustments. |
| Branch collections | Location-based checkout and account payments, fees, fee tax, refunds and register details |
| Sales tax | Recorded invoice tax, tax requiring review, and tax on qualifying account collection fees |
| Products, categories, line items, employees | Sales detail by product/SKU, category, billed line, or staff member |
| House invoices and house-account activity | Invoices billed to accounts and the activity used to understand balances |
| House accounts due | Verified open balances, printable statements, and email review and send selections |
| Imported payment activity and flagged records | Dated imported evidence and issues such as missing or ambiguous matches |
| Reconciliation | Review discrepancies in imported totals, balances, payments, tax, or account links and record review decisions |
| Wire-out, canceled tickets, occasion reminders, mileage | Channel activity, canceled order references, upcoming occasions, and estimated or completed delivery miles |

Use the report date filters and drill down from order links. Financial reports cover recorded data. A blank or flagged amount can mean evidence was unavailable. Reconcile cash and external processor results when closing.

### Vendor invoices and spending

**Accounting → Vendor invoices** replaces the old imported service-billing view with administrator-managed vendor profiles and invoices. Record the vendor, invoice number, invoice date, optional due date, full total including tax and shipping, amount paid, and notes. Invoice statuses show Unpaid, Part paid, Paid or Voided. Corrections and voids retain audit history, and stale edits cannot overwrite newer changes. Duplicate active invoice numbers for the same vendor are rejected; network retries do not create a second invoice.

Choose **Daily**, **Monthly**, **Quarterly** or **Yearly** and a date within that period to see total invoiced spend, paid amounts and outstanding balances for each vendor. Quarters use the calendar year. Filters follow the selected shop location, with all-location reporting available at company scope. Spending uses **invoice date**; paid/outstanding amounts describe those invoices and are not a payment-date cash-out report. CSV exports include all matching invoices across pages. Voided invoices remain available for review and are excluded from spending totals. Vendor profiles and invoices are included in business-record backups; older backups remain compatible. Imported service-billing records are retained separately and never included as new vendor spending.

**Daily review → Recorded activity** uses the local date money was collected or returned, including payments received today on older invoices, proposal payments and overpayments retained as store credit. Credit redemption is separate from new receipts. It shows payment-type totals and clickable invoice records, with check numbers and pagination. Its CSV uses the same payment-date totals. Invoice-date sales, tax and reconciliation exceptions are displayed separately.

### Historical imports

The installation never includes a shop archive. Historical imports require existing order references and shop-approved mapping. For existing mapped records, change to the directory containing the installed copy of `install.sh` and use the installation's Python interpreter to preview changes:

```sh
../.venv/bin/python -m src.import_payment_activity ../data/pos.sqlite /private/payments.csv --from YYYY-MM-DD --through YYYY-MM-DD
../.venv/bin/python -m src.import_receivable_balances ../data/pos.sqlite /private/balances.csv --as-of YYYY-MM-DD
../.venv/bin/python -m src.import_verified_invoice_tax ../data/pos.sqlite /private/tax.csv
```

Review the previews against the source, back up the database, and add `--apply` only to a verified operation. Use `--help` and confirm the column names against the importer before shaping each CSV. Payment activity CSVs use the headings `Order #`, `Order Date`, `Transaction Type`, `Grand Total` and `Payment Method`. Supported activity types are House Account Payment, Refund, and House Account Credit. Each import replaces the previous payment snapshot and must cover the same dates or a wider interval. Review counts of missing prior rows, duplicates, and unlinked tickets before applying it. Original print files are provisioned separately by the operator.

## Printing

From an order, open a current ticket, invoice, work order, or receipt. Review the preview before printing. The current ticket uses Legal landscape and three equal top card regions, with text centered horizontally and vertically within each card. Card messages and entered acknowledgments retain line breaks, blank lines, spaces and indentation. Acknowledgement cards show the configured shop logo on the left with the shop name, website, address and phone to its right, above the sender details; the complete card content stays centered. On both the address and acknowledgment cards, the website appears directly below the shop name and the shop email is omitted. Empty contact fields are omitted. The shop copy prints the delivery date before the ticket number on its top line. The driver slip keeps both on its top line. For delivery, the first card prints the recipient’s phone number beneath the delivery address. For pickup, it shows the schedule and recipient details. If no recipient was entered, the first pickup card shows the sender’s name and phone number beneath the schedule. The delivery and pickup slips also include the sender’s name and phone number. The lower shop copy separates Sender, Recipient, Card message and Payment summary into bordered boxes, with delivery instructions below. Invoice, work order, account statement, event, and report layouts use their document-specific formats. Original archived files open in a contained browser view if available.

The ticket indicator is red until a print is recorded and green after confirmation. The Windows connector records the print when the Windows queue accepts the ticket. After printing from the browser preview, choose **Mark printed** once the ticket comes out. To skip the question on this browser, choose **Skip future confirmations on this browser** in the dialog. The POS then records a print when the browser print dialog closes, including canceled prints. Choose **Turn print confirmation back on** in any current ticket preview to restore the question.

Administrators can assign a printer to each document type per paired Windows terminal. A stationary browser can share those assignments across POS sign-ins, use a one-time override, or switch back to standard printing while retaining assignments. The connector requires HTTPS, Windows with WebView2, and the appropriate installed printer driver. Standard printing uses the print preview or the existing host receipt printer configuration.

Thermal receipts support 58 mm or 80 mm ESC/POS, network or configured CUPS destinations, optional cutter, and configured cash drawer pin. The initial recorded cash receipt may send the drawer pulse. Copies and test receipts do not open the drawer. If direct printing reports an uncertain outcome, check the actual printer before sending another copy. Use the alignment test on plain Legal paper and confirm performance on the shop's actual stock. See [Windows terminal printing](terminal-printing.md).

## Staff, administration and integrations

| Access | Typical work |
| --- | --- |
| Owner and administrators | Shop configuration, staff grants, locations, registers, payment types, print profiles and protected administration |
| Manager | Order approvals and corrections, local settings, dispatch and production, reports and account collection |
| Sales | Order intake, customer lookup and allowed order work |
| Designer, dispatcher, driver | Production, assignment and route management, or assigned delivery outcomes respectively |
| Bookkeeper | Company reporting and account history. Posting actions depend on separate grants. |
| Timeclock Only | Time entry with access limited to Timeclock for the assigned worker |

**Settings → Store locations** is the owner and administrator directory for all stores. Choose **Add store** or **Edit store** to manage its name, code, active status, street address, city/state/ZIP, phone, email, website and hours. A missing delivery address is flagged on the store card. These fields use the same location settings as dispatch, ticket printing and delivery calculations. The original shop can inherit its address and phone from Shop branding. Other stores need their own address and phone. Email, website and hours can use shared defaults. Select **Use default** to remove an override. Public storefront page content and email server credentials are managed separately.

Use **Staff & locations** to create or disable staff, set passwords, grant location roles, and add registers. Staff passwords accept 6–256 characters. Use a longer unique password for accounts with administrative access. New accounts can keep the assigned password by default. Select **Require password change at next sign-in** to issue a temporary password. New and reset passwords default to permanent. Accounts with a pending prompt are marked **password change required**. To remove the prompt without changing the password, select the account, leave the password blank, uncheck the requirement and save. The employee must sign in again. Existing temporary passwords retain their requirement until explicitly cleared. The initial owner setup still requires a password change. Staff can sign in with their username or their optional login email and the same password. Set the address in **Staff & locations** or in **My account → Login email**. Individual staff can also change their password and display preferences. In Settings, configure shop name, logo and contacts, locations and register-specific defaults, printing, designers, checkout taxes and fees, preferences, document templates, mailing, and address services.

Under **Settings → Network & email**, configure the SMTP relay privately and test the connection. The POS uses this relay for statements, invoices, proposals and receipts.

For one order, choose **Complete & email receipt** in Take Order, or **Email receipt** on a saved ticket or the register’s sale confirmation. The POS saves the order first. Check the buyer’s email address, enter a different address for this copy if needed, and choose **Send receipt**. You can preview the itemized PDF before sending. The dialog warns you if an earlier receipt was sent or queued. Canceling leaves the sale intact. This option works with automatic receipts turned off.

To send automatic receipts, enable **Automatically email a receipt when a payment is received** under **Payment receipts** and choose **Save email receipt settings**. This shop-wide option starts off. Each new payment on an order, house account or proposal queues one email with a PDF receipt for the paying customer. Partial payments get their own receipts. A payment covering several invoices lists them together. An unpaid house charge, a backdated entry or a change to a payment method alone does not send a receipt.

The POS skips missing, invalid or ambiguous billing addresses. It never substitutes the flower recipient’s address. Delivery runs in the background under the shop’s email limits. Turning this setting off stops new receipts from entering the queue.

Places and Routes keys are separate. Flower Shop Network supports incoming orders and delivery confirmation.

### Order notifications

In **Settings → Shop settings → Notifications**, administrators can enable order sounds across the POS and touch registers. Select **Website orders**, **Wire service orders**, or both, then choose one sound and volume. Select **Save notifications** to apply the changes. Website alerts work even when Flower Shop Network is off. Shops keep the sound, volume and enabled setting they previously saved under FSN.

Choose a counter bell, doorbell, garden chimes, classic tones, a longer busy-shop alert or one of three voice announcements. **New order received** is the default at 55%. **Play preview** and **Stop preview** let you try the sound before saving. The volume slider runs from 0% to 100% in 1% steps. Older Standard, Loud and Maximum levels appear as 14%, 55% and 100%.

The orange banner lists incoming website and FSN orders separately. Muting a source, choosing **Silent** or setting volume to 0% keeps the banner visible. Acknowledge each source separately to silence its current orders. The orders stay in their inbox for review.

Click or press a key in each POS tab to allow sound. Under **Order notification sound**, staff can select a different sound for their login on this browser or use **Shop default**. Browser choices respect the shop’s mute and volume settings. Phone push sounds follow the phone’s settings.

### Flower Shop Network connection

Open **Settings → Wire Services → Wire Service settings → FSN** to enable Flower Shop Network, select an environment and test the saved connection. The **Shop settings → Notifications** shortcut opens the shared sound controls.

Set `POS_FSN_DEVELOPMENT_API_TOKEN` for Development or `POS_FSN_PRODUCTION_API_TOKEN` for Production on the POS server. Existing deployments can continue to use `POS_FSN_API_TOKEN` for the environment set by `POS_FSN_ENVIRONMENT`, which defaults to Development. The server uses that credential only for its configured environment. Select **Use server default** to follow `POS_FSN_ENVIRONMENT`.

Tokens obtained through **Get and save token** and the FSN account name are saved in the shop database. Existing token files and environment-provided tokens are imported automatically on upgrade. Saving a token preserves its selected environment. Keep the database in persistent storage across code deployments. **Shop settings** backups include the saved FSN tokens and environment settings, so keep these backups private.

When FSN is enabled, authorized staff can open **Wire Services → Flower Shop Network**. **Find florists** searches the connected FSN directory by city and state or postal code, with an optional order amount. **Order history** searches POS records by FSN number, POS ticket, sender, or recipient. Production history includes older FSN tickets saved in the POS. Development history shows test inbox records.

With a configured FSN token, the server checks its inbox every 30 seconds. Alerts continue while the POS tab is running, including when another window is active.

Review the order and select **Accept at** the location that will fulfill it, or select **Reject** and enter a reason. Confirmed refusals appear in **Wire Services → Order history** with a crossed-out reference, the rejection reason, and the staff member who rejected the order. FSN must confirm acceptance before the order appears in POS production and delivery. After you accept an order, keep the inbox open: once FSN confirms and the POS ticket is saved, that ticket opens automatically for review with **Print ticket** ready. Use **Back** to return to the FSN inbox. Failed, uncertain or revised orders do not open automatically, and incoming orders accepted by another user do not interrupt your screen. Record delivery through the regular POS delivery workflow. The server retries outstanding confirmations and the inbox displays when FSN confirms delivery.

### Wire Out

Set the shop’s one-way mileage cutoff in **Settings → Delivery**, with overrides under **Location settings**. When Google Routes places a recipient beyond that cutoff, **Take Order** offers to switch to Wire Out and keeps the order details. Staff can also choose Wire Out directly when mileage is unavailable or the recipient is inside the service area.

Add and price the ticket’s products first. **Wire-Out routing** appears after **Order items** and unlocks when the current quote has a positive product total after discounts. It displays the amount sent to FSN (products after discounts + delivery + tax); routing waits while totals recalculate. Then choose an enabled network and either **Auto-route through provider** or **Choose a florist**. For florist selection, search using the recipient’s address and the combined product, delivery and tax amount. Complete the highlighted required fields, choose a payment type and record full payment, or confirm **Charge to House Account and send**. The popup confirmation names the account and exact charge; accepting queues the Wire-Out while leaving the customer’s account due. No second send button or review is needed on the saved order; it shows that the confirmed House Account order is queued to send. Changing an existing unpaid Wire-Out to House Account uses the same confirmation. Declining leaves the order unchanged. Cash, credit and check orders wait until full payment is recorded; there is no send-before-payment option. Cancelling the House Account popup returns to the editable checkout with its items, customer and routing preserved, without saving an order or account charge. **Record only** supports orders relayed separately. After a successful Development relay, an administrator can enable live Wire-Out in the FSN settings.

If the recipient address and Wire-Out routing address differ, the POS displays both addresses, lists the fields to check and provides **Review address fields** to focus the correction. On an unsent saved order, **Use recipient address from order** copies a safely recognized address into the routing form. Review it, reselect an eligible florist if prompted and save routing. Addresses that cannot be split safely must be entered manually. A mismatch blocks checkout or sending until corrected.

The saved ticket and provider history show the FSN reference and status. If the response is lost, a manager can link a verified FSN order number or record confirmation from FSN that the relay was never sent before allowing another send.

Open **Accounting → Wire Service ledger** for FSN orders, fill values, expected payouts, receipts, and outstanding amounts. An administrator can record each deposit allocation with its received date and reference. These deposits are recorded in the provider ledger. Use a separate POS test database in Development to keep test fulfillment records out of live operations.

Outbound fill values and provider charges appear in a separate section of the same ledger when FSN reports them. The customer sale and payments stay on the POS ticket.

## Timeclock

At a shared terminal, open **Timeclock** and enter your own username or email and password. The clock shows your Monday–Sunday sheet before you punch. Closing it, completing a punch or reaching the verification timeout clears the sheet. Open **My Timeclock** for earlier weeks.

**Timeclock Dashboard** opens on the weekly timesheet. Owners and administrators see all authorized locations by default. Each row includes daily paid hours, the week and the full pay period, even for employees with zero hours. Paid breaks count toward paid hours. Unpaid breaks are deducted. A week spanning two periods shows both totals.

Use **Employees** to add or link staff and set effective rates. Use **More → Settings** for pay schedules and mobile punch addresses. For custom dates, use **More → Pay periods**. Select a day to correct time and enter a reason. A red asterisk indicates a correction. **Shifts and approvals → History** shows the original entries, changes and mobile punch locations. Reviewers can approve shifts in their assigned locations. Only admins and owners can enter or apply corrections. Employees can request changes in **My Timeclock**.

Choose **Install Timeclock App** on the shared sign-in screen to install the phone app at `/timeclock`. Use your existing POS password unless you have a separate Timeclock password. The app requests a fresh location at clock-in and clock-out and signs out after one action. Owners and administrators can select **Mobile** or **Off-site** on the weekly timesheet to review the original addresses, GPS readings and map links. Breaks and shared POS punches do not request GPS. In the public demo, punches use a fictional shift at the sample shop and leave the visitor’s location private.

Select **Process payroll** to review hours, gross amounts and exceptions. Record completed payments individually or for everyone remaining, then close the paid period. [Timeclock and payroll](payroll.md) covers setup, address lookup, role permissions and the payroll provider workflow.

## Phone installation and notifications

Use **Add to Home Screen** in the signed-in POS header. Android browsers show their install prompt when available. Otherwise the button shows browser installation instructions. On iPhone or iPad (iOS 16.4 or later), open the POS in Safari, choose **Share → Add to Home Screen**, then open that icon and sign in.

Expand **Phone notifications** and tap **Enable notifications**, then allow the phone’s permission request. **Send test notification** checks delivery through the browser push service. **Disable notifications** removes the device subscription. New saved POS orders notify sales staff with access to that location. New or revised incoming FSN orders notify staff who can review the FSN inbox. Existing orders are not replayed when a phone subscribes. A notification opens the appropriate order or FSN inbox and requires a valid login.

Notifications can arrive while the app is in the background. Signing out, session expiry, disabling the staff account, or removing access stops further sends. Existing opt-in is reused after the same browser signs in again. Lock-screen messages contain no customer names, addresses, messages or prices. Phone sound, Focus, battery and browser settings control presentation and may delay or silence alerts. The POS flashing banner and configured in-app sounds remain available.

## Required checkout payment type and ticket corrections

Checkout starts with **Select payment type**. Previewing totals does not require a payment choice. Before completing the order, choose how to record payment or select the applicable billing option. **House Account** bills the customer, **Cash on Delivery (COD)** leaves collection for later, and **Write Off** records an authorized shop expense. These three choices skip the payment prompt. Automatically generated standing-order drafts require a payment type before publication.

Open a POS ticket and choose **Correct payment type** beside its current type. Select the correct type, enter a reason and save. The ticket, current prints and payment-type reports show the corrected classification. Existing payment IDs, amounts, dates, registers, tax and fees are preserved. Choosing a type does not create a payment or mark an unpaid ticket paid. For an unpaid ticket linked to a customer, House Account assigns Net 30 billing. The correction records the staff member, reason, previous type and new type in the audit history.

Refunded tickets, split or imported payments, legacy house-account references, account collections and provider-paid FSN tickets retain their Accounting or Wire Service review paths. A concurrent ticket change requires reloading before a correction can be saved.

Wire-Out checkout shows editable **Wire-Out delivery charge** and **Wire service fee** beside the order total. FSN receives one combined **Product total + Delivery + Tax** amount. The product total reflects discounts. Wire service fees, tips and card fees remain separate customer charges. The order’s Wire-Out details show the components, and the FSN product description preserves the arrangement details and included delivery/tax breakdown. The combined FSN product price equals its total order value.

## Matching printed and emailed customer documents

House-account statements, account ledgers and paid invoices use the same printable document for their formatted email body and attached PDF. The email includes the shop logo, customer mailing details, every printed invoice/charge/payment line, the current balance and paid-on dates when known. Original recipient review and editable single-customer email addresses remain available. Customer accounts can share an email address and still receive separate statements. Each statement and its optional invoice attachments cover only the selected account.

Use **Save statement PDF**, **Save ledger PDF** or the paid invoice’s **Save PDF** link to download the matching copy. Printing and emailing share the same information and PDF renderer. PDF generation follows preview confirmation and runs outside the database write transaction. A PDF failure prevents that customer’s email from being sent. Emails keep a complete plain-text alternative and inline logo for mail clients.

Ticket payment corrections can explicitly record the remaining balance as received and mark the ticket paid. The receipt date, register and staff member are retained. House Account corrections identify the linked customer and verify that the unpaid invoice appears on that customer’s statement before committing. **Apply account payment** is available directly from a house-account ticket.


## POS reporting and customer documents

The Reports screen starts with POS sales summary and provides products, categories, staff, tax, payment types, register closeout, refunds/cancellations and receivables aging. Quick date ranges cover Today, Yesterday, This week (Monday onward), This month and This year. Sales use invoice dates; posted POS collections use actual collection dates. Imported payment headers and wire-provider payments are not POS cash receipts. Canceled/rejected records and billing credits do not create cash refunds. Imported reversals remain available for review without changing the original records.

Receivables aging uses current verified balances and current payment allocations, aged against the chosen due-date cutoff. It is not a reconstruction of a past balance. Imported late fees without location evidence appear only at company scope in the Undated column.

Customer statements show item names and quantities. Account ledgers group invoice and payment rows in separate date/reference/description/charge/payment/current-invoice-balance columns; the header shows the current verified House Account balance. The last column is not a running account balance. The same source document supplies printed PDFs and email copies. Email messages contain readable text and formatted HTML, plus the PDF attachment, using standards-compliant MIME boundaries. Reports open a separate branded print preview identifying date filters and the displayed page; printing does not imply a full multi-page data export.

The top search bar finds literal text contained in customer names, companies, emails, phone numbers and addresses, as well as order references, sender/recipient details, card messages, delivery instructions and active line items. Results can be viewed together or under Customers or Orders, with independent paging. Existing location/role restrictions and exclusions for confirmed FSN rejections and removed orders remain in effect.

### FSN florist eligibility and API coverage

Wire-Out **Choose a florist** displays every unblocked match returned by FSN for the recipient city, state and ZIP and the combined product, delivery and tax amount. There is no local 100-florist cutoff. Address or relay-amount changes require a fresh choice; eligibility is checked again before sending. FSN searches a delivery area, not an exact street, so final availability depends on the provider. See [FSN API capabilities and next steps](fsn-capabilities.md) for the documented functions and remaining opportunities.

### Automatic Wire-Out and delivery updates

Required checkout fields have a red outline and a checklist above Payment. Select a checklist entry to move to that field. FSN requires a recipient first and last name, full structured address, ten-digit phone, a delivery date of today or later, valid routing, and enabled live sending in Production. The server checks these before recording any payment, including a later ticket payment or account collection. Recording an offline card payment does not itself charge the card.

New provider-linked orders queue automatically after full payment or explicit confirmation of a House Account charge and send. A persistent worker picks them up; closing the browser does not stop dispatch. The server checks current payment/account approval and routing details again immediately before sending. Changing the billed account, order total, or account adjustments invalidates a House Account send approval. The customer is not marked paid. A pending removal blocks dispatch. Cash, credit and check require full payment through every send path, including the manual relay endpoint. House Account tickets show their confirmation/dispatch state without full-payment waiting notices, optional send controls or the saved-ticket routing editor. A missing or lost provider response leaves **Verify send**, and it is never automatically resent. Existing unconfirmed House Account orders require explicit send approval through the ticket’s payment-type action; they do not wait for customer payment or inherit authorization from a later account collection. Restoring a historical backup clears unsent House Account approvals and holds automatic dispatch for verification.

Active sent FSN orders refresh their provider status every hour. The Orders list shows that status and refreshes visible badges without reloading the page. **Complete** is displayed as **FSN · Delivered** and produces a persistent shop pop-up with **Open ticket** and **Dismiss**. Dismissal is per staff account. Devices already opted into browser notifications also receive a delivery push. Completed/cancelled orders stop routine polling once their provider charge is known. A temporary status failure retains the last known status and retries at the next hourly check. Provider cancellation does not automatically create a customer refund.

### Edit order items and prices

Managers and administrators can open **Edit items and pricing** on a ticket. For unpaid orders entered in the POS, update descriptions, quantities, unit prices, line/order discounts, delivery, wire fee, tips and tax settings; the editor previews the recalculated total before saving. House Account balances, statements and current tickets use the updated invoice immediately. Superseded verified balances are cleared and the edit keeps its before/after versions and reason in the audit trail.

On tickets outside House Account, an actual tender payment, collection, refund or account adjustment locks financial amounts on the server. Item descriptions, additional description, category and SKU can still be corrected, and the existing card/contact/instruction text editors remain available. The pricing editor will not allow an item addition/removal, quantity, price, discount, fee, tax or total change on those paid records. Imported non-house financial amounts and provider-confirmed Wire-Out amounts retain their Accounting/provider protections. House Account edits, including product changes after collections, follow the balance rules below. Text edits cannot change the record's accounting classification. A concurrent payment invalidates an open edit rather than allowing it to overwrite the new payment.

Use the editor to remove unpaid items so tax and account balances update together. Changed ticket text or items reset the printed indicator to red until the updated ticket is printed. Existing original archived print files remain available separately; the current ticket uses the saved POS details.


## Previous recipients and house-account ticket edits

In **Take Order**, select the buyer's customer account, then choose **Previous recipients** in the Recipient section. The dropdown shows that customer's earlier delivery destinations, most recent first, including linked/imported account history. Repeated name/address pairs share one entry using the latest contact details; different addresses stay separate. Selecting an entry fills editable recipient name, address, phone and email. Delivery mileage and Wire-Out florist eligibility are checked again for the selected address. Canceled, rejected, removed, draft and pickup/taken orders are excluded. Results follow the staff member's current branch and selling permissions. Lookup failure leaves manual entry available.

Managers and administrators can use **Edit items and pricing** on House Account tickets to add, replace or remove products, edit descriptions and quantities, and adjust prices, delivery, fees, discounts and tax. **Add from catalog** and **Choose product** search the product catalog. This also works after account payments have been collected and for verified imported house invoices. Existing receipts, refunds and collection allocations remain unchanged. Revised totals increase or decrease the current house balance automatically; reductions below payments already received show an account credit, including on statements. A zero total is allowed. Unknown imported starting balances still require verification in Accounting. Every edit requires a reason, keeps before/after history and marks the ticket for reprinting. Actual-tender tickets outside House Account retain their financial locks.

The global customer/order search occupies its own second header row at every screen size. Phone notification settings appear only on mobile browsers, including iPhone/iPad Home Screen setup; desktop browsers keep the regular workspace alerts.

Accepted FSN orders show the provider’s order value in the Orders list and order details, with available item prices, delivery, tax and discount amounts. Existing accepted POS orders with missing amounts are repaired from their saved FSN snapshot at startup. Unknown vendor values remain unknown. FSN payouts and deposits remain in the separate Wire Service ledger, and these order totals do not create customer payments, house-account debt or ordinary POS sales.

In **Take Order → Card message and instructions**, choose the buyer’s customer account and use **Previous card messages** to copy a prior message. Choices show the most recent use and repeat count; identical messages appear once. The full copied text keeps its line breaks, blank lines, spacing and capitalization and remains editable. Imported and linked account history is included within the current branch’s sales permissions, including messages on pickup/taken orders. Empty messages, canceled/rejected/removed orders, drafts and account-payment records are excluded. Switching customers or a delayed lookup never overwrites the current message; selecting a previous message explicitly replaces it. Manual entry and shop-wide shortcuts remain available.


## Late-fee rules, removal and customer notices

Open **Accounting → Late fees**. Administrators can enable a fixed fee or percentage of the verified unpaid invoice balance, choose how many days after the due date the first fee can apply, and optionally repeat it after a chosen number of days. Zero repeat days means once per invoice. Rules start disabled. Saving enabled rules assesses currently eligible invoices; the server then checks daily. Missed repeat periods are not backdated. Fees never earn additional fees, account credits reduce the eligible balance, and invoices awaiting balance verification are skipped. Optional taxation uses the selling location's sales-tax rate.

Each new charge is a separate, immediately due House Account invoice with the original invoice reference. It appears on the customer's statement and ledger and can be collected through normal account payments. It stays out of the flower-order list and product recommendations. The rule and charge basis are retained for each assessment.

From this screen or **Manage late fees** on a customer account, remove individual fees, select multiple fees, or remove all outstanding fees for the current account or company scope. Enter a reason and review the count and amount. Bulk removal rejects a stale review if fees or payments changed. Only the unpaid balance is removed; recorded payments remain intact. Imported late-fee balances can also be removed without rewriting the imported source. Turn on **Show removed and paid fees** to review the status, reason and removing user. Removing a charge prevents it returning in the same cycle; disable the rule to stop future repeat charges.

Use **Send notice**, selected-account notices, or all notices in the current scope to review customer email addresses and send late-fee notices. A single customer's account address is shown and can be edited before sending. The message highlights outstanding late fees and includes the complete updated account statement in the formatted email body and as a matching PDF attachment. Accounts without an amount due in late fees are skipped; a change after preview requires a fresh review. Notices are sent only when requested through this review flow. Fee rules, assessments and removals survive upgrades and backups.

### Sender accounts and delivery tickets

Take Order uses sender contact details for both the order and a new customer account, removing the separate new-customer form. As staff type, possible registered customer matches appear by name, email, phone or address, including linked profiles. Staff choose an existing account or explicitly continue creating a new one; editing the sender invalidates that decision, and checkout rechecks matching accounts before creating a profile. Lookup failures offer a retry and keep the entered order.

Delivery/pickup instructions sit at the bottom of the shop copy and driver slip, above the delivery signature. Driver slips default to 16-point text with a separate 12–20 point administrator setting under ticket printing. Fit checks can reduce crowded slips to 12 points, and printing remains blocked if the content cannot fit safely.

### Combined delivery log and delivery reports

Every signed-in POS user can open **Deliveries → Delivery Log** to browse the combined history across drivers and shop locations. Each row has a **Delivery report** with driver name, shop, delivery and recording times, destination, address, received-by name, notes, reported mileage, photo and signature. Print the report or save it as a PDF. Linked deliveries include a link to the actual current ticket; unlinked paper deliveries explain that an administrator must link an order first. Staff without sales access receive a fulfillment ticket without sales amounts or sender account details.

Delivery reports use a compact, single-page print layout with the delivering shop's logo, address and contact information. The photo and signature appear side by side at reduced size. Previous/next arrows browse older and newer reports across dates; day arrows on the Delivery Log move the selected date backward or forward. Report navigation and administration controls stay off the printed page.

Administrators can **Delete delivery report** after confirmation, either on the report or in the Delivery Log. Deleted reports and their proof are removed from report/history views; the completed delivery, order, ticket and financial records remain unchanged. Original evidence is retained for the audit trail. Business-record backups preserve the deletion markers so a restore does not make deleted reports reappear.

Mobile submissions freeze the driver's device-reported coordinates, accuracy, location timestamp and submission timestamp with the delivery. Tracking updates, logout, code changes, later proof uploads, paper-ticket linking and records backup/restore preserve this snapshot. It identifies the device position at submission, rather than verifying a street address. Older records and office-entered deliveries show that no delivery location was captured. Administrators retain the existing edit and linking controls.

### Visual weekly timesheets

**Time & Payroll → My Timeclock** shows a calendar grid with clock-in/out times, locations, paid and unpaid break intervals, daily paid time and continued overnight shifts. Open shifts and breaks are clearly marked through the last refresh. Use the existing week/date controls and **Print week** to print the same grid.

**Timeclock Dashboard** opens on **Weekly timesheet**, always Monday through Sunday. Reviewers can navigate previous/next/current weeks or jump to a historical date, and filter workers, authorized locations and schedules. Employees have the same Monday–Sunday review in **My Timeclock**. Both views show weekly paid time, worked time and break totals in hours/minutes and decimal hours, plus full paid-time totals for the pay periods overlapping the week. A week crossing a period boundary lists both full periods with their dates. Print the comparison and grid using **Print week**. Existing corrections, approval and history controls remain below the grid. Staff see only their own timesheets; reviewers' totals stay within selected authorized locations and schedules. Grid timestamps account for daylight-saving transitions. The calendar layout adds no punch rounding and leaves configured payroll workday, workweek and overtime calculations unchanged.


### Updating a customer while taking an order

Choose an existing buyer in **Take Order**, then edit the sender's name, email, primary phone or mailing address. The buyer stays linked to the same account. **Add another phone number** offers **Home** and **Cell**; both numbers are saved separately and can be used to find the customer. The customer detail page displays the saved phone labels.

At checkout, a review shows each changed field with its saved and new value. Choose **Update customer & save order**, **Use for this order only**, or **Return to editing**. Updating changes contact information only and records an audit trail. Existing orders and account balances retain their history. If someone else changed the customer in the meantime, select the customer again and review the edits before saving. New customers save their entered contact details with their first order. Home and Cell numbers are also captured on the order when the saved customer is left unchanged.

### Cash received and change

Cash payments distinguish the **payment amount** applied to the order or account from **cash received** handed over at the counter. Enter the payment amount first, then cash received; **Change expected** updates immediately. Leaving cash received blank assumes exact cash. Insufficient cash blocks recording the payment. A $40 payment with $50 received records $40 paid and $10 change; it does not create customer credit.

This applies to Take Order, the Retail POS Register, account/invoice collections, unpaid ticket payments and proposal/deposit payments. Receipts show cash received and change; proposal payment history retains both amounts. For an account payment spanning several invoices, the cash evidence is recorded once for the entire payment. An intentionally larger payment retained as store credit still requires the existing overpayment confirmation; cash received and change remain separate. Old payments without cash evidence stay unknown, and older backups can be restored without inventing cash amounts.


### Choosing the receiving florist

For a Wire Out, choose **Choose a florist** as the routing method and select **Find florists**. A popup shows the existing FSN florist results: shop name, city/state, preferred status and phone. Filter by those details or refresh the FSN results. Selecting a shop closes the popup and shows the selected shop on the order. **Escape** or **Close** dismisses the popup without changing an existing selection. Changing the recipient address or order amount requires another eligibility search. No additional florist enrichment is requested.

### Paid invoice copies after an account payment

After recording a house-account payment, the POS asks whether to email copies of the invoices that payment fully settled. A partial payment does not mark an invoice paid or offer it as a paid copy. For a payment covering several invoices, one email includes a PDF for each invoice paid in full; partially paid invoices stay out of that email.

Accepting the prompt opens the normal recipient/document review. Confirm or correct the email address before sending. Declining leaves the payment recorded. SMTP/PDF errors affect only the email action, and retrying the same email request does not resend a confirmed email. The account's saved email is not changed by an address entered for one email.

Paid copies and current invoice prints show a **PAID** stamp with the final recorded payment date in the shop's local time zone. Historical payments without a provable date show **Payment date unavailable**. Canceled, refunded, written-off and unverified invoices are not stamped paid. Archived original documents remain available as their original snapshots. Collectors may send only eligible invoice copies tied to their own collection receipt at the active location/register; company-wide statement permissions are unchanged.


### Find and merge duplicate customer accounts

Open **Administration → Merge duplicate customers**. The utility suggests accounts with matching or similar names, matching primary/Home/Cell numbers, or the same billing address. It normalizes capitalization, punctuation, phone formatting and common street suffixes. Unit numbers stay distinct. Reasons and match strength appear beside each pair; suggestions never merge accounts automatically. Filter by name, phone or address and display 25, 50, 100, 250 or All pairs per page. Select individual pairs, all pairs on the current page, or **Select all matching pairs** across the filtered results. Selections remain when paging. Choose **Review selected merges** to combine connected pairs into groups; separate groups retain separate main accounts. For each group, choose the main account and the saved contact details to keep. Confirm the reviewed batch once. If any group is blocked or any balance changes before confirmation, no accounts in the batch are merged. You can also choose two accounts manually. Accounts already linked together are excluded.

Choose **Review merge**, select which account should remain the main account, and choose the saved name, email, phone numbers, company and address to use. Conflicting values are marked for review. Original profiles, alternate details, prior primary-contact values and addresses are retained; previous names, emails and phone numbers remain searchable. The account detail page includes **Retained contact profiles**, and recent merge records show the complete original profile snapshots.

Review each account's known amount due, store credit, order/payment counts, proposals and verification flags beside the combined result. The server requires matching totals and an unchanged review before enabling a confirmed merge. A new payment, changed profile or another merge requires reviewing the updated accounts again. If a merge would automatically reassign guest or unrelated orders, review/link those orders first. Unverified balances remain flagged; the utility does not invent payment or balance information.

**Confirm merge** asks for the final decision. Merging links all aliases into the chosen main account without rewriting orders, payment entries, refunds, store-credit movements or proposal payment history. A repeated retry of the same confirmed request returns the recorded result. No customer profile is deleted. Merge history and retained contact versions are included in records backups, and older backups remain compatible. Only company owners/administrators can use this utility; location managers and bookkeepers do not receive merge access automatically.


### Type a manual delivery fee

In **Take Order**, type the desired charge directly into **Delivery charge** to override the calculated fee. The field stays editable after route lookup, and a lookup finishing in the background does not replace a typed amount. Totals and delivery tax recalculate from the manual fee. Enter **0** explicitly for free delivery; a blank or negative manual fee cannot complete checkout. **Use calculated delivery fee** restores the current route/ZIP/default calculation.

The Retail POS delivery-fee field supports the same manual override. Selecting **Calculate delivery** starts a fresh calculation; a fee typed while that calculation is running is retained. Delivery-area limits, signed route validation and existing manager approval for out-of-area deliveries still apply. Saved manual overrides are recorded in the order audit trail.


## Consolidated workspaces

- **House accounts:** open balances, invoice/activity/aging views, late fees and Accounting review. Apply payment opens the existing collection workflow and returns to its origin. Ordinary collectors see a location-scoped due list; this does not grant company-report access. Verify the current account total and allocations on the payment review before collecting.
- **Accounting → Review:** current billing exceptions, historical archive review, resolved decisions, imported-payment review and reconciliation have separate queues. Administrators can open the existing Payment repairs preview from this hub. Reports label invoice-date sales separately from payment-date receipts and collecting-location totals.
- **Events:** List, Pipeline, Calendar and Galleries. The calendar is a Monday–Sunday month grid with previous/next month navigation, multiple events per day, and unscheduled proposals. Opening an event returns to its originating list, pipeline or month. Gift cards and Galleries have one operational editor; imported-reference Settings link to those editors.
- **Deliveries:** Board, Production, History and My stops remain role-specific views. Drivers retain their dedicated mobile capture application; Driver access remains administrative. Photos/signatures reuse protected proof links and the existing one-page report generator.
- **Employee profiles:** select an employee under Staff & locations, then use Identity & access, Time & pay and Payroll setup. Each section edits its existing authoritative record for the same staff ID. Payroll setup requires a time/pay profile. Payroll links to the existing time-review screen for corrections; employee and manager grids still share Monday–Sunday calculations.
- **Settings:** shop values are defaults. Location settings show each effective source and inherited value; select **Use inherited default after saving** to remove an override. Register printing fields show their effective source; blank fields or **Use location defaults** remove register overrides when saved. Terminal document-printer routing remains separate, with Standard printing available as the browser-print fallback.
- **Documents and payments:** ticket document/email actions, account statements/invoices/ledger actions and proposal documents are grouped by task. Payment, classification correction, credit-memo notes, refunds and deletion retain their distinct permissions and effects.

Direct customer-linking requests to the old `/api/customer/{cid}/link-profile` endpoint now return a retired-route message. Use the administrator reviewed merge utility; it preserves the account-history and balance checks.

### Configure tax on credit-card fees

In **Administration → Settings → Checkout**, use **Apply sales tax to credit-card fees** to control whether new card fees include sales tax. Leave **Charge a credit-card fee** enabled to keep charging the fee while its tax is disabled. The setting applies to Take Order, the Retail POS card total and checkout, and new house-account card payments. Product and delivery taxes keep their existing settings.

The toggle defaults to on to preserve existing behavior. An administrator can override it in **Location settings**, or choose **Use shop default** to inherit the shop setting. Staff and location managers cannot change this tax toggle. Changing it does not recalculate saved invoices, posted payments, receipts or refunds. A house-account payment quoted before the setting changes must be reviewed again before it can be posted.
