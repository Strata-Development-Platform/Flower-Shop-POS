# Stripe integration: test-mode foundation

Stripe checkout and live processing are not implemented or enabled. Do not use this foundation to collect payments.

Administrators can save a Stripe test publishable key and a test secret or restricted key in Settings → Payment Processing → Stripe. Live keys are rejected. The test secret is kept in a deployment-local file with mode 0600 and is not returned to the browser or included in POS records backups. Protect and back it up separately. The connection check queries the Stripe test balance and makes no payment; a restricted key must have the necessary permission. The check verifies the secret key, not whether the publishable key belongs to the same account.

The test-mode PaymentIntent adapter and durable test-attempt reservation are exposed through administrator-only, same-origin HTTPS endpoints when `POS_STRIPE_UAT_SUBMIT=1`; there is no payment UI yet. They reserve before creation, block duplicate creation, verify the Stripe account and retrieved intent before marking approval, and leave uncertain outcomes for review. Stripe test-secret changes are blocked after Stripe attempts exist, preserving the credential for reconciliation. The client secret is returned only transiently to an authenticated test caller and is not stored in the attempt record. These endpoints do not confirm or post a payment. Future work must integrate hosted card entry and physical terminals, bind verified attempts to native order and account ledgers, and complete refunds, recovery, webhooks, testing and merchant qualification. Never retain a PaymentIntent client secret in logs, order data, or backups.

References: https://docs.stripe.com/api/payment_intents/create and https://docs.stripe.com/api/idempotent_requests
