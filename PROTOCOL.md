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
  |--- subscribe to wake events ---------->|   (Nostr relays; idle)
  |                                        |
  |   command queued                       |
  |<-- kind 30078 wake --------------------|   (no command, no secret)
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

An agent that still looks only at `command` keeps working. There is no
fallback poll interval: idle agents wait on the relay subscription.

## Nostr push-wake

Signing, verification, and relay fan-out live in `tollbooth.wake`
(`tollbooth-dpyc==0.148.0`). ChartRemotely only names the topic, the
public payload, and the subscription details returned to agents.

### Event

| | |
|---|---|
| Kind | `30078` (NIP-78, parameterized-replaceable) |
| Author | this operator's key, derived from `TOLLBOOTH_NOSTR_OPERATOR_NSEC` |
| Tags | `["d", "chartremotely:<agent_id>"]`, `["t", "chartremotely-wake"]`, `["expiration", "<unix>"]` |
| Content | compact JSON `{"reason":"command_queued"}`. Public on the relays. Never a command, ticker, npub, secret, or reply |
| Relays | `TOLLBOOTH_NOSTR_RELAYS` when set (comma-separated `wss://` URLs); otherwise the DPYC relay set from `tollbooth.relay_registry` |

The operator signs with the same nsec it already uses for Secure Courier
and the vault cipher. Publish uses `tollbooth.wake.publish_wake`.
`expires_at` is now plus the command timeout (45 seconds for a tool call,
25 for `/agent/forward`, 10 for the follow-up read after a live snapshot).

If `publish_wake` reaches zero relays, enqueueing fails immediately. A
paid tool rolls the debit back instead of waiting out the timeout. The
queued row is deleted either way.

Kind 30078 is stored and replaceable per `(author, kind, d)`. An agent
that reconnects can read the latest unexpired wake for its topic.

### Subscription details

Returned as `wake` on a successful `/agent/collect` and on every
successful `/agent/poll`:

```
{
  "kind": 30078,
  "topic": "chartremotely:<agent_id>",
  "tag": "chartremotely-wake",
  "relays": ["wss://…", "..."],
  "operator_pubkey": "<64 hex chars>",
  "operator_npub": "npub1…",
  "authors": ["<operator_pubkey>"],
  "filter": {
    "kinds": [30078],
    "authors": ["<operator_pubkey>"],
    "#d": ["chartremotely:<agent_id>"],
    "limit": 1
  }
}
```

If the operator cannot derive its public key, `operator_pubkey`,
`authors`, and `filter` are omitted. An agent that cannot name the
signer must not treat a wake as authentic.

The default listen set drops `relay.snort.social` (short idle timeout).
An explicit `TOLLBOOTH_NOSTR_RELAYS` override is passed through.

There is no separate config endpoint. Collect delivers the subscription
at pairing; poll refreshes relays and keys without another round trip.

### Agent verification

On each relay event the agent accepts a wake only when
`tollbooth.wake.verify_wake` (or the same checks) succeeds:

1. `kind` is `30078`
2. `pubkey` equals `operator_pubkey` from the latest `wake` object
3. the Schnorr signature verifies over the recomputed event id (NIP-01)
4. tags include `["d", "chartremotely:<this agent's agent_id>"]`
5. NIP-40 `expiration` is still in the future

A matching event means "poll now", never "run this". The payload is
public coordination metadata only. A forged, expired, or mis-tagged
event is dropped.

### Idle behaviour the operator expects

A wake-capable agent:

- keeps a relay subscription open with `filter` above
- on a verified wake, `POST /agent/poll` once and runs any command
- on relay reconnect, reads or receives the latest unexpired wake and
  polls once in case a signal arrived while it was gone

There is no `fallback_poll_seconds`. A command is only meaningful now.
If the agent does not poll before the caller times out (45 seconds for a
tool call, 25 for `/agent/forward`), the row is deleted and the caller
is refunded or told the display did not answer.

## Last seen

`last_seen` is written on every authenticated `/agent/poll`. Idle agents
no longer heartbeat, so `last_seen` is a record of the last poll, not a
live connected flag.

`chart_agent_status` reports `last_seen` as an ISO-8601 UTC timestamp,
or `null` if the display has never polled. The `connected` field is
gone.

Commands do not consult `last_seen`. A tool call or `/agent/forward`
queues the command, publishes the wake, and waits out the timeout.
When several displays share a name, the one with the newest unique
`last_seen` is chosen; a tie is refused with the candidates.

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
could mean (`candidates`), 503 a wake that reached no relay, 504 no answer.
Unmetered.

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

One hit is the display. Several: the one with the newest unique
`last_seen`; a tie is refused with the candidates. None: refused with the
owner's names. Deterministic, no model.

## Failure modes worth naming

| | |
|---|---|
| Agent silent | The command is queued and woken. If nothing answers before the timeout, the caller is refunded |
| Agent refuses | Out-of-vocabulary requests return the agent's refusal text, unmetered |
| Operator down | The patron's agent still works locally. Nothing about the local install depends on the operator |
| Wake reaches zero relays | Enqueueing fails immediately and a paid tool refunds. The command row is deleted |
