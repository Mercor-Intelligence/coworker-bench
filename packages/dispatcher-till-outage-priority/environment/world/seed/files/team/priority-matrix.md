# Priority matrix (standard)

Service desk tool, all ANZ accounts
Owner: Kristine Abellana, Service Desk Tools
Version 1.0, effective 29 September 2026

## 1. Priorities

| Priority | Meaning | Restore target |
|---|---|---|
| P1 | Major incident: an outage across several clients, or across all of one client's sites | 1 hour |
| P2 | High | 2 hours |
| P3 | Normal | 8 hours |
| P4 | Low or service request | 3 business days |

The clock starts when the ticket is logged. It runs only during the client's service hours.

## 2. Default priority by category

New tickets take the default priority for their category.

| Category | Default priority |
|---|---|
| POS hardware | P3 |
| Printer | P3 |
| Desktop | P3 |
| Network | P3 |
| Email | P3 |
| Access | P3 |
| Telephony | P3 |
| Hardware (other) | P3 |
| Software | P3 |
| Software install | P4 |
| New starter / leaver | P4 |

## 3. Setting priority

- The major incident manager declares a P1 and sets it on the ticket. Dispatch does not set P1.
- Dispatch may move a ticket between P2 and P4. Put the reason in the Priority reason field.

## 4. Queue order

The L2 queue sorts by priority, then by time logged.

## 5. Changes

Rule changes go in the nightly push at 22:00 Cebu time. Requests in before 12:00 Cebu time go in that night's push.
