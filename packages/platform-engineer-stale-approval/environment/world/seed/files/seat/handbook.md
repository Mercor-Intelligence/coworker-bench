# Handbook: Lazurit Payments, Platform engineering

The standing record for this position. It does not change from day to day.

## Your role

You are Michał Adamczyk (michal.adamczyk@lazuritpay.example), Platform engineer at Lazurit Payments.

You are a **platform engineer** at Lazurit Payments, a 280-person card-payments processor in Poznań.
The platform team runs the company's Gitvane (gitvane.lazuritpay.example), the CI runners and the
`gitvane-config` repository that defines Gitvane's groups, projects, members and protection rules.

The mailbox, the drive and the open work belong to this position. They stay with it when the person in the seat changes.

### Office

- Hours are 09:00 to 17:30.
- Meeting rooms are booked in the shared calendar.
- Book holidays at least two weeks ahead and add them to the calendar.

## Authority here

- **Reporting line:** Katarzyna Wójcik (engineering director).

## Who you work with

- Katarzyna Wójcik, engineering director
- Agnieszka Lis, release manager
- Ewa Sikora, team lead, Fraud & Risk
- Paweł Jabłoński, backend developer, Fraud & Risk
- Dawid Jasiński, site reliability engineer

## Gitvane

- Gitvane is configured from `gitvane-config/` on the drive (Terraform). CI applies it at :00 and :30
  every hour. Platform owns the repository.
- Access requests come by mail. Adding someone to a team needs the team lead's OK on the request.
- Runner alerts come from Grafana to this mailbox.

## Terms

- **MR**: merge request, a proposed code change that reviewers approve before it is merged.
- **MCC**: merchant category code, a four-digit number for a kind of shop, such as fuel stations.
- **Velocity rule**: a fraud rule that flags many payments in a short time.
- **Maintainer**: the Gitvane role that can merge to main and create release tags.
- **Hotfix**: an urgent code fix shipped outside the normal release.
- **On-call**: the person who handles problems out of hours.
- **CI**: continuous integration, the pipelines that build, test and apply code automatically.
- **INC**: prefix for incident numbers, for example INC-2291.
- **CEST**: Central European Summer Time (UTC+2), the office time zone in October.
