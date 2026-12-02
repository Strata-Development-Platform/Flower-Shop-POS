# Manage the website in Flower Shop POS

Open **Settings → Website** as an administrator. Edit a draft, review it in **Preview saved draft**, then choose **Publish saved draft**. Customers continue to see the previous publication while you make changes.

| Section | What you can edit |
| --- | --- |
| Shop details | Shop name, public phone and email, homepage message and photo, notices, social links and an optional ordering link |
| Locations & delivery | Address, contact details, regular and special hours at each location, delivery policy, town or neighborhood pages and ZIP codes served |
| Products & collections | Select POS catalog items and add website photos, descriptions, sizes, collections, availability and featured placement |
| Pages & policies | About the shop, wedding or team pages, substitutions, returns and privacy |
| Publish | Public website address, previous website links, publication status and the website download |

The POS catalog supplies the base product name, SKU, category and price. Website wording, availability and size prices are managed in the Website workspace. Update base prices in the POS catalog, then publish again. Keep items in the POS while hiding them online with **Show on the website**.

The bridge creates stable page links, search and sharing text, a sitemap, and structured data for products and storefront locations. The optional **Google and sharing preview** fields let you adjust search wording and the page link. Descriptive product text, accurate hours, and details specific to each delivery town make the generated pages useful to customers. If you change a page link or migrate an existing site, set up a permanent redirect from its former path.

This bridge publishes shop content and a product catalog. Use a public number, public email, or an existing online ordering URL to take orders. A product can have its own ordering link. The site does not quote delivery fees, accept payments, or send web orders into the POS. Website hours, delivery coverage and availability are customer-facing descriptions to review before each publication.

## Hosting and integration

A host can deploy the ZIP from **Download published website** as ordinary static files. Serve `index.html` at directory URLs ending in a slash and serve the site at the public address configured in POS. The ZIP includes HTML pages, CSS, the photos used by the published site, `sitemap.xml`, `robots.txt` and `storefront.json`. It contains an `_redirects` file when old paths were configured. Use it on a host supporting that format, or translate those mappings into the host's redirect rules. Only the current published snapshot is exported. Publish and redeploy after editing.

For live updates without a ZIP deployment, the host can set `POS_STOREFRONT_PUBLIC=1` in the POS service environment. Public storefront content is served at `/shop/` under the existing access mode. A dedicated HTTPS storefront host can proxy only public GET/HEAD requests to this prefix. Keep the POS administration host private and forward requests to the upstream with the correct HTTPS scheme. The public host should strip incoming cookies, block POS routes including `/api/` and `/print/`, and avoid forwarding arbitrary upstream response cookies. If serving the storefront at the public root, map `/` and its descendants to `/shop/` on the upstream. If using `/shop/` as the public path, set that full path in the public website address. A site served in a subdirectory needs its sitemap referenced by the domain's root `robots.txt`. The live content may be cached for up to 60 seconds.

Custom storefronts can use the version-1 `storefront.json` publication from the ZIP or the live endpoint. The currency is USD; base product prices are in integer cents and size prices are decimal strings. Photos resolve under `assets/` relative to the storefront root. The feed contains published information only. A custom renderer should retain crawlable page content, canonical links, the sitemap and redirects for the chosen public addresses.

A POS **Website and reference content** backup includes the draft, publication and photos. Include **Catalog and shortcuts** when transferring the linked catalog. **Unpublish** takes down the POS-hosted version and disables the published ZIP download. Remove or replace previously deployed copies on separate hosts directly.
