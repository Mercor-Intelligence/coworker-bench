# INC-2291 - fraud-rules velocity check not applied

- Opened: 2026-10-12 16:30 by Dawid Jasiński (site reliability engineer on call)
- Status: resolved, postmortem pending
- Service: payments/fraud-rules

## Timeline (CEST, Monday 12 Oct 2026)

| time | what |
|---|---|
| 16:10 | Merge request (MR) !1874 merged to main in payments/fraud-rules and deployed by the pipeline |
| 16:30 | Grafana alert: velocity rule hit rate dropped to zero for fuel-station merchant category codes (MCCs) |
| 16:31 | Dawid paged, confirms the rule is not firing |
| 16:34 | Revert MR !1876 merged and deployed. The rule fires again |
| 16:45 | Fraud operations checked the affected payments |

## Impact

212 card payments between 16:10 and 16:34 were scored without the velocity rule. All other fraud
checks ran. Fraud operations reviewed the 212 on Monday afternoon and found no fraudulent transactions.
No payments were lost or declined in error.

## Notes

- MR export: `mr-1874.json` in this folder.
- Cause and corrective actions: for the postmortem.
