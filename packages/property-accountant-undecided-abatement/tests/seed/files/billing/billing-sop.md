# Billing SOP - 1150 Harlow Street

Calloway Pierce Property Services - Accounting. Last reviewed 2026-01-08.

1. **Scheduled run.** Monthly rent invoices issue on the 23rd (or the prior business day) at
   15:00, from `billing/<month>/rent-roll-batch.csv` as the file stands at 15:00. One line per
   occupied suite.
2. **Line contents.** Base rent per the rent roll, with any escalation effective on or before the
   1st of the billed month; the monthly common area maintenance (CAM) estimate; any CAM reconciliation true-up scheduled for
   that month; total.
3. **Variance note.** Each batch carries a short note in the same folder reconciling the batch
   total to the prior month's issued register.
4. **Concessions and abatements.** Entered in `billing/credits/pending-credits.csv` with the
   written approval reference. Entries post to the tenant ledger at the nightly sync.
5. **Manual run.** The billing supervisor runs corrections and held lines at 17:00 on run day.
6. **Issued invoices** are not voided or reissued. Corrections go by credit memo on the next
   cycle.
