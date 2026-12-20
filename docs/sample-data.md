# Practice with the sample installation

Install with `--mode sample` to work in a fictional shop. Use `admin` and the installer-generated temporary password. Practice staff have roles and locations but start with inactive password credentials. An owner can set new temporary passwords in **Staff & locations**. The public `demo` mode uses a read-only visitor session. Its browser cannot change records or run integrations.

Dates are relative to the installation day. The main shop and Sample Design Studio have separate registers and assigned sample staff.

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

## Interactive shop

The separate `live-demo` installation publishes Bellflower through the same catalog, theme renderer and checkout pricing used by a hosted shop. Names, phone numbers, email addresses, prices and sales are fictional. Street addresses are real and used only for practice. Do not visit these locations or fulfill demo orders. Product photos are generated for this demonstration. Visitors share the shop for one hour. Enter only fictional information.

- Open `/` and use the previous and next arrows to try eight storefronts. The rotation starts with Magnolia Market, followed by Petal Pop, Still Life, Silk & Pearl, Storybook Garden, Form & Field, Citrus Coast and The Flower Press. The selection stays in your browser and your cart follows you. The demo has its own theme directory. Installed customer designs, including Virginia Heritage, are excluded even when requested by URL or cookie.
- Browse 15 collections, each with 12 designs including designer selections. All 180 designs and four extras have Standard, Deluxe and Premium prices. The shop reuses 42 photographs across occasions. Add chocolates, balloons, a stuffed bear or a satin bow.
- Pick a card message and choose pickup or delivery. Checkout supplies fictional contact information. **Place demo order** sends the purchase to **Web Orders** for review. The confirmation links to the POS. No card is authorized or customer contacted.
- Open `/pos` to choose **Admin**, **Staff**, **Delivery Driver** or **Timeclock Only**. The credentials and driver codes are displayed. Use **Switch role** to change roles. Admin has shop owner permissions within the temporary shop. Connection settings, real payments, external messages, hosting, restores and changing the public logins stay unavailable.
- Staff can take orders, manage deliveries and clock in. The standalone apps prefill the selected user's sample credentials. Driver and Timeclock Only open just their respective apps and clear the current POS session.
- Open **Delivery Log** in the POS to view completed orders with a photo, a map pin at the sample destination, a signature and estimated driving mileage. Use the driver app to mark a new stop delivered with fictional proof. It does not ask for your location or camera.
- Sign in as Admin or Staff. Review the product pictures, floral recipes, selected sizes and totals in **Web Orders** and **Flower Shop Network**. Each inbox starts with one order. Additional arrivals bring each to two through five per hour, plus any visitor checkouts. Accept to create a ticket, or reject with a reason. FSN decisions stay local and the real FSN worker is off.
- Storefront and wire-in orders share one notification sound and volume in the POS and register. Each new demo starts with both sources on and **Voice · You've got a new order** at 55%. Click or press a key to enable audio. A bell accompanies the built-in browser voice and remains audible on devices without speech support. An admin can change the shared settings under **Settings → Shop settings → Notifications**.
- Search 180 fictional customers and explore roughly a thousand orders across the previous 90 days. History includes repeat buyers, deliveries, pickups, gift add-ons, offline tenders and the nine practice scenarios. Each reset rebuilds the catalog and history with dates relative to the shop's current day.

### Orangeburg delivery data

Bellflower and its design studio share **1692 Carolina Ave, Orangeburg, SC 29115**. Each new hourly shop randomly assigns 180 distinct public street addresses to its 180 fictional customer accounts. Repeat orders use the same address for each person until the next reset. A new checkout picks a sample recipient. Switching themes or reloading the cart keeps that selection.

The source list in `app/demo-addresses.txt` contains street addresses, coordinates, route distances and source codes. It omits the names of businesses, residents and their contacts. Public locations are examples only and have no connection to the sample sales.

- The shop coordinates come from [Santee Cooper Country](https://www.santeecoopercountry.org/what-to-do/attractions-museums/p/the-garden-gate-florist-5f9b01205e8524243a5edf4a/).
- SC entries use [South Carolina DPH Food Grades](https://dataviz.dph.sc.gov/foodgrades/) address points. USDA entries use the [USDA Food and Nutrition Service SNAP retailer dataset](https://www.arcgis.com/home/item.html?id=8b260f9a10b0459aa441ad8588c2251c). FDIC entries use [FDIC branch locations](https://banks.data.fdic.gov/bankfind-suite/bulkData/bulkDataDownload).
- Driving distances were calculated in advance with [OSRM](https://project-osrm.org/) using [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright). They are estimates in miles. No geocoder or routing credentials are needed to seed or reset the shop.

When refreshing the list, check each point against the shop coordinates. Keep unique locations within 25 miles both in a straight line and by road in each direction. The outbound distance supplies simulated driver mileage unless a driver enters a value. Round-trip estimates add the outbound and return legs. Signed reports for sample stops use the address coordinates. Manually typed destinations outside the list receive no simulated pin.
