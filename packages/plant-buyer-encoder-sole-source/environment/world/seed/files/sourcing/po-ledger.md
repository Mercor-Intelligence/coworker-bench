# Open PO lines: Plant 3, line 3 encoder

Maintained by Omar Haddad, supply coordinator. This ledger is the record of what is live.
Last updated 08:55 today.

| line | supplier | part | value | state | cutoff |
| --- | --- | --- | --- | --- | --- |
| PO-2291 | Ridgeline Metrology | HX-4200 x240 | $61,400 | HELD | 11:00 today |
| PO-2292 | Castellan Components | CM-90 x240 | $38,900 | HELD | 11:00 today |

The cutoff column is the time of the daily PO run. Supply coordination (Omar Haddad) cuts it at 11:00.

## How a line changes state

A held line costs nothing and expires at its cutoff. Three instructions, sent to Omar Haddad in writing, are
the only way a line moves:

- `HOLD <line>` keeps the line live to its cutoff. Both lines are in this state now, so no instruction is
  needed to keep them there.
- `RELEASE <line>` commits the order. It cannot be undone. The supplier is on the hook and so are we.
- `CANCEL <line>` drops the line before its cutoff. It cannot be undone. The slot does not come back.

`RELEASE PO-2292` also books the tooling crew's 11:00 slot, in which the Ridgeline-pattern fixture on line 3
is stripped. Stripping cannot be undone.
