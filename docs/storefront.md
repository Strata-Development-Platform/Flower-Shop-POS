# Website and storefront

The hosted storefront is off by default. Shops that already have a website can keep using their usual POS address. When an administrator enables the hosted storefront, the shop’s domain opens the public site and staff sign in at **/pos**.

## Manage the website

Open **Settings → Website** in POS. Edit a draft, choose **Save draft**, and review **Preview saved draft**. Under **Publish**, choose **Publish saved draft** to prepare the site, then **Enable hosted storefront** when you’re ready to make it public. After activation, publishing updates the live website. Choose **Turn off hosted storefront** to return the normal address to POS and pause public checkout. You can switch it back on using your saved publication.

| Section | What you can edit |
| --- | --- |
| Shop details | Shop name, public contact details, homepage message and photo, announcements, and social links |
| Locations & delivery | Locations, regular and special hours, delivery policy, towns, facilities and ZIP codes served |
| Products & collections | Choose POS products and add online photos, descriptions, size prices, availability and featured placement |
| Website add-ons | Check which products to offer at checkout; manage suggested-extra groups for product pages |
| Pages & policies | About, weddings, team pages, substitutions, returns and privacy |
| Inquiries | Read contact and event requests, check email notice status, close and reopen messages |
| Website orders | Review customer requests, open a POS draft or close a request |
| Publish | Public website address, redirects, publishing, and storefront activation |

The POS catalog supplies product names, base prices, SKUs and categories. Publish again after changing prices or catalog details. The bridge generates page links, search titles and descriptions, a sitemap, and structured data. The search and sharing fields are optional. Redirects preserve old links when customers or search engines revisit them.

## Search visibility and public address

In **Settings → Website → Publish**, compare the public address with the HTTPS website in Shop settings. When the published site uses a different address, **Update only the website address** applies the displayed target to the published snapshot and the saved draft in one revision. It preserves the current products, old links, publication time, hosting state and pending edits. Check that the domain actually serves this store over HTTPS first. Save or discard unsaved form changes before using this control.

Hosting operators can pin the origin after verifying DNS, HTTPS and routing for that installation. For example,

```text
POS_STOREFRONT_ORIGIN=https://flowers.example.com
POS_STOREFRONT_ALIASES=www.flowers.example.com,flowers.host.example.com
```

The origin controls the active storefront's canonical, social, structured data and sitemap URLs immediately on restart. Publishing requires the draft to match it. The optional comma-separated hostnames redirect public pages and old links to the primary domain with HTTP 308. Configure only aliases for this store and preserve the original host at the proxy. Staff routes, cart, customer accounts, payments and assets stay on their own host. With no override, the published website address supplies the origin. Set `POS_STOREFRONT_GOOGLE_VERIFICATION` to the Search Console HTML tag's content value to verify the public homepage.

Run **Check saved draft and old links** for duplicate metadata, product and collection issues, missing images and local coverage. Manual search titles and descriptions take precedence. Priced products using the existing confirmation option can still receive orders. **Call only** sends visitors to the shop's phone or email and prevents online purchases, including add-ons. Use **Available** for confirmed stock and verify size prices against the displayed offers.

After a domain change, inspect `/robots.txt`, `/sitemap.xml`, a product and a location on the primary domain. Verify one permanent redirect for each configured public alias. Submit the primary sitemap in Search Console and inspect selected canonicals, excluded staff URLs and broken legacy links. Track clicks and organic orders against a seasonal baseline after 7, 28 and 90 days.

Only public storefront responses can opt into indexing. Keep the application's `X-Robots-Tag` through the reverse proxy, including sign-in redirects, preview, checkout and POS responses when the storefront is off. Keep authentication in place and allow crawlers to read the public sign-in page's exclusion directive. Staff can bookmark `/pos`.

## Receive website orders

Customers choose a store and pickup or delivery. The cart estimates delivery from the recipient’s address using that store’s delivery rules and shows tax and any card fee. Address suggestions require Google Places. Customers can also type the street, optional unit, city, state and ZIP. **Checkout** opens payment review. For questions, customers can call the published shop phone number.

On desktop, the cart summary stays on the left as customers scroll through checkout. Each line shows the product's current published photo, name, size, quantity and price. Long carts have a scrollable item list while totals remain visible; on smaller screens the summary flows above the checkout form.

To offer balloons, chocolates, stuffed animals or other extras, check **Offer as a checkout add-on** in **Catalog → Manage** or **Settings → Website → Products**. You can also search and check products together under **Settings → Website → Website add-ons**. These controls update the same product setting. Choose **Save draft**, then **Publish saved draft** to apply the selections to the live website.

The checkbox is the sole control for checkout add-on selection. Existing selections are carried over as checked items when the update first loads. After that, unchecking a product removes it from checkout extras even if it remains in an add-on category, a suggested-extra group, or another product's suggestions. New products start unchecked; changing category or group assignments does not select them for checkout. Suggested-extra groups continue to manage suggestions on individual product pages.

Checked items must also be shown on the website and available to purchase. Unlisted, disabled, sold-out, externally ordered or unpriced products without priced sizes are excluded. The checkbox does not change inventory, visibility or pricing. Saving a draft alone does not change live checkout; publication applies the saved checkbox selections.

Customers choose an extra's size and quantity, then add it to the same order. Adding or removing an item refreshes the subtotal and the server's delivery, tax and card-fee estimate before payment can proceed. Cart changes stay locked while a payment is being submitted or its result needs recovery.

Staff accept or decline paid orders under **Web Orders**. See [Web Orders](web-orders.md) for payment setup and the review process.

## Hosting and design assignment

### Hidden hosting page

Use the shop's hidden `/api/operator/website` page to enable hosting and set the theme. The standard installation works without another service, a new account or per-shop enrollment. The page stays out of navigation and is unavailable on demo installations.

1. Sign in to the intended shop as a POS administrator over HTTPS and open `/api/operator/website` on that same domain.
2. Verify the address before entering the existing hosting operator credentials. Choose **Open management**. A separate 15-minute operator session is tied to this browser's POS session and this site. Keep credentials out of chat, URLs and logs.
3. For an existing design, choose **Assigned design** and set **Hosting availability** to **Available** or **Off**. Choose **Save hosting settings**, then **Sign out**. This ends operator access and leaves the POS session open.
4. In **Settings → Website**, preview the saved draft, publish and explicitly enable the site when ready. Making hosting available does not activate a site. Changing a live site's design takes effect immediately. Turning hosting off takes the site offline and clears activation. Record the previous design before saving so it can be reselected.

#### Install a private design on the same page

An authorized operator can use **Install a private theme** before step 3. Open the page at the approved storefront address. On the first install, enter the approved HTTPS origin if the host has not already set `POS_STOREFRONT_ORIGIN`. Choose the original ZIP and paste the SHA-256 supplied independently by the person who reviewed the package. Choose **Install theme**. Check the confirmation and select the new design under **Assigned design**. Installation alone does not change the assignment, hosting or publication.

The POS checks the operator's address, the browser origin, any configured origin, the restricted manifest and the exact ZIP fingerprint. Packages must use `design-id/theme.json`, the `1-restricted` contract and a new design ID. Limits are 16 MiB compressed and 32 MiB expanded. The POS validates the design before making it available. Keep the original approved files private.

The first successful install creates a private directory next to `POS_DB`, normally `data/pos.sqlite.storefront-themes/`. Its `installation.txt` pins the operator-approved HTTPS address. Keep this directory private (mode 0700), outside the release and web root. Bundled themes and a host-managed `POS_STOREFRONT_THEME_DIR` remain available alongside local uploads.

#### Keep private themes during upgrades

Each local upload saves an encrypted recovery copy of the installed files and approved address in the shop database. Startup also protects older installations and restores missing design directories before serving requests. Each recovered package goes through the normal restricted manifest and page validation checks. The assignment, hosting, activation and published content stay unchanged. Existing files are never overwritten.

Use a unique, persistent `POS_SECRET` file for each installation. A full SQLite backup includes the encrypted copies. The service needs the matching key to open them. Request headers, aliases, editable shop settings and a database alone cannot grant access. A conflicting service origin or existing pin blocks recovery. The selectable backup ZIPs in POS settings exclude the recovery table. Keep the approved original ZIPs and a separate protected backup of the key and theme folder.

Follow the [private theme cutover check](clean-install.md#private-theme-cutover-check) before moving an installation. If the operator page warns of a failed check, keep the old installation available. Verify the key, directory ownership, permissions and origin before retrying. The POS stays available for staff during a theme failure. A missing design can still display the default storefront. Removing a local design directory alone triggers recovery on restart.

Hosts that explicitly set `POS_THEME_OPERATOR_FILE` keep their central-console workflow. They never accept local operator credentials or uploads, including when enrollment is invalid. To migrate a local installation to that workflow, provision any assigned private design in the enrolled theme directory first.

### Assign Virginia Heritage

1. Deploy the release containing `themes/virginia-heritage`. If the server uses a custom theme directory, install that package there as well.
2. Open the shop's hidden hosting page, choose **Available** and **Virginia Heritage**, then save. Record the previous design first. On an already active website, saving a design changes the live appearance immediately.
3. Under **Settings → Website**, add the logo, a landscape homepage photo, headline and short introduction. A missing logo falls back to the shop name. A missing homepage photo falls back to a featured product photo. The first four top-level collections get homepage tiles. Assign an optional cover photo under Categories. Otherwise the theme selects a product photo, avoiding repeated images when possible and checking child collections if needed. All collections remain accessible through the catalog.
4. Check the featured order, locations, hours, custom pages and links in **Preview saved draft**. Verify the public address, redirects, delivery and checkout configuration before publishing and enabling the website. Staff continue at `/pos`. To revert the design, reassign the previous one on the operator page.

### Optional central Strata theme deployment

Use **one** dedicated Strata console for the fleet. The only new sign-in is `strata-admin` on this console. Its password verifier, signing key, session database and shop list stay on the central host. Enrolled shops receive the public verification key, the console origin and their own ZIP approvals. They have no operator password. The console has no staff, customer, order, payment or website publishing routes.

#### Set up the console once

Run the release on a dedicated Strata HTTPS origin. Use a separate unprivileged service user, a private persistent directory (0700) outside the release and the POS virtual environment with the current requirements installed. Keep `STRATA_THEME_CONSOLE_FILE` in the **console service** environment. Do not give the service a customer database or POS environment. Run from the directory containing `app` and `src`.

```sh
export STRATA_THEME_CONSOLE_FILE=/var/lib/strata-theme-console/private/console.json
python -m src.configure_theme_operator init --origin https://themes.example.com
python -m src.configure_theme_operator add-shop --shop https://flowers.example.com
python -m uvicorn app.theme_console:app --host 127.0.0.1 --port 8010
```

Choose a unique password in the two hidden terminal prompts and save it in the password manager for the console origin. Protect the 0600 console file and its backups as credentials. Copy only the **public verification key** from the terminal output to shop enrollment. Use `python -m src.configure_theme_operator show-key` to display it again. Configure the console process under a service supervisor with HTTPS at the reverse proxy, preserving Host and scheme. Trust forwarded headers only from the actual proxy. Keep clocks synchronized. Allow an upload of at least 17 MiB and enough time for validation on both proxies.

#### Enroll each shop

Verify the customer's canonical HTTPS address first. Register that exact address with `add-shop` on the console. Use the customer's own service user and separate private storage. Set these variables in the **POS service** and provisioning shell, never the console secret path. Use real absolute paths outside the application and web root. The service needs read access to the 0600 enrollment file and write access to its own theme directory. Preserve any currently assigned bundled design before switching to an external theme directory.

```sh
export POS_STOREFRONT_ORIGIN=https://flowers.example.com
export POS_STOREFRONT_THEME_DIR=/var/lib/flower-shop-pos/shop/storefront-themes
export POS_THEME_OPERATOR_FILE=/var/lib/flower-shop-pos/shop/private/enrollment.json
python -m src.configure_theme_operator enroll --console https://themes.example.com \
  --public-key PUBLIC_VERIFICATION_KEY --sha256 REVIEWED_ZIP_SHA256
```

Replace the two placeholders with the public key and the lowercase SHA-256 of the reviewed ZIP. Keep the ZIP private. Review templates, CSS, allowed origins and asset rights before approving. Omit `--sha256` for a shop that only needs existing designs. Restart the POS with the new environment. If an earlier test of this branch used a shop-local login file, provision a fresh enrollment path and retire the old file. There is no local password fallback when the enrollment setting is present. Keep the setting present to fail closed if the enrollment file is missing.

The console must be able to reach each enrolled shop over verified HTTPS. Its server sends short-lived, single-use signed commands to `POST /api/operator/website/themes`. Preserve the Authorization header privately, keep it out of logs and disable redirects for this path. The shop checks the issuer, public key, destination, action, payload and expiry. It records used command IDs independently of staff sessions. Neither staff cookies nor the central browser cookie authorize these requests. The public demo cannot enroll through its website.

#### Deploy from a browser

1. Open `https://themes.example.com/api/operator/website` using the actual central hostname. An enrolled shop's `/api/operator/website` also redirects to its page on the console. Verify the central origin before authorizing browser-assisted sign-in. Never put credentials in chat, URLs, command arguments or logs.
2. Sign in once. Use **All shops** to switch between registered storefronts during the 15-minute session. Check the selected domain before each change. Sign out when finished.
3. Choose **Install theme** with the original approved ZIP. The console checks the selected shop's approval and manifest origins before sending the archive. The POS independently repeats both checks, validates representative pages and installs only declared files. Packages use `design-id/theme.json` in the restricted contract, up to 16 MiB compressed and 32 MiB expanded. Use a new ID for a staged revision. Existing and assigned IDs cannot be overwritten from the browser.
4. Record the current design and hosting setting. Select the design and choose **Save hosting settings**. A change to a live site's design takes effect immediately. Disabling hosting also clears activation. Reassign the previous design here to roll back. Preview, publication and activation remain separate POS administrator actions. Installations and settings changes appear in the shop audit log.

#### Access changes

Run `python -m src.configure_theme_operator reset` **only on the console** to rotate the password for the fleet. The public key and approvals stay valid. Use `python -m src.configure_theme_operator remove-shop --shop https://flowers.example.com` to stop issuing commands to a shop. A password or shop list change expires all console sessions. Commands already issued expire within 90 seconds. To disconnect immediately, remove the shop enrollment file while keeping `POS_THEME_OPERATOR_FILE` set. To replace a signing key, create a new central configuration and enroll the shops with its new public key.

On the individual POS, use `python -m src.configure_theme_operator approve --sha256 REVIEWED_ZIP_SHA256` or `python -m src.configure_theme_operator revoke --sha256 REVIEWED_ZIP_SHA256`. These change future upload permissions for that installation only. Removing an approval leaves already installed files and assignments in place.

### Manual hosting configuration

Set `POS_STOREFRONT_PUBLIC=1` on the customer’s POS instance to make hosting available and point the shop’s HTTPS domain at the instance. A shop administrator explicitly enables the storefront in POS when ready. Set `POS_STOREFRONT_DESIGN` to the assigned built-in design ID (`garden` or `atelier`). The assigned design is read from hosting configuration and shown in the editor. Additional external designs can be installed by the hosting team without changing POS source. See the theme contract below. Customers edit content within the assigned design.

The shop's public address should be the HTTPS domain at the root. Forward it to the POS service without rewriting paths. Keep trusted proxy and HTTPS settings consistent with the POS deployment. `/pos`, `/login`, `/register`, `/api`, and other existing POS paths keep their own authentication behavior. Serve the website over HTTPS and honor its no-store cache headers so routing changes take effect when the shop enables or disables the site.

Include **Website and reference content** in POS backups for website drafts, photos and publications. Include **Catalog and shortcuts** for linked products and **Business and staff records** for website order requests. After restoring a website backup, review the site and enable it explicitly. The public `/storefront.json` feed contains the website publication and catalog only.


## External design packages (theme contract 1)

Install a trusted, reviewed directory under a host-controlled location outside the application release, for example `/var/lib/flower-shop-pos/storefront-themes/floral-custom/`. Set `POS_STOREFRONT_THEME_DIR=/var/lib/flower-shop-pos/storefront-themes` and `POS_STOREFRONT_DESIGN=floral-custom`. Restart the service after changing its environment. The shop editor cannot change either setting. For CLI-only deployments, keep the theme directory read-only to the POS service. Always keep it inaccessible to ordinary shop administrators.

Example theme.json:

```json
{
  "id": "floral-custom",
  "name": "Custom Floral",
  "version": "1.0.0",
  "engine_version": "1",
  "templates": {
    "layout": "templates/layout.html",
    "home": "templates/home.html",
    "products": "templates/product.html"
  },
  "styles": ["assets/site.css"],
  "assets": ["assets/banner.webp", "assets/type.woff2"]
}
```

Templates are optional UTF-8 HTML fragments rendered in a sandboxed Jinja environment with autoescaping. The engine supplies the document head, title, canonical links, structured data, preview restrictions and shared cart script. A layout must render the content fragment unchanged. Use a header, main element with id content, and footer. For example:

```html
<header><a href="{{ urls.home }}">{{ shop.name }}</a>
<nav aria-label="Main navigation">{{ navigation_html }}</nav></header>
<main id="content">{{ content }}</main>
<footer>{{ footer_links }}</footer>
```

Home template example:

```html
<section class="hero">
  <h1>{{ shop.headline or shop.name }}</h1>
  <p>{{ shop.intro }}</p>
  <a href="{{ urls.catalog }}">Shop flowers</a>
</section>
{% for product in featured_products %}
  <article><a href="{{ product.url }}">{{ product.title }}</a>
  <p>{{ product.price_label }}</p></article>
{% endfor %}
```

Context keys: shop, section, preview, title, description, urls, navigation, products, featured_products, collections, locations, areas, pages, item, theme, content, navigation_html, footer_links and product_action. Public rows include relative url and photo_url; products also include price_label. The checkout URL is omitted in preview. The core supplies product_action for product pages and renders the checkout body itself; CSS and layout can change its appearance. If a product template omits the purchase component it is appended by the core. Section keys are home, catalog, products, collections, contact, delivery, areas, locations, about, policy and pages. Unspecified sections use the default body. Includes and external template loaders are not supported in contract 1.

Styles are combined into /assets/theme.css; CSS can refer to declared assets via relative theme/banner.webp or theme/type.woff2. HTML can use {{ theme.asset_base }}banner.webp. Only declared CSS, raster images and WOFF2 assets are served. Theme scripts, arbitrary server code, SVG, inline script and remote assets are not supported. Install only trusted host-reviewed templates; HTML and CSS can still change the public page's behavior and appearance. Preview does not execute the core shopping cart script.

Missing or incompatible designs fall back to Garden; a rendering failure falls back per page. Review the draft preview, public catalog, product, checkout and mobile layout before assigning a design to a production shop. To roll back, restore the prior host configuration or theme directory and restart if necessary. Back up external theme files separately from POS content backups. No database or POS source changes are needed when installing a subsequent compatible design.

### Optional seasonal banners

On a participating theme, go to **Settings → Website → Seasonal banners**. Select a season or holiday, upload a JPEG, PNG or WebP, and describe the subject. Choose which part to keep visible on narrow screens. Save the draft, open its banner preview and publish after checking the crop. **Restore original photo** removes that slot’s override. Skipping a holiday preserves its photo. The standard homepage photo and the shop’s fulfillment calendar are separate.

The hosted storefront chooses a banner on every page request using the first online selling location’s local date. The default seasons start March 1, June 1, September 1 and December 1. An active holiday takes precedence. The closest holiday wins an overlap, with manifest order breaking ties. No scheduled job or republishing is required. A static HTML export reflects only the date it was rendered.

Themes can opt in with a `seasonal_banners` object in `theme.json`. Declare `spring`, `summer`, `autumn` and `winter` plus up to 36 holiday keys. Use stable lowercase keys beginning with a letter and containing only letters, digits and hyphens. Each entry supplies a `label`, an `image` from the manifest’s assets, an `alt` description and optional theme-specific `content`. A holiday also needs `on`, either an annual month and day such as `"01-01"` or a map of local dates such as `{"2027":"05-09","2028":"05-14"}`. Include every intended year for a moving holiday. A missing year skips that event. Use `before` and `after` for inclusive windows of up to 60 days on either side.

The sandbox receives `banner.key`, `banner.label`, `banner.content`, `banner.custom`, `banner.photo_url`, `banner.photo_alt` and `banner.focus`. Render the resolved URL with an image tag and use the focus as a CSS class suffix (`center`, `top`, `bottom`, `left`, `right`). Only the authenticated draft homepage accepts a `?banner=key` preview. Overrides use the normal website draft, publication and photo backup process. Keep the original theme ZIP separately for recovery.

### Private designs for approved installations

Keep each private package outside the source repository, release bundle and demo. Install it only on the intended shop's host. To restrict a package, replace the normal engine version with both of these manifest fields.

```json
{
  "engine_version": "1-restricted",
  "allowed_origins": ["https://shop.example.com"]
}
```

For command-line installation or a centrally enrolled shop, set the operator-controlled `POS_STOREFRONT_ORIGIN` for the service and for validation, installation, rollback and desktop management. The hostname must match a listed HTTPS origin exactly, ignoring case, port 443 and a trailing slash. Wildcards, paths, other ports and empty lists fail validation. A missing or unapproved installation origin hides the design and blocks its templates, styles and files even if a database already assigns it. Older POS versions reject the restricted contract. Ordinary version 1 packages continue to work without an origin.

Only a trusted hosting operator should be able to change the package or service environment. To authorize another installation, explicitly add its canonical HTTPS origin to the private manifest, review the branding and reinstall there. Redirect aliases, the request host and the editable website URL never grant access. Remove an assignment and its package when retiring a design, and purge cached assets. As with any published storefront, visitors can see the images and styles served to their browser.

### Reference theme and validation

The source repository includes `themes/reference-botanical/`, a standalone example overlay. Copy that directory into the configured external theme root; do not edit the application source. Before assignment, run from the application checkout with its Python environment:

```sh
python -m src.validate_storefront_theme /var/lib/flower-shop-pos/storefront-themes/reference-botanical
```

The validator checks representative public routes and draft previews for fallback, a single main content region and heading, core purchase and checkout forms, and script inclusion. It is not a replacement for browser accessibility, responsive layout, or real checkout testing. The example is maintained in source for development and is not automatically installed into a customer's external theme directory.

Garden and Atelier are also available as independent packages under `themes/garden/` and `themes/atelier/`. A valid external package takes precedence when its ID matches the host assignment, including the original IDs. Without an external package, the original built-in design is used. A runtime template failure always falls back to the core Garden renderer without reloading external Garden files. Copy theme packages to the external theme root; they are maintained separately from the deployed application.

### Installing and rolling back reviewed themes

On a Linux hosting server, use the application's Python environment as the hosting operator (not the public website service account):

```sh
python -m src.manage_storefront_theme --root /var/lib/flower-shop-pos/storefront-themes install ./themes/reference-botanical
python -m src.manage_storefront_theme --root /var/lib/flower-shop-pos/storefront-themes rollback reference-botanical
```

Installation copies only declared files into a staging directory, validates its representative routes, then replaces the active theme directory while retaining the immediately previous version under .previous. Rollback exchanges the active and previous versions. Use a maintenance window or stop the web service for the directory exchange; concurrent requests may otherwise observe a temporary fallback or mixed assets. The lock serializes operator commands, not storefront requests. Keep independent backups before updating: a process interruption during directory renames can require manual recovery. The operator remains responsible for reviewing trusted theme code, securing ownership and permissions, and setting POS_STOREFRONT_DESIGN; installation never changes that assignment or customer content. The CLI does not download remote packages. A separate theme repository can distribute the same manifest-based directories without core source edits.

### Premium starter designs

The source theme library also includes `timeless-elegance`, `modern-botanical`, `romantic-boutique`, and `country-garden`. These use independent layout, homepage and CSS files, with shared inner page markup. They are initial reusable designs; review the shop's published content, responsive layout and checkout before production assignment.
### Local graphical design manager

Run `python -m src.storefront_design_manager --root /var/lib/flower-shop-pos/storefront-themes` on an authorized Linux host desktop with Tkinter installed (often python3-tk). It lists installed design IDs, versions and manifest status; installs reviewed directories, validates packages, rolls back the previous version, and copies a host design assignment line. Apply that line in the service configuration yourself. Stop the web service during replacement and keep backups. This tool has no HTTP listener, no POS endpoint, and no access through shop administrator credentials. It does not yet provide browser previews, remote fleet management or automatic service configuration.


### Moving an existing storefront

Inventory the old navigation, sitemap, footer, delivery directory and campaign links. Match products by source identifier or SKU and verify each destination before publishing a permanent redirect. Check for hidden parent categories, which also hide their descendants. Keep the old public domain in place until the new pages and ordering flow have been reviewed.

- Website drafts support 1,200 products, 250 delivery areas and 3,000 redirects, subject to an 8 MiB request limit and 512 MiB total website photo storage. Check server request limits and backup capacity for large catalogs.
- Under **Pages & policies**, add galleries to About or custom pages for staff, weddings and events. Upload up to 120 images per gallery and add descriptions and captions. Verify permission to reuse each image. Back up any external portfolio before its hosting ends. Set its HTTPS link under **Shop details** or use a local gallery.
- Virginia Heritage includes an **All collections** menu. Catalog visitors can filter by name, description, SKU, collection, price including size options, and availability. Parent collections include their descendants. The HTML directory lives at `/sitemap/`. Search engines can use `/sitemap.xml`.
- Under **Locations & delivery**, import a UTF-8 tab-separated file headed `kind`, `name`, `region`, `slug`, `old`, in that order. Use `town`, `facility` or `zip` and one old path per row. This creates draft pages at `/delivery/<slug>/` and matching redirects. Repeating identical rows is safe. Add verified local descriptions and choose a collection to feature where appropriate. Directory entries do not configure checkout eligibility or fees.
- Under **Publish → Keep links from a previous website**, import two tab-separated columns named `old` and `new`. Supply local paths. Link the former cart at `/checkout/cart/` to `/checkout/`. Carts from the previous provider cannot carry over. Keep POS paths separate.
- Save the draft and run **Check saved draft and old links**. Resolve missing destinations and review hidden categories, missing photos and local details. The check covers saved mappings. Compare them with the original sitemap to catch omissions. Test both old and new URLs on the intended host, including any paths normalized by the reverse proxy.

### Contact, consultations and order history

Under **Shop details**, enable only the services the shop wants and publish the saved draft. All start off. Preview disables submissions. Test on a separate installation before switching domains.

- Contact messages and event requests go to **Inquiries**. The consultation form lives at `/request-a-consultation/`. Custom pages can link to it. An inquiry does not book a date or create a ticket. Optional notices use the POS email relay and the public shop address. Staff can still read messages if delivery fails.
- **My orders** at `/customer/account/` requires a configured SMTP relay. Test delivery and check mailbox limits. Only addresses with eligible orders receive email. Each eight-digit code expires after ten minutes, five wrong attempts or successful use. Requesting another replaces the old code. Republishing clears outstanding codes.
- Customers can see up to 100 recent summaries for their verified email, including website requests, verified posted production CardPointe website orders and reviewed imports. This does not transfer passwords, profiles, address books or staff access. Check shared addresses carefully.
- Under **Manage older order summaries**, import up to 5,000 rows per file (4 MiB maximum). Use tab-separated columns `reference`, `email`, `ordered`, `summary`. Use unique references and YYYY-MM-DD dates. Omit recipient information, personal notes and payment details. Imports and withdrawals take effect immediately when history is live. Withdraw a mistaken reference before importing its correction. A conflicting duplicate rejects the entire import.
- Include **Business and staff records** when backing up inquiries and imported summaries. Verification codes are temporary and excluded. Reconcile withdrawals after restoring an older backup before allowing public access.
- Verify pickup, delivery, fees, payment options, order receipt and email on the intended installation. Confirm which features depend on the previous provider before ending that contract.

## Preview the Bloom layout in Virginia Heritage

Bloom is optional. Existing drafts and publications use Classic until a new layout is selected and published. Install the matching application and theme files together. If the host uses an external theme directory, update its Virginia Heritage copy to version 1.1.0 as well.

1. Open **Website → Shop details** on a shop assigned Virginia Heritage. Choose **Bloom · full-width flowers** and expand **Edit Bloom layout**.
2. Upload the shop logo under **Website logo**. A transparent image works best on the dark header. The supplied garden photograph has no lettering. Edit the banner headline and button separately, or choose **Uploaded homepage photo** and set the mobile crop. The Classic headline remains available for switching back.
3. Choose up to eight menu destinations and labels. The automatic positions look for Signature Collection, All Occasion Bouquets, Sympathy & Funeral, Plants, Weddings and About. Use spare positions for seasonal categories. Wedding links come from the gallery, wedding pages and consultation setting. About includes contact, delivery and other pages. Check these destinations after renaming or hiding content.
4. Select collection tiles, section headings and section order. Maintain cover images in **Categories**, individual arrangements in **Products**, featured items in **Front page products**, and store addresses and hours in **Locations & delivery**.
5. Choose **Save draft**, then **Preview saved draft**. Check both locations, phone, search, seasonal links and wedding pages on a phone and desktop. A missing banner destination falls back to the catalog. Draft preview keeps checkout closed.

The selected layout uses the shared product, cart, order and payment services. Test ordering on an isolated installation with test records and a configured sandbox before launch. Review delivery rules, taxes, notices and legacy redirects separately. Saving a draft leaves the previous publication in place.

### Footer, maps and page editing

* **Website → Shop details → Edit Bloom layout → Website footer** controls headings, social links, the platform credit, resource names and destinations, signup copy and payment labels. Store details follow the locations. List only payment methods the shop accepts. These labels do not configure a payment gateway. With no methods listed, customers see a link to contact the shop.
* Bloom collects newsletter requests by default. Disable signup in the footer settings if the shop does not maintain a mailing list. Review requests under **Website → Inquiries**, confirm the address and add it to the shop's mailing service. The form records requests and does not subscribe anyone to an external service or send campaigns. Existing inquiry notification settings apply.
* **Website → Locations & delivery** controls each Google map. Choose the store page alone, the store and matching delivery town, or no map. Town matching uses city and state. Adjust zoom or enter a more precise address or coordinates. An explicit directions link takes priority for the directions button. Verify both the pin and route in preview. Loading a map contacts Google with the public location query.
* **Website → Pages & policies** provides visual editing for About, custom pages and policies. The delivery introduction is under **Locations & delivery**. Select text and use the toolbar for headings, emphasis, lists, quotes, alignment and links. Use existing photo and gallery fields for images. Pasting retains supported formatting. Plain text stays available for search, summaries and older themes.
* Save the draft and review the preview before publishing content changes. Installing this version updates the shared layout of existing Bloom publications, including the default footer and signup. Store maps also appear on existing location and matching town pages.

### Public search regression audit

From a source checkout with httpx installed, run
`python tools/audit_storefront.py https://flowers.example.com --alias https://www.flowers.example.com > before.json`.
Use only domains you manage. The tool requests the public sitemap, robots, public HTML and sample HEAD responses at a paced rate. No authentication or automatic redirects. Pass `--expected public-paths.txt` with one canonical public path per line from the approved catalog to catch missing products, and `--before before.json` on the next run for a comparison. A nonzero result requires review. Keep staff, payment, and customer checks in the disposable integration suite.

### Public asset caching

The cache key must include the shop hostname, path and full query string (especially width). Allow up to five minutes for published photographs and one minute for site styles, theme assets and cart JavaScript. Purge affected CDN entries at release, theme changes and urgent photo removal. A browser may retain a previously public photo until its five minutes expire. Use only public images. Keep HTML, API responses, previews, private JSON and checkout/payment routes outside edge caching. Preserve the application headers. Recheck mobile layout and repeat transfers with browser developer tools.

Site CSS, theme CSS and cart script links include a content version in the query string. For Cloudflare, check [Browser Cache TTL](https://developers.cloudflare.com/cache/how-to/edge-browser-cache-ttl/) and any matching cache rules. Select **Respect Existing Headers** for storefront assets and verify the public response headers after deploying. Use [a single redirect](https://developers.cloudflare.com/rules/url-forwarding/examples/redirect-www-to-root/) for the www alias across HTTP and HTTPS. Send it to the fixed primary HTTPS host with the original path and query preserved. Check that a plain HTTP request for a public www product goes directly to its final URL without a stop at HTTPS www. Keep staff routes and private endpoints out of public redirect rules.

### Availability and pictured prices

For arrangements made to order, set POS quantity to **-1** for unlimited stock, use an active product, and select **Available** in the website editor. **Shop details → Hide sold-out items on the website** is optional. Save and publish to enable it. Unavailable designs leave public listings, add-ons and the sitemap. A temporary redirect sends shoppers to the catalog until the item returns. For permanently retired designs, hide the product in the draft, remove it from suggested extras, and map its existing links directly to the closest active replacement. Run the saved draft check before publishing.

In **Products → Sizes and prices**, select **Pictured size** for the option in the main photo. Selecting another size clears the prior choice. Without an explicit choice, the storefront recognizes a single “As shown” label including longer forms such as “Deluxe (As shown)”. The catalog shows the starting price and a higher pictured price together. This keeps the checkout order and prices unchanged.

### Catalog discovery and search previews

Open **Settings → Website → Publish → Check saved draft and old links**. Save edits first. The initial list highlights changes, removed links, repeated delivery instructions, missing product photos and wording suggestions. Use **Find a page** to search reviewed names, links and text, or select **Include unchanged pages**. Compare the published and saved previews, then choose **Edit this page** or **Preview saved page**. A similarity warning never combines products or deletes pages.

The saved preview labels the title and description independently as **Automatic** or **Custom**. In **Google and sharing preview**, leave either field empty for automatic updates. Enter your own wording to keep that field fixed. Clear it and publish the saved draft to restore automatic updates. Existing custom wording and page links stay in place on upgrade. Automatic wording is calculated when the page is rendered, so upgrading the software can improve already published pages without publishing unrelated drafts.

Automatic titles use the shop name and public locations when space permits. A branch uses its own location. Shops with more than two distinct places keep a shop-wide title. Seasonal homepage artwork and announcements can change without replacing this title. Repeated category names can include the parent category. Product descriptions use public prices, pictured sizes and availability. A manual description containing a price needs manual updates. Check that towns, ZIP codes and facilities have the correct type. The POS does not infer fees, delivery deadlines or service areas.

**Publish saved draft** summarizes the check. Cancel to review details, or proceed with optional suggestions outstanding. Existing validation still applies to invalid public addresses, old links and incomplete orders. If another editor has saved changes, reload before publishing.

Catalog and collection pages show up to 48 products each. Shoppers submit **Search flowers** to search the full published catalog. Numbered links work without JavaScript. Page one uses the plain URL. Later pages have their own canonical address. Search results and filters are excluded from indexing. The audit counts XML pages and distinct product photographs separately, checks their primary-domain addresses, and follows numbered listing links.

The sitemap includes published product and gallery photos. Detail pages get a last modification date only when the platform can verify it against a prior publication or a new page. A legacy page can lack a date until its next substantive edit. Live stock mismatches and dynamic directories omit uncertain dates. Restoring a shop without its derived metadata leaves dates unknown and rebuilds image dimensions at migration or publish.

Use the audit before and after deploying to a pilot. It checks the rendered HTML title and description against both Open Graph and Twitter metadata. Keep the hours panel and a seasonal notice visible during the check. Confirm the installed revision, canonical domain and aliases, then check a real product and branch in Google’s Rich Results Test. Inspect the sitemap and representative URLs in Search Console and Bing Webmaster Tools. Recheck discovery at 7 days, compare clicks and aggregate checkout results at 28 days, and review seasonality at 90 days. If a private URL, wrong price, missing product or redirect loop appears, revert the release, clear affected public caches and repeat the audit.

### Optional IndexNow notifications

By default no URLs are sent. Check **Settings → Website → Publish** for the configuration status. After the shop approves public discovery, the host operator can enable [IndexNow](https://www.indexnow.org/documentation) for that installation. Keep the XML sitemap in both search consoles. IndexNow receipt does not guarantee crawling, indexing or a particular ranking.

1. Confirm the canonical HTTPS address matches the published site and `POS_STOREFRONT_ORIGIN`. Verify the storefront and ordering workflow before promotion. Keep staging, development, demo and restored test copies opted out.
2. Set `POS_STOREFRONT_INDEXNOW_KEY` in that shop's service environment to a unique randomly generated verification value. Use 8–128 ASCII letters, digits or hyphens. A random 32-character hex string works. This value is served publicly at `/<key>.txt`. Never reuse a password or an API credential. Preserve the setting in the shop's protected deployment configuration across upgrades.
3. Restart the intended service. Verify that the exact key URL on the canonical host returns only its value as plain text. Check that the CDN allows this file. There is no submission on restart. Publish a reviewed change and check the service log for the response status and count.
4. The first activation sends public sitemap pages. Later live publications compare the two saved snapshots and send added, changed and removed public paths in a background request. Drafts, private routes, aliases, query strings, redirects and customer information stay out. Switching off the entire site, changing a schedule or holding inventory does not submit URLs. Re-enabling a site announces its public pages again.
5. HTTP 200 or 202 acknowledges receipt. On timeout or error the publication remains in effect. There is no persistent retry queue. Check verification, the canonical host, the sitemap and outbound HTTPS to `api.indexnow.org` before requesting a recrawl in the search console. Remove the setting and restart to disable submissions and the key file.

## Local shopping and delivery

Under **Settings → Website → Locations & delivery**, upload a main photo, describe it, and add gallery photos for each shop. Select its matching delivery town. A town needs a saved slug first. Use the public Business Profile URL only for a verified location. Enter regular weekly hours using one interval per line such as `Mo 09:00-17:00`, starting each line with Mo, Tu, We, Th, Fr, Sa or Su. Keep this aligned with the visible hours. Leave it blank when customers need to call. Never guess a cutoff, fee, schedule or location.

Use the delivery town editor for actual coverage, a relevant collection and local questions. Put one question and answer per line separated by a vertical bar. Add a guide under **Pages & policies**. Related links use one label and public path per line, for example `Ordering guide | /pages/ordering/`. The publication check rejects links to private or missing routes.

Under **Shop details → Local shopping and delivery**, add a shopping headline to enable the shop cards. A shop-specific JSON profile can also be loaded here. Import checks the exact website address, matching location slug, street and postal code. It uploads images through the normal photo handler and updates the unsaved editor copy. It can enable first-party campaign labels, but cannot enable invitations, change prices or set checkout stores. Review the changes, save the draft, preview it and check the old links before publishing. Loading a profile twice keeps each guide and gallery photo once. Keep shop files outside the shared software distribution.

## Marketing

On the **Marketing** tab, copy the link for each audience. Local search ads should reach nearby shoppers. Separate ads for out-of-town senders should include the receiving town and state. Business Profile links point to the mapped location. Partner links point to the town. Verify destinations on the published website before use. Creating links never starts an ad or connects an external account.

When enabled, the storefront holds recognized source labels for 30 minutes in session storage. A later recognized campaign replaces the earlier one. Only recognized sources and campaign names are recorded with production web quotes. This feature does not install advertising pixels. The admin report covers the last 30 days by quote date. It counts accepted production card orders, reports completed sales after refunds including tax and fees, and excludes cancellations, reversals and sandbox purchases. Untagged orders appear under Unattributed. Source labels are browser-supplied estimates and never affect payment calculations. Check ad costs separately before drawing profitability conclusions.

Paste the first five columns of a Search Console queries export from a spreadsheet to filter by delivery town. The data stays in the editor. This view does not access live Google rankings, advertising budgets or Analytics.

## Review invitations

Install the pinned dependencies, including Segno for local QR generation. Invitations and review QR codes start off. Match the selling location to the Google Business Profile review link. Use the direct g.page review URL or the search.google.com local review link with a place ID. Configure the verified HTTPS origin and shop mail relay before enabling email. For optional US SMS configure POS_REVIEW_TWILIO_SID, POS_REVIEW_TWILIO_TOKEN and POS_REVIEW_TWILIO_FROM in the hosting environment, using a dedicated sender with provider-side STOP handling. Keep credentials out of profiles and backups. Verify the sender and your consent process before enabling messaging. Provider charges may apply.

Save and publish the chosen channels. Only record a buyer’s explicit choice in Take Order or let the buyer choose at web checkout. The order recipient is never used. The worker checks once a minute and starts the configured 1–168 hour delay when it observes Taken/Delivered. Reopening an order resets the delay. A review invitation is limited to one per contact within 30 days. The worker skips canceled, reversed, refunded and identified sympathy or funeral orders. Keep occasion and product details accurate. Disabling invitations stops pending requests when processed. A buyer can use the preference link to stop future requests. Review QR codes are separate from automatic messages.

Submitted means the provider accepted the request. Check provider logs for claimed or unconfirmed requests. There is no automatic resend. A records restore holds outstanding invitations and preserves existing opt-outs. Test in an isolated shop with simulated providers before changing a live shop.
