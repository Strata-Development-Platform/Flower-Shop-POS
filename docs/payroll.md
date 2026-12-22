# Run payroll and review timecards

## Set up employees

Open **Timeclock Dashboard → Employees** as an owner or administrator. Create a schedule under **More → Settings** if needed. Use **Add employee** for a timeclock-only login or **Link staff** for someone who already uses the POS. Choose clock locations, a schedule, hourly rate, effective date and overtime eligibility. Use **Edit** for changes and **Details** for salary, job fees and location-specific rates.

**Delete** removes timeclock access. Finish any open shift first. An unused, standalone clock login can be deleted. People with records are kept under **Inactive employees** so their time and pay history stays available. Removing a linked employee leaves their other POS access intact.

## Mobile clock-in and clock-out

On your phone, choose **Shared timeclock → Install Timeclock App** below **Verify credentials**. Confirm the browser’s installation prompt. If a Timeclock setup page opens, tap **Install Timeclock App** there when available.

- **Android** — If you see no browser controls, choose **Open in Chrome**. You can also find it under **Missing the Timeclock icon?** on the sign-in screen or **No Chrome menu?** during installation. If the phone stays in the POS, choose **Copy Timeclock link**, open Chrome from your phone’s app list and paste the link into a new tab.
- **In Chrome** — Tap **⋮ → Install and create shortcut** or **Add to Home screen**, then **Install**. If Chrome offers only **Create shortcut**, choose it and tap **Add**. If Timeclock already appears in your app list, drag its icon to the home screen.
- **iPhone or iPad** — Choose **Share → Add to Home Screen** in Safari.

Sign in with your username or email and your current POS password. If you have a separate Timeclock password, use that instead. For a temporary POS password, finish changing it in the POS or ask an administrator to assign a Timeclock password. Signing in to the phone app does not open a POS session.

Open `/timeclock` over HTTPS and sign in. Tapping **Clock in** or **Clock out** requests a fresh high-accuracy reading for that punch. Allow precise location for this site. The phone supplies coordinates, accuracy and a capture time. The server records its own punch time. The browser may use GPS, Wi-Fi or other device location services. If permission is denied or the reading is stale, enable location and retry or use the shared POS clock. Breaks do not request a position. A failed clock-out leaves the shift open so you can retry.

Owners and administrators can select **Mobile** or **Off-site** beside the hours on the **Weekly timesheet** or beside individual punches in **Shifts and approvals**. This opens the original clock-in and clock-out readings, with the address, coordinates, accuracy, times and a Google Maps link for each available reading. You can review a locked shift this way. Select the hours themselves to correct an unlocked shift.

Blue **Mobile** marks phone punches. Amber **Off-site** means at least one reading was outside the 50-meter shop radius even after allowing for the phone’s reported accuracy. This comparison uses the current saved pin for the shift’s location. A punch matched to a shop, one without a valid pin or one with accuracy worse than 100 meters stays **Mobile**. Labels do not change paid time or block punches.

**History** shows the original coordinates and times to the employee and administrators. Corrections and business backups preserve both original location stamps. The public demo always uses the sample shop location.

### Set up address matching

1. Check the shop address in **Staff & locations**. In **Timeclock Dashboard → More → Settings → Mobile timeclock addresses**, select the shop. Enter its coordinates or choose **Use this device’s location** while at the shop. Verify the result and choose **Save shop coordinates**. Update the coordinates if the address changes.
2. The nearest saved shop within 50 meters is used when the phone reports accuracy of 100 meters or better. This does not restrict where employees may clock in or out. For other locations the host can set the server environment variable `POS_TIMECLOCK_GEOCODIO_KEY` to a dedicated [Geocodio](https://www.geocod.io/docs/) key and restart the POS. Only coordinates go to the address service. The app selects the nearest returned street address. This service is optional and may incur charges.
3. A valid GPS punch is saved before address lookup. If the address is unavailable the timecard shows **Address pending** and the server retries using the original reading. Saving a shop pin also queues unresolved stamps for another check. Without a matching pin or a configured provider, the coordinates and accuracy remain available. Refresh the timesheet to see the updated address.

## Review the week

The dashboard opens on **Weekly timesheet**. Use the arrows, **This week** or **Filters** to select a week. Each employee has a row with daily paid time, a weekly total and full pay-period totals. A week crossing two pay periods shows both date ranges. The totals include unapproved time and reflect the selected locations and schedule.

Select a day to add missing time or correct a shift and breaks. Enter the reason, save and check the corrected hours marked in red with an asterisk. Only owners and administrators can change time or apply correction requests. Use **More → Needs review** to resolve exceptions and requests. Authorized reviewers can approve timecards in their assigned locations. Use **Print week** for a detailed copy.

## Process payroll

1. Choose **Process payroll**. The suggested period is a completed open period when available. Choose another schedule or period, or use **Find dates**. A single-location filter is for reporting. Select all assigned locations to process the schedule.
2. Review regular, overtime and total paid hours, hourly rates and gross pay. Expand a name to see the shifts. Contractors are listed separately. Resolve issues, confirm zero hours and approve completed shifts. Partial amounts require review before manual payment.
3. Use **Prepare payroll**, check the totals and choose **Approve payroll**. If the inputs changed, refresh the review first. Approval locks the hours. An unsubmitted run can be returned for correction before payment begins.
4. After paying employees outside the POS, select an individual or **Everyone remaining**, enter the actual pay date, confirm and choose **Record payment**. Only administrators can record these manual payments. The POS records gross amounts before deductions. It does not send money, withhold taxes or file payroll returns.
5. After all payments are confirmed, an administrator can select **Close pay period**. Closed hours stay locked. Review the frozen records in **History** and use a linked adjustment for later changes.

In the public demo, use **Record sample payment** to simulate payments. The hourly reset replaces the sample records. Provider submission is disabled there.

## Advanced options and provider payroll

The owner can assign payroll viewing, preparation, approval, export and provider reconciliation separately under **Staff & locations → Payroll access**. Approval and export require access to all contributing locations. In **Advanced → Payroll settings**, verify employer ID, overtime policy, employee IDs and eligibility. Schedules with the same employer ID share workweek calculations. Keep provider calculation selected unless the shop has verified the single-rate policy. Enable a separate approver if required.

Use **Advanced** to enter PTO, bonuses or contractor fees with a reason. Include a unique job reference for each fee. When the provider must calculate unresolved pay, select the hours-only handoff and supply a reason during approval.

For provider payroll, download the approved employee and contractor CSVs as applicable. Base rows show period totals, Breakdown rows give hours or dated attendance and Earnings rows carry extra amounts. Send the files to the provider, record the submission reference, then record confirmed payment and any reconciled gross amount before closing. Once manual payments begin the run cannot switch to provider submission.

**History** includes revisions, downloads, payment records and provider outcomes. **Legacy hours exports** retains older timeclock exports. Payroll records and frozen CSVs are included in business backups. Assign payroll access explicitly after restoring to another installation.

## Browse your own timecards

Sign in and open **My Timeclock**. Use **←** and **→** to move one week at a time, including weeks without shifts. Choose **This week** to return to the current week. You can also **Jump to date** or switch to **Pay period** and use the arrows to browse pay periods. The selected range controls your cards, totals, correction requests, and printout. Use **History** on a card for the recorded changes. Use **Flag for payroll review** when a closed card needs attention.

On the shared timeclock and phone app, sign in and use the arrows below the punch buttons to review your own hours. On the phone, expand **Weekly hours** to see each day. Browsing stops at the current week and keeps the same 90-second sign-in limit. Clocking in or out always records the current time, even while viewing an earlier week.

The weekly grid always runs **Monday through Sunday**, independent of the payroll schedule's workweek boundary. It shows clock-in/out times, paid and unpaid break intervals, continued overnight shifts and open punches. **Week and pay-period totals** shows paid time, time worked, and both break totals in hours/minutes (including seconds when present) and decimal hours. No punch rounding is added. Each pay-period date range shows the worker's full recorded paid time for that period through the last refresh, including time outside the displayed week. A week spanning two periods lists both separately. The selected pay-period estimate below is identified by its dates.
