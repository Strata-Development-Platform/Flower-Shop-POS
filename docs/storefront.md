# Website and storefront

On a storefront-enabled shop, the public website opens at the shop's domain. Staff use **/pos** and sign in with their POS account. Customer pages, product links and the cart are public. POS sessions and permissions continue to control staff pages, order records and the website editor.

## Manage the website

Open **Settings → Website** in POS. Edit a draft, choose **Save draft** and review **Preview saved draft**. Choose **Publish saved draft** when ready. Publishing updates the hosted site. The old publication stays visible while you work on a new draft.

| Section | What you can edit |
| --- | --- |
| Shop details | Shop name, public contact details, homepage message and photo, announcements, and social links |
| Locations & delivery | Locations, regular and special hours, delivery policy, towns and ZIP codes served |
| Products & collections | Choose POS products and add online photos, descriptions, size prices, availability and featured placement |
| Pages & policies | About, weddings, team pages, substitutions, returns and privacy |
| Website orders | Review customer requests, open a POS draft or close a request |
| Publish | Public website address, redirects from an old website, preview and publishing |

The POS catalog supplies product names, base prices, SKUs and categories. Publish again after changing prices or catalog details. The bridge generates page links, search titles and descriptions, a sitemap, and structured data. The search and sharing fields are optional. Redirects preserve old links when customers or search engines revisit them.

## Receive website orders

Customers can add products and sizes to their cart and submit contact, pickup or delivery details, and a card message. POS verifies the product prices against the current publication and gives the customer a request number.

Administrators review requests in **Settings → Website → Website orders**. Choose a selling location in POS and create a POS draft to work the order. Confirm the date, delivery fee, tax, and payment with the customer before completing the order. The storefront collects order requests. Payment is arranged by the shop. A product may link to an existing external ordering page.

## Hosting and design assignment

Set `POS_STOREFRONT_PUBLIC=1` on the customer's POS instance and point the shop's HTTPS domain at the instance. Set `POS_STOREFRONT_DESIGN` to the assigned built-in design ID (`garden` or `atelier`). Existing POS-only installations keep their normal home page until storefront hosting is enabled. The assigned design is read from hosting configuration and shown in the editor. Additional designs can be registered by the hosting team. Customers edit content within the assigned design.

The shop's public address should be the HTTPS domain at the root. Forward it to the POS service without rewriting paths. Keep trusted proxy and HTTPS settings consistent with the POS deployment. `/pos`, `/login`, `/register`, `/api`, and other existing POS paths keep their own authentication behavior. Public pages are served on HTTPS. Published catalog pages and assets may be cached for up to 60 seconds. The cart and request submissions are served without caching.

Include **Website and reference content** in POS backups for website drafts, photos and publications. Include **Catalog and shortcuts** for linked products and **Business and staff records** for website order requests. The public `/storefront.json` feed contains the website publication and catalog only.
