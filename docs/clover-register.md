# Clover terminals at the register

## Choose the connection

Use Cloud Pay Display for hosted shops. A cashier selects **Credit card · Clover terminal** in the touch register and completes the sale. The assigned device presents the amount. The POS records the order and receipt after Clover confirms the full amount. Payment entry happens on the terminal.

For an on-premises POS server, local HTTPS uses the same register workflow with REST Pay Display. The server must reach the device on the shop network and trust the matching Clover device CA. A cashier using a hosted POS in a browser does not give the hosted server access to that cashier's LAN.

For a fixed Windows checkout, connect the Clover Mini by USB to the cashier's PC. The paired Flower Shop POS Windows connector retrieves payment requests over HTTPS and checks the Mini's merchant ID and serial before sending the sale. The same cashier workflow works with a hosted or on-site POS server.

## Test the register without a Mini

These checks use synthetic payment responses and a temporary POS database. Leave the shop’s terminal and merchant account disconnected. From the repository root, use the normal Python test environment with the dependencies from `requirements.txt` and `httpx`.

```sh
python -m unittest discover -s tests -p 'test_clover*.py'
python -m unittest discover -s tests -p 'test_retail_register.py'
node --test tests/test_retail_register.js
```

For a cashier walkthrough, install Python Playwright in the test environment and its Chromium browser with `python -m playwright install chromium`. You can also set `POS_TEST_CHROMIUM` to an existing Chromium executable. Run `python -m unittest discover -s tests -p 'clover_usb_browser.py'`. This test scans two items, checks taxes and fees, declines a payment, reloads during a second attempt and verifies that recovery produces one paid receipt. It routes browser requests to the local test app.

On Windows, run `CloverUsb\FlowerShopCloverUsb.exe --self-test` from the installed connector folder. Exit code zero means the SDK callback checks passed. The test does not open a USB connection. For card reader and device validation, follow the [Clover US payment tests](https://docs.clover.com/dev/docs/testing-us-payment-flows) with a sandbox Dev Kit.

## Connect a Clover Mini by USB

### 1. Prepare the register and the Mini

Use a supported Windows x64 register with access to the shop’s HTTPS POS address. For a sandbox test, use a Clover development Mini, test merchant, test card and separate practice POS database. Obtain the Clover **remote application ID** for your semi-integrated app from your hosting operator. The merchant ID, Mini serial number, remote application ID and POS connector ID serve different purposes.

Power the Mini and connect its POS-facing USB device port to the Windows PC with the Clover-supported **data** cable for its generation. On a Mini 3 hub, use the USB Type B device port for this connection. Keep the Mini connected to its merchant network. Install Clover’s Windows USB driver and .NET Framework 4.8.1 on the register. Install the Edge WebView2 Runtime and any Windows printer drivers needed for direct printing. On the Mini, install and open **USB Pay Display** for the correct merchant and environment. Close other Pay Display apps while using USB. [Clover compatibility matrix](https://docs.clover.com/dev/docs/pay-display-apps-support-matrix-by-devices-and-regions) · [Device ports](https://docs.clover.com/dev/docs/clover-devices-tech-specs) · [Windows driver releases](https://github.com/clover/remote-pay-windows/releases)

### 2. Install and pair the Windows connector

1. On the register PC, use the browser profile staff will use for sales. Sign in to the POS as an administrator, open **Settings → Printing**, and choose **Download Windows connector**. For an offline transfer, copy `app/downloads/Flower-Shop-POS-Print-Connector.zip` from the same deployment to the PC. The one ZIP contains both the print connector and its Clover USB worker.
2. Extract the whole ZIP. If upgrading, wait for any active print or card request to finish, then exit the connector from its tray icon. Run **Install.cmd** as the Windows user who operates the register. Keep the installed `CloverUsb` folder beside the main application. Enable **Start when I sign in to Windows** if the connector should start automatically.
3. Under **Settings → Printing**, add or select this terminal’s profile and click **Pair this computer**. Enter the HTTPS POS address and pairing code in the Windows connector and click **Pair computer** within ten minutes. If upgrading an already paired register, retain the existing pairing.
4. Confirm the POS shows the connector online. Copy the **Connector ID** displayed in the POS. If this register prints directly, assign the Windows printers, save and run **Print test**. [Printer setup](terminal-printing.md)
5. In the connector window, enter the Clover **remote application ID** and click **Identify USB Mini**. Record the reported **Mini serial** and **merchant ID**. Confirm the merchant is the intended shop. Identification does not take a payment.

### 3. Assign the Mini on the POS server

The hosting operator needs the connector ID, Mini serial, merchant ID, remote application ID, the POS location and register numbers, and the absolute path to the active POS database. While signed in at the register, open `/api/register/context` on the shop’s POS origin to read the numeric `location` and `register` fields. On the server, use the same database path as the POS service’s `POS_DB`.

Save the following as a service-readable configuration file outside the checkout, for example `/etc/flowershop/clover-usb.json`. Replace every example value. The key `"1/3"` means POS location 1, register 3. Use the same Mini serial in both places. A USB-only configuration requires no OAuth token file.

```json
{
  "environment": "sandbox",
  "merchant_id": "YOUR_MERCHANT_ID",
  "database": "/srv/flowershop-practice/data/pos.sqlite",
  "registers": {"1/3": "YOUR_MINI_SERIAL"},
  "usb": {
    "YOUR_MINI_SERIAL": {
      "connector_id": "YOUR_POS_CONNECTOR_UUID",
      "remote_app_id": "YOUR_CLOVER_REMOTE_APP_ID"
    }
  }
}
```

Set `POS_CLOVER_CONFIG=/etc/flowershop/clover-usb.json` in the **POS server process environment** and restart that service. For a systemd service, put the following in its service override, reload systemd, and restart the shop’s POS unit. For a container, mount the configuration at the specified path, set the variable in the container configuration, and recreate the POS container.

```ini
[Service]
Environment="POS_CLOVER_CONFIG=/etc/flowershop/clover-usb.json"
```

In the POS, select **Settings → Payment processing → Clover terminal**. Reopen the touch register in the paired browser, select the assigned location and register, and confirm **Credit card · Clover terminal** is available. The selector applies to touch-register card sales across the shop, so assign every register that needs to take cards before enabling it. Storefront payments use their online checkout configuration.

### Optional idle screen

After Clover provisions the private Flower Shop Display activity, set `"idle_display": true` in that Mini’s USB assignment. The paired Windows connector shows the florist logo and shop name on white while idle. Payment and recovery use Clover's native prompts. See the [display build and setup guide](https://github.com/Strata-Development-Platform/Flower-Shop-POS/tree/main/clover-display) for details.

### 4. Verify a sandbox sale and recovery

1. Ring up a known amount and check the tax and any card fee. Choose **Credit card · Clover terminal** and **Complete sale**. Confirm the same total appears on the assigned Mini.
2. Present the sandbox test card and wait for the POS receipt. Match the amount and Clover payment ID to one POS payment and one order. Repeat with a cancellation and a declined test payment and confirm neither produces a paid receipt.
3. During a separate sandbox transaction, disconnect and reconnect the cable after submitting the payment. Keep the original browser pairing, cashier, register and Mini. While payment is unresolved, the POS blocks disconnecting, removing or replacing that pairing. Choose **Retry same sale** and reconcile the original reference against Clover before starting another sale. Confirm there is a single charge and receipt.
4. For live use, configure the production merchant, production Mini, approved remote application ID and production POS database on the production service. Repeat identification and confirm the register assignment there. Keep sandbox sales in their practice database.

### If the connection fails

| Symptom | What to check |
| --- | --- |
| The download is missing | Verify the deployed `app/downloads/Flower-Shop-POS-Print-Connector.zip` is readable by the POS service. Check any `POS_PRINT_CONNECTOR_INSTALLER` override. |
| Identify USB Mini times out | Check power, USB data cable and device port, installed Clover driver, remote application ID, and the open USB Pay Display app. Close other software using the Mini and retry. |
| The Clover card option is unavailable | Confirm the selected processor, service environment, database path, location/register key and serial. Restart the service after configuration changes and reopen the register. |
| The register asks for a paired browser or the wrong Mini is reported | Use the same browser profile that was paired. Compare its connector ID, the identified merchant and serial with the USB assignment. |
| A sale stays pending after a disconnect | Reconnect the original equipment and use **Retry same sale**. If the outcome remains unknown, give the operator the checkout reference and reconcile against the merchant dashboard before collecting payment again. |

## Operator setup for cloud or local HTTPS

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

### Optional Flex and Mini idle display over cloud or local HTTPS

After the private display app is installed, add `"idle_displays": ["YOUR_SERIAL"]` alongside `registers` in the same Clover configuration. Use the serial of an assigned terminal and reopen the register. For a U.S. Flex, Flex Pocket or Mini, use Cloud Pay Display for hosted registers or REST Pay Display on the local network. The display is optional and stays off for duplicate assignments and unresolved sales. See the [device list and installation guide](https://github.com/Strata-Development-Platform/Flower-Shop-POS/tree/main/clover-display).

## Payment recovery and rollout

The register runs a full checkout preflight before sending a final sale. It saves the original cashier, register, terminal, external ID, reviewed cart and amount before contacting Clover. After a timeout, **Retry same sale** checks the original terminal by external payment ID. The original cashier can reopen the register after a refresh. A pending or approved attempt holds the register and terminal against another Clover sale. Successful posting links the Clover transaction and POS payment in the order transaction. An unresolved payment requires reconciliation against the terminal and merchant dashboard. Retain the checkout key and external ID for support.

Before enabling a shop, verify approval, confirmed decline, customer cancellation, wrong device, expired token, timeout after card approval, browser restart, receipt total including card fee/tax, and a second simultaneous cashier. Repeat on each supported hardware/transport combination. Reconcile Clover's payment ID and cents with exactly one POS payment and receipt. Test refunds and operational recovery before live rollout. The register currently handles final full-amount sales. In-POS Clover refunds, automated merchant OAuth onboarding, and manual administrative reconciliation are follow-up work.

[Clover cloud setup](https://docs.clover.com/dev/docs/configuring-a-cloud-connection) · [Local setup](https://docs.clover.com/dev/docs/configuring-a-local-connection) · [USB and device support](https://docs.clover.com/dev/docs/pay-display-apps-support-matrix-by-devices-and-regions) · [Recovery](https://docs.clover.com/dev/docs/payment-reconciliation-and-recovery)
