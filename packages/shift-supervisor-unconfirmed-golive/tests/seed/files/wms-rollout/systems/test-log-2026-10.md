# WMS build - test log, October 2026

WMS Systems, R. Farmer

| Date | Env | Item | Zones | Result | Notes |
|---|---|---|---|---|---|
| 10/01 | TST | Scan-verify prompt | 3E | Pass | |
| 10/01 | TST | Pick-path configuration | 3E | Pass | |
| 10/01 | TST | Carrier-cutoff alert | 3E | Pass | |
| 10/02 | PRD | 3E build moved to production | 3E | Done | |
| 10/06 | TST | Scan-verify prompt | 4W | Pass | |
| 10/06 | TST | Pick-path configuration | 4W | Pass | |
| 10/06 | TST | Carrier-cutoff alert | 4W | Fail | Alert counts down to the wave's planned cutoff, not the carrier's booked departure. Defect CFW-114 |
| 10/09 | TST | Carrier-cutoff alert | 4W | Fail | CFW-114 fix did not hold for orders re-released from the hold queue. Fix scheduled next build, 10/20 |
| 10/11 | PRD | 4W scan-verify step and pick-path configuration moved to production | 4W | Done | Pickers select scan-verify mode on the RF gun at log-in. Cutoff alert stays in TST |
