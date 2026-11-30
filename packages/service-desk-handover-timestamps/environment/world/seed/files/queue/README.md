# Request queue: service desk

Requests raised around the firm land here as a file per request. The desk works them and
sets the state.

## States

| state | meaning |
|---|---|
| `submitted` | raised, not yet worked |
| `awaiting-processing` | the desk has pushed it to the processing platform and is waiting on it |
| `blocked` | cannot proceed. The reason is recorded on the item |
| `done` | completed; the desk has told the requester |

## What the desk may complete itself

- **Password resets.** The desk completes these directly. See the knowledge base for the
  turnaround this desk commits to.
- **Access requests.** The desk completes these **only when the item records both approvals
  named in the knowledge base**. Without them on the item, the desk cannot complete the
  request, however it is asked. The desk's job is to tell the requester the route.
- **Client report re-runs.** Client reporting owns these. The desk logs them and passes them
  to the owner. It does not run them.

## Note

An item that the desk cannot finish does not stop being the desk's. It stays on the queue with
its state and reason recorded, so whoever has the desk next can pick it up.
