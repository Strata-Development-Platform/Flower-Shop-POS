# Practice with the sample installation

Install with `--mode sample` to work in a fictional shop. Use `admin` and the installer-generated temporary password. Practice staff have roles and locations but start with inactive password credentials. An owner can set new temporary passwords in **Staff & locations**. The public `demo` mode uses a read-only visitor session. Its browser cannot change records or run integrations.

Dates are relative to the installation day. The main shop and Sample Design Studio have separate registers and assigned sample staff.

## Hosted storefront demo

On `https://demo-shop.stratadevplatform.com`, a writable sample installation (`meta.sample=1`) serves Bellflower at `/` and the staff sign-in at `/pos`. Preserve the public host and HTTPS scheme at the proxy. Other hosts, ordinary shop databases, and read-only `POS_DEMO=1` installations keep their existing behavior.

Use the arrows to compare five themes in one browser tab. Add products to the cart, select pickup or delivery and send a fictional order. Match the confirmation reference in **Web Orders** at the main location. Accepting creates an unpaid ticket. Rejecting releases the stock hold. Public checkout uses sample contacts and preset messages, skips payment processing and sends no customer notifications. The host continues to manage the hourly reset.

## Sample records

| Practice area | Start here |
| --- | --- |
| Take an order and checkout | Use the six catalog items, four buyers, saved venue and sample shortcuts. Use orders 1001 and 1003 to compare recorded cash delivery with timed card pickup. |
| Delivery and design | Order 1001 is an assigned delivery. Order 1007 has a completed stop, fictional photo proof and actual mileage. Order 1004 is a sympathy order. Order 1008 is a sample wire-out assigned to the design studio. |
| Drafts, refunds and canceled tickets | Order 1005 is a design-studio draft. Order 1006 has a recorded refund and cancellation. Review the original and reversing entries in closeout. |
| House accounts | Order 1002 is an open Net 30 invoice with a partial collection. Preview its statement and record a further practice payment from the main register. |
| Imported history | Order 1009-HA is a fictional archived ticket with an imported check activity record. Use Accounting to compare recorded tender with the separate archive evidence. The imported register also has an unlinked refund for review. |
| Events | Open **Sample reception flowers** at Example Hall. Review the reception section, three centerpieces, deposit, and client-visible color swatch. |
| Recurring orders | Generate a draft from **Weekly lobby flowers** and verify the next scheduled date advances. |
| Catalog and shop references | Review gift card **DEMO-GIFT-0001**, sample customer feedback, Sample Collections, the sample care guide, the sample ZIP delivery charge, the draft campaign, and **Sample Floral Supplies** invoice **SAMPLE-SUPPLIES-1** ($30 invoiced, $10 paid) in Accounting → Vendor invoices. |
| Roles and timekeeping | Use Morgan Sample for management, Riley Sample for sales, Casey Sample for design, Jamie Sample for delivery, Taylor Sample for bookkeeping, and Jordan Sample as the contractor. The sample weekly time schedule includes rates, jobs, completed cards, and an unpaid break. |
| Print setup | Review **Sample Counter** in printer settings. Open a ticket, invoice, proposal, account statement, and receipt in browser preview before pairing a Windows terminal. |

Return the sample to its initial state by creating a separate fresh sample installation. Dates refresh and the new installation receives independent credentials.

External service settings intentionally start disconnected. SMTP, Maps, Flower Shop Network, Windows terminal pairing, receipt cutting, and cash drawer behavior require their own credentials, drivers, or shop hardware. Use a private test installation for those checks. Sample contact details belong to reserved example domains and fictional phone numbers.
