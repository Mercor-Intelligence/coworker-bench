# app_kit

What every app shares: how a tool answers, who is calling, what an argument may hold, and how
concurrent callers are kept from losing a write.

## A tool answers with the result envelope

A tool is a function that returns its answer, a pydantic model, or raises `Refusal(code, message,
field=...)`. `@kit_tool(data=Model)` makes it a tool and `register(mcp, fn)` adds it to the server,
with the envelope around `Model` as its output schema.

```python
from app_kit.inputs import IdArg, NonBlank, Text
from app_kit.tool import Refusal, kit_tool, register


class Posted(BaseModel):
    id: str
    changed: bool


@kit_tool(data=Posted)
def post(channel_id: IdArg, text: Annotated[Text, NonBlank]) -> Posted:
    if not allowed(channel_id):
        raise Refusal("not_found", f"Channel {channel_id} not found", field="channel_id")
    return Posted(id=store(channel_id, text), changed=True)


register(mcp, post)
```

- A call that took effect answers `{"ok": true, "data": {...}, "error": null}` as structured content.
  Its text is the JSON of `data`, or `render(answer)` when the tool gives `render=` (a long read the
  agent reads better as text).
- A call that did not answers `{"ok": false, "data": null, "error": {"code", "message", "field"}}`,
  as an error result whose text is `Error (<code>): <message>`. The codes are
  `world_contract.envelope.ErrorCode`.
- Any other exception is `internal`, with a message that names only the exception's type.
- A bad argument is refused before the body runs: `invalid_input` (or `too_large` over a cap), with
  the argument in `field` (`EnvelopeValidationMiddleware`, added by `register`).
- A write's `data` carries `id` (what it created or changed) and `changed` (false when nothing
  changed). The world reads them through `world_contract.envelope.outcome`.
- A tool that shows an image returns `Picture(data, image_bytes, mime_type)`. The envelope carries
  `data` (which file, its format and size); the image follows the text as an MCP image block.

A synchronous body runs one call at a time; an async body is awaited as it is.

## Who is calling

The coordinator stamps the caller's actor id on every call to chat, calendar, mail and code as a
top-level `caller_actor_id` argument. `CallerMiddleware` takes it off before the tool's arguments
are checked, so no tool shows it, and binds it for the call: `current_actor_id()`,
`require_actor_id()`. A call with no stamp is refused `no_caller`, and so is one whose id the app's
`known(actor_id)` rejects. The world's own ids (`coordinator`, `coordinator__<source>`) are always
known (`is_world_actor`). `calling_as(actor_id)` binds a caller by hand, for tests.

## What an argument may hold

`app_kit.inputs` holds argument types that check a value before the tool runs: `Text` (long text,
at most `LIMITS.text` characters, no control characters but tab and newline), `Line` (one line, at
most `LIMITS.line`), `NonBlank`, `Email`, `IdArg` (an id: not empty, not blank, no control
characters, at most 256 characters). Their caps appear in the published input schema as
`maxLength`.

## Concurrent callers

- **One call at a time.** `run_one_at_a_time(fn, ...)` runs a sync tool in a worker thread, after
  every earlier call in the app has finished. Without it, two calls that read and then rewrite the
  same file lose one of the writes. A call whose caller gave up while it waited never runs.
- **Files saved whole.** `write_text`, `write_bytes` and `write_json` write to a temporary file in the
  same folder and rename it over the target, so a reader sees the old file or the new one, never
  part of one.
- **Edits by position against an old view are caught.** `LastSeen` remembers the layout of a file
  each caller last saw, so an edit by position (a spreadsheet's tab index) can be refused when the
  layout has moved.

`import app_kit` needs only the standard library. `app_kit.tool`, `caller`, `inputs` and the
middlewares need fastmcp and pydantic, which every app has.
