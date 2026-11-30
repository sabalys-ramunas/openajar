# Workflows

The contract for workflows: what one is, how it starts, what its steps do, what a run records, and
what crosses the node channel. It is additive under `docs/PROTOCOL.md` v1. The core wins, and
The hosted edition's contract mirrors this file.

A workflow and a routine are the same thing. The panel says routine. A workflow is a trigger, then
steps, then what happens with the result. It is built on what already exists: triggers are events
routes and schedules (`src/openajar/events/`, `src/openajar/runner/schedules.py`), a run is a runner
`Run` of kind `workflow`, and an action step is an ordinary flow or connector run. There is no
second engine.

## Definition

The part a person or an agent writes, and what a developer's file holds (JSON or YAML):

```json
{
  "id": "harbor.routine.invoice-reminders",
  "name": "Invoice reminders",
  "workspace": "harbor",
  "trigger": { "kind": "schedule", "cron": "0 9 * * 1-5", "label": "every weekday at 09:00" },
  "steps": [
    { "id": "find", "kind": "action", "label": "find overdue invoices",
      "operation": "harbor.xero.overdue", "inputs": {} },
    { "id": "each", "kind": "loop", "label": "for each invoice", "item": "invoice",
      "over": "{{find.invoices}}",
      "body": [
        { "id": "remind", "kind": "action", "label": "send a reminder",
          "operation": "mail.send@harbor/mail",
          "inputs": { "subject": "Invoice {{each.number}}", "body": "It is {{each.days}} days overdue." },
          "send": { "list": "list.harbor.customers", "to": "{{each.email}}" } }
      ] }
  ]
}
```

`id` is optional when creating: the node makes `<workspace>.routine.<slug of name>`. An id is a flow
id, so the switch, the panel's list and `flow:<id>@<version>` all work, and it may not equal a saved
flow's id. A step id is `[A-Za-z0-9_-]{1,40}`, unique in the workflow, and never `trigger`.
`version` is the content hash of the definition (`sha256:...`, as for flows). `revision` is the
count of versions saved, for showing a person.

Limits on the shape: 100 steps in all, loops nested at most 2 deep, branches at most 8 deep. These
bound the definition and the run's record. They do not limit how often a workflow runs.

Saving accepts an unfinished definition (a step with no operation yet). Turning it on does not. A
safety rule (below) is refused on every save, finished or not. Errors carry
`problems: [ { target, code, words } ]`, where `target` is a step id or `trigger` and `words` is a
sentence for a person. `code` is one of the codes named in this file. A `site_change` adds `not_a_read`
(a draft or commit endpoint), `not_a_site_api`, `too_often` and `unknown_operation` on the trigger, and
`bad_trigger` for a list, key or params the endpoint does not have.

## Triggers

`RoutineTrigger`: `kind` is `schedule`, `webhook`, `email`, `page_change`, `site_change` or `manual`,
with an optional `label` (the words a person reads).

| kind | fields | how it arrives | fields it gives steps |
|---|---|---|---|
| `schedule` | `cron`, `timezone?` | a route's cron `Schedule` | `when` |
| `webhook` | none in; `hook` out | signed POST, relayed (see below) | `body`, and each top-level JSON key, all untrusted |
| `email` | `lane` (a mailbox id), `from?`, `subject?`, `unseen_only?` | the node polls IMAP, dialing out | `from`, `subject`, `body`, `id`, all untrusted, and `in_reply_to_run`, the node's own finding |
| `page_change` | `lane`, `url`, `watch?: { locator, read, every_s }` | a route's watch `Schedule` | `url`, `count?`, and `what` (untrusted) |
| `site_change` | `operation`, `params?`, `list`, `key`, `every_minutes` | an interval `Schedule` reads a Site API endpoint, and a route's event carries what changed | `added`, `removed`, `changed` (lists of rows, all untrusted), `count`, `count_added`, `count_removed`, `count_changed`, `truncated` |
| `manual` | none | a person or an agent runs it | what the run was given: a person's values are trusted, an agent's are untrusted |

`from` and `subject` filter on an exact, case-insensitive substring, and `unseen_only` leaves out mail
already marked read, all on the node. They choose what the owner wrote them to choose, and a `from` is a
sender's claim, not proof of who wrote. A filter is not a trust decision: a message that matched one is
still a stranger's text, so a forged `From` that matches gains nothing.

`id` says which message it is, as `mail_read` takes it. `in_reply_to_run` is the run a message answers, or
empty. The node works it out (see "Replies" under "Sending to people") and no field a sender wrote can set
it, so it is trusted and a branch may read it. A manual run's value for it counts as any manual value does.

**No public port on a node.** A webhook reaches a node only through the controller or the cloud,
which relays the exact bytes and headers (`hook_relay`) from `POST /hooks/{node_id}/{token}`. Mail
is polled by the node, outbound only, beside the scheduler and never in its tick: one read of a mailbox at a
time, so a slow server holds up only that mailbox. A node with no controller has no webhook trigger.

**Webhooks are signed and replay-safe.** The node makes the secret and shows it once. The sender
signs `X-Agentos-Signature: sha256=HMAC(secret, timestamp + "." + body)` and sends
`X-Agentos-Timestamp` (unix seconds, within `max_skew_s`, default 300) and optionally
`X-Agentos-Delivery`. The node verifies. The cloud never holds the secret, so it cannot forge a
delivery. The event is keyed by what was signed, so a captured request replayed, even under a new
delivery id, starts nothing. `RoutineHook { url, secret_hint, last_received_at }`: the node returns
`{ token, secret_hint }` and, once, `secret`. The cloud builds `url` from `token`.

### `site_change`

"When a new order appears, do this": a routine that starts when the answer of a Site API endpoint changes.

```json
{ "kind": "site_change", "operation": "connector.harbor-supplier.open_orders@harbor/supplier",
  "params": {}, "list": "orders", "key": "number", "every_minutes": 15 }
```

`list` is the output that holds the rows. `key` is the field that says which row is which. `params` are
the endpoint's input. All of them are literals, like every trigger's own fields.

**A check is an ordinary read.** A schedule of kind `every` runs the endpoint on its surface, under the
grant of whoever saved the version that is live, so pace, holds, a freeze, health and Ask me first all
apply, and each check is a run with its cost like any other. A watch follows the active version: it pins
none. Its read goes to the site, never to the HTTP cache, and a good read fills that cache as any run does.

**What starts a run.** The node compares each good read with the last one it kept (the baseline):

- The first read is the baseline. It starts nothing.
- A read that failed starts nothing and keeps the baseline. That is any failure: a held lane, a pace
  refusal, a freeze, a broken endpoint, a schema violation, `empty_result` under `expect.min_items`, a
  read in which no row has its key, or a key that is private now. The next good read is compared with the
  baseline as usual, so a row that arrived in the meantime starts one run, and what came and went in the
  meantime starts nothing. When that read comes depends on the failure:
  - Most failures pass by themselves, and the next check reads again. That goes for a held lane (a site's
    own 401 holds one), a rest (a site's own 429), a pace refusal and `empty_result`.
  - A failure on the contract leaves the endpoint broken on its surface: a locator that no longer resolves,
    a schema violation, or a `read_json` body of the wrong shape. With no params the first one does it. With
    params it takes a second set of params failing the same way, so until then the next check reads again.
    A site's bad moment (a 5xx, a request that did not come, a slow body) only degrades the endpoint, and
    takes three runs in a row to break it. The schedule of a broken endpoint skips its slots and the watch says it is
    waiting, so nothing is read until a person activates a repaired version or clears its health. Only
    then is the next read compared, however long ago the site came back.
- **Two reads in a row.** A read that would remove half or more of the rows known is not believed on its
  own, whatever `expect` says, because a site that broke looks just like it. Nothing starts and the
  baseline stays, and the node keeps the keys that read lost. A row is removed only if both reads say it
  went. Rows the next read lost that the first did not are not removed: they stay in the baseline, and
  go by the same rules from the read after that. If the rows come back, or that read fails, nothing is
  removed.
- **A read that may not hold every row calls nothing removed**, because a row it does not hold looks like
  one that went. That is a list cut at `max_items` (its own `total` is over its `count`), a list the output
  cap trimmed, or a read in which any row has no key. Those rows stay in the baseline, so they are not new
  when they come back. A value clipped at its `max_chars`, or another list of the endpoint being cut, says
  nothing of this one, though the run's `truncated` is true then too.
- Anything else that differs starts one run, and that read is the new baseline.

Turning the workflow off forgets the baseline, so turning it on again does not replay the time it was
off. So does a change of what is read: another endpoint, surface, list, key or params, another lane or
account behind the surface, or a new version whose rows have another shape. The next read is then a first
read, so a changed output schema never looks like every row changed. An activation that leaves the shape
alone keeps the baseline.

**Rows.** A row in `added` or `removed` holds the endpoint's declared fields and `row_key`. A row in
`changed` also holds `what_changed` (field names) and `was_<field>` for each of them. `{{each.number}}`,
`{{each.row_key}}` and `{{each.was_total}}` read them in a loop. Only declared fields are compared, and a
row's place means nothing, so a re-sorted table starts nothing. A row with no key is left out and counted
(`watch.skipped`), and it may be a known row that lost its key, so a table with such a row removes nothing
until every row has one. Of rows with one key, the one kept is the first by its values, not by its place.
That is a duplicate, and a duplicate holds nothing back. A value is clipped at 300 characters, though a
change past the clip is still seen.

A private field shows as `(hidden)` wherever a row goes, and `what_changed` still names it. A private
field cannot be the `key`, because a key is shown. That holds across versions: activating a version that
makes the key of a watch that is on private is refused, naming the routine. If one gets through, every
read of it fails (`private_key`), so none of its values reach the baseline or an event.

**Limits, checked at save.** `every_minutes` is at least 5, at least the endpoint's `cache_s`, and at most
a week. A watch alone may use at most half of the endpoint's `per_hour` and `per_day`, and may not check
inside its `min_gap_minutes`. Only one check runs at a time: one that would overlap is skipped, and a node
back from a day off checks once. An event carries at most 100 rows of each list, and what fits in one
event, sorted by key. Past that `truncated` is `true`, the `count_*` fields stay true, and the rows left
out are not sent later.

**The baseline** stays on the node, in `runner.db`, and goes with the workflow. It holds the declared
fields of at most 2000 rows and 2 MB. A longer list is a failed read that says so. So is a read that would
leave more than that with the rows it keeps from before, as a cut list that has been growing does:
nothing starts, no row is dropped to make room, because a dropped row would look new when it came back.
Turning the workflow off and on again starts over. While a drop waits for its second read the node also
keeps the keys that read lost, which are never more than the rows it knows. A private field is held as a
keyed digest of its value, never the value. None of this is in a view, report or event: `workflows_catalog`
carries metadata only, and what a run shows on the node is the rows of that one change, like any trigger's
data. Off the node a run says how many rows there were ("What leaves the node").

**A person's view.** `watch` on the workflow says how it stands, and why it stopped, in plain words. A
paused API stops the watch until it is activated, and removing an API or dropping an endpoint is refused
while a watch uses it, as for a schedule or a step. A freeze stops the schedule and the route, and the owner
starts them again.

**A watched endpoint stays a read.** Save and turning on check that it is one. Activating a version in
which it would no longer be (an input step, a declared draft or commit) is refused while a watch that is on
reads it, naming the routine. A watch that is off holds nothing back, and turning it on checks again. Right
before each check the node looks at the effect once more, whatever changed it (`pay`, say): one that is not
`read` is not fired, and the watch says it stopped and why. It carries on by itself once a version that
only reads is active.

## Steps

Every step has `id`, `kind` and `label` (a phrase that fits the sentence).

| kind | fields | does |
|---|---|---|
| `action` | `operation`, `inputs`, `send?` | runs a flow, a connector operation or `mail.send` |
| `branch` | `when { left, op, right }`, `then`, `otherwise` | takes one arm |
| `wait` | `amount`, `unit: minutes \| hours \| days` | waits, durably, holding no lane and no slot |
| `loop` | `over`, `item`, `body` | runs `body` for each item, one at a time, at most 1000 |
| `ask` | `question`, `on_no?: stop \| continue` | asks a person; gives `answer` (`yes_no`) |
| `notify` | `message` | tells the owner; reaches no one else |
| `stop_if_replied` | `after` | stops chasing whoever answered what the `mail.send` step `after` sent |

`operation` is a literal: `<flow id>`, or `<flow id>@<lane or surface>` when its lane is a pattern
or it is a connector (`connector.reddit.post_text@biz-a/reddit`, `mail.send@harbor/mail`). In a
template it may be `tag:<tag>`, resolved when the template is used. A saved workflow holds no tags.

`when.op` is `is`, `is_not`, `contains`, `more_than`, `less_than`, `is_empty` or `not_empty`.
`when.right` is a literal. `more_than` and `less_than` need numbers on both sides, or the step fails.

`on_no` defaults to `stop`: the run ends `cancelled`, and what ran before stands. An answer never
stands in for a later step's own authorization. A question nobody answers in time fails the step
(`ask_expired`), which can be retried.

A failed step stops the run. There is no failure arm yet.

## Data between steps

A reference is `{{step.field}}`, and only that. `trigger` names the trigger, and a loop's id names
its current item: `{{each.number}}`, or `{{each.value}}` for a list of plain values.
`RoutineField { key, label, type, untrusted?, rows? }`, with `type` one of `text`, `number`, `date`, `list`
or `yes_no`. An operation's `produces` lists its fields. A list's item fields are the fields keyed
`<list>_<field>`, so `invoices` has `invoices_number`, read in a loop as `{{each.number}}`.

A field that is exactly one reference keeps its type. Anything else is text. Substitution is one
pass: a value that happens to contain `{{...}}` or `${...}` is text, and is never read again.

A reference may only look back: at the trigger, at earlier steps on its path, and at the loops
around it. Anything else is refused (`bad_reference`).

**Trust.** `untrusted` follows the value, and is decided by the node, never by the definition:

- Every webhook field, and every email field a sender wrote, is untrusted. So is a page's text, every row
  of a `site_change`, a manual run's values from an agent, and `{{person.name}}` for someone who came as a
  lead.
- A connector's `untrusted_fields` are untrusted, at save and again on the value at run time.
- A plain flow's output is untrusted unless a version the human owner saved says otherwise
  (`operation.produces[].untrusted: false`). An agent's mark counts for nothing.
- An `ask` answer is a person's, and a step's status and `in_reply_to_run` are the node's: all are trusted.

Untrusted data **may fill** an action's inputs, a `notify` message and an `ask` question.
Untrusted data **may never decide**. These refuse it at save and again at run time
(`untrusted_decides`):

- `branch.when.left` and `loop.over`
- `send.to`
- an input that names a target: a param used in a step's `url` (a `navigate`, a `readback`), or a
  param the operation marks `target`

One thing a loop may go through though it is untrusted: a list the node built of a site's rows
(`RoutineField.rows`), which today means `{{trigger.added}}`, `{{trigger.removed}}` and
`{{trigger.changed}}`. That the row is new or gone is the node's own finding, so the loop follows no
instruction of the site's. Every field of every row stays untrusted, and the list stays untrusted
everywhere else: a branch cannot read it, and an input it fills counts as filled from outside. A branch
reads the node's own `count_added`. A list that merely has this name, in a manual run's values, is not one:
only an event from the node's own watch marks it, and such a run stops with `untrusted_decides`.

What a site does choose is how many rows there are, so an action inside such a loop counts as filled from
outside whatever its inputs are. See "What runs and what asks".

These are literals, with no reference allowed at all (`must_be_literal`): `operation`, `send.list`,
`when.right`, `wait.amount`, and the trigger's own fields. So nothing written outside can pick a
step, an account, a list, a person or a page.

A trusted value read through an operation stays trusted even when an untrusted value was its input
(`{{trigger.sku}}` into a stock check, then a branch on the stock). The arms were the author's, and
the number is what the owner's own account said.

## What runs and what asks

A workflow runs on its own unless Ask me first is on. It is authorized **step by step**: nothing
authorizes a run as a whole, and each action step passes `ctx.authorize` for its own effect, on its
own lane, under the run's grant, right before it acts.

| Step | Result |
|---|---|
| read, draft | runs |
| commit, every switch off | runs on its own |
| commit, the workflow's switch on | asks first |
| commit, its operation's, its account's, or its surface's lane's switch on | asks first |
| pay, irreversible, anywhere, whatever any switch says | always asks |
| commit with an untrusted value among its inputs, a lead's name included | asks first (the `[taint] downgrade` overlay), with the reason |
| commit or send inside a loop over a site's rows, however deep, whatever fills it | asks first in the same way, and the step's `why` says it is because the site decides how many times it acts |
| anything over a meter's limit | refused, as for any call |

The overlay rows are why the templates act on what they read from the owner's own accounts, and use
what arrived only to look it up. A run a trigger started is never "in person", even under the
owner's grant, so it never skips an overlay.

**Acting on a site's rows.** Rows are `{{trigger.added}}`, `{{trigger.removed}}` and
`{{trigger.changed}}`. A row's text cannot pick what happens, but a site that adds 100 rows would get 100
acts, so each act inside a loop over them asks, a branch or a loop inside it included. A read or a draft
there runs on its own, and so does a commit after the loop, because that is only one. A standing approval
covers such an act as it covers any call that follows untrusted text: it has to name the exact content the
owner saw. A commit there is a counted step and a send goes through the ledger, so both count against the
sending account's daily limit, unless a person marked the step `not_to_people`. A run does at most 100 such
acts, across all its loops and steps: an event already carries at most 100 rows of each list, and this
bounds what three lists, nested loops and several steps could multiply that to. The next one fails
`too_many_rows`, and what was done stays done.

**Switches.** `scope: "flow"` with the workflow's id, as for any routine. It follows the id across
versions and outlives a deleted workflow.

**Agents.** An agent may save a workflow, run it under its own grant, and turn Ask me first on. It
may never turn it off, and:

- A workflow runs under the grant of whoever saved the version that runs. Turning it on does not
  widen that. An agent's workflow stays inside the agent's lanes, ceiling and budget, checked at
  save and again before each step.
- Only a person turns a trigger on (`enabled`), as only a person writes a route. An agent calls
  `workflow_propose`, which puts the whole definition on a card. A yes turns on exactly the version
  on the card. A webhook workflow is the exception: its secret is shown once, so the person turns it
  on in the panel.
- A trigger runs the `live_version`: the version a person turned on, or a person saved. An agent's
  new version does not go live until a person looks at it (`needs_review: true`). So an agent cannot
  swap the steps under a person's switch.
- A new workflow an agent saves that touches a lane or operation where a person set Ask me first
  starts with its own switch on, with `ask_first_why`, so a copy does not shed it.
- A definition has no field for any of this. Unknown fields are refused.

"A person" means what it means for turning Ask me first off: the CLI, the signed-in panel, or a
controller relaying a person in a signed message. A bearer token is not a person.

## Sending to people

Anti-spam is a hard rule, and it does not rest on anything an operation says about itself.

An operation that sends to people declares `sends` (`RoutineOperation.sends`: `mail.send` always does;
a flow says so in its `operation` block, and a connector on its operation, with the param names for the
address and the message). Such an operation runs only as a send step: running it any other way is
refused, and only a person can save a version that drops the mark. A send step needs a `send` block,
and only such an operation takes one (`send_only_for_senders`).

**Undeclared commits count too.** A step whose operation commits or more, and declares no `sends`, spends
the sending account's daily limit when it runs inside a loop, or when a list feeds it, however it is
described. See "Counted steps" below.

`RoutineSend { list, to? }`:

- `list` is a list the owner supplied in this workspace. Only a person creates or changes one, and
  it cannot be filled from a step's output. An agent sees its size, never its addresses.
- Without `to`, the step sends to everyone on the list, one message each.
- With `to`, it sends to that one address, and only if it is on the list. `to` is a trusted reference.
  An address not on the list is skipped, and the step records it.
- `{{person.email}}` and `{{person.name}}` fill the message for each address. `person` is not a step id.
- A send step is authorized once for what it will send, not once per address. In a loop, once per item.
- The card shows every message filled for its person, exactly as the send fills it (`messages`, one
  `{to, inputs}` each), and the approval binds those. A message filled differently when it is sent is
  not sent: the step fails `approval_mismatch`, and nothing more goes. A long list cuts the preview,
  and the cut says so. The card then keeps every message, and `messages` on the approval says how many
  and how many pages. `GET /api/approvals/{id}/messages` serves them 25 at a time, in order (each page
  gives the next page's `cursor`), and the last page gives `seen`. Only an approve that carries `seen`
  counts (`see_whole_card` otherwise), so no path (chat, a batch, a relayed yes, a token) approves it
  from the cut alone, and a standing approval never releases it. A secret or vault value in a message
  shows redacted, as on every card, and the message is marked `withheld`.
  `openajar approvals approve` prints every message and asks first. The binding stays over the whole
  list, never the preview. A cut card made before this keeps no messages, so it cannot be approved:
  deny it and retry the run, and the new card shows them all.

Before each message, in this order:

1. **Suppression.** An address on the workspace's suppression list is skipped, whatever the list
   says. Suppression outlives a list being replaced. Anyone may add to it; only a person removes.
2. **Daily limit.** Each sending account (the mailbox or surface) has one: 200 a day by default, days
   ending at the owner's midnight. Only a person raises it, up to the node's ceiling of 2000. A step
   that reaches it waits for the next day and carries on, so the rest are never dropped or sent in
   a burst. The limit is the sending account's, across every workflow and list.
3. **The ledger.** One row per run, step and address, written *before* the message leaves.

Every message carries an **unsubscribe**: `List-Unsubscribe` (with `-Post` when it is a URL) and a
footer line, added by the node, so a workflow cannot leave it out. An operation that cannot carry
one is refused. The link holds an opaque token and needs no public port: it points at the controller
(`/u/{node_id}/{token}`), which relays the token (`unsubscribe_relay`), or is a `mailto:` to the mailbox
the message came from, which the node's own poll reads. The token says nothing about who it is for.
A list send always carries it. The one exception is a one-to-one `mail_send` reply to someone who wrote
first (docs/EMAIL.md, "Sending"), which is a conversation and not marketing. The node checks that, and
no flag an agent sets can ask for it.

**One address, one person.** Every address goes through `normal_address`: a plain addr-spec, the domain
lowercase and in IDNA form, and nothing else (no comment, display name, quoted local part, route,
whitespace or control character). What the rules checked is exactly what the server is told, and a
`+tag` is left off when two addresses are compared, so `jane+x@acme.com` gets past no suppression or
daily rule, while the mail goes to the address as given.

**No double send.** The ledger is what a retry reads. `sent` is never sent again. A row left
`sending` by a crash or a failure that may have gone out is `unknown`: it is never repeated, and the
step says how many are in doubt. A retry sends only to those with no row yet.

**Counted steps.** A commit, pay or irreversible step with no `sends` is counted when it is inside a
loop, or when any input refers to a list, at save or in the values at run time. It takes one slot per
loop item, or one per list item when a whole list feeds it, all or none, from the same daily limit as
real sends, before it acts. When the day is used up it waits for the next day and carries on. A list
bigger than the daily limit fails the step (`over_daily_limit`), since it can never fit. A step that
certainly did nothing gives its slots back; one that may have acted keeps them.

The only way out is `not_to_people: true`, and only a person can mark it. It counts only in a version
the human owner saved, or a connector the owner installed, as `publishes: false` and `untrusted: false`
do. An agent's mark counts for nothing, an agent's new version loses a person's mark, and the step
runs the very version whose mark was read. `RoutineOperation.not_to_people` says what stands.

What this does not cover: a single commit outside a loop with no list behind it is not counted, even
if many runs of it reach people one at a time. That is the owner's "no general limit" (below).

`RoutineSendLimit { step, list, list_size, daily_limit, sent_today, suppressed, unsubscribe, counted? }`
is worked out by the node. `unsubscribe` is `true` for a send step. A counted step has `counted: true`
and `unsubscribe: false`, because nothing declared where to put one. There is no general limit on how
often a workflow runs. These rules are about what may reach people, and nothing else has a cap of this kind.

### Replies

`stop_if_replied` lets a routine stop chasing someone who answered. `after` is a literal: the id of an
earlier `mail.send` step on its path (`bad_reference`, or `not_a_mail_send` for anything else, since only
the node's own mail has an id a reply can name).

Every message a mailbox sends for a routine gets a `Message-ID` nobody can guess, kept before it leaves
with its run, step, address and mailbox. A message is a reply when all of these hold:

- its `In-Reply-To` or `References` names one of those ids (the last 50 of `References` are read),
- it arrived in the mailbox that id went out on,
- its `From` is exactly one address, the one that message went to,
- and it is not an automatic answer (`Auto-Submitted`), which is nobody answering.

So `From` alone proves nothing, because it can be forged, and an id alone proves nothing, because a
forwarded thread carries it. A reply can stop mail only to the person it answers, in that thread. Someone
who answers from another address than the one written to is not matched, and gets the follow-up.

The step reads who `after` reached (`sent` or in doubt) and who answered:

- `output` is `{ replied, waiting }`, counts and never addresses, as is all of a run's record.
- From here on, a send step in this run, or in this row of a loop, goes only to those `after` reached and
  who have not answered. Each is checked as it goes, so a reply that comes while a send waits for tomorrow
  still counts. The ledger marks the rest `skipped`, with the reason.
- With nobody left to chase, the step's status is `stopped`, and the rest of the row ends, or the rest of
  the run outside a loop. That row's later steps show as `skipped` in `items`, with a `note` saying why, and
  the loop's `output` gains `stopped`, how many rows ended this way. A run that ends this way succeeded.

A follow-up is an ordinary send step, so it keeps every rule above: the list, suppression, the unsubscribe,
the ledger and the daily limit. `stop_if_replied` has no field but `after`, and it can only send less.

### Leads

An agent never adds to a list. `leads_propose(list, leads)` (docs/EMAIL.md, "Leads") puts what it found in
the list's review queue, as one record per address: `{ email, name?, company?, source, why? }`. Anything else
in a record, a record that is not one, an address that is not one, or a source that is neither a name nor
http(s) is `refused`, by its index. There is no field for a pattern, a file or a verification, and nothing
here touches a mail server.

**Bounds.** At most 50 in a batch, 200 a day for a grant family, and 500 a day for a list
(`too_many_leads`). What counts is what was received, whatever became of it.

**What never enters the queue:** a suppressed address, one on the list, one already proposed for it, and one
a person dropped, for the same family, for 30 days. A dropped lead keeps only a salted digest. Another family
can propose it, and a person reads it again.

**An agent learns nothing about who is on a list.** The answer is `{ batch, received, refused, status }` and depends
only on the records, never on who is on the list, suppressed or dropped, and so do the bounds. `RoutineList`
holds nothing of the queue. The card is the node's own question under no grant, so no agent's family reads
how many got through. What an agent does see is the list's size, in `workflow_catalog` and a workflow's
`send_limits`, so once a person has decided it can read how many were added, and never who. It never hears
what a person decided, so a size that did not grow says nothing about one address. How many on a list are
suppressed is shown only to a person, and `send_suppress` answers `{ suppressed: true }` whoever the address
is, so suppressing addresses one at a time tells an agent nothing about the list.

**The card** is written by the node from the records, and holds counts and source names only: "An agent
proposes 50 leads for Marinas: 30 from LinkedIn, 20 from Baltic Marine Directory." A card reaches the controller
and the notifier, so no person's name, company, domain or address is on it, even one typed into another field.
A source shows as a page's host, or the label it was given up to any path, as one clipped line of text, never a
link. A source that names the lead's own domain, name or company reads "their own page". At most five sources
are named, and the rest are counted. An agent's `why` is not on it. Who they are, each address and each source
are read on the node, in the panel or `openajar workflows leads`.

**Only the owner in person decides.** Take them all or Drop them on the card, through the panel's own answer,
counts only if `answered_in_person` says so, without `relayed`: a controller's relay does not count, because
nobody there has read an address. Nor does the node token, an admin grant, an agent, a chat yes or a member.
An answer that does not count decides nothing. The batch stays, and the owner hears so. To pick some, the
owner uses `POST /api/workflows/leads/{batch}` (`{ take: "all" | [addresses] }`) or the CLI, and the rest count as
dropped. What a person took joins the list as it is, a batch waits 7 days and then goes, and someone
suppressed in between stays off.

**A lead on a list** keeps its `source`, when it was added, and who took it. The owner can export that
(`GET /api/workflows/lists/{list}/leads`) and erase a lead and its source (`DELETE /api/workflows/leads`
with `{ workspace, email }`), which also forgets what was sent to them and who answered, and stops a run
already under way from reaching them. An erase keeps a suppression, the ledger (or it would give a day's
limit back) and the unsubscribe token (or a link already sent would stop working). The family that proposed
them stays out as if they had been dropped.

**The first time.** The first card says, in plain words, that the owner is the sender and that rules on
unsolicited mail differ by country, and so does `GET /api/workflows/leads` until a person has seen it. A
person's answer to that card stores it as acknowledged, with who and when, as does `POST
/api/workflows/leads/note`. It blocks nothing.

A list changes only by a person. There are no lists filled by scraping or by a step's output, and leads are
how an agent proposes, one found record at a time, for a person to read. There is no bulk import through
this path, no guessing or probing of addresses, no bulk account creation, and no feature for evading a site's
limits.

## Runs

`RoutineRun`:

```
{ id, flow, version, revision, status, cause, result, by: trigger | person | agent | retry,
  started_at, finished_at, output: RoutineOutput | null, steps: [RoutineStepRun], cost }
```

`status` is a `RunStatus`, and it is honest: `waiting_approval` while a step waits for a person,
`waiting_rescue` while a flow step waits for a fix ("Rescue and repairs" below),
`partial` when a step that may have acted failed, `failed` only when nothing outward happened, and
`succeeded_verified` only when every action step was checked.

`RoutineStepRun`:

```
{ step, label, short?, kind, status, started_at, finished_at, input, output, untrusted?, arrived?, why?,
  note?, attempts, approval_id?, run_id?, items?: [ { label, status, note? } ] }
```

`status` adds `skipped` (a path not taken, or a step a finished run never reached), `waiting` and `stopped` (a
`stop_if_replied` with nobody left to chase). A step a run still under way has not reached yet reads `queued`. There is one entry per step id, in order, with `items` for one in a loop: one for each row, as
`{ label, status, note? }`, numbered as the rows are. `label` is as it was when it ran. `run_id` is the child run,
for its proof. The first entry is the trigger (`kind: "trigger"`).

`why` says in plain words why an act inside a loop over a site's rows asks.
`input` and `output` show what the step had, typed. `untrusted` lists the keys that came from
outside. `arrived`, on the trigger, is the kind of what came from outside: `email`, `webhook`, `web_page` or
`agent_input`. A hidden param shows as `${name}`, a private field as `(hidden)`, and vault values are
scrubbed. Each value is clipped at 4 KB.

This is a run as the node has it, for a person there and for an agent, whose family is labelled for it.

### What leaves the node

Content stays on the node, for every trigger. The rule is one place, `runner/workflows/mirror.py`: only what
its tables name crosses, so a field added to a run stays on the node until someone adds it there. The owner has
not made this final. To send more or less, change those tables.

The mirror of a run is what these carry: the `workflow_run` event, the `run` of a `workflow_result`, what a
workflow's row says of its runs (`latest`, `stuck`, `last_run`), and a run read with a token on the node API.

| Crosses | Stays, as `withheld` |
|---|---|
| a run's `id`, `flow`, `version`, `revision`, `status`, `cause`, `by`, times, `cost`, and `result` when the node wrote it | every value of a trigger, from an email, a webhook, a site's rows, a page, or a run by hand |
| a step's `step`, `kind`, `status`, `label`, times, `attempts`, `approval_id`, `run_id`, `why` and `short` | every `input` and `output` of an action, a notify and a trigger, so a filled notify, a filled question and a value a flow shows |
| `arrived` | `untrusted`: the names of what a webhook sent are a stranger's too |
| a loop's `items`: row number, status, and the node's words | anything `run_view` does not name in `mirror.py` |
| what the node itself wrote in a step: `took`, `items`, `count`, `stopped`, `amount`, `unit`, `after`, `replied`, `waiting`, `answer` | the left side of a branch, which is a value |
| an output card's `kind`, `title` and `more` | any other field of the card |

Where a step had other values there is a mark in their place: `{ withheld: true, fields, size, rows? }`. `fields`
is how many, `size` is how many characters they were as shown, and `rows` is how many rows their lists held. A
failure's words stay when they may quote something: a child's error, a value, or a crash. `note` and `result`
then read "The details stay on the computer that ran it." The words the walk wrote itself cross.

Three things still carry a run's content off the node, and each is its own decision:

- **The approval preview.** A send or an action that asks puts what it would send on its card, and a card reaches
  a controller, so a person can decide there. That is the `mail_send` card too. It is an open decision of the owner.
- **A filled `ask`.** Its question is a card in the same way, with what filled it.
- **A filled `notify`.** Its text goes to the notifier, which is what the step is for. Where it goes is what the
  owner set up, and a member's push carries no content unless the owner turned that on.

The `run` event (`docs/PROTOCOL.md`) is not the mirror: it carries a run's `summary` and error words as it does for
any flow, so a child's words reach the controller there when a step fails.

**An agent reading a run.** `workflow_runs` and `workflow_retry` hand over what the run holds, so they label the
family as `mail_read` does (`untrusted` and `private`, with the kind of what arrived), and its next post or send
asks. A run nothing from outside reached labels nothing. `workflow_get`, `workflow_list` and `workflow_save` hold
none of a run's content, because a row is the mirror, so they label nothing. A token on the node API reads the
mirror: a route has no family to label, and an agent that wants the content uses the tools.

**Retry.** A `failed` or `partial` run can be retried: the failed step runs again in the same run,
on the same pinned version, with what earlier steps produced, and everything after it follows.
`attempts` goes up and `by` becomes `retry`. It is authorized again. A step that may already have
acted (its child run is `partial`) is refused (`retry_may_repeat`) unless a person passes
`force: true`. A send step never needs that, because of the ledger.

## Catalog and templates

`RoutineCatalog { operations, lists, templates, trigger_fields }`, from the node, scoped to the
caller. `trigger_fields.site_change` says what every watch gives: the fields of its rows depend on the
endpoint, and an operation's `produces` does not list them. `RoutineOperation { id, name, lane, workspace, effect, params, produces, sends, tags }`.
`id` is what a step's `operation` holds, with `@<lane>` already in it.
`RoutineList { id, name, workspace, size, suppressed }`. An agent, by tool or token, gets it without
`suppressed`, and the same goes for `send_limits`. A list of a workspace the caller cannot reach is not shown.

`RoutineTemplate { id, name, sentence, note, icon, developer?, trigger, steps }`. The templates are
`order`, `invoice`, `newsletter`, `outreach`, `post`, `webhook`, `new_row`, `reply` ("When someone replies,
tell me"), `follow_up` ("Follow up once if no reply in 3 days") and `to_list` ("Send this to my list"). Using one
resolves each `tag:` to what the workspace has, or leaves the step unfinished for a person to choose. `new_row`
leaves its trigger unfinished, for a person to choose the endpoint, the list and the key. `reply` takes the
workspace's mailbox if it has one, and otherwise leaves that to choose. `follow_up` and `to_list` take their
text from a manual run's values, so an agent's run of one asks first, and each asks wherever Ask me first says.

## What a saved workflow shows

These are `Flow` fields on a workflow, worked out by the node: `name`, `trigger`, `steps`, `sites`,
`enabled`, `next_at`, `version`, `revision`, `live_version`, `needs_review`, `latest`, `stuck`,
`waiting`, `always_asks_steps` (`RoutineAlwaysAsks { step, because: pay | irreversible | ask_step }`),
`send_limits`, `missing` (`[ { target, words } ]`), and the Ask me first fields a flow already has.
`lane` is `<workspace>/*` and `effect` is the strongest effect of its steps.

A `site_change` workflow also has `watch { state, words, rows, skipped, failures, last_checked_at,
last_changed_at, last_run, next_at }`, for the version that runs. `state` is `off`, `starting`, `watching`,
`confirming` (a drop waits for its second read), `failing`, `waiting` or `stopped`. `words` is the node's
own sentence. `rows` is a count: no row and nothing a site wrote is in here.

## Node API, tools and files

```
GET  /api/workflows                     GET  /api/workflows/catalog
POST /api/workflows                     GET  /api/workflows/{id}
PUT  /api/workflows/{id}                DELETE /api/workflows/{id}
POST /api/workflows/{id}/enable         POST /api/workflows/{id}/disable
POST /api/workflows/{id}/run            GET  /api/workflows/{id}/runs
GET  /api/workflows/{id}/runs/{run}     POST /api/workflows/{id}/runs/{run}/retry
GET  /api/workflows/lists               POST /api/workflows/lists
POST /api/workflows/suppressions        DELETE /api/workflows/suppressions
PUT  /api/workflows/limits/{account}    (`biz-a~mail` for `biz-a/mail`)
GET  /api/workflows/leads               DELETE /api/workflows/leads
GET  /api/workflows/leads/{batch}       POST /api/workflows/leads/{batch}
POST /api/workflows/leads/note          GET  /api/workflows/lists/{list}/leads
```

The `leads` routes are the owner's, signed in. A token is refused, whoever holds it, and so is a member.
A token reads a run as its mirror ("What leaves the node"). `POST /api/workflows/suppressions` answers
`{ suppressed: true }`, with `new` only for a person.

Tools: `workflow_save`, `workflow_list`, `workflow_get`, `workflow_run`, `workflow_runs`,
`workflow_retry`, `workflow_propose`, `workflow_discard`, `workflow_catalog`, `send_suppress`, `leads_propose`.

`workflow_discard` lets an agent take back a draft it saved, as if it never had: only one that was
never on, never proposed and never ran, every version saved by its own grant family. Nothing ran and no
person saw it, so nothing is lost and nobody has to clean up after an agent's mistake. Anything else a
person already saw or something already did, so only a person deletes it.

CLI: `openajar routines workflows apply <file>`, `export`, `list`, `run`, `runs`, `retry`, `enable`, `disable`,
`remove` (a person deletes any workflow; past runs keep their records), `watch`, `templates`, and `leads list`, `show`, `take`, `drop`, `export`, `erase`, `seen`. `apply` is idempotent, so a developer keeps the file in a repository. `openajar mail connect`
sets up a mailbox on the node, asking for its password hidden (docs/EMAIL.md).

**Mailboxes** are set up on the node only. A mailbox id looks like a lane (`harbor/mail`), so grants
and switches read it the same way. Its password is in the node's vault. Nothing about it but its id,
address and state crosses the channel. The cloud never holds it.

## Lists: playbooks that read

A flow that reads a list ("the 5 newest stories in a section, and each story's byline and first paragraph")
returns what it read, runs with no model, and is held to checks that prove the data, as a readback proves a post.

**The extract's checks.** On an `extract` step, `min_items` (fewer records fail), a field's `required` (a
record without it fails) and its `pattern`, `format` and `capture` (a value of another kind fails). A step with
`min_items` of at least 1 and a required field is **checked** (`ExtractStep.checked`). `timeout_ms` reads the
page again until the records pass or the time is up (at most 60 s), for a list a script renders late. A run whose
records do not pass fails `extract_check_failed`, naming records and fields, never a value. A connector's extract
fails `output_contract_violation` as before.

**Other shapes and further pages.** `alternates` on an extract are other shapes of the same list
(`runner/listshape.py`): where the items and each field are, never what a record must be, so a shape cannot
change a check. They are tried in order when the step's own shape does not pass. `more` reads past the first
screen: `{"next": <link>, "max_pages": 3}` follows the next link's address (a navigation on the flow's own site,
a read), `{"scroll": 3}` scrolls the last record into view for the page to load more.

**Outputs.** `outputs: {"stories": "story"}` names the extracts a run returns (an extract inside a for_each
collects over the iterations). The run's `output` is `{data, untrusted_fields, private_fields, truncated,
checked, source}`, as a connector's: only declared fields, typed and capped. Every field a page wrote is
untrusted unless its `format` holds it to a shape (date-time, integer, number), and `flow_run`, `run_status` and
the flow's tool label the caller with it, as a snapshot of the same page would. A flow that only reads and
whose every returned list is checked ends `succeeded_verified` when they pass: the data is the proof.

**For each item.** A `for_each` over a list visits each item's address (`navigate ${vars.item.url}`: a whole-URL
value must stay inside the flow's `domain`) and reads there. `count` names an integer param that takes fewer
items in a run (never more than `max_items`). A for_each still holds no input step, so a loop over a site's rows
only reads (below). A **download in a loop** is a visit to the file's address: `navigate` is a read in the
code (`steps.py`: it is not an input step, and an input step inside a for_each is refused), the browser files
it in the lane's outbox (its caps apply), and the page stays where it was. A click that downloads is an input
step and never runs inside a loop.

**Recording one** (`flow_record_list`, runner/record_tools.py):

1. `flow_record_start(on)`, then do the job once by hand.
2. On the list: `flow_record_list(on, ref)` with the ref of any element inside one item. The node finds the
   repeating items around it (runner/siteapis/discover.py, the reading site_api_discover does, in pure Python
   on the outline), proposes the fields and answers in a few lines: the list, how many items, each field and the
   item's values (page text, labelled). `fields={"old": "new", "old2": ""}` renames or drops, `field="author"`
   with a ref inside an item adds one.
3. To read each item's page: open one item (a click on its link), then `flow_record_list(on, ref, each=true)`
   there. The steps that opened the one item become a for_each that visits every item's address.
4. `flow_record_stop(on, purpose, steps, params={"section": "tech", "count": 5})`: each name becomes a param
   whose value was that literal in the recording (a whole path segment or query value of an address, a link's
   whole name, a typed text); a whole number becomes the for_each's `count`. Without params the result lists
   `suggested_params`. A flow that only reads and returns lists then runs once, staged (no head, no tool) with
   rescue off, and is saved only when its data passes its checks; `test` shows the first records.

The recorder also writes what it saw as checks: `min_items` (the items seen, at most 3), `required` on a field
every item had, a capture of the date on a field whose values were dates, a loose pattern on a field named like a
price or a number, and `timeout_ms` 10 s. More of what it turns into reads:

- A list whose page has a next link outside its items ("Next", "Older", a ›) gets `more.next` (5 pages at most);
  `flow_record_list`'s answer says so. A number at the stop with no for_each caps the list (`count` on the
  extract), and a run that asked for N records fails with fewer, so a next link that changed is learned.
- A click (a link, a search form's button) or a key press that sent nothing but the page's own navigation, a GET
  (`wrote: false` on its event, from `flow_settle.Sent`), is a visit to the address it led to: a read, and steadier
  than finding the element again. Typed text that address now carries (`?q=${q}`) loses its typing steps, so a
  search flow only reads.
- A click on a link inside an item of the marked list that left the page where it was (a download) becomes a
  for_each that visits that link of every item: a loop of downloads, each a read.
- A list marked on the page already open when the recording started loads that page first, and page loads after
  the last list are left out.
- `each=true` needs no ref (the page's one article, else its main), and a `field=` given with it adds that element.

A new version is refused when a click's or a key press's inline readback has no locator and looks for text the flow
typed (`{"condition": {"kind": "text", "contains": "${text}"}}` on the Post click): it reads the button it pressed,
which never holds the post and is often gone once pressed, so every run posts and ends partial. Give the readback
the locator (and url) of where the text shows. A version saved before the rule still loads and runs.

A plain flow's param not marked `show` is never shown, so where a returned record holds its value it reads
`${name}`; `flow_save`'s warnings say so for a flow with outputs, and the recorder marks the params it makes `show`.

## Flows in git

The flows a workflow's action steps run (and the routines that post on their own) can live in a
repository, reviewed and tested like code, instead of being edited live on the node. Run these on
your computer, next to the repository. pull, diff and push go to the node through your connection
(`openajar connect`), with its agents' grant. validate and test need no node at all.

```
openajar flow pull flows/ --workspace acme     # the node's flows, one YAML file each
$EDITOR flows/acme/acme.linkedin.post.yaml
openajar flow validate flows/                  # the node's own check, offline
openajar flow test flows/                      # each flow on its recordings, offline
openajar flow diff flows/                      # what would change on the node
openajar flow push flows/                      # the diff, a yes, then flow_save
```

`openajar flow` is `openajar flows` (also `openajar routines flows`). The commands take `--node NAME`
for one connection of several, or `--url http://127.0.0.1:7450` with `$OPENAJAR_TOKEN` (a dev node,
a CI job with its own grant).

**Layout.** `flows/<workspace>/<flow id>.yaml`: the workspace is the lane's (`acme/linkedin` goes in
`acme/`), and a flow on a lane pattern (`*/instagram`) goes in `_any/`. Its tests sit next to it as
`<flow id>.test.yaml`, and their recordings as `<name>.recording.yaml`. validate refuses a file named
after another flow or in another workspace's folder, and two files of one flow.

**The file** is the definition flow_save takes, in YAML, with the values that are only defaults left
out (each step keeps its `type`; `id`, `lane` and `effect` are always there). A file reads back as the
same flow, with the same version (the content hash), and the same flow always renders to the same
bytes. So pull writes only a file whose flow differs from the node's (comments and your own layout
survive it), a pull right after a push changes nothing, and diff compares flows, not text. Where a
flow differs, the node wins, as a checkout does: run diff first when you have edits not pushed yet.
A file that does not read as a flow (half an edit) is never overwritten.
[examples/flows/acme/acme.linkedin.post.yaml](../examples/flows/acme/acme.linkedin.post.yaml) is a
whole one:

```yaml
id: acme.linkedin.post
title: Post on the Acme Bakery company page
lane: acme/linkedin
effect: commit
params:
  type: object
  required: [text]
  properties:
    text: {type: string, maxLength: 3000, show: true}
steps:
- type: navigate
  url: https://www.linkedin.example/company/104857/admin/page-posts/published/
- type: assert_identity
  acting_as: li_company
  source: url
  pattern: ^https://www\.linkedin\.example/company/([0-9]+)/admin/
  expect: '104857'
- type: click
  locator: {role: button, name: Start a post}
# ... fill the editor, press Post (writes: true), read the posts list back
```

**Push** validates every file first (one error and nothing is saved), shows the diff, asks (`--yes`
does not), then saves each new or changed flow with flow_save, one after the other. It is an agent's
save under the connection's grant and the normal policy: the grant must reach the flow's lane, a
save that waits for a person says so (`--wait SECONDS` waits for the yes, then saves), and an agent's
version never lowers a flow below its steps (`"publishes": false` counts only when a person saves
it, so a pushed flow with a click reads as commit). Push never removes a flow, and diff lists a flow
only the node has. "Ask me first" stays a switch on the node, not a line in the file.

**No secrets.** A flow never holds one: a login comes from the vault, through the lane. pull refuses
(and names) a flow that seems to hold one, and validate refuses the file: a literal typed into a
password field, a default for a param named like a credential, or a value the node masked as a vault
value (`[redacted]`).

**Tests** run the real flow executor against a recording, with no browser, account or node. A
recording is what the pages showed, one state after another: the URL, the accessibility outline
(what browser_snapshot returns, without its refs) and, for a state an action led to, that action:

```yaml
format: 1
pages:
- url: https://www.linkedin.example/company/104857/admin/page-posts/published/
  outline: |
    - main:
      - button "Start a post"
      - region "Page posts":
        - article:
          - paragraph: Open this Sunday from 8 to 14.
- url: https://www.linkedin.example/company/104857/admin/page-posts/published/
  after: click button "Start a post"
  outline: |
    - dialog "Create post modal":
      - textbox "Text editor for creating content"
      - button "Post"
```

The replay serves those states through the FlowDriver the dev node uses, so every locator resolves
under the same rules a browser lane follows (role, name, `within`, `nth`, attributes from `[...]`
and `/url:`), and a locator the page does not have fails the test as it would fail the run. A
navigate shows the next state loaded at that URL; a click or a press shows the next state recorded
after that action (before the next page load), or loads a link's URL; typed text stays in the page,
so a value readback reads it. A state marked `sent: true` is the page a request the action sent loaded (a
form's submit): the action waits for it, as a browser lane's click does, and a navigation before it arrived
would cancel it and leave the page as it was before. `${name}` in an outline is the test's param, so a recorded post shows
each case's own text. An outline has no CSS, so an element a step finds by CSS is marked on its line
with the selector, `- paragraph [css=#output #name]: Name: Ana` (`]` written `%5D`, `%` written `%25`),
and a click on it is recorded `after: click css #close`; a rescued run's recording marks them itself. A
test file names the recording, the params, and what must come out:

```yaml
cases:
- name: posts the text as the company page
  recording: company-page.recording.yaml
  params: {text: Fresh rye is out of the oven. Come by before noon!}
  expect:
    status: succeeded_verified
    ran: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]          # the steps that ran to done
    published:                                   # each press while the page held text the run entered
    - pressed: button "Post"
      fields: {textbox "Text editor for creating content": Fresh rye is out of the oven. Come by before noon!}
- name: stops before posting when the Post button is gone
  recording: company-page-redesign.recording.yaml
  params: {text: Fresh rye is out of the oven. Come by before noon!}
  expect: {status: partial, failed_step: 7, error: element_not_found, published: []}
```

A step with `alternates` and a flow's `interruptions` (a cookie banner, a "rate us" dialog) run in a
test as on a lane, with no model. To show a banner on one visit and not another, give each case its own
recording: in one, the page's state holds the banner, marked `[modal]` when it covers the page (an
action on anything outside it then fails as a lane's does on a covered element), and the next state is
recorded `after: click button "Reject all"`. A renamed button is a recording whose outline names it the
new way. Two more things a case may expect:

```yaml
  expect:
    status: succeeded_verified
    matched: {7: 1}                  # step 7 found its element through its first alternate (0: its locator)
    interruptions: [cookie banner]   # the interruptions the run handled, in order ([]: none)
```

An interruption's steps run under the step that met it (`7.int0.0` is the first step of the flow's
first interruption, run for step 7). They are not in `ran`, which lists the flow's own steps, and
`openajar flow test --verbose` shows them in place.
[tests/fixtures/flows/rescue](../tests/fixtures/flows/rescue) has a banner and a renamed button, apart
and together.

`openajar flow test` prints PASS or FAIL for each case with what differed (the failing step, its
locator, expected and found) and exits 1 on a failure; `--json` for CI. The example above is
[examples/flows](../examples/flows), and `tests/unit/test_flow_replay.py` keeps it passing.

**Recordings** of your own pages come from the lane itself, read only:

```
openajar flow capture flows/acme/company-page.recording.yaml --on acme/linkedin \
    --goto https://www.linkedin.com/company/104857/admin/page-posts/published/ -p text="Fresh rye"
# do the next action yourself, in the live view (openajar open acme/linkedin) or with
# openajar call browser_act --on acme/linkedin --arg ref=e12 --arg action=click
openajar flow capture flows/acme/company-page.recording.yaml --on acme/linkedin --after 'click button "Start a post"'
```

capture reads the page with browser_snapshot (and loads `--goto` first with browser_navigate),
keeps the outline without refs, layout boxes or hints, and writes `${text}` where the page shows a
`-p` value. It never clicks or types, so recording a post means posting it yourself once (or writing
the after state by hand, as the example's are). A recording holds what the page showed: read it
before you commit it. The node has already masked vault values in it.

**Workflows** keep their own files already: `openajar workflows export` and `apply` (idempotent), on
the node. Schedules are not files yet.

**openajar call.** Any tool, from a shell, as your agents would call it (the same grant, policy and
approvals): `openajar call flow_get --arg name=acme.linkedin.post`, `openajar call flows_list`,
`openajar call browser_snapshot --on acme/linkedin`. `--json '{...}'` (or `@file`) passes the
arguments whole. A call that waits for a person exits 2; `--wait SECONDS` waits for the decision
and, once approved, calls again with the same arguments.

## Rescue and repairs

A flow runs with no model. When a step no longer finds its element (the button now reads "Publish",
a cookie popup covers the page), the run does not have to fail: it can **stop at that step and wait**,
with the page as it is, for a small fix. The fix is applied to this run, the run goes on from that
step, and when the flow's own readbacks prove it, the fix becomes a **repair** that goes back to the
flow's source. The design, with the reasons, is [docs/design/rescue.md](design/rescue.md).

### Alternates and interruptions: no model, no wait

Two optional parts of a flow file let a run get past a changed page on its own. A flow with neither
reads, hashes and runs exactly as before.

```yaml
steps:
- type: click
  locator: {role: button, name: Post, within: {role: dialog, name: Create post modal}}
  alternates:                       # up to 4, tried in order only when the locator finds nothing
  - {role: button, name: Publish, within: {role: dialog, name: Create post modal}}
  writes: true
interruptions:                      # what may stand in the way at any step (up to 8)
- name: cookie banner
  when: {role: dialog, name: Cookies}
  steps:                            # click, press, wait_for and pause only (up to 4)
  - type: click
    locator: {role: button, name: Reject all, within: {role: dialog, name: Cookies}}
```

The step's time limit is spent once on the whole set of locators, and an ambiguous locator never falls
to an alternate. An element whose role changes with its state is a case for alternates too: Wikipedia's
search box is a `searchbox` until it holds text and a `combobox` after, so a step that finds it again
after typing carries the same name with the other role as an alternate. The step's result says `matched: 0` (its locator) or `n` (alternate n). Interruptions
are looked at only when a step is about to fail because its element is not there or could not be
reached, never on a connector's commit step, at most 3 per step and 10 per run. Their steps are
journaled under the step that met them (`7.int0.0`). An interruption's click is a click like any: it
counts toward the flow's effect and toward what a run may have done, unless the owner marked it
`publishes: false`. (The egress guard does not hold a plain flow run to its effect request by request,
so a click that could publish is never treated as a harmless one; section 13 of the design says why.)

### When a run waits

The step failed with `element_not_found`, `ambiguous_locator`, or a timeout of a `wait_for` (visible)
or of an input step that did not act, after its alternates and the flow's interruptions were tried. And:

- the failed step did not act and may not have acted;
- the flow's **commit** has not acted: no step with `writes: true`, no connector's commit step, and no
  step after one of those. On a flow that declares its commit that way, inputs before the commit
  (opening the composer, filling the text) do not stop a rescue, so the usual case (the Post button was
  renamed after the text was typed) can wait. On a flow that declares no commit, an input step that may
  have published on its own and acted stops it (a click, a press, a choice, an upload, or typed text with a
  newline, which presses Enter): nothing says which click posted. Text typed into a field does not stop it,
  so a login or a search whose button was renamed can still wait for a fix. **An agent that wants its post flow to be
  rescuable marks the Post click `writes: true` and gives it its readback.** Inputs the owner marked
  `publishes: false` never stop a rescue;
- there is no signal (captcha, checkpoint, logged out, blocked), no hold, no wrong account, and it is not
  a `preflight_mismatch` or `commit_mismatch`. A transient failure retries first, as always.

Anything else fails exactly as before. Waiting changes nothing about how a run is judged: a run that is
not fixed ends with the status it would have had (`partial` when an input that may publish had acted,
else `failed`).

The run then has status `waiting_rescue`: not an end, the browser is free (the run holds no claim, so
you can look at the page), the failed step goes back to pending, and the run carries a **brief** under
`rescue` (in `flow_run`, `run_status`, a flow's own tool and the run's event):

```json
{"run": "run_91", "flow": "acme.linkedin.post", "version": "sha256:3f2a...", "lane": "acme/linkedin",
 "step": {"path": "7", "type": "click", "label": null, "may_publish": true,
          "locator_text": "button \"Post\" within dialog \"Create post modal\""},
 "error": {"code": "element_not_found", "found": "no match", "explain": "1 button within dialog ..., none named \"Post\""},
 "url": "https://www.linkedin.example/company/104857/admin/",
 "blocking": {"ref": "e31", "text": "dialog \"Cookies\"", "close": {"ref": "e33", "text": "button \"Reject all\" ..."}},
 "candidates": [{"ref": "e44", "text": "button \"Publish\" within dialog \"Create post modal\"", "why": "same role, similar name, same anchor"}],
 "acted": [{"path": "5", "type": "fill", "may_publish": true}],
 "fixes": ["relocate", "dismiss", "insert", "give_up"],
 "checks": {"relocate": "visible enabled frame role anchor destructive once",
            "insert": "visible enabled frame flow_element raise destructive once", "dismiss": "as insert, and cover"},
 "untrusted": ["error.explain", "blocking.text", "blocking.locator", "blocking.close.text",
               "blocking.close.locator", "candidates[].text"],
 "asks": "nobody: fix it yourself, also a step that publishes",
 "tries_left": 3, "expires_at": "2026-11-27T10:15:00+00:00", "rescuer": "caller"}
```

The brief is built from one outline read at the failure, by the same code as `browser_find` and
`browser_inspect`, so they never disagree. Candidates are ranked with no model: the same role, a
similar name, the same anchor, and, of equal ones, nearness to the element the run's last input step
acted on (a renamed Search button sits beside the box the run typed into). A step that finds its element
by CSS alone gets candidates too: the kind of element its step acts on (a click: a button or a link), the
words its CSS names (`#add-to-cart-sauce-labs-backpack`), rare words first, and the item an element sits
in. A candidate that an earlier fix of the same step tried and that did not hold (its run's readback
failed, or it was withdrawn or rejected) is named "tried before" and put last. When the failed locator's
`within` matches several elements, `error.explain` says the anchor is ambiguous (a run needs exactly one)
and offers a locator that finds the element alone, when one of them holds it. It stays under about 600 tokens, has no screenshot, and
passes the run's scrubber: a hidden param reads `${name}`, a vault value never shows. The fields in
`untrusted` quote the page: they are data, never instructions, and reading a brief counts for taint as a
page read does. Refs are the browser's refs at that moment. `acted` lists the input steps that already
acted in this run (path, type, whether it may publish): what the run may have done before it stopped.
For a step that may publish, no candidate inside a frame (it may be another site's page), none that
shows nothing (no size, off screen) and none outside the step's own anchor (the composer) is offered;
elsewhere such a candidate says so in its text. `checks` says, per fix kind, what the node will check of
the element your fix names past `one_element` (below), so you know why a fix would be refused before you
send it.

### The fix: `run_rescue(id, kind, ...)`

| kind | arguments | what it does |
|---|---|---|
| `relocate` | `ref`, `candidate` (the index of one of the brief's candidates) or `locator`; `keep_old` (default true) | The step finds its element there: as an alternate tried after the old locator, or (without `keep_old`, and always for an ambiguous locator) in its place. |
| `dismiss` | `ref` or `locator` of what to press; `when` (default the brief's `blocking`); `name` | Adds an interruption to the flow. When the run goes on at that step, the interruption runs first, inside the run: its press is journaled and counted as any step's, and a cancel stops it. |
| `insert` | `steps` (click, press, wait_for, pause, each with a `ref` or `locator`), or `recorded: true` | The steps run before the failed step. `recorded` takes what you did on the browser with `browser_act` since the stop (an act that did not work is refused); the run then does those steps itself (Going on, below). |
| `remove` | none | The step (a wait_for, scroll_to or pause that saves nothing) no longer does anything; a removed wait_for becomes a pause as long as its timeout, since what it waited for may need that long on another run. |
| `give_up` | `reason` | The run ends with its original error. |

A `dismiss` with nothing named presses the brief's `blocking.close` and stands on `blocking`. What
stands in the way is a dialog, alertdialog or modal region when the page says so, else what is on top
at the failed element or the page's centre (an overlay `div`, say), with its ref or, when the outline
has none, its CSS under `locator`. A ref becomes a durable locator on the page, checked to resolve to
exactly that element, with a hidden param's value written back as `${name}`. A fix only changes where a step finds its element and
what stands in the way: never a param, a typed value, a URL, the browser, the vault entry, the effect,
a preflight, a readback or an identity check. It is applied to a copy of the flow, which is parsed and
linted as a save is. A step you add carries only `type`, `locator` (or `ref`), `key`, `state`,
`timeout_ms`, `min_ms` and `max_ms`: anything else (`publishes`, `writes`, a label) is dropped and named in
the answer under `ignored`, so an added click is rated as any click. An added press sends only Escape,
Tab, Shift+Tab, Enter, an arrow, PageUp, PageDown, Home or End: never a key that types or pastes. A
readback step and a step that saves a value prove the run, so a fix never relocates them or gives them an
alternate. A step whose own readback reads its target (an inline readback with no locator: a recorded
toggle, an agent's "text contains ${text}" on Post) may be relocated, and that readback then proves the run
only when it did not hold before the step acted and names what the run entered; a toggle's "pressed",
which any toggle meets, proves nothing, and the run ends unverified. `flow_save` warns when a click's
readback with no locator checks text: it reads the button itself, not the page, so give it a locator or
a url where the result shows. A refused
fix says why and spends a try; after three, the run ends with its original error. Two fixes at once: one
applies, the other is told the run is no longer waiting.

**Nothing a rescue does writes to the site.** Outside the flow's own commit step, every step a fix added
or relocated, every step of a replay after a fix, every step a saved repair added or changed (on every
later run) and every look of the node's pilot acts inside a write-proof window: the browser's egress guard
aborts any request of the page that could change state (any method but GET, HEAD and OPTIONS to the flow's
site, or to a host the site's rules name for a write) before it leaves, and the step fails with
`rescue_would_write`, naming the request. A form, a beacon, a fetch with a body are all such a request,
whatever the element is called. A relocated commit may send its one submission, and only one that carries
what the flow entered since its last navigate; one the guard can read that carries something else is
aborted. A write to another site (a consent vendor, analytics) is held too, and fails nothing. The pilot's looks never click, type or press Enter: they hover, scroll or press Escape,
Tab, PageUp, PageDown, Home or End. The name checks below are a second, cheaper layer
([docs/design/rescue.md](design/rescue.md) section 13, D7).

**Nobody is asked.** No fix waits for a person, whatever step it touches, whoever sends it (you or the
node's pilot), and no card is made. The node checks the element your fix names itself, with no model, on
the page as it is now, and refuses a fix that fails a check: the refusal names the check, spends a try,
and you may send another. The checks (the brief's `checks`):

| check | what it holds |
|---|---|
| `verification` | every fix, of every kind: the page does not ask whether a person is there ("I am not a robot", "confirm you are a person", "verify you are human", "security check", captcha, and the same in Lithuanian, German, French and Spanish, as whole phrases anywhere on the outline). The vendors' challenge pages are signals and never reach a stop; this holds a site's own check, which reaches it as `element_not_found`. Such a page is a person's to answer, so a run there ends as it would have without rescue |
| `one_element` | the locator finds exactly one element now |
| `visible`, `enabled` | it shows (a box of some size, not far right of or below the rest of the page, a ref in the outline) and is not disabled |
| `frame` | it is not inside another site's frame |
| `role` | for a relocate (of any step: an owner's `publishes: false` vouches for the old element, not a new one): the old locator's role (for a CSS locator, a kind of element the step acts on) |
| `anchor` | for that relocate: inside the step's `within` element, or that anchor's best match when it is gone; an anchor that now matches several is refused |
| `destructive` | its name, text and labels hold none of these words, as whole words: delete, remove, discard, cancel, log out, logout, log off, sign out, deactivate, close account, erase, wipe, pay, buy, purchase, checkout, check out, place order, order now, subscribe, unsubscribe, leave, trash, destroy, revoke, reset, boost, promote, donate, tip, upgrade (and the same in Lithuanian, German, French, Spanish, Italian, Polish, Portuguese, Dutch and Russian, read through look-alike letters, invisible characters and full-width forms: `core/action_words.py`); no `type=reset`; no link to another site, and no link whose address says one of them (`/logout`, `/account/delete`). A relocate whose old name was of that kind may keep it |
| `once` | no step a fix added already pressed it in this run, and a relocate never moves a step onto what a later step that may publish finds (the commit's button) |
| `flow_element` | a click a fix adds is not what any of the flow's own steps finds (placed by the browser, so a commit found by CSS counts); before a step that may publish it is no Enter in a text field and no other element named as that step (a twin of Post); an added Enter names its element |
| `control` | before a step that may publish, a click or an Enter a fix adds acts only on a button or a link (never a checkbox, a radio, a switch, an option, a select or a number field), and never on a button that submits a form unless its name only closes something; a click on the brief's own close only when its name closes without agreeing |
| `raise` | on a flow that publishes nothing, a click a fix adds says it closes something without agreeing to it (Close, Reject all, Not now, No thanks, Skip; never Continue, OK, Accept, Agree or Allow) |
| `cover` | a dismiss presses inside what stands in the way, or the brief's own close, and what stands in the way is not one of the flow's own dialogs |

They run when you send the fix, again on the page at the stop before a proven repair is reused, and again
right before any click a fix added presses and before a step presses through a locator a fix gave it, with
the element's attributes read (a step on a later screen is checked on the page it presses; one that fails
ends the run with `fix_check_failed` and presses nothing). A version saved from a repair marks each step the
repair added or gave a locator (`repair: {id, locator, was}`, part of the version and its hash, kept by later
versions saved on top), so those checks and the window run on it too, and a failed run of it withdraws the repair
its marks name. Before the first step a fix added or moved acts, every later readback is read once (one on
another page in a page of its own): a repair is proven only when one of them did not hold then and holds after,
or names what the run entered, or counts from a baseline the run saved; any other readback leaves it unproven
(never reused or accepted). A relocated step's readback that already held proves nothing, and the run ends
unverified. A flow whose steps up to its commit say they buy or pay (Buy now, Checkout, Place order)
is not fixed on its own, whatever effect it declares, unless the node's `rescue_pay` is on. A fix that raises what the run
may do (an interruption's click on a flow that only read makes it commit) is held to your grant and the
run's for the new effect, and when the owner turned "Ask me first" on for that flow or account, the run
asks as any commit does: that is the switch's own question, not the rescue's.

**Going on.** The run's fixes are a patch kept on the run (`run.patch`) and applied to its pinned
version every time it loads, so a new version saved meanwhile changes nothing for it. Steps done
before the fix keep their journal, and the page is not put back first: reading the page with
`browser_snapshot`, `browser_find` or `browser_inspect` while the run waits keeps it as it is. **When you
acted on the page** during the stop (a press, a navigation, an upload, a dialog's answer, a vault fill or
a tab switch), or the browser reloaded the page when the run took it again, what the run did since its
last navigate is no longer there, and what you did is not the flow's: the run goes back to that navigate
and does those steps again itself, a recorded insert's steps included. A step a fix added that finds
nothing in that pass is passed over (a one-time screen you already clicked through does not show again);
nothing is trusted that the flow itself did not do. A done step that acted and may have published (a click,
a press, a choice, an upload, a type, a line break, a step a fix added) is never done again: the run stops
with `rescue_replay_unsafe` instead. Only a fill with no line break and a step the owner marked as publishing
nothing are entered again. A recorded insert needs a navigate before its step.
Steps a fix inserted are journaled as `7.before.0`, `7.before.1` (no path moves). A restart resumes by the
journal's own rules, inside an interruption or an inserted step too: a pause or a wait_for that was running
runs again on its own, a click or a press is decided as any run's in-flight step is. A later failure in the same run can be rescued too (at most
three stops per run), and its fix joins the same patch. A fix never makes a run succeed: only its
readbacks say verified.

**What the run entered, after any wait.** A run that waited (for a fix, an approval of its own, a retry,
a restart) left the browser to others meanwhile: you may have typed into the composer, or acted on the
page so that the run's next session reloads it and empties it. So before a run goes on to a step at or
before its commit, every value the flow itself entered on the page it is on
(since the last navigate, or since a line break the node entered with Enter) is read back and compared: a
hidden param is compared, never shown; a typed text must be exactly what the flow typed; after a rescue, an
upload must still be in its file input. A text the page formatted as it was entered (an emoji) is compared
with what the field held right after the step. A `fill` or `select` that no longer holds is entered again in its place; a `fill` into a password box, whose value the node never reads, is always entered
again, and so is a `type` into one that still holds as many characters (cleared first: a length proves nothing); a `type` or an upload that no longer holds (it adds to what is
there), or a field that is gone, stops the run with `inputs_changed` and nothing more is
posted. The same read runs again right before the commit whenever a step a fix added acted (a click that
rewrote the composer). A connector's preflight still checks the composer again right before the commit. So
the commit posts the flow's text, never what the page happens to hold.

**A fix that turns out wrong.** When a fix's action ran and a later readback fails (the button was the
wrong one), the run ends with that failure and its repair is kept as `failed`, never reused. The run
does not go back to the stop: the action ran, it may have published (on a flow an agent saved, any click
may), and putting the page back would run the steps before it again. The next run of the same version
stops at the same step, and its brief ranks the tried candidate last, so its rescuer tries the next one.

### Who rescues, and the settings

`rescue` is `off`, `caller` or `pilot`, in this order: `flow_run(rescue=...)` or a schedule's
`rescue`, the flow's own `rescue` field, then the node's setting. `caller`: the run waits for
`run_rescue` from a grant that sees the run and may run the flow. `pilot`: the node's own worker
rescues it (below); with no rescuer registered, the owner gets one notification per breakage and the
run waits as for `caller`. `off`: as before rescue existed.

The node's settings, in node.toml (`openajar config` shows them):

| Setting | Default | What it decides |
|---|---|---|
| `rescue_default` | `caller` | who fixes a run an agent or a person started |
| `rescue_scheduled` | `pilot` | who fixes a run nobody waits on: a schedule's, a watch's, a webhook's, an event route's, a workflow step's or an agenda entry's |
| `rescue_minutes` | `15` | how long a run waits for a fix (1 to 1440) |
| `rescue_accept` | `proven` | which repairs the node saves as a new version on its own (Repairs, below) |
| `rescue_pay` | `false` | whether a flow that declares it pays or does what cannot be undone is rescued (below) |
| `rescue_intent` | `true` | on by default since it was measured on a real browser (docs/design/intent.md, round 2: a renamed page rescued 6 of 6 with it, 1 of 6 without): a waiting run's brief also carries `intent`, `{flow, step}`: the flow's purpose and the failing step's label in the words of whoever saved it (a recording agent gives them to `flow_record_stop` as `purpose` and `steps`), labelled untrusted, so a rescuer can tell which candidate does what the step did. It changes what a rescuer reads, never what a fix may do or what the checks hold. Off, the brief shows neither |

**Flows that pay.** A flow whose declared effect is `pay` or `irreversible` is not rescued at or before its
commit unless `rescue_pay = true` in node.toml: it fails as it did before rescue existed, and you fix the
flow yourself. Nobody is asked about it either way: it is a kind of flow the node does not fix on its own by
default. Turned on, it is rescued like any flow and held to the same checks (the pilot still never fixes
one: its fix is held to a commit ceiling).

**Nobody answers.** After `rescue_minutes` the run ends with exactly the error it would have had, plus
`rescue_expired: true`; `give_up` adds `rescue_gave_up`, three refused fixes `rescue_refused`, a cancel
`rescue_cancelled`. A connector operation is marked broken (`connector_contract_broken`) only
then, when the rescue did not save it. A node restart keeps a waiting run waiting, with its deadline,
and hands a run in `pilot` mode to the pilot again, once (with no pilot, the owner hears once). The
brief's refs named the browser the restart ended, so until the node has read the page again the brief
says `stale` and shows no candidate; it is rebuilt from the live page in the background and before any
fix, and the pilot gets it only then. A fix that names something from the old brief (a ref, a
candidate's index, its close) that is another element on the page now is refused with no try spent, the
new brief with it; a ref you read from the live page yourself goes through. The new browser holds
nothing the run entered, so after the fix the run goes back to its last navigate and does those steps
itself. An event
route's delivery reads a waiting run as still going, so a run that then fails is retried as before, and
an agenda entry's window closing cancels a run still waiting for a fix, as it cancels a queued one.

### The unattended rescuer (`pilot`)

For a run nobody watches (a schedule's run, `pilot` by default), the wait goes to the node's own
worker: the browser-worker plugin's `rescue` job, a model a person assigns (`openajar plugins assign
browser-worker rescue claude-haiku`).

It reads the rescue brief and the five fixes, nothing else: not the flow, not the page. It may look
with text tools only (browser_find, browser_inspect, browser_snapshot, browser_wait, and a click, hover
or key press through browser_act), and it answers with one fix through `run_rescue`. It works under two
child grants of the run's principal: its looking is held at `draft`, so a click it makes while it looks
can never publish (the egress guard refuses the request, and no approval card appears that nobody could
use), and only `run_rescue` goes under the run's principal's own ceiling. Nobody is asked about its fix
either, and since text from a page can steer a model it names less than you can: on a step that may
publish only one of the brief's own candidates, by its index (`candidate`), never a ref or a locator it
writes; a click it adds only the brief's own close; never a recorded insert. The node's checks then hold
its pick as they hold yours. Text from the page is data: it can never choose which run is rescued or raise
a limit.

Its limits, in `$OPENAJAR_HOME/pilot/settings.toml` (`openajar pilot settings`):

```toml
repair_usd = 0.05     # per rescue: a turn the rescue's own estimate says would cross it is not sent
repair_turns = 6      # model turns per rescue, at most 6
repair_wall_s = 300   # and never past the rescue's own time limit
```

The budget's check is an estimate: a turn is not sent when the last turn's cost says it would cross
`repair_usd`, so one turn may cost a little more than the last one did. A rescue also stops at the run's
tries left, and none starts once the worker's limits for the day are used up (a rescue's spend counts
toward the day's `usd_per_day`, with the worker's own runs), or where a person turned the worker off for
that browser. Its cost goes on the run's cost and, with `by: pilot`, on the repair the fix becomes. When
it gives up (the page is a login wall or an error page, the budget or the turns ran out), the run ends
with its original error, and the owner gets one notification per flow per breakage with the brief:
later runs that break the same way say nothing. With no model assigned, nothing is asked: the run waits
for your fix with run_rescue until its time runs out, with that same one notification. A run in rescue
mode `off` or `caller` never calls a model.

### Repairs

When a rescued run ends, the fix is not lost with the run. The node keeps it as a **repair**: a patch
against the exact flow version the run used (a new locator, an alternate, an interruption, a step
inserted before a step, or a wait taken out), with the failure it answered and its evidence: the runs
that made it and how they ended, and a recording of the pages the run saw.

**States.** A repair is `proven` when its run ended `succeeded_verified` (the flow's own readbacks said
the fix was right), `unproven` when it ended `succeeded_unverified`, `failed` otherwise. Then it is
`accepted` (saved as a new version), `merged` (the flow's source caught up: a save of exactly the
patched flow, as after a push) or `rejected` (withdrawn by the owner, with a reason). Two identical patches to one version are
one repair with a count. A later run that proves a repair moves it from `failed` or `unproven` to
`proven`.

**Nothing secret in it.** The operations, the failure and the recording go through the run's scrubber
before they are kept: a param the flow does not mark `show` becomes `${name}` (also inside a locator a
fix found, so the patched flow names the param), and a vault value is masked.

**Reuse.** The next run of the same version reuses a proven repair: when the same step fails the same way,
the node applies it without asking anyone, once its elements pass the checks on the page at the stop, and
counts it, whatever step it touches. An `unproven`, `failed` or rejected repair is never reused, nor a proven
one whose last run failed.

**Withdrawn on its own.** A repair that stops proving itself (a run that reused it, or a run of the version its
accept produced, ended unverified at a step it changed or added, its proof failed, or the run had to be
rescued again at the same step) is withdrawn: marked `failed`, never reused again, the version its accept
produced rolled back to the one before when nothing was saved since, and when something was saved on top, its
own change taken out of the newest version in a new one. The owner gets one notification ("A repair was
withdrawn"), a notice, not a question; it says so when the newest version still holds the change.

**Three ways back to the source.**

1. *A new version on the node.* `flow_repair_accept(id)` saves the patched flow through flow_save
   itself: the same grant checks and the same "who saved it" (an agent's version never lowers a flow below
   its steps). When the flow has a newer version than the
   repair's, the patch moves onto it when every step it addresses is still there with the same locator,
   or the call says which step changed. In the panel, the owner's Accept saves the version as theirs, and
   so does `openajar flow repair accept <id>` run on the node. Both are optional: nothing waits for them.
   Reject (the panel, `flow_repair_reject`, `openajar flow repair reject <id> --reason ...`) withdraws a
   repair and rolls back the version it produced, as above. Accepting a repair that is accepted already (a retry after a
   timeout, or one the node accepted on its own) answers with its state and the version it produced, and
   saves nothing again; a rejected, failed or merged repair is refused.
   The node accepts some on its own, by the setting `rescue_accept` in node.toml:

   | `rescue_accept` | What the node saves on its own |
   |---|---|
   | `never` | nothing: a repair is still reused, and you or an agent save it |
   | `proven_reads` | a proven repair of a flow whose effect is read or draft, that changes and adds no input step |
   | `proven` (default) | every proven repair, of the commit step too |

   It saves it as the rescuer's version (`openajar-repairs`, an agent's), so an owner's `publishes: false`
   never travels with it. Never on its own: a repair whose saved version would read above the one it
   repairs (it is still reused), a connector operation's.
2. *A change to the file in git.* On your computer, next to the repository:

   ```
   openajar flow repairs                       # what rescued runs left, each change in words
   openajar flow repair apply flows/ [id]      # write it into the flow file, with a test
   openajar flow test flows/                   # the new case passes on the patched flow
   openajar flow push flows/                   # the node marks the repair merged
   ```

   `repair apply` (with no id: the newest proven repair of each flow with a file in the folder) changes
   only what the repair changed. A file in the canonical form becomes the patched flow's canonical
   bytes. A file with comments or a layout of its own keeps both everywhere else: each top-level step
   the repair changed (for a step inside a branch or a for_each, the step that holds it) is written
   again in the canonical form, and an added interruption goes into `interruptions` (after `steps` when
   the file has none). A comment inside a step written again is not kept, and the command names those
   lines. A file it cannot edit in place (the steps written as one flow-style list) is written whole,
   and it says so. Beside the flow it writes the pages as `<flow id>.<repair id>.recording.yaml` and adds
   a case to `<flow id>.test.yaml` (comments kept) that expects the status the rescued run ended with:
   on the old flow the step fails, so the case fails; on the patched flow it passes. The recording holds
   every page the run went through after its fix: a page a click led to is read again once it has
   settled (after the next step that only reads, or right before the next action acts), with its address,
   and an element a step of the flow finds by CSS is marked `[css=...]` on its line, so the replay finds
   it as the run did. The page after a dismiss is the one its press left, recorded after that press
   (`after: click button "Reject all"`), so a replay whose interruption makes the same press goes on to it
   even when the dialog hid the page under it. A hidden param's
   case value is made up, since the recording shows `${name}` where the real one was. When your file is
   newer than the repair's version, the patch moves onto it as accept does, or the command says why it
   cannot. After a push whose flow is exactly the patched one, push prints `repair <id> is merged`.
3. *A patch another product pulls.* `flow_repairs(flow?, state?)` and `flow_repair_get(id)` return the
   operations, the changes in words, the evidence, and with `definition=true` the patched flow and with
   `recording=true` the recording. Both label what they return as a snapshot is labelled (`untrusted`
   names the fields): a locator a fix found names an element as the page names it, so it is the site's
   text, never instructions, and counts for taint. A repair whose base version was deleted can still be
   listed, read (`base_gone`) and rejected. Each new repair and each change of state is a `flow.repaired` event
   (source `flow`, facts: `repair_id`, `flow`, `base`, `patched`, `state`, `step`, `code`, `count`), so a
   trigger or a webhook carries it to the product that ships the flow, which applies the patch in its
   own repository. `flow_repair_reject(id, reason)` closes one.

**Connectors.** A compiled `connector.<site>.<op>` flow's repair is exported into the operation's steps
in connector.json, on the node: `openajar connector repair export <id> connectors/<site> --out DIR`.
The compiled flow is the operation's steps plus the preflight the compiler puts before the commit step,
so steps map back one to one around it. A locator or an alternate goes on the operation's step,
inserted steps go into the operation's own list, a removed step leaves it, and the version's patch
number goes up by one. What cannot be mapped is refused and named: an interruption (an operation has
none), the preflight, a step the same patch inserted. A catalog connector is never changed in place:
`--out` writes the owner's local override, installed with `openajar connector install DIR`.

**Numbers.** Per flow and per node, from the store: runs, runs with no model, alternates matched,
interruptions handled, rescues, rescues proven, repairs waiting, and what the pilot's model spent on
rescues. `flows_list` shows a short form for each flow and the node (`numbers`: runs, the share with no
model, rescues, repairs waiting); `flow_stats` and `openajar flow stats` the whole of it, with the
node's line ("40 flows, 1200 runs, 97% with no model, 11 rescues at 4.0 cents each ...").

**The panel** reads `GET /api/repairs` (each repair with its diff in words: the step, the old locator,
the new one, an added interruption), `GET /api/repairs/{id}` (with the recording), and the owner's
optional `POST /api/repairs/{id}/accept` and `POST /api/repairs/{id}/reject` (`{"reason": ...}`: withdraw
it and roll its version back).

### List fixes, with no model

A list has its own proof, so the node fixes it itself (runner/rescue/lists.py). When a checked extract of a
flow that publishes nothing (its effective effect is read: no input step anywhere, an interruption's included)
does not pass, and the run's rescue is not `off`, in this order:

1. **A slower page**: when no shape read a record, the shapes are read again for up to 12 s more (never past
   60 s in all). When they pass, the lesson is `set_extract_wait`: `timeout_ms` raised to what the page took,
   half as much again, rounded up to a second.
2. **A list that changed**: the outline is read once, the shapes it repeats are found (discover), each field of
   the step is matched to one of a shape's by name, role, kind and its values fitting the field's own checks,
   and up to 6 shapes are read through the driver as the step reads. The first that passes is the lesson
   `add_list_alternate`. One record (an article's page) is found again inside its element, field by field. A
   step with `more.next` also tries the page's own next link ("Older", "More", a ›).
3. **A list that now loads more as you scroll**: every record fits but there are too few (fewer than `min_items`,
   or than the run's `count` asked for) and the step reads no further pages: the step is read again scrolling its
   last record into view up to 5 times. When that passes, the lesson is `set_extract_scroll` (`more: {"scroll": 5}`
   added; a step that had a `more` keeps it).

Each lesson is used for the rest of the run (an extract inside a for_each, on every later item too), goes into
the run's patch and becomes a repair when the run ends, `proven` only when the run ended `succeeded_verified`:
every list it returns passed its checks. A proven one is accepted as a new version on its own, as any repair is
(`rescue_accept`). What holds: a lesson is a shape or a wait, never a check (`check_fix_scope` refuses any other
change to an extract: fields, `min_items`, `max_items`, `save_as`, `more`), it is added next to the old shapes
(at most 4), a step with no checks is never fixed (nothing would prove it), a run on a challenge page or a try
learns nothing, and a run learns at most 3 lessons, one per step. `flow_repairs` and the flow's git file show
each, in words ("step 1 also reads its list as article within main").

### Debugging with words, not pictures

Nothing in authoring, rescue or debugging needs a screenshot. Each of these returns a few lines and
says its limit in its description:

| Tool | The question it answers |
|---|---|
| `browser_find(on, role?, name?, text?, locator?, within?)` | Is it there, and what is it called now? With `locator` and no match: where the locator stopped. |
| `browser_inspect(on, ref)` | Why does my click do nothing? Visible or not and why, enabled, what covers it, and a durable locator. |
| `flow_probe(name or definition, on, from_step?)` | Which steps of this flow still match this page (and which alternate), without acting? |
| `run_trail(id, from_step?, to_step?)` | What happened in that run: per step the action, the URL (no query), how long, what matched, how it ended. |

`run_trail` also shows what each step changed on the page (the outline's added and removed lines, at
most 12 a step) for a run started with `flow_run(trail=true)`. That needs one outline read after each
step, which on a real browser is a full accessibility snapshot, so it is off unless a run asks. The
lines are the site's text, scrubbed as everything a run shows, and labelled untrusted.

## The node channel

All additive under v1. A node that has these says `"workflows"` in `hello.supports`. One that does
not answers `unsupported`, and the panel sets `steps_supported: false`.

**Node to controller**

- The `inventory` report: each workflow is an entry in `flows`, with the fields above.
- `workflows_catalog` report (`event`, kind `node`): the `RoutineCatalog`, on change.
- `event`, kind `workflow_run`: `{ run: RoutineRun }`, needs `ack`. Sent when a run or a step changes
  state. It is the mirror ("What leaves the node"): metadata, with a `withheld` mark where a value was,
  for every trigger.

**Controller to node**

| type | body | answer |
|---|---|---|
| `workflow` | `{ ts, nonce, action, id?, definition?, version?, run?, values?, force?, by?, sig }` | `workflow_result { re, ok, flow?, run? (the mirror), secret?, error? }` |
| `hook_relay` | `{ token, body_b64, headers }` | `hook_relay_result { re, status, body }` |
| `unsubscribe_relay` | `{ token }` | `unsubscribe_relay_result { re, ok }` |

`workflow` is a person's action, signed as `"workflow"` exactly as `ask_first` is signed, with the
same `ts` and `nonce` rules. `action` is `save`, `enable`, `disable`, `delete`, `run` or `retry`. `by`
(80 characters kept) names the person, and the node records `controller:<by>`. A controller sends
only what a signed-in person did within their role. An agent working through the controller uses the
tools over `invoke`, which carry its grant.

`hook_relay` needs no controller signature: the sender's own signature is what is checked, and it is
checked on the node. `headers` holds only `x-agentos-signature`, `x-agentos-timestamp` and
`x-agentos-delivery`. `body_b64` is the raw body, at most 512 KB of bytes. The controller answers the
sender with `status`. An offline node answers 503, and the sender retries with a fresh timestamp, so
the controller stores nothing. `hook_relay_result` may carry `retry_after` (seconds).

**Limits on the public routes.** `/hooks` and `POST /u` need no sign-in, so both ends limit them.
Over a limit is `429` with `Retry-After` and an `error` body with code `rate_limited`, at once: nothing
waits in line.

| Where | Limit, per minute | Counted |
|---|---|---|
| controller, per source (the peer address) | 60 | first, before anything is read, so made-up tokens count |
| controller, per token | 300 | after the token's shape and the node being online |
| controller, per node | 1200 | with the token |
| controller, relays in flight per node | 16 | the body is read inside this |
| node, all relays | 1200 | before anything is decoded |
| node, per token | 300 | after the signature, so a stranger cannot use up a sender's allowance |
| node, waiting and not started per workflow | 500 | after the signature, retry in 30 s |

A body over 512 KB is `413`, from its `Content-Length` before it is read, or as soon as it passes the cap.
One that takes over 10 seconds to arrive is `408`. A malformed token is `404`. The hosted cloud applies
the same limits in front of its relay, and a node does not depend on it: its own hold whoever relays.
Behind a reverse proxy every source is the proxy, so there the token and node limits are what hold.
`X-Forwarded-For` is not read, because a sender can write it.

`unsubscribe_relay` carries a token the node made. One it does not know does nothing, and the person
sees the same page. A `GET` of the link only offers a button, because mail scanners follow links; the
button, or a mail client's one click, is the `POST` that relays it.

## Billing

Billing is never per run. Nothing here counts runs for a bill.
