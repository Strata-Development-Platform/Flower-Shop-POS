# Strata Stripe onboarding service

The standard distribution includes the service code. Run a single instance per environment on a trusted Strata host, isolated from all shop processes. It issues onboarding links and records one verified Stripe merchant per registered shop. Optional sandbox Checkout Sessions use direct charges on the connected test merchant. Live checkout is disabled. The shop receives a unique registration token, its own account ID, readiness flags and transient Stripe links. The platform key and OAuth tokens never go to the shop.

## Platform setup

1. Use the standard clean installer on the platform host. It installs the pinned Stripe SDK and creates `run-stripe-connect` beside `run-pos`. Only start `run-stripe-connect` on this host. The POS launcher never starts the platform service. The ZIP contains no registrations, keys or registry.
2. Configure a dedicated HTTPS hostname and a single trusted reverse proxy. Forward the canonical Host and HTTPS scheme. Restrict the backend to loopback. Disable access logs and request or response recording at the proxy, application and tracing layers for authorization callbacks, secrets and single-use links. Set a small POST body limit at the proxy. Disable caching. Exclude the service from search indexing and analytics.
3. Start in a Stripe sandbox with Connect enabled. Register the exact service URL ending in `/oauth/callback` in Stripe's Connect OAuth settings. Enable OAuth for eligible existing businesses. Use the corresponding client ID and restricted key from the same environment. Grant only account and balance reads, merchant creation, account link creation, connected account reads and Connect OAuth write access. Keep transfer permissions disabled. For onboarding alone omit payment permissions. For sandbox qualification add only the Checkout Session and related test permissions needed for direct charges. Review [existing account limitations](https://docs.stripe.com/connect/oauth-changes-for-standard-platforms), [OAuth](https://docs.stripe.com/connect/oauth-standard-accounts), [merchant configuration](https://docs.stripe.com/connect/saas/tasks/create) and [account links](https://docs.stripe.com/api/v2/core/account-links/create).
4. Mount the operator configuration from the secrets vault as a private JSON file readable only by the service (0600). Set `STRATA_CONNECT_CONFIG` to its absolute path. Set `STRATA_CONNECT_DATA` to an absolute private directory (0700) on persistent local storage. Use a single service instance with its own SQLite registry. Protect and back up the registry together with the shop mapping. Never reset the registry to retry an operation.

The configuration shape below uses placeholders. Keep all deployed values outside source control.

```json
{
  "mode": "test",
  "service": "https://connect.stratadevplatform.com",
  "platform": "<sandbox platform account ID>",
  "client_id": "<sandbox Connect client ID>",
  "key": "<restricted sandbox key from vault>",
  "managed_origins": ["https://florist.example.test"],
  "shops": {}
}
```

## Standard install and upgrade

1. Run the service on `https://connect.stratadevplatform.com` for this sandbox release. Configure its DNS, TLS proxy, service supervisor and Stripe callback `https://connect.stratadevplatform.com/oauth/callback` once. Confirm the service is using the Strata Development Platform sandbox. A POS upgrade alone cannot start the central service.
2. Feed eligible shops from the trusted provisioning system using `managed_origins_file` in the private service configuration. Set it to an absolute path on the service host containing a JSON array of exact approved HTTPS origins, for example `["https://florist.example.test"]`. Publish by atomic replacement in a protected directory. Use a regular file owned by root or the service user, writable only by its owner. Verify control of each domain, restrict sandbox access to approved test operators, and remove retired origins before reassignment. Changes apply on the next request without a restart. Static `managed_origins` and manual `shops` also remain valid independently. Keep an origin in one source only. No public enrollment by suffix or wildcard is allowed.
3. A standard POS needs no Stripe-specific host file. The owner opens **Shop Settings → Payment processing → Stripe** and chooses **Connect with Stripe** or **Create new Stripe account**. Discovery sends the canonical HTTPS origin and mode to the bundled service address. Only an approved response permits the POS to pin that address, mode and origin in `stripe-installation` beside the session key. The HTTPS origin must match `POS_STRIPE_CONNECT_ORIGIN` or `POS_STOREFRONT_ORIGIN` when configured. A separate self-hosted POS without either setting uses the owner's current HTTPS address after approval.
4. Forward HTTPS and the correct Host, reject unexpected hosts and allow the service to fetch `/api/stripe/installation` directly without redirects or caching. The service checks the public digest against the shop's credential and pins it in `connections.sqlite`. Discovery sends no secret. A digest alone cannot authenticate. Keep local network restrictions intact and use manual registration for private installations when necessary.
5. Preserve the shop's original `session.key`, `stripe-installation` if present, existing private registrations and supervisor settings. Preserve the central registry, private configuration and inventory across service upgrades. Verify the same account ID and environment after restart. Never reset a binding or reassign it to another florist.

### Overrides and rollback

An existing `stripe-onboarding` registration takes precedence. Shared host defaults in `/etc/flower-shop-pos/stripe-connect.json` or `POS_STRIPE_CONNECT_SERVICE` with `POS_STRIPE_CONNECT_MODE` remain supported. Set the service override to an explicitly empty value to disable automatic enrollment. A saved discovery binding must agree with overrides. Never switch an existing binding from test to live. Sample, demo, standalone sandbox and local UAT deployments do not automatically enroll. Keep Stripe sandbox and production hosts separate.

### Sandbox qualification

Add `sandbox_webhook_secret` from the vault only to the test service and register a connected-account event destination for `https://connect.stratadevplatform.com/v1/stripe-events`. Subscribe to `checkout.session.completed`, `checkout.session.expired`, `checkout.session.async_payment_succeeded` and `checkout.session.async_payment_failed`. Preserve the unmodified body and Stripe signature. Configure the proxy for up to 256 KiB on this endpoint and 2 KiB on onboarding. Test checkout requires the sandbox key, correct merchant permissions, this signing secret, and verified card, business and payout readiness. The service refuses to enable it in live mode.

The registry reserves one pending checkout per shop before contacting Stripe. The service checks merchant, environment, reference, session, currency and amount on signed events and retrieval. Use **Refresh status** or **Resume test checkout** for the existing session. For unresolved creation, preserve the reference and reconcile against the connected sandbox merchant using its `pos_attempt` metadata. Do not clear reservations. An open payment blocks disconnect. Disconnection requests OAuth revocation, clears sandbox channel choices and preserves the original merchant for reconnection. If revocation cannot be verified, access stays paused until reviewed and reauthorized.

## Manual registration

Verify ownership of the exact shop origin. Use a permanent unique shop ID. Verify that the target shop and environment do not already have a binding. Use a private output path outside the checkout.

```sh
python -m connect_service.register --shop sample-florist --mode test \
  --origin https://florist.example.test --service https://connect.example.test \
  --output /private/staging/sample-florist
```

Merge the generated `registry-entry.json` object into the operator's `shops` mapping. It contains the authorized origin and token digest. Install only `stripe-onboarding` next to that shop's `POS_SECRET` file with mode 0600 for the POS service user. Its bearer token authenticates only that shop. Do not send the token by email or chat. Remove private staging copies once installed.

Restart the central service after configuration updates. The installed launcher runs the following command from the release source directory.

```sh
python -m uvicorn connect_service.service:create_app --factory --host 127.0.0.1 \
  --port 8421 --proxy-headers --forwarded-allow-ips 127.0.0.1 --no-access-log
```

Always use separate service origins, registries, client IDs, restricted keys and registrations for test and live environments. The operator must explicitly set both `mode` to `live` and `STRATA_CONNECT_ALLOW_LIVE=1` to enable live onboarding. Keep live access disabled until sandbox qualification and approval. Live onboarding would create or authorize real merchants and still would not enable POS charges.

## Verification and recovery

Run `python -m unittest connect_service.test_onboarding` in the development checkout with both POS and service dependencies plus httpx. The automated tests intercept the Stripe SDK's HTTP transport. Qualify both existing and new business flows in the actual sandbox before rollout. Test cancellation, expired links, revocation, mismatched accounts and a second shop. Confirm the correct merchant in the Dashboard, check for duplicate accounts, and verify that no sales or payments were posted. The current UI checks status on demand. Onboarding status is checked on demand. Checkout events use the signed sandbox endpoint above.

OAuth state expires after 15 minutes. The callback consumes it once. A three-minute receipt requires the original authenticated POS session. The return page removes the receipt from the address bar before posting it. Denial or expiry cannot replace an existing binding. After a lost OAuth response, verify in Stripe and reauthorize the same account. Stripe may still show a granted authorization even if the browser closed before finishing the POS binding. Review any unused grants in Stripe.

For a new merchant, a reservation is committed before the external call. If creation is uncertain, stop and preserve the registry. Look up the shop's `creation` reference in the protected registry and search Stripe for the matching `pos_setup` metadata. Verify the platform, mode, origin and merchant against provider evidence. Escalate to the platform operator for reviewed recovery. Never delete a reservation to bypass an unresolved outcome. If only the onboarding link expired, use **Continue setup** for the same account.

To suspend onboarding, stop the central service and preserve all registrations and its registry. For a compromised manual credential replace its digest and private registration together. For automatic enrollment remove the origin from approval, preserve evidence and investigate before a reviewed recovery. Service removal does not revoke Stripe access. Use Stripe's own controls for revocation.
