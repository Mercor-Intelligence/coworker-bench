# Retries v2 - rollout notes

T. Vance. Times UTC.

**9 Sep** - 10% cohort live 15:00. Day-one recovery +2.1 pts over control.

**11 Sep** - 25% live 14:30. Double authorizations since 9 Sep: cohort 0, control 2.

**14 Sep** - Corvane incident CVN-0914, 14:05-20:40. Corvane re-sent `authorization.approved`
webhooks for multi-capture merchants and the capture worker sent a second capture for each repeat.
1,206 orders captured twice, about $187k (counts from Corvane's CVN-0914 incident summary). Held at 25%.
Split of the 1,206: v2 cohort 301, control 905. Duplicate-capture rate in the window: v2 cohort
0.47%, control 0.48%. None of the 301 had a retry attempt in the window.

**15 Sep** - Corvane root cause analysis (RCA): their webhook queue replayed after a failover. Corvane refunding the second
captures from 16 Sep.

**16 Sep** - Checkout shipped a replay guard on the capture worker (CHK-612). 50% live.

**21 Sep** - 100% live. Control group retired.

**28 Sep** - Two-week check. Duplicate-capture rate since 16 Sep: 0.01%, same as the August baseline.
Double authorizations: 0 since 9 Sep (v1 ran about 3 a week). Recovery +2.4 pts.
