# Flower Shop Display for Clover Flex and Mini

One private Android app shows the florist logo above the shop name on white. It uses the available window size, preserves the logo proportions and balances long names across lines. A missing or unreadable image leaves the name centered. The display receives only the name and thumbnail. It needs no network, storage, customer or payment permissions. There is no launcher icon. Clover launches the activity from Pay Display and owns every payment and receipt screen.

## Supported device selection

In the Clover Developer Dashboard open the display app, click **App Releases** and edit **Supported devices**. Enable the models you intend to distribute to. Clover stores this list separately from the APK. Keep the Android package name and signing key the same for updates.

| Target | Layout | U.S. connection to Flower Shop POS |
| --- | --- | --- |
| Flex (2nd Gen) | Portrait | Cloud or local HTTPS |
| Flex (3rd Gen) | Portrait | Cloud or local HTTPS |
| Flex (4th Gen) | Portrait | Cloud or local HTTPS |
| Flex Pocket | Portrait | Cloud or local HTTPS |
| Mini (2nd Gen) | Landscape | Cloud, local HTTPS or supported Windows USB |
| Mini (3rd Gen) | Landscape | Cloud, local HTTPS or supported Windows USB |
| Mini (4th Gen) | Adaptive landscape | Confirm the available Pay Display apps on the merchant device |

Check [Clover's device and region matrix](https://docs.clover.com/dev/docs/pay-display-apps-support-matrix-by-devices-and-regions) for the exact device and region. The test suite covers 720 × 1280 and 720 × 1440 portrait windows, 1280 × 800 and 1920 × 1080 landscape windows, Android 8.1, 10, 13, 14 and 15. Newer landscape tests are a compatibility check. Mini 4 panel specifications and physical device behavior remain unverified.

## Enable the display

1. Confirm the shop name and logo in Flower Shop POS. Choose artwork that works on white.
2. Arrange installation of the signed private activity through Clover Developer Relations for a merchant terminal. Use the debug build only for development devices. See [Clover customer-facing activities](https://github.com/clover/CustomerFacingPlatformExamples) and [private deployment](https://docs.clover.com/dev/docs/using-custom-activities-with-rest-pay-display).
3. Follow the [register connection guide](../docs/clover-register.md) and assign exactly one register to each display. Leave the option off until Clover provisions the app.
4. For **Cloud Pay Display** or **REST Pay Display** add the assigned serial to the top-level array `"idle_displays": ["YOUR_SERIAL"]` in the POS service's Clover configuration. Reload the register. The register requests the display on opening and after a resolved card payment. The server checks both the POS ledger and the device status. It starts a non-blocking activity only when the device reports IDLE. Busy receipt prompts get a limited series of status rechecks. No automatic reset is sent.
5. For **USB Pay Display** on a supported Mini, update the Windows connector. Set `"idle_display": true` beside `connector_id` and `remote_app_id` in that device's USB assignment. The connector checks at startup, after checkout and approximately once a minute. It verifies the merchant and serial and releases USB for identification, payment and recovery.

## Build and verify

Use JDK 17 or 21, Gradle 8.11.1, Android SDK platform 35 and Build Tools 35.0.0. Set ANDROID_HOME to the SDK installation and run from this directory

```sh
gradle assembleDebug assembleRelease testDebugUnitTest lintDebug
```

The debug APK and unsigned release APK are under `build/outputs/apk`. Use the original private keystore outside this repository, increase versionCode for each update and follow [Clover's APK rules](https://docs.clover.com/dev/docs/adding-an-apk-to-your-app). Sign the release using only the v1 scheme and signature name CERT. Verify the signing certificate against the previous upload. Never commit private keys, passwords or signed packages.

Run the optional network checkout test from the repository root with Playwright and Chromium installed

```sh
python -m unittest discover -s tests -p 'clover_display_browser.py'
```

Before rollout, verify each physical model's startup, four-corner exit gesture, idle display, payment, cancellation, receipt prompt, disconnected device and recovery. Confirm that a missing activity leaves standard payments usable. Use sandbox devices and test merchants for checkout testing.
