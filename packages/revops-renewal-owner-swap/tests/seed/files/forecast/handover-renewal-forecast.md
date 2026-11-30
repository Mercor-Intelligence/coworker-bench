# Renewal forecast handover

Brendon Halvey, 29 Sep 2026

Wesley gets the renewal forecast every other Monday by 3:00 pm. He takes it into the exec revenue call
at 3:30 pm, so don't be late with it. Next one is 12 Oct.

## What goes in

- All renewal opportunities with a close date in the current quarter (Q4 is 1 Oct to 31 Dec).
- One row per account exec (AE): number of opportunities (opps), then Commit, Best case and Pipeline
  in dollars, and a total. Use the forecast category on the opp as it stands. Don't go by the stage.
- Amounts are annual recurring revenue (ARR) as on the opp. Don't adjust for multi-year deals.
  Finance does that.
- Template is in `forecast/template`. My last one (28 Sep) is in `forecast/2026-09-28` if you want
  to compare.

## How I build it

1. Open `crm/opportunities.xlsx`. Everything in there is a renewal for this quarter, so no
   filtering needed.
2. Save-desk renewals are owned by the CS Save Desk queue user, so they don't roll up to a rep.
   Before you export, reassign them to the account exec on the account, export, then switch them
   back. Takes ten minutes.
3. Run the "Renewal forecast by owner" report and export it into the template. In the sheet view
   that's just the Opportunities tab grouped by Owner, then by forecast category.
4. Mail it to Wesley with two or three lines on what moved since last time.

## Other bits

- The account execs will ask you for their own numbers. Fine to send them their row.
- If an opp has no forecast category, ask the AE before you guess.
- Wesley likes the total at the bottom, not the top.
