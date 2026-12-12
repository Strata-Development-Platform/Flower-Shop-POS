# Clover terminals at the register

## Choose the connection

Use Cloud Pay Display for hosted shops. A cashier selects **Credit card · Clover terminal** in the touch register and completes the sale. The assigned device presents the amount. The POS records the order and receipt after Clover confirms the full amount. Payment entry happens on the terminal.

For an on-premises POS server, local HTTPS uses the same register workflow with REST Pay Display. The server must reach the device on the shop network and trust the matching Clover device CA. A cashier using a hosted POS in a browser does not give the hosted server access to that cashier's LAN.

For a fixed Windows checkout, connect the Clover Mini by USB to the cashier's PC. The paired Flower Shop POS Windows connector retrieves payment requests over HTTPS and checks the Mini's merchant ID and serial before sending the sale. The same cashier workflow works with a hosted or on-site POS server.

## Windows USB setup

1. Install .NET Framework 4.8.1 and Clover's Windows USB drivers for the PC. Connect the Mini with its supported USB data cable and start **USB Pay Display** on the device. [Clover Windows SDK and drivers](https://github.com/clover/remote-pay-windows/releases)
2. Download this build's Windows connector from POS Settings → Printing, extract the ZIP and run **Install.cmd**. Pair the computer from the browser that will run the register. An existing pairing survives the connector upgrade. Copy the displayed **Connector ID** for the hosting operator.
3. In the Windows connector, enter your Clover remote application ID and select **Identify USB Mini**. With USB Pay Display open, the connector displays the attached Mini’s serial number and merchant ID without starting a payment. Confirm they match the intended shop and device. Configure the register, merchant ID, database and environment as shown below. Add `"usb":{"YOUR_SERIAL":{"connector_id":"YOUR-PAIRED-CONNECTOR-UUID","remote_app_id":"YOUR-CLOVER-REMOTE-APP-ID"}}`. USB uses the Clover remote app ID. A USB-only installation can omit the OAuth token file. Use a Clover development Mini and test merchant with the sandbox installation.
4. In the touch register choose **Credit card · Clover terminal**, then **Complete sale**. The customer presents their card on the Mini. Leave the receipt screen open while the connector returns the outcome.
5. If the cable is disconnected during payment, reconnect the same Mini and choose **Retry same sale**. The connector looks up the existing payment reference. Keep the original pairing while a payment is unresolved. A signature or duplicate challenge is rejected for cashier review. Reconcile unresolved outcomes before collecting payment again.

## Operator setup

1. Create a Clover semi-integrated app, obtain the required remote application ID and permissions, and authorize it for the shop. Supply the merchant's OAuth access token through a service-readable secret file. Provision a token refresh process that replaces that file atomically. Keep separate credentials for each environment.
2. Start Cloud Pay Display on the merchant terminal. For local HTTPS use REST Pay Display, enable HTTPS, and install the environment-specific Clover CA in PEM format on the POS server.
3. On an isolated sandbox POS installation, set the service environment variable `POS_CLOVER_CONFIG` to an operator-controlled JSON file. Keys under `registers` are POS location ID/register ID. Use the terminal serial number as the value. Protect both files with service-only read permissions. Example:

```json
{
  "environment": "sandbox",
  "merchant_id": "YOUR_MERCHANT",
  "database": "/srv/flower-practice/pos.sqlite",
  "token_file": "/etc/flowershop/clover-sandbox-token",
  "registers": {"1/1": "YOUR_SERIAL"}
}
```

4. For a LAN terminal add `"local_network":{"YOUR_SERIAL":{"host":"device-hostname","ca_file":"/etc/flowershop/clover-sandbox-ca.pem"}}` to that configuration. Use the hostname shown on the device that matches its TLS certificate and the default port 12346. Cloud is selected for serials without a USB or LAN assignment. The server never selects another transport after a failure.
5. In **Settings → Payment processing**, choose **Clover terminal** and reopen the touch register. This routes register card sales to Clover and disables the credit card option at registers without an assigned terminal. Existing installations retain their previous per-register routing until an administrator changes the processor. Selecting another processor stops new Clover sales. Keep the terminal assignment in place to recover an existing payment. Storefront checkout uses its separately configured online gateway.
6. Restart the POS service after setting the environment variable. For production use a separate installation, production credentials, environment `production`, and the merchant's actual database path. Sandbox sales create regular orders and receipts in the configured database.

## Payment recovery and rollout

The register runs a full checkout preflight before sending a final sale. It saves the original cashier, register, terminal, external ID, reviewed cart and amount before contacting Clover. After a timeout, **Retry same sale** checks the original terminal by external payment ID. The original cashier can reopen the register after a refresh. A pending or approved attempt holds the register and terminal against another Clover sale. Successful posting links the Clover transaction and POS payment in the order transaction. An unresolved payment requires reconciliation against the terminal and merchant dashboard. Retain the checkout key and external ID for support.

Before enabling a shop, verify approval, confirmed decline, customer cancellation, wrong device, expired token, timeout after card approval, browser restart, receipt total including card fee/tax, and a second simultaneous cashier. Repeat on each supported hardware/transport combination. Reconcile Clover's payment ID and cents with exactly one POS payment and receipt. Test refunds and operational recovery before live rollout. The register currently handles final full-amount sales. In-POS Clover refunds, automated merchant OAuth onboarding, and manual administrative reconciliation are follow-up work.

[Clover cloud setup](https://docs.clover.com/dev/docs/configuring-a-cloud-connection) · [Local setup](https://docs.clover.com/dev/docs/configuring-a-local-connection) · [USB and device support](https://docs.clover.com/dev/docs/pay-display-apps-support-matrix-by-devices-and-regions) · [Recovery](https://docs.clover.com/dev/docs/payment-reconciliation-and-recovery)
