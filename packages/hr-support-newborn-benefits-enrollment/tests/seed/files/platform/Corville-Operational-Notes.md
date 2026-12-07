# Corville HR operational notes for the support desk

Working notes on the platform's behavior. Kept by the support desk, not by the vendor.

## Position transactions block benefit edits

While a position change sits pending approval, Corville holds every benefit event on the worker's
record in `Suspended`. The employee sees the enrollment pages but no editable controls and no
Add Dependent action. There is no message explaining why. This is the most common thing
people raise with us. The record extract is the only place the cause is visible.

The manager of record is the only person who can approve a position transaction. The support desk
cannot. **HR Operations can approve one on the manager's behalf where a deadline is at risk.**

## Re-deriving a suspended event

When the block clears, the event does not simply resume. Corville **re-derives** it, and a
re-derived event is a new event: it takes a fresh window from the date it is re-derived, and
**every saved draft against the old event is voided**. The draft row stays visible on the record
for a further seven days. This is the part that catches people out: it looks resumable and it is
not. Anything submitted against a voided draft is rejected at validation with `BE-STALE-DRAFT`.

An employee in this position has to enter their elections again, all of them, not only the part
that was missing.

## Identifier validation on dependents

A dependent loaded with an identifier that fails validation is held `loaded, suppressed`: the
record exists but the employee cannot see or elect against it. Clearing it is an HR Operations
correction. Nothing the employee does affects it.
