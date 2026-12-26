# Strata Stripe onboarding service

Run this service centrally, separately from every POS process and outside customer installations. It issues onboarding links and records one verified Stripe merchant per registered shop. It has no checkout or money movement API. The shop receives a unique registration token, its own account ID, readiness flags and transient Stripe links. The platform key and OAuth tokens never go to the shop.

## Platform setup

1. From a reviewed source checkout on a trusted operator host, use Python 3.12 or later and install `python -m pip install -r connect_service/requirements.txt` in a dedicated virtual environment. The service source and secrets are excluded from the POS release ZIP.
2. Configure a dedicated HTTPS hostname and a single trusted reverse proxy. Forward the canonical Host and HTTPS scheme. Restrict the backend to loopback. Disable access logs and request or response recording at the proxy, application and tracing layers for authorization callbacks, secrets and single-use links. Set a small POST body limit at the proxy. Disable caching. Exclude the service from search indexing and analytics.
3. Start in a Stripe sandbox with Connect enabled. Register the exact service URL ending in `/oauth/callback` in Stripe's Connect OAuth settings. Enable OAuth for eligible existing businesses. Use the corresponding client ID and restricted key from the same environment. Grant only account and balance reads, merchant creation, account link creation, connected account reads and Connect OAuth write access. Do not grant payment or transfer permissions. Review [existing account limitations](https://docs.stripe.com/connect/oauth-changes-for-standard-platforms), [OAuth](https://docs.stripe.com/connect/oauth-standard-accounts), [merchant configuration](https://docs.stripe.com/connect/saas/tasks/create) and [account links](https://docs.stripe.com/api/v2/core/account-links/create).
4. Mount the operator configuration from the secrets vault as a private JSON file readable only by the service (0600). Set `STRATA_CONNECT_CONFIG` to its absolute path. Set `STRATA_CONNECT_DATA` to an absolute private directory (0700) on persistent local storage. Use a single service instance with its own SQLite registry. Protect and back up the registry together with the shop mapping. Never reset the registry to retry an operation.

The configuration shape below uses placeholders. Keep all deployed values outside source control.

```json
{
  "mode": "test",
  "service": "https://connect.example.test",
  "platform": "<sandbox platform account ID>",
  "client_id": "<sandbox Connect client ID>",
  "key": "<restricted sandbox key from vault>",
  "shops": {}
}
```

## Register a shop

Verify ownership of the exact shop origin. Use a permanent unique shop ID. Verify that the target shop and environment do not already have a binding. Use a private output path outside the checkout.

```sh
python -m connect_service.register --shop sample-florist --mode test \
  --origin https://florist.example.test --service https://connect.example.test \
  --output /private/staging/sample-florist
```

Merge the generated `registry-entry.json` object into the operator's `shops` mapping. It contains the authorized origin and token digest. Install only `stripe-onboarding` next to that shop's `POS_SECRET` file with mode 0600 for the POS service user. Its bearer token authenticates only that shop. Do not send the token by email or chat. Remove private staging copies once installed.

Restart the central service after configuration updates. For a loopback reverse proxy the launch command is

```sh
python -m uvicorn connect_service.service:create_app --factory --host 127.0.0.1 \
  --port 8421 --proxy-headers --forwarded-allow-ips 127.0.0.1 --no-access-log
```

Always use separate service origins, registries, client IDs, restricted keys and registrations for test and live environments. The operator must explicitly set both `mode` to `live` and `STRATA_CONNECT_ALLOW_LIVE=1` to enable live onboarding. Keep live access disabled until sandbox qualification and approval. Live onboarding would create or authorize real merchants and still would not enable POS charges.

## Verification and recovery

Run `python -m unittest connect_service.test_onboarding` in the development checkout with both POS and service dependencies plus httpx. The automated tests intercept the Stripe SDK's HTTP transport. Qualify both existing and new business flows in the actual sandbox before rollout. Test cancellation, expired links, revocation, mismatched accounts and a second shop. Confirm the correct merchant in the Dashboard, check for duplicate accounts, and verify that no sales or payments were posted. The current UI checks status on demand. There is no webhook listener or background synchronization.

OAuth state expires after 15 minutes. The callback consumes it once. A three-minute receipt requires the original authenticated POS session. The return page removes the receipt from the address bar before posting it. Denial or expiry cannot replace an existing binding. After a lost OAuth response, verify in Stripe and reauthorize the same account. Stripe may still show a granted authorization even if the browser closed before finishing the POS binding. Review any unused grants in Stripe.

For a new merchant, a reservation is committed before the external call. If creation is uncertain, stop and preserve the registry. Look up the shop's `creation` reference in the protected registry and search Stripe for the matching `pos_setup` metadata. Verify the platform, mode, origin and merchant against provider evidence. Escalate to the platform operator for reviewed recovery. Never delete a reservation to bypass an unresolved outcome. If only the onboarding link expired, use **Continue setup** for the same account.

To suspend onboarding, stop the central service and preserve all registrations and its registry. Revoke compromised shop tokens by replacing their digest and corresponding private registration without changing shop identity. Service removal does not revoke Stripe access. Use Stripe's own controls for revocation.
