# Website and storefront

The hosted storefront is off by default. Shops that already have a website can keep using their usual POS address. When an administrator enables the hosted storefront, the shop’s domain opens the public site and staff sign in at **/pos**.

## Manage the website

Open **Settings → Website** in POS. Edit a draft, choose **Save draft**, and review **Preview saved draft**. Under **Publish**, choose **Publish saved draft** to prepare the site, then **Enable hosted storefront** when you’re ready to make it public. After activation, publishing updates the live website. Choose **Turn off hosted storefront** to return the normal address to POS and pause public checkout. You can switch it back on using your saved publication.

| Section | What you can edit |
| --- | --- |
| Shop details | Shop name, public contact details, homepage message and photo, announcements, and social links |
| Locations & delivery | Locations, regular and special hours, delivery policy, towns and ZIP codes served |
| Products & collections | Choose POS products and add online photos, descriptions, size prices, availability and featured placement |
| Pages & policies | About, weddings, team pages, substitutions, returns and privacy |
| Website orders | Review customer requests, open a POS draft or close a request |
| Publish | Public website address, redirects, publishing, and storefront activation |

The POS catalog supplies product names, base prices, SKUs and categories. Publish again after changing prices or catalog details. The bridge generates page links, search titles and descriptions, a sitemap, and structured data. The search and sharing fields are optional. Redirects preserve old links when customers or search engines revisit them.

## Receive website orders

Customers can add products and sizes to their cart and submit contact, pickup or delivery details, and a card message. POS verifies the product prices against the current publication and gives the customer a request number.

Administrators review requests in **Settings → Website → Website orders**. Choose a selling location in POS and create a POS draft to work the order. Confirm the date, delivery fee, tax, and payment with the customer before completing the order. The storefront collects order requests. Payment is arranged by the shop. A product may link to an existing external ordering page.

## Hosting and design assignment

Set `POS_STOREFRONT_PUBLIC=1` on the customer’s POS instance to make hosting available and point the shop’s HTTPS domain at the instance. A shop administrator explicitly enables the storefront in POS when ready. Set `POS_STOREFRONT_DESIGN` to the assigned built-in design ID (`garden` or `atelier`). The assigned design is read from hosting configuration and shown in the editor. Additional designs can be registered by the hosting team. Customers edit content within the assigned design.

The shop's public address should be the HTTPS domain at the root. Forward it to the POS service without rewriting paths. Keep trusted proxy and HTTPS settings consistent with the POS deployment. `/pos`, `/login`, `/register`, `/api`, and other existing POS paths keep their own authentication behavior. Serve the website over HTTPS and honor its no-store cache headers so routing changes take effect when the shop enables or disables the site.

Include **Website and reference content** in POS backups for website drafts, photos and publications. Include **Catalog and shortcuts** for linked products and **Business and staff records** for website order requests. After restoring a website backup, review the site and enable it explicitly. The public `/storefront.json` feed contains the website publication and catalog only.
