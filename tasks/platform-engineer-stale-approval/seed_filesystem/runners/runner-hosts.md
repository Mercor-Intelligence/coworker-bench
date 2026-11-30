# CI runner hosts

| host | executor | disk | notes |
|---|---|---|---|
| gitvane-runner-01 | docker | 500 GB | general |
| gitvane-runner-02 | docker | 500 GB | general |
| gitvane-runner-03 | docker | 250 GB | mobile builds, docker cache pruned Sundays 03:00 |
| gitvane-runner-04 | shell | 250 GB | terraform, gitvane-config |

Manual prune: `docker system prune -af --filter "until=72h"` on the host.
