# coordinator

Runs the simulated day. It sits in front of every tool call the agent and the coworkers make.

| file | does |
|---|---|
| `runtime.py` | the clock, scheduled events, waking coworkers, delivering messages, sign-off |
| `middleware.py` | records each tool call, charges its simulated time, adds the time tools (wait, sign off), hides tools a caller may not use, refuses everything but reads once the agent's day is over |
| `day_end.py` | which app calls only read, so the agent may still make them after its day is over |
| `deliveries.py`, `mail_recipients.py` | who a sent mail or chat message reaches, and when they are woken to read it |
| `clock.py`, `completions.py` | the simulated clock, and things scheduled for a later simulated time |
| `vca_prompt.py` | each coworker's turn ("VCA" means virtual coworker agent): the task's coworker system prompt with this coworker's files, persona and instructions filled in, and the wake messages |
| `tool_audience.py` | which coordinator tools each caller may see |
| `utils.py` | helpers the other files share: the current UTC time, the text of a tool result, the gateway URL, the agents' working folder, writing JSON |
| `timeline.py` | a time-ordered log of the day, for debugging |
| `coworker_record.py` | the coworkers' turns as one record, read once the final snapshot is written, for the agent's transcript |
| `state/store.py` | the coordinator's files on disk, and launching a coworker's agent loop |
| `config/`, `agents/`, `events/`, `checkpoints/` | the shapes of its settings, coworkers, events and records |
