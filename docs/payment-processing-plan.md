# Customer payment processing plan

Draft for Flower Shop POS and the Garden Gate Florist pilot. Prepared November 16, 2026.

## Current workflow and goals

The POS records cash, check, custom tenders, external card payments, and house-account receivables. Staff take or refund external card payments through their processor and record the result in the POS. The proposed integration would send the order amount to the reader or a hosted checkout and post a payment after the processor confirms it.

- Support chip insertion and contactless cards and wallets at a register. Evaluate phone-based Tap to Pay separately for deliveries and pop-ups.
- Support order-specific payment links for phone orders, then extend the same flow to event deposits and house-account invoices.
- Let each shop connect its own merchant account where supported, receive its own deposits, and choose whether to use integrated or external payments.

## U.S. options

Public prices are planning benchmarks. Confirm the merchant's actual rates, eligibility, contract terms, and hardware requirements before buying or enabling anything.

| Provider | Integration fit | Planning prices |
| --- | --- | --- |
| Stripe Terminal and Checkout | Use the server-driven API with an S700 or S710 countertop reader for chip and contactless payments. Hosted Checkout covers remote payments. Compatible phones use a separate mobile integration. | Domestic in-person cards 2.7% + 5¢. S700 or S710 $299. Standard domestic online cards 2.9% + 30¢. Phone Tap to Pay adds 10¢ per authorization. [Terminal pricing](https://stripe.com/terminal) · [Online pricing](https://stripe.com/pricing) · [Server-driven integration](https://docs.stripe.com/terminal/payments/setup-integration?terminal-sdk-platform=server-driven) |
| Square | The Terminal API connects a custom POS to Square Terminal for chip and contactless payments. Square Checkout supports hosted payment links. | Square Free in-person payments 2.6% + 15¢. Square Terminal $299. [Pricing](https://squareup.com/us/en/pricing) · [Terminal hardware](https://squareup.com/us/en/hardware/terminal) · [Terminal API](https://developer.squareup.com/docs/terminal-api/overview) · [Checkout API](https://developer.squareup.com/reference/square/checkout-api) |
| PayPal | PayPal Checkout is an online option. PayPal Point of Sale documents native iOS and Android SDKs for U.S. in-person integrations. The Zettle cloud API for browser and Windows integrations is listed as unavailable in the U.S. | PayPal Point of Sale lists 2.29% + 9¢ for card-present payments. Online pricing depends on the product. [Developer resources](https://developer.paypal.com/developer-resources/) · [Supported markets](https://developer.zettle.com/docs/get-started/concepts/zettle-apis-sdks) · [POS pricing](https://www.paypal.com/us/business/pos-system/pricing) |
| NMI or Fiserv CardPointe | Both offer cloud-connected chip and contactless terminal integrations. Ask the current processor which gateway and terminal it can provision for the shop's merchant account. | Obtain a written quote for processing, gateway and monthly fees, hardware, contract terms, and support. [NMI Customer Present Cloud API](https://docs.nmi.com/docs/device-api-cloud) · [CardPointe Integrated Terminal](https://support.cardpointe.com/integrated/terminal/) |

## Proposed pilot

1. Confirm Garden Gate's processor and terminal make/model. Compare the cost and effort of integrating that account with a Stripe pilot. Use the simulated Stripe reader to prototype before buying hardware.
2. In test mode, add **Pay on reader** and **Send payment link** to **Take Order** for one register. Keep **Record external card payment** available. For a phone order, use hosted checkout first. Evaluate processor-approved mail and telephone order entry separately. [Stripe MOTO access](https://docs.stripe.com/terminal/features/mail-telephone-orders/overview)
3. Connect verified payments and refunds to the existing ledger. Extend to event deposits and house-account invoices after the checkout flow reconciles. Compare Stripe Connect direct charges and Square seller authorization for connecting each shop to its own merchant account. [Stripe Connect charge types](https://docs.stripe.com/connect/charges) · [Square OAuth](https://developer.squareup.com/reference/square/oauth-api)

## Accounting and release checks

- Verify signed processor events and match the merchant, order, amount, currency, and payment status before posting. Save the processor reference and make retries and duplicate events safe. Card entry stays on the processor's reader or hosted page. [Stripe event verification](https://docs.stripe.com/webhooks/signature) · [Hosted checkout fulfillment](https://docs.stripe.com/checkout/fulfillment?ui=full-page)
- Show **Check payment status** after a timeout before allowing a new charge. Plan for internet outages using the shop's existing approved external payment workflow. Stripe's server-driven integration requires connectivity. [Server-driven limitations](https://docs.stripe.com/terminal/payments/setup-integration?terminal-sdk-platform=server-driven)
- Require the existing administrator approval for integrated refunds. Send the refund to the original processor and post the confirmed full or partial amount once. Reconcile gross payments, processor fees, refunds, and payouts with the bank deposit.
- Test chip, tap, mobile wallet, hosted checkout, decline, cancellation, timeout, duplicate notification, partial refund, and closeout. Verify sandbox and live account isolation and coordinate a real reader test at Garden Gate before any live pilot.
