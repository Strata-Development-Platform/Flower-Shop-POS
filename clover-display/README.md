# Florist idle screen for Clover Mini

A private Android customer-facing activity displays the current shop logo and name on white. The logo keeps its proportions. A missing or unreadable logo leaves just the name. The activity has no network, storage or payment permissions. It receives only the name and a small image over the assigned USB connection.

## Install for a shop

1. Confirm the location name and shop logo in Flower Shop POS. Use a logo that works on white.
2. Build the Android app separately from the Windows connector. For sandbox hardware, use the debug APK on a Clover development device. For a merchant, arrange a signed private app deployment with Clover Developer Relations. Follow [Clover's customer-facing activity guidance](https://github.com/clover/CustomerFacingPlatformExamples) and [private deployment prerequisites](https://docs.clover.com/dev/docs/using-custom-activities-with-rest-pay-display). Do not sideload a debug build on a merchant terminal.
3. Follow the [Mini USB setup](../docs/clover-register.md) for the Windows computer and POS server. Leave USB Pay Display open on the Mini.
4. After provisioning the activity, set `"idle_display": true` alongside `connector_id` and `remote_app_id` for the assigned Mini in the server's `usb` configuration. Enable only one register assignment per paired connector. Leave the option off or omit it to retain the standard Clover screen.

The connector checks for branding at startup, after checkout, and approximately once a minute while idle. It verifies merchant and serial, checks the device state, and starts the non-blocking activity only on an idle device. It releases USB for identification, payment and recovery. A pending payment takes priority over branding. No cart, address, card, PIN or order data is sent to this activity.

Clover controls the payment amount, card prompts and receipt screens. This activity adds no graphics or customer prompts while taking a payment. Merchant artwork on those screens depends on Clover's own support and merchant settings.

## Build and verify

Use JDK 17 or 21, Gradle 8.11.1, Android SDK platform 35 and Build Tools 35.0.0. Set `ANDROID_HOME` to the SDK installation. From this directory run

```sh
gradle assembleDebug assembleRelease testDebugUnitTest
```

The debug APK and unsigned release APK are under `build/outputs/apk`. Keep production signing keys outside this repository. The Android tests exercise the layout and name fallback on simulated Android 8.1 and 10 devices. The POS tests and Windows connector self-test cover assignment, busy states and checkout priority.

Before rollout, verify on a sandbox Mini that the name and logo appear after startup, the activity yields to a payment, and the logo returns after an approval or cancellation. Check a lost connection and recovery with the same payment reference. Verify Clover's standard four-corner exit gesture and that the terminal remains usable if the activity is missing.
