# Agent protocol

How the operator reaches a display it does not own.

## Design constraints

**The work is irreducibly local.** Driving a desktop chart means
synthesising input into a GUI on a specific machine. A remote MCP can never
do that directly, so the operator is a broker and the agent is the executor.

**The agent dials out.** The patron's machine holds an outbound connection
to the operator and never listens on a public port. No Funnel, no NAT
traversal, no firewall rules, and nothing on the patron's network is
reachable from the internet. This is the single most important choice here:
the alternative — each patron exposing an HTTPS endpoint — is worse in every
respect.

**The agent is the final authority on what it will do.** The operator
relays a request; the agent decides whether it is in the vocabulary. A
compromised operator cannot widen the surface.

## Pairing

Binding an agent to an npub, without the patron ever sending a credential
to their own machine.

```
1. patron installs the agent and runs:  chartremotely pair
   -> the agent prints a short pairing code and begins polling

2. patron calls pair_agent(code, label) on the operator
   -> operator binds npub <-> agent, mints an agent secret

3. the agent's next collect returns the secret, its assigned agent id,
   and the wake subscription (see "Nostr push-wake")
   -> it persists the identity and opens the relay subscription

4. the code expires: single use, short lived
```

The patron proves a machine is theirs. They never hand over access to it.

`POST /agent/collect` when paired:

```
{
  "paired": true,
  "agent_id": "<16 hex chars>",
  "secret": "<bearer secret>",
  "wake": { ... subscription details ... }
}
```

`wake` is additive. An agent that ignores unknown keys still receives
`agent_id` and `secret`.

## Relay

```
agent                                   operator
  |--- subscribe to wake pings ----------->|   (Nostr relays; idle)
  |                                        |
  |   command queued                       |
  |<-- kind 24101 wake ping ---------------|   (no command, no secret)
  |--- POST /agent/poll ------------------->|
  |<-- {id, "set PLTR | scalp", wake} -----|   (after debiting the npub)
  |--- {id, "Showing PLTR at scalp.",      |
  |         proof: <png>} ---------------->|
```

Commands are the agent's own vocabulary, verbatim. The operator does not
parse or rewrite them; it meters, routes, and returns the reply.

`POST /agent/poll` authenticates `{agent_id, secret}`, records `last_seen`,
and returns at once:

- work waiting: `{"id": "<uuid>", "command": "<opaque>", "wake": { ... }}`
- nothing waiting: `{"wake": { ... }}`

An agent that still looks only at `command` keeps working. Until it
subscribes to wake pings it must pause between empty polls; the operator
no longer holds the request open.

## Nostr push-wake

The contract the follow-up `ChartRemotely-agent` change implements.

### Event

| | |
|---|---|
| Kind | `24101` (NIP-01 ephemeral, `20000`–`29999`) |
| Author | this operator's key, derived from `TOLLBOOTH_NOSTR_OPERATOR_NSEC` |
| Tags | `["d", "<agent_id>"]`, `["t", "chartremotely-wake"]` |
| Content | empty string. Never a command, never a secret, never a reply |
| Relays | `TOLLBOOTH_NOSTR_RELAYS` when set (comma-separated `wss://` URLs); otherwise the DPYC relay set from `tollbooth.relay_registry` (Oracle `get_relays`, published `relays.json` if the Oracle is silent) |

The operator signs with the same nsec it already uses for Secure Courier
and the vault cipher (`pynostr`, via `tollbooth-dpyc[nostr]`). Publish
uses `tollbooth.nostr_profile.publish_event` (NIP-20 `OK`). A publish
failure is logged; the command stays in `chart_commands`.

Ephemeral kinds are not stored. An agent that was disconnected when the
ping was sent must poll: on reconnect, and on the fallback interval.

### Subscription details

Returned as `wake` on a successful `/agent/collect` and on every
successful `/agent/poll`:

```
{
  "kind": 24101,
  "tag": "d",
  "topic": "chartremotely-wake",
  "relays": ["wss://…", "..."],
  "operator_pubkey": "<64 hex chars>",
  "operator_npub": "npub1…",
  "authors": ["<operator_pubkey>"],
  "filter": {
    "kinds": [24101],
    "authors": ["<operator_pubkey>"],
    "#d": ["<agent_id>"]
  },
  "fallback_poll_seconds": 360,
  "connected_within_seconds": 450
}
```

If the operator cannot derive its public key, `operator_pubkey`,
`authors`, and `filter` are omitted. An agent that cannot name the
signer must not treat a ping as authentic.

There is no separate config endpoint. Collect delivers the subscription
at pairing; poll refreshes relays and keys without another round trip.

### Agent verification

On each relay event the agent accepts a wake only when all of these hold:

1. `kind` is `24101`
2. `pubkey` equals `operator_pubkey` from the latest `wake` object
3. the Schnorr signature verifies over the recomputed event id (NIP-01)
4. tags include `["d", "<this agent's agent_id>"]`
5. `created_at` is at most 60 seconds in the future and at most 120
   seconds in the past

Content is ignored. A matching event means "poll now", never "run this".
A forged or mis-tagged event is dropped.

### Idle behaviour the operator expects

A wake-capable agent:

- keeps a relay subscription open with `filter` above
- on a verified wake, `POST /agent/poll` once and runs any command
- otherwise polls at most once every `fallback_poll_seconds` (360),
  which is longer than Neon NewEngland's five-minute autosuspend
- on relay reconnect, polls once in case a ping was missed

A command is only meaningful now. If the ping is missed and the agent
does not poll before the caller times out (45 seconds for a tool call,
25 for `/agent/forward`), the row is deleted and the caller is refunded
or told the display did not answer.

## Online status

`last_seen` is written on every authenticated `/agent/poll`.
`Agent.connected()` is true when `last_seen` is younger than
`connected_within_seconds` (450: the 360-second fallback plus 90 seconds
of slack).

That window is what `chart_agent_status` reports, what
`/agent/forward` uses to refuse an offline target with 503, and what
picks the live display when several share a name. A healthy idle
wake-capable agent that last polled on the fallback is still connected.
A machine silent past 450 seconds is offline: forward fails fast, and a
tool call still waits out the command timeout if it was already queued
against a display that then went quiet.

The 90-second window belonged to the 25-second hold. Keeping it would
mark every idle wake-capable agent offline.

## Metering

The npub is debited **before** the command is relayed, and refunded if the
agent reports failure or does not answer within the timeout. Free tools are
never metered.

## Multiple displays

One npub may pair several agents — a desk, a wall, a second location. Each
gets an id and a patron-supplied label, so `show_chart(symbol, display:
"east wall")` addresses one of them. A patron with a single agent may omit
it.

## Forwarding between displays

A voice command is heard by one Mac, but may be meant for another display of
the same owner. The hearing agent posts to `/agent/forward`:

```
{agent_id, secret, display: "<name as dictated>", cmd: "set PLTR | daily"}
```

The operator authenticates the caller, finds `display` among the caller's
owner's displays only — by agent_id, or by a loosely matched name (see
"Naming a display") — relays `cmd` opaque, and returns `{display, reply}`.
`{self: true}` means the name is the caller's own and it runs the command
itself. 404 carries the owner's names (`displays`), 409 the displays the name
could mean (`candidates`), 503 an offline target, 504 no answer. Unmetered.

## Naming a display

Every tool's `display` and `/agent/forward` resolve a name the same way, in
the operator only (agents pass what was said through verbatim). Rules are
tried in order and the first that finds anything decides:

1. the same name ignoring case, spaces, hyphens, underscores and dots
   ("mac-mini" is "Mac Mini"), or the exact agent_id;
2. the same words in any order ("mini mac");
3. every word said is a word of the name ("mini", "office" for "office wall");
4. the start of the name ("macm");
5. rules 2 and 3 on American Soundex codes, word by word ("mack meeny").

One hit is the display. Several: the one live display among them, if exactly
one is live; otherwise refused with the candidates. None: refused with the
owner's names. Deterministic, no model.

## Failure modes worth naming

| | |
|---|---|
| Agent offline | `show_chart` fails fast and refunds. It does not queue: a chart command is only meaningful now |
| Agent refuses | Out-of-vocabulary requests return the agent's refusal text, unmetered |
| Operator down | The patron's agent still works locally. Nothing about the local install depends on the operator |
| Wake publish fails | The command stays queued until the caller times out. The enqueue itself succeeds |
