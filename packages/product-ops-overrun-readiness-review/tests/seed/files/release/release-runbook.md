# Carrier Portal release runbook

Owner: Product Operations. Last reviewed 2026-06-30.

## Roles

| Role | Who | Covers |
|---|---|---|
| Product operations lead | Gabriel Archer | Readiness review, readiness checklist, launch settings, go/no-go |
| Support | Austin Alvarez | Support readiness |
| Billing | John Clark | Billing readiness |
| Documentation | Tim Wallace | Release notes |
| Product security | Javon McCoy | Security sign-off |
| Release Engineering | release-eng@tessaline.example | Deploy |

## Readiness review

Held the day before the deploy, in the release's review channel. Each area owner reports status and
the readiness checklist is updated.

## Go/no-go

- Go/no-go is posted in #cp-release.
- Release Engineering deploys on a posted go. With no go posted, the deploy does not start.

## Launch settings

`launch-settings.yaml` in the release folder holds the production settings the deploy applies.

## Release notes

Published on the help site when the deploy finishes.
