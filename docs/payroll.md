# Run payroll and review timecards

## Set up access

Open **Staff & locations → Payroll access** under a worker's location. The owner can assign viewing payroll and wages, preparing, approving, exporting, and recording provider results separately. Approving or exporting a schedule requires access to all contributing locations. Reviewers use the existing Timeclock Dashboard for punch corrections and timecard approvals.

In **Payroll → Review & process → Payroll settings**, set the schedule's employer ID and overtime policy. Schedules with the same employer ID share workweek calculations. Verify a worker's overtime eligibility and provider employee ID here. The existing Timeclock Dashboard controls schedules, worker profiles, and pay rates. Leave the overtime policy on **Calculated by provider** unless the shop has verified that the single-rate rule fits its workweek. Use the independent approver option when two people handle payroll.

## Process a period

1. In **Time & Payroll → Payroll**, choose the schedule and period. Compare staff hours worked, paid hours, estimated gross employee wages, and contractor fees. The location filter is a reporting view.
2. Open **Review & process** to resolve the timecard requests and missing inputs listed in Overview. Add documented payroll items such as PTO, bonus, confirmed zero hours, or completed contractor job fees. For each fee, use a unique job reference in the reason.
3. Prepare the period and approve the reviewed revision. Use **Hours-only handoff** with a reason when your payroll provider must calculate an unresolved amount. Prepare the latest revision again if inputs change after review.
4. Download the employee CSV and the separate contractor export. **Base** rows give the main period totals, **Breakdown** rows explain regular or overtime hours or give dated attendance detail, and **Earnings** rows carry additional amounts. Send the appropriate file to your provider and record its submission reference.
5. Confirm payment with the provider, then record the pay date and any reconciled gross amount. **History** shows the approved revision, downloads, provider outcome, and prior revisions. Return an unsubmitted run for correction, or open a linked adjustment following a paid, rejected, or voided submission.

The provider makes final payroll calculations, issues payments and pay statements, and handles tax filings. Closed timecards stay locked. Payroll records and frozen CSVs are included when business records are backed up. Assign payroll access explicitly after restoring to another installation. Older closed timeclock exports are available under **History → Legacy hours exports**.

## Browse your own timecards

Sign in and open **My Timeclock**. Use **Week** or **Pay period**, then **Previous**, **Next**, **Current**, or **Jump to date**. The selected range controls your cards, totals, correction requests, and printout. Use **History** on a card for the recorded changes. Use **Flag for payroll review** when a closed card needs attention.

The weekly grid always runs **Monday through Sunday**, independent of the payroll schedule's workweek boundary. It shows clock-in/out times, paid and unpaid break intervals, continued overnight shifts and open punches. **Week and pay-period totals** shows paid time, time worked, and both break totals in hours/minutes (including seconds when present) and decimal hours. No punch rounding is added. Each pay-period date range shows the worker's full recorded paid time for that period through the last refresh, including time outside the displayed week. A week spanning two periods lists both separately. The selected pay-period estimate below is identified by its dates.

## Compare weekly timecards as a reviewer

**Timeclock Dashboard** opens on **Weekly timesheets**. Use **Previous week**, **Next week**, **Current week**, or **Week containing** to review any historical Monday–Sunday week. Choose a worker, authorized location, worker type or pay schedule, then **Review week**. Worker type selects profiles as of the selected week; the selected worker's punches are retained across any midweek profile change. The comparison includes all punches, regardless of approval status. Corrections, approvals and history remain below the grid; **Needs review** retains its separate filters.

Reviewers' weekly and full-period totals include only the selected authorized locations and schedule. Employees see only their own records. Use **Print week** to print or save the same comparison and grid as a PDF. Reviewing history or generating a pay-period preview does not create periods, change punches, or change the configured payroll workday, workweek and overtime rules.
