# Windows terminal printing

Flower Shop POS supports one-click printing through the Flower Shop POS Print Connector on Windows 10 (22H2) and Windows 11 x64. The POS must be available over HTTPS. The connector uses the Microsoft Edge WebView2 Runtime for document printing. Install that Windows component if the terminal does not already have it. Each Windows printer and its driver must already be installed on the terminal.

## Set up one terminal

1. On the computer, sign into the POS as an administrator in the browser the staff will use. Open **Settings → Printing** and click **Download Windows connector**. Extract the ZIP and double-click **Install.cmd** to install for the current Windows user and launch Flower Shop POS Print Connector.
2. Add a terminal or select its existing profile, then click **Pair this computer**.
3. Enter the HTTPS POS address in the Windows connector. Copy the pairing code from the POS and click **Pair computer**. Windows automatically starts the connector when that Windows user signs in. You can open it later from its icon near the Windows clock.
4. Back in the POS, choose a printer for each document you need. Select **Send to assigned printers** and click **Save print settings**. Click **Print test** beside each assignment. A blank assignment opens the normal web print page.
5. Check the configured terminal by signing out and back into the POS as a staff member using that same browser. Each POS user shares the pairing and assignments on that browser. Pair again from Settings if the browser is reset or replaced. Successful re-pairing revokes the old connector credentials and preserves the printer assignments.

Use **Print options** to choose a different installed printer, select copies, or open browser print for one document. Original archived prints continue to open in the browser. Reports print the currently displayed page. If Windows cannot confirm a print, check the printer before retrying.

To return to the ordinary workflow, open **Settings → Printing** and click **Use standard printing**. Saved assignments remain available if you later switch back. The previous LAN or CUPS receipt settings remain available for standard mode.

To retire a computer, sign in as an administrator, select its profile in **Settings → Printing → This computer**, and choose **Remove terminal**. Confirm the terminal name. Removal revokes its pairing and deletes its saved printer assignments. Finish any active print job or outstanding Clover sale first. If the profile was assigned to a Clover Mini, update the register’s USB connector ID when pairing the replacement computer.

## Card layout and lettering

In **Settings → Printing → Order tickets → Card lettering**, administrators can preview and set the acknowledgment card and message card independently. Choose Arial, Times New Roman, Georgia, Verdana or Great Vibes (script). Set the acknowledgment size from 8 to 20 pt and the message size from 8 to 24 pt. The message also has a Regular or Bold setting. The cards center the text and shrink long entries to fit.

Choose **Use Great Vibes at 18 pt on both cards** for regular script on both cards. This changes the preview until you click **Save ticket settings**. Shop contact details, the address card, shop copy and driver slip keep their own lettering. Open the alignment test to check the saved layout.

Use **Print ticket** for the current layout. **Original ticket** opens the archived copy unchanged. Great Vibes comes with the POS. For direct printing, update the Windows connector from **Settings → Printing** on each terminal using script. Older connectors may substitute a standard font. Browser printing needs no connector update.

## Pilot checklist

- **Ticket:** print the alignment test and a current order ticket on plain Legal paper first. Verify landscape orientation, scale, offsets and message fit before using ticket stock.
- **Office forms:** print a Letter invoice, work order, statement, proposal and report. Confirm statement window alignment and that any proposal photos and shop logo appear.
- **Receipt:** confirm roll width and print a copy. For an ESC/POS printer, select the Windows printer for receipts and enable the ESC/POS checkbox. The location/register settings determine width, cutter and drawer pin. Test cutting and a single cash-drawer pulse on an initial cash receipt. A copy or test receipt should never open the drawer. Verify that a house-account collection receipt has the expected amount.
- **Fallback:** exit the connector from its tray icon. Check that a new direct job can open browser print, then restart the connector. Switch back to standard printing and verify that the assignments are still saved.

## Build and deploy to a test POS

The POS adds the printing tables automatically on startup. The clean distribution includes the Windows connector, and `./install.sh` stages it automatically. For an existing server, download `Flower-Shop-POS-Print-Connector.zip` from its matching build in [GitHub Releases](https://github.com/Strata-Development-Platform/Flower-Shop-POS/releases). From the POS release root, the directory containing `app/main.py`, stage the ZIP directly:

```sh
python3 -m app.stage_print_connector /absolute/path/Flower-Shop-POS-Print-Connector.zip
```

This validates the archive and installs it at `app/downloads/Flower-Shop-POS-Print-Connector.zip`, where the administrator download link finds it automatically. The app service account must be able to read that path. For container deployments, include the staged file in the image or mount durable storage at that path. Git checkouts include the combined installer at that path. Preserve it when copying the application into a release or container. For Clover Mini setup, follow the [USB connection guide](clover-register.md#connect-a-clover-mini-by-usb). The download uses the staged file on the next request. An explicitly configured `POS_PRINT_CONNECTOR_INSTALLER` still overrides this default path.

From the repository root, build with the .NET 8 SDK:

```sh
dotnet publish print-connector -c Release -r win-x64 --self-contained true -o publish/print-connector
```

For a local installer, put the published files into an `app` folder and include `print-connector/Install.cmd` beside that folder in a ZIP, then stage it using the command above. The test build is unsigned. The pairing step requires no custom key or signing certificate.

The three cards, shop copy and driver or pickup slip fit independently on one Legal landscape sheet. A crowded section first uses less spacing, then reduces its type size. Long item lists can split into two columns with headings on both sides. Read down the left side first. If necessary, the POS reflows and scales the contents within that section. The signature space and perforation positions stay fixed. Very dense text can become small. Check the preview and use **Open work order** for a larger copy of production details when needed.

Print the alignment test at 100% / Actual size with browser headers and footers disabled. Use the horizontal and vertical shift controls to align the sheet with your printer. Update the Windows connector on direct-print terminals to use the new fitting behavior.

## Refresh the repository installer

When a connector source or dependency changes, use the successful **windows-connector** job for the revised commit. Download the **windows-register-connector** artifact, extract its inner `Flower-Shop-POS-Print-Connector.zip`, and replace the file of that name in `app/downloads/`. Include the ZIP update in the deployment PR. Use the inner installer exactly as produced by the Windows job so the root of the ZIP contains `Install.cmd` and `app/`. Release builds can supply the Windows-tested installer explicitly via `--print-connector`.
