# Stripe integration: test-mode foundation

Stripe checkout and live processing are not implemented or enabled. Do not use this foundation to collect payments.

Administrators can save a Stripe test publishable key and a test secret or restricted key in Settings → Payment Processing → Stripe. Live keys are rejected. The test secret is kept in a deployment-local file with mode 0600 and is not returned to the browser or included in POS records backups. Protect and back it up separately. The connection check queries the Stripe test balance and makes no payment; a restricted key must have the necessary permission. The check verifies the secret key, not whether the publishable key belongs to the same account.

The internal test-mode PaymentIntent adapter is not wired to any route or user interface. It does not confirm or post a payment. Future work must reserve durable checkout references before creating intents, handle uncertain responses without unsafe replay, integrate hosted card entry and physical terminals, verify the account and PaymentIntent before posting, and complete refunds, recovery, webhooks, testing and merchant qualification. Never retain a PaymentIntent client secret in logs, order data, or backups.

References: https://docs.stripe.com/api/payment_intents/create and https://docs.stripe.com/api/idempotent_requests
