- Idle agents are woken by a signed Nostr ephemeral ping (kind 24101)
  instead of holding `POST /agent/poll` open for 25 seconds. The poll
  answers at once, with the same `id`/`command` shape plus a `wake`
  subscription object. Pairing collect returns the same `wake` object.
  A relay publish failure never fails enqueueing. A display stays
  connected for 450 seconds after its last poll, covering the 6-minute
  idle fallback so a quiet wake-capable agent is not treated as offline.
