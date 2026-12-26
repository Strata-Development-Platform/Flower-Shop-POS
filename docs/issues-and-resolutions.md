# Documenting issues and resolutions

[Agent reference](../agent.md) · [Operations](operations.md) · [Maintenance](maintenance.md)

Keep a useful record from the first symptom through verified recovery. A future operator should be able to recognize a recurrence, find the safe action and tell which deployments still need it.

## Where to record work

| Information | Record |
| --- | --- |
| Real shop, staff and customer details, transaction evidence, logs, raw screenshots, backups and host paths | The shop's approved restricted operations record. Reference a private case ID in shared notes only if safe. Never record passwords, session cookies, tokens or full card data in tickets. |
| Reproducible product defect | A sanitized issue in the project's tracker when authorized, using the maintenance issue template. Use fictional data and short redacted observations. If external reporting is outside scope, prepare the record privately. |
| Reusable diagnosis or maintenance change | Update the affected runbook and [known issues](#known-issues) in the same change. Link the relevant issue, PR and tests. Keep customer-specific details out of the shared release. |
| Customer rollout | A separate private deployment entry per installation, including build, cutoff, recovery point, operator, checks and follow-up owner. A merged change establishes source status only. |

## From report to closure

1. **Open or match an issue.** Search by symptom, module, build and affected workflow. Reuse a matching incident or cross-link a recurrence. Record the first observation, shop time zone, environment, impact, scope, frequency and last known good state. Separate an existing exception from a new regression.
2. **Contain.** For a wrong tenant, suspected data loss, unclear payment, duplicate transmission or exposed private content, stop the affected operation. Preserve evidence and assign an owner. Keep unaffected workflows available where practical. Record any gate, blocked queue, paused job and customer impact.
3. **Reproduce.** Record what should happen, the shortest safe steps, what actually happened, and whether it is reproducible on an isolated copy. Note the build, interface, device class, enabled mode and recent changes. Avoid replaying payments, wires, mail or customer actions to reproduce a symptom.
4. **Diagnose.** List confirmed facts, hypotheses and evidence that rules alternatives out. State “cause unconfirmed” when appropriate. Distinguish a temporary workaround from a durable repair. Record failed attempts that would be unsafe or costly to repeat.
5. **Resolve.** Identify the smallest applicable fix, affected versions, preconditions, backup ID and rollback procedure. Record the exact safe steps or reviewed code change, actor, time, result and any one-time upgrade step. Preserve an audit trail for changed records.
6. **Verify.** Repeat the original check, verify an adjacent unaffected workflow, test a negative case and compare control totals. Record the exact revision, environment, test results and remaining limitations. For a deployment issue test a second upgrade or restart. Link a regression test or explain how to check manually.
7. **Close or hand off.** Record each actual rollout and the user-visible result. Verify paused jobs resumed once and reconcile outstanding external activity. Record unresolved work, next owner and review time. If the issue recurs, reopen it with new evidence and the previously verified version.

Use the most accurate status. Suggested states are **Investigating**, **Contained**, **Fix ready**, **Verified in staging**, **Released**, **Verified on target** and **Closed**. Mark a blocked action and its owner explicitly. A successful test, a release and a production verification are distinct milestones.

## Record template

Copy into a new case. Use a neutral title and remove any private fields before sharing. Record dates with a time zone. Append dated entries instead of erasing earlier findings.

```text
Case ID and short title
Status, impact, priority and current owner
First observed, last known good and last updated
Environment, affected workflow, scope and builds
Expected behavior and actual behavior
Safe reproduction steps and frequency
Evidence references and before-state measurements
Containment, paused work and recovery point
Confirmed cause, supporting evidence and open questions
Workaround, limitations and expiry
Resolution steps, actor, revision, PR and one-time actions
Rollback trigger and exact recovery procedure
Verification on isolated data, including failure cases
Deployment record and target verification
Outstanding risk, next owner and review time
Prevention, regression test and runbook links
Closure or recurrence date and reason
```

## Known issues

Keep this index searchable. For a new recurring issue add one row and a short entry below it, or link a sanitized, maintained procedure. Link to the known fix and specify how to verify it. Track deployment status per shop privately.

| Reference | Observable symptom | First action | Procedure |
| --- | --- | --- | --- |
| OPS-001 | A previously assigned private storefront falls back to the default after a clean install | Compare assignment, local folder, approved origin and key | [Theme recovery](#ops-001-private-design-missing-after-upgrade) |
| OPS-002 | Settings shows the previous build after the service path changes | Identify the PID, working directory and actual listener | [Release selection](#ops-002-previous-build-still-running) |
| OPS-003 | A restore is blocked by payment history or unresolved activity | Preserve the evidence and reconcile the attempt | [Restore safeguard](#ops-003-records-restore-blocked) |
| OPS-004 | Multiple storefront tabs show “Shop hours” | Compare the HTML title with the sharing preview while hours are visible | [Storefront titles](#ops-004-storefront-titles-show-shop-hours) |
| OPS-005 | A synthetic POS order is rejected as containing card credentials before Stripe test entry opens | Check for a top-level credit card tender and any actual credential fields | [Stripe sandbox](stripe-integration.md#local-connect-sandbox) |
| OPS-006 | Stripe asks for test keys after a standard install | Check the running build, host defaults and approved origin | [Stripe Connect setup](#ops-006-stripe-connect-setup) |

### OPS-001 Private design missing after upgrade

**Observation.** The POS retained catalog data and the operator's assigned design ID. The storefront showed the fallback design and the operator could no longer select the private package.

**Cause and scope.** Local packages and the site pin were stored beside SQLite. A clean-release deployment copied the database and selected service files but omitted the private directory. A database made before recovery support cannot recreate those missing files on its own.

**Resolution.** Keep traffic gated. Use the same installation's protected directory and session key during the [first protected upgrade](operations.md#private-designs). Where present, use the recovery check against the staged shop. Preserve any conflicting files and investigate rather than overwriting them. Earlier builds need the directory on every cutover. See [PR #261](https://github.com/Strata-Development-Platform/Flower-Shop-POS/pull/261).

**Verification and fallback.** Two isolated releases demonstrated initial protection and later recovery without copying the folder. Confirm the expected ID, actual homepage and image, inactive designs and a second restart. A different key or conflicting origin must fail. See `tests/test_theme_operator.py`. Roll back to the previous matching release and data if verification fails. Record production rollout separately.

### OPS-002 Previous build still running

**Diagnosis.** A changed link can coexist with an old worker. Compare the intended SHA, package metadata, supervisor PID, working directory, proxy destination and **Running build** before deciding whether the cause is a stale worker, wrong artifact or wrong upstream.

**Resolution and verification.** Use the [service procedure](maintenance.md#host-service-and-database). Drain and switch the intended unit, confirm the listener and recheck sign-in and the real site. On failure keep traffic gated and [roll back](operations.md#rollback).

### OPS-003 Records restore blocked

**Diagnosis.** A category restore can overwrite processor attempts, recovery evidence or reversal history. The POS can reject that replacement intentionally. Save the exact refusal privately and identify the evidence it protects.

**Resolution and verification.** Use [payment review](maintenance.md#payments-and-cleanup). Preserve the current state. Reconcile the original external outcome and choose the correct [recovery path](backup-restore.md#choose-the-recovery-path). A narrower supported correction may suffice. Check payment history and ledger totals afterward. A refusal does not authorize deletion of payment records.

### OPS-004 Storefront titles show Shop hours

**Evidence and scope.** Fourteen sampled pages on one hosted shop had the same browser title despite distinct headings. The shared storefront renderer could affect any theme when weekly hours were displayed. Compare the HTML title and sharing metadata on the homepage, catalog, a product and a delivery page.

**Cause and resolution.** The schedule loop reused the title variable after generating the sharing metadata. Its last hours label was written into the document title. The renderer now keeps the label separate. Search previews and public pages use one metadata generator. Keep approved custom text in the website editor.

**Verification and owner.** The regression in `tests/test_storefront_seo.py` compares titles with hours off and on. After deployment the operator should verify the running build, open the hours panel on a signed-out phone and run the [storefront audit](storefront.md#catalog-discovery-and-search-previews). Check a holiday and a numbered catalog page. Record results and affected URLs privately. If a mismatch remains, verify the worker and public cache before rollback. Avoid publishing a pending draft to diagnose a renderer issue.

### OPS-005 Stripe sandbox refuses the POS credit card tender

The Take Order form sends the selected tender in `payment_method`. A local test shop reproduced a 400 response before card entry because the sandbox rejected every field with that name. The validator now allows only the exact top-level POS value `credit_card`. All Stripe payment-method IDs, nested credentials and raw card fields remain prohibited.

Run the Stripe attempt and Connect tests. Verify an authenticated synthetic checkout from quote through payment verification without creating an order or ledger entry. The operator should verify the direct charge in the correct test merchant's Dashboard before real-world rollout.

### OPS-006 Stripe Connect setup

Earlier releases shipped only the shop client and required a private registration for each installation. The standard distribution now includes the service launcher. The owner can start enrollment from an approved domain without a shop server configuration file. If the POS cannot verify the address, check the central service, trusted deployment inventory, canonical origin and HTTPS routing before attempting another authorization. Verify the [platform and host setup](../connect_service/README.md#standard-install-and-upgrade), including the original shop key, existing standalone settings and the approved HTTPS origin. Keep existing registrations intact.

The distribution checks exercise clean and sample installs. The onboarding tests exercise first use, restart, identity mismatch and preservation of the same merchant. After deployment the operator should verify the intended environment and account in Shop Settings without creating a duplicate or taking payment.
