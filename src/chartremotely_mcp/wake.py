"""Nostr push-wake: a signed ping that tells one idle agent a command is waiting.

The operator never connects to a patron. An idle agent used to hold
``POST /agent/poll`` open so a command could be handed over the moment it
was queued. That hold kept Horizon and Neon awake around the clock. The
replacement is a Nostr ephemeral event: when a command is queued, the
operator publishes a wake ping; the agent, subscribed to the relay, then
polls once and claims the row.

The ping carries no command and no secret. The command stays in
``chart_commands`` until the agent claims it over the existing HTTP
routes. A missed ping is not a lost command: the row waits until the
caller times out, and a wake-capable agent also polls on a slow fallback
so Neon can autosuspend between those checks.

Signing and relay fan-out reuse the Tollbooth stack already on this
operator: the operator nsec, ``pynostr`` (via ``tollbooth-dpyc[nostr]``),
``tollbooth.relay_registry`` for the DPYC relay set, and
``tollbooth.nostr_profile.publish_event`` for the NIP-20 publish.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from chartremotely_mcp.agents import CONNECTED_WITHIN_SECONDS, FALLBACK_POLL_SECONDS

logger = logging.getLogger(__name__)

#: NIP-01 ephemeral kind. Relays forward it to current subscribers and do
#: not store it, which is what a wake ping wants: a late subscriber should
#: poll, not replay yesterday's pings.
WAKE_KIND = 24101
#: Single-letter tag naming the target agent. Relays index it, so a
#: subscriber asks only for its own pings (NIP-01 ``#d``).
WAKE_TAG = "d"
#: Topic tag so a packet capture of the relay traffic is readable.
WAKE_TOPIC = "chartremotely-wake"
#: Relays that do not answer in this many seconds are abandoned. A wake
#: is useful only if it arrives inside the command timeout.
PUBLISH_TIMEOUT_SECONDS = 5.0


def wake_filter(agent_id: str, operator_pubkey_hex: str) -> dict[str, Any]:
    """The NIP-01 subscription filter one agent uses for its own pings."""
    return {
        "kinds": [WAKE_KIND],
        "authors": [operator_pubkey_hex],
        f"#{WAKE_TAG}": [agent_id],
    }


def subscription(agent_id: str, *, relays: list[str],
                 operator_pubkey_hex: str | None,
                 operator_npub: str | None) -> dict[str, Any]:
    """Wake subscription details returned to a paired agent.

    ``authors`` and ``filter`` are omitted when the operator cannot name
    its own key: an agent that cannot verify the signer must not treat a
    ping as authentic, and an empty author list would subscribe to anyone.
    """
    details: dict[str, Any] = {
        "kind": WAKE_KIND,
        "tag": WAKE_TAG,
        "topic": WAKE_TOPIC,
        "relays": list(relays),
        "fallback_poll_seconds": FALLBACK_POLL_SECONDS,
        "connected_within_seconds": CONNECTED_WITHIN_SECONDS,
    }
    if operator_pubkey_hex:
        details["operator_pubkey"] = operator_pubkey_hex
        details["authors"] = [operator_pubkey_hex]
        details["filter"] = wake_filter(agent_id, operator_pubkey_hex)
    if operator_npub:
        details["operator_npub"] = operator_npub
    return details


def sign_wake(agent_id: str, nsec: str, *, created_at: int | None = None) -> dict[str, Any]:
    """A signed wake event for ``agent_id``. Content is empty: the ping is the signal."""
    from pynostr.event import Event
    from pynostr.key import PrivateKey

    key = PrivateKey.from_nsec(nsec) if nsec.startswith("nsec1") else PrivateKey(bytes.fromhex(nsec))
    event = Event(
        kind=WAKE_KIND,
        content="",
        pubkey=key.public_key.hex(),
        created_at=int(time.time() if created_at is None else created_at),
        tags=[[WAKE_TAG, agent_id], ["t", WAKE_TOPIC]],
    )
    event.sign(key.hex())
    return event.to_dict()


def verify_wake(event: object, *, agent_id: str, operator_pubkey_hex: str,
                now: float | None = None, max_age: float = 120.0) -> bool:
    """Whether ``event`` is an authentic wake for this agent from this operator.

    Used by tests here and documented for the agent: kind, author, ``#d``,
    Schnorr signature, and a created_at that is neither stale nor far in
    the future. Content is ignored; a ping is never a command.
    """
    if not isinstance(event, dict):
        return False
    if event.get("kind") != WAKE_KIND or event.get("pubkey") != operator_pubkey_hex:
        return False
    tags = event.get("tags")
    if not isinstance(tags, list) or [WAKE_TAG, agent_id] not in tags:
        return False
    try:
        created = int(event.get("created_at") or 0)
        clock = time.time() if now is None else now
        if created > clock + 60 or clock - created > max_age:
            return False
        from pynostr.event import Event
        return bool(Event.from_dict(event).verify())
    except Exception:  # noqa: BLE001 — a malformed event is not a wake
        return False


def _nsec_of(runtime: Any) -> str | None:
    try:
        nsec = runtime._get_nsec()
    except Exception:  # noqa: BLE001 — boot without nsec is a warning, not a crash
        return None
    return nsec or None


def _operator_identity(runtime: Any) -> tuple[str | None, str | None]:
    pubkey = None
    npub = None
    try:
        pubkey = runtime.operator_pubkey_hex()
    except Exception:  # noqa: BLE001
        pubkey = None
    try:
        npub = runtime.operator_npub()
    except Exception:  # noqa: BLE001
        npub = None
    return pubkey, npub


def configured_relays() -> list[str]:
    """Relay URLs from the operator override, else the DPYC registry cache.

    Does not fetch. Call :func:`resolve_relays` from an async path so a
    cold cache is warmed without hitting ``asyncio.run`` on the event loop.
    """
    from chartremotely_mcp.config import get_settings

    override = (get_settings().tollbooth_nostr_relays or "").strip()
    if override:
        return [part.strip() for part in override.split(",") if part.strip()]
    try:
        from tollbooth.relay_registry import get_relays
        return list(get_relays())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Nostr relays unavailable for wake publish: %s", exc)
        return []


async def resolve_relays() -> list[str]:
    """Warm the DPYC relay cache, then return the relay URLs to publish to."""
    from chartremotely_mcp.config import get_settings

    override = (get_settings().tollbooth_nostr_relays or "").strip()
    if override:
        return [part.strip() for part in override.split(",") if part.strip()]
    try:
        from tollbooth.relay_registry import ensure_relays_seeded
        await ensure_relays_seeded()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not seed the Nostr relay cache: %s", exc)
    return configured_relays()


async def details_for(agent_id: str, runtime: Any) -> dict[str, Any]:
    """Wake subscription details for one paired agent."""
    relays = await resolve_relays()
    pubkey, npub = _operator_identity(runtime)
    return subscription(agent_id, relays=relays, operator_pubkey_hex=pubkey,
                        operator_npub=npub)


async def publish_wake(agent_id: str, runtime: Any) -> bool:
    """Publish a wake ping for ``agent_id``. Never raises.

    Returns True when at least one relay accepted the event. A missing
    nsec, an empty relay set, a signing error, or a relay refusal is
    logged and reported as False so the caller can leave the command in
    ``chart_commands``.
    """
    try:
        nsec = _nsec_of(runtime)
        if not nsec:
            logger.warning("Wake for %s skipped: operator nsec is not available", agent_id)
            return False
        relays = await resolve_relays()
        if not relays:
            logger.warning("Wake for %s skipped: no Nostr relays configured", agent_id)
            return False
        event = sign_wake(agent_id, nsec)
        from tollbooth.nostr_profile import publish_event
        result = await asyncio.wait_for(
            asyncio.to_thread(publish_event, event, relays),
            timeout=PUBLISH_TIMEOUT_SECONDS + 2,
        )
        if result.get("success"):
            logger.info("Wake for %s accepted by %s/%s relay(s)",
                        agent_id, result.get("accepted"), result.get("attempted"))
            return True
        logger.warning("Wake for %s was not accepted by any relay: %s",
                       agent_id, result.get("error") or result.get("relays"))
        return False
    except Exception as exc:  # noqa: BLE001 — enqueueing must not fail because a ping did
        logger.warning("Wake for %s failed (command stays queued): %s", agent_id, exc)
        return False
