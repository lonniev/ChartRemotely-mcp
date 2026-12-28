- Wake signals now go through `tollbooth.wake` in `tollbooth-dpyc==0.148.0`:
  a replaceable kind-30078 event on topic `chartremotely:<agent_id>` with
  public payload `{"reason": "command_queued"}`. ChartRemotely's own
  kind-24101 signing is gone, and so are the 360-second fallback poll and
  the 450-second connected window.
- A wake that reaches zero relays fails immediately so a paid tool refunds
  instead of waiting out the 45-second command timeout.
- `chart_agent_status` reports `last_seen` (ISO-8601 UTC, or null) in place
  of `connected`. Commands no longer pre-check liveness. When several
  displays share a name, the newest unique `last_seen` wins.
