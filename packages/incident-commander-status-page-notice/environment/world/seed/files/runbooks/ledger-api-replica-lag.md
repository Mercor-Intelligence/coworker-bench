# Runbook: Ledger API replica lag

1. Check replication lag on the dashboard (ledger-api-replicas).
2. Above 60s for more than 5 minutes pages the DBA on call.
3. A connection pool restart on the primary clears most lag spikes.
4. If lag recurs after a restart, open an incident and tell the support lead.
5. The permanent remedy for repeated lag is the move to the new cluster (see CHG-4417).
