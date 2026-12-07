# Print-run schedule: how it is built

1. For each title, take the confirmed press date, bind/finish days and freight days from the
   printer's latest slot confirmation (`printer/`).
2. Warehouse arrival = press date + bind/finish days + freight days (calendar days).
3. Retail distribution needs 21 days, so a title makes its on-sale date if warehouse arrival is on
   or before on-sale minus 21 days.
4. Proofs must be signed off (`production/proof-status.md`) at least 5 days before the press date.
5. The update is saved as `schedule/spring-2027-print-schedule-<date>.md`: a per-title table (press,
   arrival, days of margin, proofs), and a line saying whether the on-sale date holds.
