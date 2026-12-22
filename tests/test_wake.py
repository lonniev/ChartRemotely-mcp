"""The Nostr wake ping: shape, signature, verification, and publish failures."""

from __future__ import annotations

import time

import pytest
from pynostr.key import PrivateKey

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


def test_a_wake_event_is_ephemeral_signed_and_carries_no_payload():
    event = wake.sign_wake(AGENT, NSEC_HEX, created_at=1_700_000_000)
    assert event["kind"] == wake.WAKE_KIND
    assert 20000 <= event["kind"] <= 29999
    assert event["content"] == ""
    assert event["pubkey"] == PUBKEY
    assert ["d", AGENT] in event["tags"]
    assert ["t", wake.WAKE_TOPIC] in event["tags"]
    assert "command" not in event["content"]
    assert wake.verify_wake(event, agent_id=AGENT, operator_pubkey_hex=PUBKEY,
                            now=1_700_000_000)


def test_a_wake_from_the_wrong_key_or_for_another_agent_is_refused():
    event = wake.sign_wake(AGENT, NSEC_HEX)
    other = PrivateKey().public_key.hex()
    assert not wake.verify_wake(event, agent_id=AGENT, operator_pubkey_hex=other)
    assert not wake.verify_wake(event, agent_id="ffffffffffffffff", operator_pubkey_hex=PUBKEY)


def test_a_tampered_wake_does_not_verify():
    event = wake.sign_wake(AGENT, NSEC_HEX)
    event["content"] = "set PLTR"
    assert not wake.verify_wake(event, agent_id=AGENT, operator_pubkey_hex=PUBKEY)
    forged = wake.sign_wake(AGENT, NSEC_HEX)
    forged["sig"] = "00" * 64
    assert not wake.verify_wake(forged, agent_id=AGENT, operator_pubkey_hex=PUBKEY)


@pytest.mark.parametrize("event", [None, "wake", 7, {}, {"kind": 24101}])
def test_a_malformed_event_is_not_a_wake(event):
    assert not wake.verify_wake(event, agent_id=AGENT, operator_pubkey_hex=PUBKEY)


def test_a_stale_or_future_wake_is_refused():
    now = time.time()
    stale = wake.sign_wake(AGENT, NSEC_HEX, created_at=int(now - 121))
    future = wake.sign_wake(AGENT, NSEC_HEX, created_at=int(now + 120))
    fresh = wake.sign_wake(AGENT, NSEC_HEX, created_at=int(now))
    assert not wake.verify_wake(stale, agent_id=AGENT, operator_pubkey_hex=PUBKEY, now=now)
    assert not wake.verify_wake(future, agent_id=AGENT, operator_pubkey_hex=PUBKEY, now=now)
    assert wake.verify_wake(fresh, agent_id=AGENT, operator_pubkey_hex=PUBKEY, now=now)


def test_subscription_details_name_the_filter_the_agent_must_use():
    details = wake.subscription(AGENT, relays=["wss://relay.example"],
                                operator_pubkey_hex=PUBKEY, operator_npub="npub1example")
    assert details["kind"] == 24101
    assert details["filter"] == {
        "kinds": [24101],
        "authors": [PUBKEY],
        "#d": [AGENT],
    }
    assert details["fallback_poll_seconds"] == wake.FALLBACK_POLL_SECONDS
    assert details["connected_within_seconds"] == wake.CONNECTED_WITHIN_SECONDS
    assert details["relays"] == ["wss://relay.example"]


def test_subscription_without_an_operator_key_omits_the_filter():
    details = wake.subscription(AGENT, relays=[], operator_pubkey_hex=None, operator_npub=None)
    assert "filter" not in details and "authors" not in details
    assert details["kind"] == 24101


def test_relay_override_is_split_on_commas(monkeypatch):
    monkeypatch.setenv("TOLLBOOTH_NOSTR_RELAYS", " wss://a.example , wss://b.example ")
    config._settings = None
    try:
        assert wake.configured_relays() == ["wss://a.example", "wss://b.example"]
    finally:
        config._settings = None


async def test_publish_skips_when_nsec_is_missing(caplog):
    caplog.set_level("WARNING")
    assert await wake.publish_wake(AGENT, Runtime(nsec=None)) is False
    assert "nsec" in caplog.text


async def test_publish_skips_when_no_relays_are_configured(monkeypatch, caplog):
    caplog.set_level("WARNING")

    async def none():
        return []
    monkeypatch.setattr(wake, "resolve_relays", none)
    assert await wake.publish_wake(AGENT, Runtime()) is False
    assert "no Nostr relays" in caplog.text


async def test_publish_sends_a_signed_event_and_reports_acceptance(monkeypatch):
    sent: list[tuple] = []

    async def relays():
        return ["wss://relay.example"]

    def fake_publish(event, relays):
        sent.append((event, relays))
        return {"success": True, "accepted": 1, "attempted": 1, "relays": []}

    monkeypatch.setattr(wake, "resolve_relays", relays)
    monkeypatch.setattr("tollbooth.nostr_profile.publish_event", fake_publish)
    assert await wake.publish_wake(AGENT, Runtime()) is True
    [(event, urls)] = sent
    assert urls == ["wss://relay.example"]
    assert event["content"] == ""
    assert wake.verify_wake(event, agent_id=AGENT, operator_pubkey_hex=PUBKEY)


async def test_publish_failure_is_false_not_an_exception(monkeypatch, caplog):
    caplog.set_level("WARNING")

    async def relays():
        return ["wss://relay.example"]

    def boom(event, relays):
        raise OSError("relay hung up")

    monkeypatch.setattr(wake, "resolve_relays", relays)
    monkeypatch.setattr("tollbooth.nostr_profile.publish_event", boom)
    assert await wake.publish_wake(AGENT, Runtime()) is False
    assert "command stays queued" in caplog.text


async def test_relays_that_accept_nothing_are_a_warning(monkeypatch, caplog):
    caplog.set_level("WARNING")

    async def relays():
        return ["wss://relay.example"]

    def refused(event, relays):
        return {"success": False, "accepted": 0, "attempted": 1,
                "relays": [{"relay": "wss://relay.example", "accepted": False, "error": "no"}]}

    monkeypatch.setattr(wake, "resolve_relays", relays)
    monkeypatch.setattr("tollbooth.nostr_profile.publish_event", refused)
    assert await wake.publish_wake(AGENT, Runtime()) is False
    assert "not accepted" in caplog.text


async def test_details_for_uses_the_runtime_identity(monkeypatch):
    async def relays():
        return ["wss://relay.example"]
    monkeypatch.setattr(wake, "resolve_relays", relays)
    details = await wake.details_for(AGENT, Runtime())
    assert details["operator_pubkey"] == PUBKEY
    assert details["filter"]["#d"] == [AGENT]
    assert details["relays"] == ["wss://relay.example"]
