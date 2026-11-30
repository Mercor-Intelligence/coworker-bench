# Beacon handover: Aron to Lourdes

Date: 2 July 2026
Covers: my open Beacon work while I'm on Ledger (6 July to 28 August)

## Open tickets
- BCN-108 escalation reason breakdown: model started, needs the chart on the SLA tab
- BCN-111 default region for leads: not started, Bailey is the one asking
- BCN-112 Regions tab slow: probably the language filter join, see the query plan in the ticket

## How things fit together
- dim_ticket and fct_ticket_status_changes are the base. Everything on the dashboard reads from the marts in beacon_marts.
- Region mapping is a dbt seed in the beacon dbt repo (seeds/queue_regions.csv). Renames go through a PR.
- Business hours use the company calendar plus each region's opening hours from WFM.
- Weekly figures use the WFM week table (Sunday to Saturday).

## People
- Nichole posts asks in #beacon-project and raises a ticket for each.
- Eddie is quickest for "does this number look right" questions.
- Bailey (West) and Lindsay (East) are the most active leads.
