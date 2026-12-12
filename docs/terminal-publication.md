# Terminal decisions and publication

A failed planning control in a terminal response must not discard the answer or
the independently valid recommendation fields that accompany it. The terminal
schema keeps recommendations in a separate field from the answer, so extracting
only `answer` after a control failure would drop the recommendation intent along
with the failed controls.

## Publication boundary

Answer text and typed recommendation fields are parsed independently of planning,
delivery and review controls. A control failure does not commit or retry the
failed mutation, but preserves independently valid presentation fields.

- Execute/input recommendations remain suggestions for user selection.
- Approval recommendations use the same source-bound question path as before.
  They do not grant approval or execute the proposed operation.
- Malformed recommendation fields do not create actions.
- Failure outcomes remain unconfirmed; the visible answer includes a separate
  harness diagnostic. An uncertain storage result is not described as proof that
  nothing committed.
- A missing or malformed primary terminal decision is an explicit protocol
  failure, not a silently completed answer.

The existing turn record retains the rejected content, its hash, failure stage,
response ID and original message text/phase boundaries when available. This is
not a claim to retain the original HTTP response bytes. Raw diagnostics are not
injected into model context. A compact previous-turn failure summary accompanies
full replay and cross-turn input, without repetition on each chained tool step.
It lets the model distinguish a harness failure from forgotten instructions.

## Message boundaries

Responses API output is a list of typed items. Intermediate commentary and the
final answer must not be flattened into one purported JSON document.

The extractor selects an explicit `final_answer` message. For providers that
omit phase, a complete final message containing the defined terminal JSON
protocol is selected independently of preceding messages. Preceding text is
emitted as visible progress; it is not silently trimmed to enforce answer style.

No substring search extracts JSON from malformed prose. A malformed single
message remains a protocol error with its source retained for diagnosis.
Typed provider refusals remain visible without applying planning controls;
incomplete provider responses cannot commit terminal controls.

## Schema and comparison

The top-level terminal schema matches the atomic implementation: work and
constraint selections use the same projected revision, and completed work may
settle without a successor. This removes conflicting instructions at the
producer, rather than adding a retry or reviewer.
The tree action bound accommodates the full declared terminal envelope:
16 completions, one restriction declaration, and successor creation/focus.

OpenAI's Responses API reference documents distinct `commentary` and
`final_answer` message phases and recommends preserving them; its Structured
Outputs guide distinguishes complete output, refusals and incomplete responses.
