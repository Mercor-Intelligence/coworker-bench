# Lobbydesk - admin how-to

Dowel IT. Last updated 12 March 2026 (Scot Alvarado).

Lobbydesk is our visitor system. Hosts register visitors in Lobbydesk. The office admin approves
requests, and the check-in iPad at reception signs visitors in on the day.

## Where things are

- `Lobbydesk.xlsx` holds the location settings (Location tab), visit requests waiting for approval
  (Pending approval tab) and approved visits (Upcoming visits tab). It is the export/import sheet
  IT set up for Lobbydesk, which syncs with it every few minutes.
- `Templates/` holds the emails Lobbydesk sends. Placeholders in braces, such as `{host_name}`, are
  filled in for each visit.

## Approving a visit request

1. Open the Pending approval tab.
2. Check the visitor, host, date and purpose.
3. Change Status to `Approved`, or to `Declined` and tell the host why.

Approved requests move to Upcoming visits at the next sync. Requests not approved by 17:00 the day
before the visit are cancelled automatically and the host is told.

## Emails Lobbydesk sends

- **Arrival email:** to the visitor at 18:00 the evening before the visit. Visits on a Monday get it
  at 18:00 on the Sunday before. Lobbydesk uses the template named on the Location tab.
- **Host notification:** to the host by email and chat when the visitor checks in.
- **Visit cancelled:** to the visitor when a host or admin cancels.

## Editing a template

Open the template in `Templates/` and edit the text. Keep the placeholders you need. The change
applies to every email Lobbydesk sends after the next sync, including ones already scheduled.

## Check-in iPad and badges

The iPad runs the Lobbydesk kiosk app and prints badges on the reception badge printer. If the
printer is offline, the iPad still signs visitors in. Write a paper badge for them.

## Help

Lobbydesk support: support@lobbydesk.example. Dowel IT: it@dowel.example.
