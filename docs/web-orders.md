# Web Orders

A published HTTPS storefront follows the active CardPointe checkout environment. There is no separate storefront enable switch. The old POS_CARDPOINTE_STOREFRONT_ALLOWED flag no longer controls checkout. Review this change before deploying to a public shop. Sandbox checkout is visible to visitors and accepts test payments only.

By default customers choose an active store. The POS uses a Website register at that store and an inactive Website identity for attribution. This identity cannot sign in. Existing explicit POS_CARDPOINTE_STOREFRONT_REGISTER and POS_CARDPOINTE_STOREFRONT_STAFF assignments remain in effect. Remove those assignments to use automatic setup across locations.

Pickup and deliveries with a verified distance-based fee can be paid online. The review dialog shows delivery, card fees and taxes. If the shop needs to confirm delivery, the customer can send an unpaid request. Stripe test utilities and offline tenders do not provide this integrated checkout.

## Staff workflow

1. Open Web Orders from Daily work or select **Review storefront orders** in the orange notification bar. **Order notification sound** controls the warning for both storefront and FSN orders. **Acknowledge storefront** silences the current storefront alerts for your login on this browser. The orders stay pending.
2. Check the store, date, items and payment. A paid submission already has a processor payment. Do not collect it again. Production stock stays reserved during review.
3. Accept to create the ticket and post the original payment together. An unpaid request creates an unpaid ticket. Confirm any outstanding fees before collecting payment.
4. To reject, enter a reason. If you lack refund permission, ask an administrator or a refund approver for this store to enter their credentials in the confirmation window. Approval applies only to this return. Your session stays active and the POS records both identities. The POS requests a full void or refund according to processor eligibility. It releases reserved stock once verified. Rejected orders retain the decision and reason without a ticket.
5. For an uncertain payment, select Check original payment. For an uncertain reversal, use Check return. These inquiries never send a second charge or return. Resolve outstanding payments before changing gateway accounts, store settings or environments.

Acceptance rechecks the original selling identity, register, pricing and payment linkage. If they no longer match, investigate before changing the order. Keep the original reference. Sandbox tickets still require normal refund and cleanup before switching to production.
