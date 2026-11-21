# Touchscreen Retail Register

Open **Retail register** from Daily work after selecting a location and register. The dedicated `/register` page fills the browser window; **Full screen** also hides browser chrome when supported. The narrower receipt keeps more space for item entry. The layout adapts to the available resolution, including compact desktop screens and larger displays. Long item lists, catalogs, contact editors, and embedded workflows scroll within the screen. On narrow phones, **Sale entry** and **Receipt and payment** switch between full-height panels.

Tap any editable text or numeric field to open the built-in touch keyboard. Numeric fields show a number pad; text fields show a letter keyboard. **Hide keyboard**, **Done**, or Escape dismisses it; the header **Keyboard** button can reopen it. Opening the keyboard reduces the available workspace instead of covering the active field. The same keyboard serves catalog searches, contact details, wire-outs, and account payments. Barcode scanners and physical keyboards still work.

## Counter sales

- Enter an item description, quantity, unit price, and dollar discount for the line. Edit or remove receipt lines. Existing manager discount permissions and limits apply.
- Scan a barcode into the SKU field and press Enter (or use a scanner configured to send Enter). Exact SKU matching preserves leading zeroes. Unknown and ambiguous SKUs do not add an item. The searchable catalog loads in pages inside a scrollable product picker. Products without a price require explicit price entry; a deliberately entered zero is allowed.
- Customer and recipient searches use the existing customer directory. Selecting a customer also offers previous recipients. Use **Details** to review or edit complete contact information in a bounded dialog. Complete addresses, including state and postal code, carry into deliveries and wire-outs. Walk-in counter purchases can be recorded without inventing a customer profile.
- In-store purchases omit the delivery charge. Delivery orders require sender and recipient contacts and use the shop's existing delivery rules, including signed mileage quotes and cutoff enforcement when enabled.
- The right receipt shows subtotal, line discounts, tax, delivery when applicable, total, and a red credit-card total including any configured fee and fee tax. Both quotes and checkout use the authoritative decimal pricing calculation. Stale quotes cannot complete a sale.
- Choose Cash, Credit, Check, House Account, or a configured custom payment type. Cash received may exceed the total; the sale records the exact amount due and displays change. Checks keep their reference as text, including leading zeroes. Credit is recorded only after the operator confirms payment was completed on the external card terminal. The register does not itself charge a card.
- House-account charges require a selected registered customer and use the normal Net 30 ledger. They create receivables rather than recording cash received.
- Successful sales offer the receipt, ticket, and a new-sale action. Counter purchases due now are marked Taken/Delivered; future pickups remain scheduled, and delivery orders retain their normal fulfillment workflow.

## Wire-outs and account payments

**Wire out** opens the existing Take Order workflow inside a full-window dialog, selects Wire Out, and carries over the current cart and contacts. Use the **Order**, **Customer**, **Recipient**, **Items**, and **Message** tabs to complete the normal wire provider, recipient, message, fee, and payment fields there. The payment panel stays within the viewport; on narrow screens, switch between **Order details** and **Payment**. Saving uses the existing wire order and provider integration. The register clears the transferred cart only after a successful save.

**Account payment** opens a searchable list of registered customers with positive open balances. All accounts are available in one internally scrolling list, with name/balance sorting and **Refresh**. Select an account to load its open invoices; an already selected retail customer is loaded automatically. Balances come from the same authoritative receivables ledger as the collection screen, and the list refreshes after payment. On narrow screens, **Accounts** returns to the list. It supports the established partial/full payments, invoice details, card-fee review, check references, and receipts. Collection permission is required. Payments use the same invoice allocation and balance reconciliation logic as the normal collection screen. Returning to the register preserves the unsaved retail cart.

## Reliability and permissions

Register sale endpoints require selling permission; the open-account list requires collection permission. Register sales retain server-side location/register validation. Embedded actions retain their original collection and order permissions. Hand-offs accept messages only between the same-origin register and its own workflow frame, and verify the active location/register.

Checkout uses the shared atomic order transaction and request-key replay protection. If a response is lost, the register freezes that sale and offers **Retry same sale**, reusing the exact payload and key. It does not create a second sale on a repeated tap. Explicit validation errors allow correction. An unsaved cart warns before leaving the page; drafts are not persisted after a reload. Review Orders before recreating a sale if a page was closed while its save result was unknown.
