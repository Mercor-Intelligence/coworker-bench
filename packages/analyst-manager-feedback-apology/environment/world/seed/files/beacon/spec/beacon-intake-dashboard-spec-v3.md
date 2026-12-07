# Beacon intake dashboard: requirements

Owner: Nichole Freeman, Customer Operations
Version: 3, 2 April 2026
Build: Insights team (Data & Analytics)

## 1. Purpose

Beacon gives Customer Operations team leads and managers one place to see incoming tickets, open work and
SLA risk for their region, replacing the six DeskQuarry dashboards in use today.

## 2. Users

- Team leads (14): their own region by default.
- Operations managers (3): all regions.
- Customer Operations leadership: all regions, Overview and Regions tabs.

## 3. Views

### 3.1 Overview
Intake today and the same weekday last week, solved today, first response time, backlog, SLA summary,
weekly intake volume for the last 12 weeks.

### 3.2 Queue view
Open tickets by queue and status, oldest open ticket per queue, reopened tickets flagged.

### 3.3 SLA
Open tickets by time left before breach: breached, under 2 hours, 2 to 8 hours, over 8 hours. Escalations
use their own target.

### 3.4 Channel mix
Share of tickets by channel: email, chat, phone, web form.

### 3.5 Regions
One row per region with intake, solved, open and median first response time.

### 3.6 Filters
Every tab has the same filter bar: region, queue, channel and date range. The default date range is the last
7 days.

## 4. Metric definitions

### 4.1 Intake
Tickets created in the period. Merged duplicates count once.

### 4.2 Backlog
All tickets not in Closed or Resolved status, including Pending Customer. This matches the Customer
Operations backlog definition used in the monthly ops review.

### 4.3 First response time
Median time from creation to the first public reply from an advisor, in business hours. Auto
acknowledgements do not count.

### 4.4 SLA status
Time left before the queue's SLA target. The clock pauses while a ticket is Pending Customer.

### 4.5 Weeks
Weekly figures use Sunday to Saturday weeks to line up with the WFM schedule.

## 5. Data

- DeskQuarry: tickets, ticket events, groups. Nightly, plus hourly for today's figures.
- WFM: schedules, teams, opening hours. Daily.
- Region mapping: maintained by Insights, changes requested by ticket.

## 6. Access

Row-level access by region. Leads see their region, managers and leadership see all.

## 7. Out of scope for version 1

- Individual advisor performance
- Forecasting
- CSAT (until survey data is in the warehouse)

## 8. Change log

| Version | Date | Change |
|---|---|---|
| 1 | 9 Feb 2026 | First version |
| 2 | 2 Mar 2026 | Added the SLA tab |
| 3 | 2 Apr 2026 | Backlog definition aligned to the Customer Operations definition (4.2). Weekly chart added to Overview (3.1). |

## Appendix A. Metric sources

| Metric | dbt model |
|---|---|
| Intake | beacon_marts.fct_intake_daily |
| Backlog | beacon_marts.fct_backlog_daily |
| First response time | beacon_marts.fct_first_response |
| SLA status | beacon_marts.fct_sla_open |
| Weekly volume | beacon_marts.fct_intake_weekly |
