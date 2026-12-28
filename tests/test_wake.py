"""ChartRemotely's wake adapter: topic, payload, relays, and fail-fast publish."""

from __future__ import annotations

import time

import pytest
from pynostr.key import PrivateKey
from tollbooth.nostr_publish import PublishReport, RelayResult
from tollbooth.wake import WAKE_KIND, verify_wake

from chartremotely_mcp import config, wake

NSEC_KEY = PrivateKey()
NSEC_HEX = NSEC_KEY.hex()
PUBKEY = NSEC_KEY.public_key.hex()
AGENT = "aabbccddeeff0011"


class Runtime:
    def __init__(self, nsec: str | None = NSEC_HEX):
        self._nsec = nsec

    def _get_nsec(self):
        if not self._nsec:
            raise RuntimeError("TOLLBOOTH_NOSTR_OPERATOR_NSEC not set.")
        return self._nsec

    def operator_pubkey_hex(self):
        if not self._nsec:
            return None
        key = PrivateKey.from_nsec(self._nsec) if self._nsec.startswith("nsec1") else PrivateKey(
            bytes.fromhex(self._nsec))
        return key.public_key.hex()

    def operator_npub(self):
        if not self._nsec:
            raise RuntimeError("no nsec")
        key = PrivateKey.from_nsec(self._nsec) if self._nsec.startswith("nsec1") else PrivateKey(
            bytes.fromhex(self._nsec))
        return key.public_key.bech32()


def _ok_report() -> PublishReport:
    return PublishReport(
        event_id="ab" * 32,
        relays=(RelayResult(relay="wss://relay.example", ok=True, message="", error=None),),
        succeeded_count=1,
        failed_count=0,
        any_ok=True,
    )


def _zero_report() -> PublishReport:
    return PublishReport(
        event_id="ab" * 32,
        relays=(RelayResult(relay="wss://relay.example", ok=False, message="", error="no"),),
        succeeded_count=0,
        failed_count=1,
        any_ok=False,
    )


def test_topic_is_the_service_and_the_agent_id():
    assert wake.topic_for(AGENT) == f"chartremotely:{AGENT}"
    assert wake.WAKE_KIND == 30078
    assert WAKE_KIND == 30078


def test_subscription_details_name_the_filter_the_agent_must_use():
    details = wake.subscription(AGENT, relays=["wss://relay.example"],
                                operator_pubkey_hex=PUBKEY, operator_npub="npub1example")
    assert details["kind"] == 30078
    assert details["topic"] == f"chartremotely:{AGENT}"
    assert details["filter"] == {
        "kinds": [30078],
        "authors": [PUBKEY],
        "#d": [f"chartremotely:{AGENT}"],
        "limit": 1,
    }
    assert "fallback_poll_seconds" not in details
    assert "connected_within_seconds" not in details
    assert details["relays"] == ["wss://relay.example"]


def test_subscription_without_an_operator_key_omits_the_filter():
    details = wake.subscription(AGENT, relays=[], operator_pubkey_hex=None, operator_npub=None)
    assert "filter" not in details and "authors" not in details
    assert details["kind"] == 30078
    assert details["topic"] == f"chartremotely:{AGENT}"


def test_relay_override_is_split_on_commas(monkeypatch):
    monkeypatch.setenv("TOLLBOOTH_NOSTR_RELAYS", " wss://a.example , wss://b.example ")
    config._settings = None
    try:
        assert wake.configured_relays() == ["wss://a.example", "wss://b.example"]
        assert wake.listen_relays(["wss://a.example", "wss://relay.snort.social"]) == [
            "wss://a.example", "wss://relay.snort.social"]
    finally:
        config._settings = None


def test_default_listen_relays_drop_the_short_idle_host(monkeypatch):
    monkeypatch.delenv("TOLLBOOTH_NOSTR_RELAYS", raising=False)
    config._settings = None
    try:
        chosen = wake.listen_relays([
            "wss://relay.tollbooth-dpyc.org",
            "wss://relay.snort.social",
        ])
        assert chosen == ["wss://relay.tollbooth-dpyc.org"]
    finally:
        config._settings = None


async def test_publish_fails_when_nsec_is_missing():
    with pytest.raises(ValueError, match="nsec"):
        await wake.publish_command_wake(AGENT, Runtime(nsec=None), timeout=45)


async def test_publish_fails_when_no_relays_are_configured(monkeypatch):
    async def none():
        return []
    monkeypatch.setattr(wake, "resolve_relays", none)
    with pytest.raises(ValueError, match="no Nostr relays"):
        await wake.publish_command_wake(AGENT, Runtime(), timeout=45)


async def test_publish_sends_a_kind_30078_wake_with_public_payload_only(monkeypatch):
    sent: list[dict] = []

    async def relays():
        return ["wss://relay.example"]

    async def fake_publish(nsec, topic, **kwargs):
        sent.append({"nsec": nsec, "topic": topic, **kwargs})
        return _ok_report()

    monkeypatch.setattr(wake, "resolve_relays", relays)
    monkeypatch.setattr(wake, "publish_wake", fake_publish)
    before = time.time()
    await wake.publish_command_wake(AGENT, Runtime(), timeout=45)
    [call] = sent
    assert call["nsec"] == NSEC_HEX
    assert call["topic"] == f"chartremotely:{AGENT}"
    assert call["payload"] == {"reason": "command_queued"}
    assert call["relays"] == ["wss://relay.example"]
    assert before + 45 <= call["expires_at"] <= time.time() + 45
    dumped = str(call["payload"])
    assert "npub" not in dumped and "PLTR" not in dumped and "command" not in dumped.replace(
        "command_queued", "")


async def test_zero_relays_accepting_is_an_immediate_error(monkeypatch):
    async def relays():
        return ["wss://relay.example"]

    async def refused(nsec, topic, **kwargs):
        return _zero_report()

    monkeypatch.setattr(wake, "resolve_relays", relays)
    monkeypatch.setattr(wake, "publish_wake", refused)
    with pytest.raises(ValueError, match="zero relays"):
        await wake.publish_command_wake(AGENT, Runtime(), timeout=45)


async def test_a_published_wake_verifies_with_the_shared_module(monkeypatch):
    """Signing lives in tollbooth.wake; this only checks ChartRemotely's
    topic and payload survive a real build."""
    from tollbooth.wake import build_wake_event

    event = build_wake_event(
        NSEC_HEX, wake.topic_for(AGENT), expires_at=time.time() + 45,
        payload=wake.WAKE_PAYLOAD,
    )
    assert event["kind"] == 30078
    assert event["content"] == '{"reason":"command_queued"}'
    signal = verify_wake(event, operator_pubkey=PUBKEY, topic=wake.topic_for(AGENT))
    assert signal is not None
    assert signal.payload == {"reason": "command_queued"}
    for banned in ("npub", "PLTR", "secret", "set "):
        assert banned not in event["content"]


async def test_details_for_uses_the_runtime_identity(monkeypatch):
    async def relays():
        return ["wss://relay.example"]
    monkeypatch.setattr(wake, "resolve_relays", relays)
    details = await wake.details_for(AGENT, Runtime())
    assert details["operator_pubkey"] == PUBKEY
    assert details["filter"]["#d"] == [f"chartremotely:{AGENT}"]
    assert details["relays"] == ["wss://relay.example"]
