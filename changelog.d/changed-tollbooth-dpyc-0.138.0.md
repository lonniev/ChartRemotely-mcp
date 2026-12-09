- tollbooth-dpyc 0.137.0 → 0.138.0. A Secure Courier request DM (NIP-40) and the
  courier link now last one hour, the same as the nonce, up from ten minutes;
  other DMs keep ten minutes. A relay whose NIP-11 document says it keeps
  events only in memory is never pinned as the courier rendezvous. A process
  that finds its own courier request expired removes the vault's pending
  record only if the vault still holds that same request (same nonce), so a
  stale process no longer deletes a newer request another process opened. The
  lock also moves httpx 0.28.1 → 0.29.0, which tollbooth-dpyc 0.138.0 pins.
