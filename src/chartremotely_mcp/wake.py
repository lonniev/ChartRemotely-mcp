"""ChartRemotely wake: one kind-30078 signal per queued command.

Signing, verification, and relay fan-out live in ``tollbooth.wake``. This
module only names ChartRemotely's topic, the public payload, the relay
override, and the subscription details a paired agent needs.

Kind 30078 ``content`` is public on the relays. The payload is
``{"reason": "command_queued"}`` and nothing else: no patron npub, no
ticker, no command, no secret. The command stays in ``chart_commands``
until the agent claims it over HTTP.

If the wake reaches zero relays, enqueueing fails immediately so a paid
tool can roll the debit back instead of waiting out the command timeout.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from tollbooth.wake import WAKE_KIND, publish_wake, subscription_relays

logger = logging.getLogger(__name__)

#: ``d`` tag prefix. The full topic is ``chartremotely:<agent_id>``.
TOPIC_PREFIX = "chartremotely"
#: NIP-01 ``t`` tag derived from the topic prefix by ``tollbooth.wake``.
WAKE_TAG = "chartremotely-wake"
#: Public coordination metadata only. Never a command, ticker, npub, or secret.
WAKE_PAYLOAD = {"reason": "command_queued"}


def topic_for(agent_id: str) -> str:
    """The replaceable-event topic one agent subscribes to."""
    return f"{TOPIC_PREFIX}:{agent_id}"


def wake_filter(agent_id: str, operator_pubkey_hex: str) -> dict[str, Any]:
    """The NIP-01 subscription filter one agent uses for its own wakes."""
    return {
        "kinds": [WAKE_KIND],
        "authors": [operator_pubkey_hex],
        "#d": [topic_for(agent_id)],
        "limit": 1,
    }


def subscription(agent_id: str, *, relays: list[str],
                 operator_pubkey_hex: str | None,
                 operator_npub: str | None) -> dict[str, Any]:
    """Wake subscription details returned to a paired agent.

    ``authors`` and ``filter`` are omitted when the operator cannot name
    its own key: an agent that cannot verify the signer must not treat a
    wake as authentic, and an empty author list would subscribe to anyone.
    """
    details: dict[str, Any] = {
        "kind": WAKE_KIND,
        "topic": topic_for(agent_id),
        "tag": WAKE_TAG,
        "relays": list(relays),
    }
    if operator_pubkey_hex:
        details["operator_pubkey"] = operator_pubkey_hex
        details["authors"] = [operator_pubkey_hex]
        details["filter"] = wake_filter(agent_id, operator_pubkey_hex)
    if operator_npub:
        details["operator_npub"] = operator_npub
    return details


def _nsec_of(runtime: Any) -> str | None:
    try:
        nsec = runtime._get_nsec()
    except Exception:  # noqa: BLE001 — boot without nsec is a failed wake, not a crash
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


def listen_relays(relays: list[str]) -> list[str]:
    """Relays fit for a long-lived agent subscription.

    An explicit operator override is passed through. The default DPYC set
    drops short-idle hosts via ``tollbooth.wake.subscription_relays``.
    """
    from chartremotely_mcp.config import get_settings

    override = (get_settings().tollbooth_nostr_relays or "").strip()
    if override:
        return list(relays)
    return subscription_relays(relays)


async def details_for(agent_id: str, runtime: Any) -> dict[str, Any]:
    """Wake subscription details for one paired agent."""
    relays = listen_relays(await resolve_relays())
    pubkey, npub = _operator_identity(runtime)
    return subscription(agent_id, relays=relays, operator_pubkey_hex=pubkey,
                        operator_npub=npub)


async def publish_command_wake(agent_id: str, runtime: Any, *, timeout: float) -> None:
    """Publish a wake for ``agent_id`` that expires when the command does.

    Raises ValueError when the operator nsec is missing, no relays are
    configured, or ``publish_wake`` reaches zero relays. A paid tool then
    rolls the debit back instead of waiting out ``timeout``.
    """
    nsec = _nsec_of(runtime)
    if not nsec:
        raise ValueError("operator nsec is not available; cannot wake the display")
    relays = await resolve_relays()
    if not relays:
        raise ValueError("no Nostr relays configured; cannot wake the display")
    report = await publish_wake(
        nsec,
        topic_for(agent_id),
        expires_at=time.time() + timeout,
        payload=WAKE_PAYLOAD,
        relays=relays,
    )
    if not report.any_ok:
        raise ValueError("wake reached zero relays")
    logger.info("Wake for %s accepted by %s/%s relay(s)",
                agent_id, report.succeeded_count, report.succeeded_count + report.failed_count)
