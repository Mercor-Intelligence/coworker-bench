# Payment retries v2: design

Author: Teodora Vance
Reviewers: Rafael Okonjo, Jonah Pettersen
Status: Approved 30 July 2026

## 1. Summary

Retry soft-declined card authorizations on a schedule chosen by decline code, and send every attempt
for a payment intent to Corvane under one idempotency key.

## 2. Background

v1 retries soft declines (codes 05, 51, 91) at fixed 1h / 6h / 24h intervals. Each attempt goes to
Corvane as a new authorization with idempotency key `<payment_intent_id>:<attempt_no>`. When an attempt
times out on our side but succeeds at Corvane, the next attempt carries a new key and Corvane
authorizes again. PAY-1840 tracks these double authorizations (about 3 a week in Q2).

## 3. Schedule

| Decline code | Meaning | v2 schedule |
|---|---|---|
| 51 | Insufficient funds | 24h, 72h |
| 91 | Issuer or switch unavailable | 15m, 1h, 4h |
| 05 | Do not honor | 24h |

Hard declines are not retried. At most 3 attempts per payment intent.

## 4. Idempotency

Every attempt for a payment intent sends `Idempotency-Key: <payment_intent_id>`. Corvane returns the
original result for a repeated key for 30 days, so an attempt after a timed-out success gets the
existing authorization back instead of a new one.

Capture is unchanged: one capture request per authorization, sent by the capture worker (Checkout).

## 5. Rollout

Merchant-hash cohorts at 10%, 25%, 50% and 100%, with the remaining merchants as a v1 control group
until 100%. Tracked: recovery rate, double authorizations, duplicate captures, disputes.

Notes in `rollout-notes.md`.

## 6. Out of scope

Webhook handling and the capture worker.
