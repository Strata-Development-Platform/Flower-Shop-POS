# Stripe onboarding and payment testing

The current integration scope is website and POS credit-card checkout using secure online card entry. The reader work below is deferred and is not required for this release.

Stripe checkout and live processing are not implemented or enabled. Do not use this foundation to collect payments.

## Managed Stripe onboarding

A registered shop administrator uses **Shop Settings → Payment Processing → Stripe** on the exact registered HTTPS origin. The Stripe panel shows which environment is selected. Strata handles credentials. The shop signs in to Stripe in a separate tab.

- **Connect existing Stripe account** opens Stripe authorization. Confirm the correct florist business. Stripe can restrict accounts controlled by another platform. If authorization fails, resolve eligibility with Stripe before considering a new account.
- **Create new Stripe account** requests one new US merchant with full Stripe Dashboard access. Use this only for a new business that needs an account. Finish verification on Stripe. **Continue setup** retrieves a new single-use link for that merchant.
- **Check status** reads business submission, card access and payout access separately. Return to the original POS session after authorization. If Stripe requests more information or a review, follow the instructions in **Open Stripe Dashboard**. Verify the account ID when switching between Dashboard accounts.

A connected account does not enable checkout or change payment routing. Processing, automated refunds and webhook reconciliation for these accounts are separate work. The intended funds flow is direct charges to the florist, with Strata software billing separate. Keep the current payment method in place until processing is qualified.

### Operator checklist

The standard clean installer and versioned upgrade include the Stripe SDK, the POS client, the return page and the central service launcher. Follow [standard install and upgrade](../connect_service/README.md#standard-install-and-upgrade) for the one-time platform setup, host defaults and approved origins. Keep platform secrets on the central service. Automatic enrollment uses the shop's existing session key. Preserve it through each cutover along with any existing `stripe-onboarding` file (0600), supervisor settings and test credentials. Never transfer these between shops.

If **Stripe Connect setup** asks for administrator help, verify the shop origin and shared service address. **Advanced sandbox settings** is for isolated standalone tests. Avoid entering platform credentials. Check pending test attempts before any transition. If verification fails, confirm HTTPS routing, the approved origin and original installation identity.

If a new account request times out, check status before proceeding. A reserved request requires reconciliation in the platform Dashboard using the original setup reference. Do not start over, clear the registry or switch accounts. For an expired existing-account authorization, use the same shop and restart authorization. An unverified account retains its original identity. Check platform connectivity and permissions before reconnecting that same Stripe account.

## Local Connect sandbox

Use one fictional US florist per fresh, operator-controlled installation on HTTPS localhost. This mode is for development only. Keep platform credentials out of hosted customer shops, distributed builds and self-hosted deployments. Never enter a platform key in the standalone settings form.

1. Select the intended Stripe sandbox and confirm Connect is enabled. Use its platform account ID, matching test publishable key and a restricted sandbox key. The key needs platform account and balance reads, merchant creation and account links, and connected-account access to read account and balance and create, read and cancel PaymentIntents. Reader discovery needs separate access. Only grant the operations under test.
2. Use an empty local shop database and a private directory outside the checkout with permissions 0700. Set `POS_SECRET` to the absolute session key **file path** inside it. Set `POS_STRIPE_UAT_SUBMIT=1` only for this local shop. Run the following in a private terminal from the directory containing the app package, substituting the actual localhost origin and sandbox platform ID.

   ```sh
   python -m app.stripe_connect --origin https://localhost:8443 --platform acct_SANDBOX_ID
   ```

   For an existing **already connected** test florist with full Dashboard access, append `--florist acct_TEST_FLORIST_ID`. Confirm this merchant belongs to the local test shop. The operator enters the two keys at hidden prompts. Never put them in arguments, chat, logs or Git. The command checks the platform secret and account ID and refuses an existing configuration. It cannot verify the publishable key pairing. Keep the private `stripe-test-config` file (0600) alongside the session key. Preserve it separately from POS records and never copy it between shops.
3. Start the local POS with that same environment. Sign in as an administrator with selling permission. Under Shop Settings → Payment Processing → Stripe, choose **Set up test florist** once for a new sandbox merchant. **Continue setup** requests a new link for the same account. Complete Stripe-hosted onboarding with test information only. Never share or store the single-use URL. After returning, choose **Check status**. The return page itself does not verify completion. Confirm the account ID, card access and payout readiness separately. Use the full Stripe Dashboard for account management and select the matching sandbox merchant.
4. Test a synthetic order using the POS sandbox button. Check the original payment in the POS and on the florist account in Stripe. Verify one direct test payment, the expected amount, no platform fee, no Strata payment and no POS sale or ledger posting. Exercise declines, cancellation and interrupted requests. Never repeat an uncertain payment. Disable the sandbox flag after testing.

If creation is interrupted, the private file retains the setup reference. Check Stripe for the original `pos_setup` metadata and reconcile the account ID before resuming. Keep the file and reference. Do not clear them or create a replacement. If an account exists but the link failed, resume the same account. Stop if the platform, merchant or environment differs from what you expected.

This sandbox uses Accounts v2, full Dashboard access and direct card payments. Software billing is separate. Production onboarding, linking an independent existing Stripe business, webhook recovery, refunds, and live posting are outside this test path. See [account creation](https://docs.stripe.com/connect/saas/tasks/create), [hosted onboarding](https://docs.stripe.com/connect/saas/tasks/onboard) and [connected account authentication](https://docs.stripe.com/connect/authentication).

## Standalone sandbox

Administrators can save a Stripe test publishable key and a test secret or restricted key in Settings → Payment Processing → Stripe. Live keys are rejected. The test secret is kept in a deployment-local file with mode 0600 and is not returned to the browser or included in POS records backups. Protect and back it up separately. The connection check queries the Stripe test balance and makes no payment; a restricted key must have the necessary permission. The check verifies the secret key, not whether the publishable key belongs to the same account.

On an isolated HTTPS test installation, setting `POS_STRIPE_UAT_SUBMIT=1` enables the administrator-only Stripe sandbox tool. In Payment Processing → Stripe, save the test keys and open the sandbox page. Supply a synthetic checkout as JSON; the tool validates it, opens a Stripe-hosted card field, and submits only a Stripe test card. It never creates a POS order or ledger entry. No test funds are sent unless the administrator confirms in the Stripe card field. The page uses a narrowly scoped content security policy for Stripe.js; verify that policy and the full flow in a real browser against Stripe test mode before use.

The test-mode PaymentIntent adapter reserves before creation, blocks duplicate creation, verifies the Stripe account and retrieved intent before marking approval, and leaves uncertain outcomes for review. Stripe test-secret changes are blocked after Stripe attempts exist, preserving the credential for reconciliation. The client secret is returned only transiently to an authenticated test caller and is not stored in the attempt record or browser storage. The browser keeps only a checkout reference, attempt ID and submitted flag until the attempt is verified. If the creation response is lost, use the reference in Stripe settings to find the original attempt; never start a second test to resolve an unknown outcome. Full browser and provider testing is still required.

For an unresolved test with a known intent, the administrator may explicitly cancel it. The POS reserves one cancellation, never automatically resends an uncertain request, and clears the browser reference only after Stripe confirms that the matching test intent is canceled with no funds received. If the original intent cannot be identified, or the result remains uncertain, retain the reference and investigate before another test. The tool is limited to one browser profile and cannot prevent a separate attempt from another profile or device. Stripe production checkout and physical terminals, native order and account ledger posting, refunds, durable recovery, webhooks, and merchant qualification remain unfinished. Never retain a PaymentIntent client secret in logs, order data, or backups.

References: https://docs.stripe.com/api/payment_intents/create and https://docs.stripe.com/api/idempotent_requests

### Website checkout foundation

The test-only website adapter reserves a Stripe-hosted card checkout against the existing server-priced storefront quote and verifies the account, quote secret, amount, currency, attempt reference and Stripe session status before recording a test approval. The hosted URL is returned transiently and is not persisted. An uncertain creation is never automatically sent a second time. This adapter has no public route and does not create an order or ledger entry; website UI, recovery for a lost creation response, posting, webhooks, production credentials and live qualification remain unfinished. The storefront's existing quote rules currently support pickup orders and require the shop to handle card-fee configurations separately.

The POS order screen offers administrators a Stripe test button when HTTPS, test credentials and `POS_STRIPE_UAT_SUBMIT=1` are enabled. It opens the isolated sandbox with the in-memory order; use synthetic details and a test card. The sandbox validates the order again, ties the attempt to the authenticated staff member and server preflight, and never saves an order or ledger entry. Native order and account-payment posting, live POS card entry, and sandbox qualification remain unfinished.

### Test reader assignments

On an isolated HTTPS installation, `POS_STRIPE_UAT_TERMINAL=1` enables administrators to discover test-mode Terminal readers and assign them to active POS registers in Stripe settings. Discovery and saving verify the current Stripe test account; the key must have permission to read Terminal readers. The supported server-driven reader types are WisePOS E, Stripe S700 and S710, including their simulated equivalents. Discovery currently returns only the first 100 readers and indicates when more exist. A reader can be assigned to only one register. The account-bound assignments are saved in a private deployment-local file, outside POS records backups; protect and back up this file separately. Recheck assignments after changing test accounts.

Reader assignment is configuration only: it does not initiate reader actions, collect a payment, or enable live processing. Card-present checkout and physical reader qualification remain to be implemented and tested.

The test gateway also contains unconnected primitives for creating a card-present PaymentIntent and handing it to a test reader. A reader response reports the action state only; payment approval must be based on independently verified PaymentIntent evidence. An internal service reserves terminal intent creation and reader handoff once, binds the attempt to its register, and keeps a reader occupied after a timeout until the matching test intent is independently verified as succeeded or canceled. An unknown intent ID can only be attached after a trusted caller supplies the ID and Stripe verifies the matching test account, attempt, amount and pending card-present state; creation is never automatically resent. These records are included in POS records backups; existing terminal evidence blocks records restoration, and restored in-flight actions are marked uncertain. The service has no HTTP route and callers must hold the Stripe settings lock during each operation. A sandbox UI and checkout integration still need implementation. These components do not implement a usable card-present payment flow.

The internal test cancellation workflow reserves reader and intent cancellation separately. It sends a reader cancellation only after observing the matching active action and requires exclusive control of that test reader by the POS: Stripe cancels the reader's current action, so another application must not concurrently control it. It then checks the reader and separately verifies that the matching PaymentIntent is canceled with zero received. A timeout is never automatically resent. If the payment succeeds during cancellation, it remains an approval and requires normal reconciliation. Cancellation has no user-facing endpoint yet; a real sandbox and hardware qualification is required.
