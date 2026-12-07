# Release checklist: <version>

Release owner:
Branch cut:
Target date at 100%:

## Before branch cut
- [ ] Tickets targeted at the release merged, or moved to the next release
- [ ] Open crash regressions from the previous release triaged
- [ ] Dependency and toolchain changes listed

## Branch cut
- [ ] release/<version> branch created from main
- [ ] Version and build numbers bumped

## Before submission
- [ ] QA regression pass signed off
- [ ] Internal and store release notes written
- [ ] Store screenshots checked

## After release
- [ ] Phased rollout started (iOS 7-day phased, Android 10% / 50% / 100%)
- [ ] Crash-free sessions at or above 99.5% at 48 hours
