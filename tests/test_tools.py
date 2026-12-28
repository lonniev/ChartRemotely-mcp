"""The tools as a caller meets them: proof, refunds, forgetting, snapshots.

Driven through FastMCP's own in-memory client, so what is asserted is what
actually reaches an MCP client - not what a function returned before the
wheel's decorators and FastMCP's serializer had their say.
"""

import base64
import time

import pytest
from fastmcp import Client
from starlette.testclient import TestClient

from chartremotely_mcp import server, snapshot
from chartremotely_mcp.agents import Agent
from chartremotely_mcp.store import AgentStore, Capture, KeptPicture, KeptSymbol

NPUB = "npub1caller"
JPEG = b"\xff\xd8\xff\xe0" + b"chart" * 50


class FakeStore:
    """A store whose displays and relay replies a test chooses."""

    def __init__(self, reply="AAPL at daily", displays=None, replies=None):
        self.reply = reply
        #: Per verb, a reply that overrides ``reply`` ("read": "PLTR at half").
        self.replies = replies or {}
        self.displays = displays if displays is not None else [
            Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=time.time())]
        self.sent: list[str] = []
        self.forgotten: list[str] = []
        #: capture id -> (agent_id, symbol, data_url, taken, scale)
        self.kept: dict = {}
        self.minted = 0

    async def resolve(self, npub, display):
        return await AgentStore.resolve(self, npub, display)

    async def for_npub(self, npub):
        return [a for a in self.displays if a.npub == npub]

    async def send(self, agent_id, command, timeout=0):
        self.sent.append(command)
        reply = self.replies.get(command.split(" ")[0], self.reply)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    async def forget(self, npub, display):
        agent = (await self.for_npub(npub))[0]
        self.forgotten.append(agent.agent_id)
        return agent

    async def claim(self, code, npub, label):
        return Agent(agent_id="new", npub=npub, label=label, secret="s")

    async def kept_captures(self, npub):
        grouped: dict = {}
        for cid, (agent_id, symbol, _, taken, scale) in sorted(
                self.kept.items(), key=lambda kv: -kv[1][3]):
            grouped.setdefault(agent_id, {}).setdefault(symbol, []).append(Capture(cid, taken, scale))
        return {a: [KeptSymbol(sym, caps) for sym, caps in syms.items()] for a, syms in grouped.items()}

    async def latest(self, agent_id, symbol=None, capture=None):
        mine = [(cid, v) for cid, v in self.kept.items() if v[0] == agent_id
                and (not symbol or v[1] == symbol) and (not capture or cid == capture)]
        if not mine:
            return None
        cid, (_, key, data_url, taken, scale) = max(mine, key=lambda m: m[1][3])
        return KeptPicture(data_url, taken, key, scale, cid)

    async def authenticate(self, agent_id, secret):
        return self.displays[0] if (agent_id, secret) == ("a1", "s1") else None

    async def touch(self, agent_id):
        self.touched = getattr(self, "touched", []) + [agent_id]

    async def next_for(self, agent_id):
        return getattr(self, "queued", None)

    async def collect(self, code):
        return ("a1", "s1") if code == "ABC234" else None

    async def keep_capture(self, agent_id, data_url, symbol="", scale=None):
        if getattr(self, "no_cipher", False):
            raise RuntimeError("no cipher")
        self.minted += 1
        cid = f"{self.minted:016x}"
        self.kept = {**self.kept, cid: (agent_id, symbol, data_url, 1700000000.0 + self.minted, scale)}
        return cid

    def by_symbol(self, symbol):
        """The one capture of a symbol a test kept, as (data_url, scale)."""
        [(data_url, scale)] = [(v[2], v[4]) for v in self.kept.values() if v[1] == symbol]
        return data_url, scale


@pytest.fixture
def billing(monkeypatch):
    """Stand in for the wheel's debit, rollback and proof checks. The
    connection proves the caller unless a test sets ``proven`` False."""
    calls = {"debit": 0, "rollback": 0, "proof": [], "proven": True}

    async def debit_or_deny(tool_id, npub, **kw):
        calls["debit"] += 1
        return 1

    async def rollback_debit(tool_id, npub, **kw):
        calls["rollback"] += 1

    async def require_caller_proof(npub):
        calls["proof"].append(npub)
        if not calls["proven"]:
            return {"success": False, "error_code": "proof_required", "error": "prove it"}
        return None

    monkeypatch.setattr(server.runtime, "debit_or_deny", debit_or_deny)
    monkeypatch.setattr(server.runtime, "rollback_debit", rollback_debit)
    monkeypatch.setattr(server.runtime, "require_caller_proof", require_caller_proof)
    monkeypatch.setattr(server.runtime, "inject_low_balance_warning",
                        lambda result, npub: _identity(result))
    for name in ("fire_and_forget_demand_increment", "fire_and_forget_supply_increment"):
        monkeypatch.setattr(server.runtime, name, lambda *a, **k: None)
    return calls


async def _identity(result):
    return result


def use(monkeypatch, fake):
    async def store():
        return fake
    monkeypatch.setattr(server, "store", store)
    return fake


async def call(tool, **args):
    async with Client(server.mcp) as client:
        return await client.call_tool(f"chart_{tool}", {"npub": NPUB, **args},
                                      raise_on_error=False)


# -- proof ---------------------------------------------------------------

@pytest.mark.parametrize("tool,args", [
    ("agent_status", {}),
    ("pair_agent", {"code": "ABC234"}),
    ("forget_display", {"display": "desk"}),
])
async def test_free_tools_refuse_a_caller_without_proof(monkeypatch, billing, tool, args):
    fake = use(monkeypatch, FakeStore())
    billing["proven"] = False
    result = await call(tool, **args)
    assert result.structured_content["error_code"] == "proof_required"
    assert billing["proof"] == [NPUB]
    assert fake.forgotten == []


async def test_a_proven_caller_sees_their_displays(monkeypatch, billing):
    use(monkeypatch, FakeStore())
    result = await call("agent_status")
    assert result.structured_content["displays"][0]["label"] == "desk"


async def test_status_reports_last_seen_instead_of_connected(monkeypatch, billing):
    seen = 1_700_000_000.0
    idle = Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=seen)
    use(monkeypatch, FakeStore(displays=[idle]))
    result = await call("agent_status")
    display = result.structured_content["displays"][0]
    assert "connected" not in display
    assert display["last_seen"] == "2023-11-14T22:13:20+00:00"


async def test_status_last_seen_is_null_when_the_display_has_never_polled(monkeypatch, billing):
    silent = Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=0)
    use(monkeypatch, FakeStore(displays=[silent]))
    result = await call("agent_status")
    assert result.structured_content["displays"][0]["last_seen"] is None


async def test_forget_removes_the_display(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    result = await call("forget_display", display="desk")
    assert result.structured_content == {"ok": True, "forgot": "desk", "agent_id": "a1"}
    assert fake.forgotten == ["a1"]


# -- refunds -------------------------------------------------------------

@pytest.mark.parametrize("tool,args", [
    ("show_chart", {"security": "AAPL"}),
    ("read_chart", {}),
    ("snapshot_display", {}),
])
async def test_a_display_that_never_answers_costs_nothing(monkeypatch, billing, tool, args):
    use(monkeypatch, FakeStore(reply=TimeoutError()))
    result = await call(tool, **args)
    assert billing == {**billing, "debit": 1, "rollback": 1}
    assert server.NO_ANSWER in str(result.structured_content or result.content)


async def test_a_never_seen_display_is_still_sent_the_command(monkeypatch, billing):
    """Commands go straight to wake + timeout. There is no connected pre-check."""
    silent = Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=0)
    fake = use(monkeypatch, FakeStore(displays=[silent], reply=TimeoutError()))
    result = await call("read_chart")
    assert fake.sent == ["read"]
    assert billing["rollback"] == 1
    assert server.NO_ANSWER in str(result.structured_content or result.content)


async def test_a_wake_that_reaches_no_relay_costs_nothing(monkeypatch, billing):
    use(monkeypatch, FakeStore(reply=ValueError("wake reached zero relays")))
    result = await call("read_chart")
    assert billing["rollback"] == 1
    assert "zero relays" in str(result.structured_content or result.content)


async def test_a_mistyped_display_name_costs_nothing(monkeypatch, billing):
    use(monkeypatch, FakeStore())
    result = await call("read_chart", display="kitchen")
    assert billing["rollback"] == 1
    assert "kitchen" in str(result.structured_content)


async def test_an_answered_command_is_charged_once(monkeypatch, billing):
    use(monkeypatch, FakeStore())
    await call("read_chart")
    assert (billing["debit"], billing["rollback"]) == (1, 0)


# -- snapshots -----------------------------------------------------------

async def test_a_snapshot_reaches_the_client_as_an_image(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore(reply=snapshot.PREFIX + base64.b64encode(JPEG).decode()))
    result = await call("snapshot_display")
    assert fake.sent == ["snapshot", "read"]
    [text, image] = result.content
    assert image.type == "image" and image.mime_type == "image/jpeg"
    assert text.type == "text" and text.text.startswith("desk · captured ")
    assert text.text.endswith(" UTC") and "None" not in text.text
    assert base64.b64decode(image.data) == JPEG
    assert result.structured_content["display"] == "desk"
    assert result.structured_content["taken_at"].endswith("+00:00")
    assert billing["rollback"] == 0


LIVE = snapshot.PREFIX + base64.b64encode(JPEG).decode()


async def test_a_live_picture_is_kept_as_a_capture_of_the_symbol_on_screen(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore(reply=LIVE, replies={"read": "PLTR at half"}))
    result = await call("snapshot_display")
    facts = result.structured_content
    assert (facts["symbol"], facts["scale"]) == ("PLTR", "half")
    assert fake.kept[facts["capture"]][1:3] == ("PLTR", LIVE)
    assert result.content[0].text.startswith("desk · PLTR · half · captured ")
    assert (billing["debit"], billing["rollback"]) == (1, 0)


async def test_a_display_that_will_not_say_what_it_shows_keeps_the_picture_as_chart(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore(reply=LIVE, replies={"read": TimeoutError()}))
    result = await call("snapshot_display")
    assert fake.kept[result.structured_content["capture"]][1] == "-"
    assert base64.b64decode(result.content[1].data) == JPEG
    assert (billing["debit"], billing["rollback"]) == (1, 0)


async def test_a_live_picture_that_cannot_be_sealed_is_shown_but_not_kept(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore(reply=LIVE, replies={"read": "PLTR at half"}))
    fake.no_cipher = True
    result = await call("snapshot_display")
    assert fake.kept == {} and "capture" not in result.structured_content
    assert base64.b64decode(result.content[1].data) == JPEG
    assert billing["rollback"] == 0


async def test_an_agent_that_cannot_capture_is_not_charged(monkeypatch, billing):
    use(monkeypatch, FakeStore(reply="ERR no thinkorswim window on screen"))
    result = await call("snapshot_display")
    assert billing["rollback"] == 1
    assert "no thinkorswim window" in str(result.structured_content)


# -- the untrusted reply --------------------------------------------------

def test_a_well_formed_reply_is_accepted():
    assert snapshot.parse(snapshot.PREFIX + base64.b64encode(JPEG).decode()) == JPEG


@pytest.mark.parametrize("reply,why", [
    ("ERR no window", "no window"),
    ("data:image/png;base64," + base64.b64encode(JPEG).decode(), "not a snapshot"),
    (snapshot.PREFIX + "not*base64", "damaged"),
    (snapshot.PREFIX + base64.b64encode(b"GIF89a").decode(), "not a JPEG"),
    (snapshot.PREFIX + "A" * snapshot.MAX_REPLY_CHARS, "too large"),
# Named by the reason. The default id is the reply itself, and the oversized
# one made a multi-megabyte line under `pytest -v` that stalled CI for hours.
], ids=["no window", "not a snapshot", "damaged", "not a JPEG", "too large"])
def test_anything_else_is_refused(reply, why):
    with pytest.raises(ValueError, match=why):
        snapshot.parse(reply)



# -- the kept picture ----------------------------------------------------------

GOOD_IMAGE = snapshot.PREFIX + base64.b64encode(JPEG).decode()


def push(fake, monkeypatch, **body):
    use(monkeypatch, fake)
    with TestClient(server.mcp.http_app()) as client:
        return client.post("/agent/snapshot", json=body)


def test_an_agent_can_keep_its_latest_picture(monkeypatch):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image=GOOD_IMAGE, symbol="pltr")
    assert r.status_code == 200 and r.json() == {"kept": True}
    assert fake.by_symbol("PLTR")[0] == GOOD_IMAGE


def test_a_picture_without_a_symbol_is_kept_as_chart(monkeypatch):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image=GOOD_IMAGE)
    assert r.status_code == 200 and [v[1] for v in fake.kept.values()] == ["-"]


@pytest.mark.parametrize("bad", ["<img src=x>", "A" * 16, "PL TR", 42, ["PLTR"]])
def test_a_symbol_that_is_not_symbol_shaped_is_refused(monkeypatch, bad):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image=GOOD_IMAGE, symbol=bad)
    assert r.status_code == 400 and fake.kept == {}


def test_a_stranger_cannot_keep_a_picture(monkeypatch):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="guess", image=GOOD_IMAGE)
    assert r.status_code == 403 and fake.kept == {}


def test_anything_but_a_jpeg_is_refused(monkeypatch):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image="data:image/png;base64,AAAA")
    assert r.status_code == 400 and fake.kept == {}


def test_no_cipher_means_nothing_is_kept(monkeypatch):
    fake = FakeStore()
    fake.no_cipher = True
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image=GOOD_IMAGE)
    assert r.status_code == 503 and fake.kept == {}


OTHER_IMAGE = snapshot.PREFIX + base64.b64encode(JPEG + b"nvda").decode()


def _captures(fake):
    """PLTR twice (the second at half), then NVDA, then an unlabelled Chart - on a1."""
    fake.kept = {
        "00000000000000a1": ("a1", "PLTR", GOOD_IMAGE, 1700000000.0, None),
        "00000000000000a2": ("a1", "PLTR", GOOD_IMAGE, 1700000030.0, "half"),
        "00000000000000b1": ("a1", "NVDA", OTHER_IMAGE, 1700000060.0, None),
        "00000000000000c1": ("a1", "-", GOOD_IMAGE, 1699999000.0, None),
    }


async def test_status_lists_symbols_by_newest_capture_each_with_its_captures(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    _captures(fake)
    result = await call("agent_status")
    assert result.structured_content["displays"][0]["kept"] == [
        {"symbol": "NVDA", "name": "NVDA", "taken_at": "2023-11-14T22:14:20+00:00",
         "captures": [{"id": "00000000000000b1", "taken_at": "2023-11-14T22:14:20+00:00"}]},
        {"symbol": "PLTR", "name": "PLTR", "taken_at": "2023-11-14T22:13:50+00:00", "scale": "half",
         "captures": [
             {"id": "00000000000000a2", "taken_at": "2023-11-14T22:13:50+00:00", "scale": "half"},
             {"id": "00000000000000a1", "taken_at": "2023-11-14T22:13:20+00:00"}]},
        {"symbol": "-", "name": "Chart", "taken_at": "2023-11-14T21:56:40+00:00",
         "captures": [{"id": "00000000000000c1", "taken_at": "2023-11-14T21:56:40+00:00"}]},
    ]


async def test_status_with_nothing_kept_lists_nothing(monkeypatch, billing):
    use(monkeypatch, FakeStore())
    result = await call("agent_status")
    assert result.structured_content["displays"][0]["kept"] == []


async def test_the_kept_picture_is_shown_and_charged_once(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    fake.kept = {"00000000000000a1": ("a1", "PLTR", GOOD_IMAGE, 1700000000.0, None)}
    result = await call("latest_snapshot")
    [_, image] = result.content
    assert base64.b64decode(image.data) == JPEG
    assert result.structured_content["taken_at"] == "2023-11-14T22:13:20+00:00"
    assert result.structured_content["symbol"] == "PLTR"
    assert result.structured_content["capture"] == "00000000000000a1"
    assert fake.sent == [], "showing the kept picture never wakes the display"
    assert (billing["debit"], billing["rollback"]) == (1, 0)


async def test_newest_or_a_symbols_newest_or_one_capture_exactly(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    _captures(fake)
    newest = await call("latest_snapshot")
    assert newest.structured_content["capture"] == "00000000000000b1"
    pltr = await call("latest_snapshot", symbol="pltr")
    assert pltr.structured_content["capture"] == "00000000000000a2"
    older = await call("latest_snapshot", capture="00000000000000a1")
    assert (older.structured_content["capture"], older.structured_content["symbol"]) == (
        "00000000000000a1", "PLTR")
    assert base64.b64decode(older.content[1].data) == JPEG
    assert (billing["debit"], billing["rollback"]) == (3, 0)


async def test_a_capture_asked_for_under_another_symbol_costs_nothing(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    _captures(fake)
    result = await call("latest_snapshot", symbol="NVDA", capture="00000000000000a1")
    assert billing["rollback"] == 1
    assert "no such capture from the last four hours" in str(result.structured_content)


@pytest.mark.parametrize("bad", ["00000000000000A1", "1", "0" * 17, "' OR 1=1 --", "../a1", "0" * 5000],
                         ids=["upper case", "short", "long", "injection", "path", "huge"])
async def test_a_malformed_capture_id_costs_nothing_and_reaches_no_store(monkeypatch, billing, bad):
    fake = use(monkeypatch, FakeStore())
    _captures(fake)
    seen = []
    real = fake.latest

    async def spy(*a, **k):
        seen.append(a)
        return await real(*a, **k)
    fake.latest = spy
    await call("latest_snapshot", capture=bad)
    assert billing["rollback"] == 1 and seen == []


async def test_a_kept_picture_leads_with_a_line_of_its_facts(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    fake.kept = {"00000000000000a1": ("a1", "PLTR", GOOD_IMAGE, 1700000000.0, "half")}
    result = await call("latest_snapshot")
    text, image = result.content
    assert (text.type, image.type) == ("text", "image"), "text first, so it survives truncation"
    assert text.text == "desk · PLTR · half · captured 2023-11-14 22:13 UTC"
    assert result.structured_content["scale"] == "half"


async def test_the_line_names_nothing_that_is_unknown(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    fake.kept = {"00000000000000a1": ("a1", "-", GOOD_IMAGE, 1700000000.0, None)}
    result = await call("latest_snapshot")
    assert result.content[0].text == "desk · captured 2023-11-14 22:13 UTC"
    assert "None" not in result.content[0].text and "Chart" not in result.content[0].text
    assert "scale" not in result.structured_content


def test_a_pushed_scale_is_kept_and_shown_back(monkeypatch):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image=GOOD_IMAGE,
             symbol="PLTR", scale=" 30  minutes ")
    assert r.status_code == 200
    assert fake.by_symbol("PLTR")[1] == "30 minutes"


@pytest.mark.parametrize("bad", ["x" * 25, "<b>half</b>", "half;", "half\x07", "", 30, ["half"]])
def test_a_bad_scale_is_dropped_but_the_picture_kept(monkeypatch, bad):
    fake = FakeStore()
    r = push(fake, monkeypatch, agent_id="a1", secret="s1", image=GOOD_IMAGE,
             symbol="PLTR", scale=bad)
    assert r.status_code == 200 and fake.by_symbol("PLTR")[1] is None


async def test_a_symbol_not_kept_costs_nothing(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    _captures(fake)
    result = await call("latest_snapshot", symbol="TSLA")
    assert billing["rollback"] == 1
    assert "no picture of TSLA from the last four hours" in str(result.structured_content)


async def test_a_malformed_symbol_costs_nothing(monkeypatch, billing):
    fake = use(monkeypatch, FakeStore())
    _captures(fake)
    await call("latest_snapshot", symbol="<script>")
    assert billing["rollback"] == 1


async def test_no_kept_picture_costs_nothing(monkeypatch, billing):
    use(monkeypatch, FakeStore())
    result = await call("latest_snapshot")
    assert billing["rollback"] == 1
    assert "no picture from the last four hours" in str(result.structured_content)


# -- one display hands a command to another ------------------------------------

OTHER = "npub1stranger"


class ForwardingStore(FakeStore):
    """Two owners' displays; records which display each command was sent to."""

    def __init__(self, reply="Showing PLTR at daily. Good luck.", displays=None):
        now = time.time()
        super().__init__(reply, displays if displays is not None else [
            Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=now),
            Agent(agent_id="a2", npub=NPUB, label="Mac Mini", secret="", last_seen=now),
            Agent(agent_id="a3", npub=NPUB, label="attic", secret="", last_seen=0),
            Agent(agent_id="x1", npub=OTHER, label="office", secret="", last_seen=now),
        ])
        self.to: list[tuple[str, str]] = []

    async def send(self, agent_id, command, timeout=0):
        self.to.append((agent_id, command))
        return await super().send(agent_id, command, timeout)


def forward(fake, monkeypatch, **body):
    use(monkeypatch, fake)
    with TestClient(server.mcp.http_app()) as client:
        return client.post("/agent/forward", json={"agent_id": "a1", "secret": "s1", **body})


def test_a_stranger_cannot_forward(monkeypatch):
    fake = ForwardingStore()
    r = forward(fake, monkeypatch, secret="guess", display="Mac Mini", cmd="set PLTR | daily")
    assert r.status_code == 403 and fake.to == []


@pytest.mark.parametrize("said", ["Mac Mini", "mac-mini", "macmini", "MAC MINI", "mac_mini", "a2"])
def test_the_named_display_gets_the_command_verbatim_and_its_reply_comes_back(monkeypatch, said):
    fake = ForwardingStore()
    r = forward(fake, monkeypatch, display=said, cmd="set PLTR | daily")
    assert r.status_code == 200
    assert r.json() == {"display": "Mac Mini", "reply": "Showing PLTR at daily. Good luck."}
    assert fake.to == [("a2", "set PLTR | daily")]


def test_another_owners_display_is_not_reachable_even_by_id(monkeypatch):
    fake = ForwardingStore()
    for said in ("office", "x1"):
        r = forward(fake, monkeypatch, display=said, cmd="read")
        assert r.status_code == 404
        assert r.json()["displays"] == ["desk", "Mac Mini", "attic"]
    assert fake.to == []


def test_an_unknown_name_lists_the_owners_displays(monkeypatch):
    r = forward(ForwardingStore(), monkeypatch, display="kitchen", cmd="read")
    assert r.status_code == 404
    assert r.json() == {"error": "no display named 'kitchen'",
                        "displays": ["desk", "Mac Mini", "attic"]}


def test_a_never_seen_display_is_still_forwarded_the_command(monkeypatch):
    fake = ForwardingStore()
    r = forward(fake, monkeypatch, display="Attic", cmd="read")
    assert r.status_code == 200
    assert fake.to == [("a3", "read")]


def test_an_idle_display_seen_two_minutes_ago_is_forwarded(monkeypatch):
    fake = ForwardingStore(displays=[
        Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=time.time()),
        Agent(agent_id="a2", npub=NPUB, label="Mac Mini", secret="",
              last_seen=time.time() - 120),
    ])
    r = forward(fake, monkeypatch, display="Mac Mini", cmd="read")
    assert r.status_code == 200
    assert fake.to == [("a2", "read")]


def test_a_wake_failure_on_forward_is_reported_without_waiting(monkeypatch):
    fake = ForwardingStore(reply=ValueError("wake reached zero relays"))
    r = forward(fake, monkeypatch, display="Mac Mini", cmd="read")
    assert r.status_code == 503
    assert "zero relays" in r.json()["error"]


def test_the_callers_own_name_sends_it_back_to_run_itself(monkeypatch):
    fake = ForwardingStore()
    r = forward(fake, monkeypatch, display="DESK", cmd="read")
    assert r.status_code == 200 and r.json() == {"self": True, "display": "desk"}
    assert fake.to == []


def test_twins_are_refused_with_the_candidates(monkeypatch):
    fake = ForwardingStore(displays=[
        Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=time.time()),
        Agent(agent_id="t1", npub=NPUB, label="wall", secret=""),
        Agent(agent_id="t2", npub=NPUB, label="Wall", secret="")])
    r = forward(fake, monkeypatch, display="wall", cmd="read")
    assert r.status_code == 409
    assert [c["agent_id"] for c in r.json()["candidates"]] == ["t1", "t2"]
    assert r.json()["error"] == ("Two displays are named wall; "
                                 "rename one at chartremotely.tollbooth-dpyc.com.")


@pytest.mark.parametrize(("labels", "spoken"), [
    (["Mac mini", "Mac studio"], "Which one: Mac mini or Mac studio?"),
    (["Mac mini", "Mac studio", "Mac pro"], "Which one: Mac mini, Mac studio or Mac pro?"),
])
def test_a_loose_name_that_finds_several_is_spoken_as_a_question_without_ids(
        monkeypatch, labels, spoken):
    fake = ForwardingStore(displays=[
        Agent(agent_id="a1", npub=NPUB, label="desk", secret="", last_seen=time.time()),
        *[Agent(agent_id=f"m{i}", npub=NPUB, label=label, secret="")
          for i, label in enumerate(labels)]])
    r = forward(fake, monkeypatch, display="mac", cmd="read")
    assert r.status_code == 409 and r.json()["error"] == spoken
    assert not any(f"m{i}" in r.json()["error"] for i in range(len(labels)))
    assert fake.to == []


def test_a_display_that_never_answers_is_a_timeout(monkeypatch):
    fake = ForwardingStore(reply=TimeoutError())
    r = forward(fake, monkeypatch, display="Mac Mini", cmd="read")
    assert r.status_code == 504


def test_forward_timeout_is_shorter_than_a_tool_call(monkeypatch):
    """Quirk kept on purpose: a Siri Shortcut is waiting, so /agent/forward
    uses FORWARD_TIMEOUT_SECONDS (25), not the 45-second tool timeout."""
    seen: list[float] = []
    fake = ForwardingStore()

    async def send(agent_id, command, timeout=0):
        seen.append(timeout)
        fake.to.append((agent_id, command))
        return "ok"

    fake.send = send
    r = forward(fake, monkeypatch, display="Mac Mini", cmd="read")
    assert r.status_code == 200
    from chartremotely_mcp.agents import FORWARD_TIMEOUT_SECONDS
    assert seen == [FORWARD_TIMEOUT_SECONDS]


@pytest.mark.parametrize("body", [
    {"display": "Mac Mini", "cmd": "x" * 201},
    {"display": "Mac Mini", "cmd": "set PLTR\n| daily"},
    {"display": "Mac Mini", "cmd": ""},
    {"display": "Mac Mini", "cmd": ["read"]},
    {"display": "m" * 65, "cmd": "read"},
    {"display": "", "cmd": "read"},
    {"cmd": "read"},
])
def test_a_malformed_forward_is_refused_before_anything_is_sent(monkeypatch, body):
    fake = ForwardingStore()
    r = forward(fake, monkeypatch, **body)
    assert r.status_code == 400 and fake.to == []


# -- immediate poll and the wake contract --------------------------------------

WAKE = {
    "kind": 30078,
    "tag": "chartremotely-wake",
    "topic": "chartremotely:a1",
    "relays": ["wss://relay.example"],
    "filter": {"kinds": [30078], "authors": ["ab" * 32], "#d": ["chartremotely:a1"], "limit": 1},
}


@pytest.fixture
def wake_details(monkeypatch):
    async def details(agent_id, runtime):
        return {**WAKE, "agent_id": agent_id}
    monkeypatch.setattr(server.wake, "details_for", details)


def test_poll_returns_at_once_with_wake_details_when_nothing_is_queued(
        monkeypatch, wake_details):
    fake = FakeStore()
    use(monkeypatch, fake)
    started = time.time()
    with TestClient(server.mcp.http_app()) as client:
        r = client.post("/agent/poll", json={"agent_id": "a1", "secret": "s1"})
    assert time.time() - started < 2
    assert r.status_code == 200
    body = r.json()
    assert "command" not in body and "id" not in body
    assert body["wake"]["kind"] == 30078
    assert body["wake"]["filter"]["#d"] == ["chartremotely:a1"]
    assert fake.touched == ["a1"]


def test_poll_returns_a_queued_command_in_the_old_shape_plus_wake(
        monkeypatch, wake_details):
    fake = FakeStore()
    fake.queued = {"id": "c1", "command": "set PLTR | daily"}
    use(monkeypatch, fake)
    with TestClient(server.mcp.http_app()) as client:
        r = client.post("/agent/poll", json={"agent_id": "a1", "secret": "s1"})
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "c1" and body["command"] == "set PLTR | daily"
    assert body["wake"]["kind"] == 30078


def test_a_stranger_cannot_poll(monkeypatch, wake_details):
    fake = FakeStore()
    use(monkeypatch, fake)
    with TestClient(server.mcp.http_app()) as client:
        r = client.post("/agent/poll", json={"agent_id": "a1", "secret": "guess"})
    assert r.status_code == 403
    assert getattr(fake, "touched", []) == []


def test_collect_returns_wake_details_once_paired(monkeypatch, wake_details):
    use(monkeypatch, FakeStore())
    with TestClient(server.mcp.http_app()) as client:
        waiting = client.post("/agent/collect", json={"code": "ZZZZZZ"})
        paired = client.post("/agent/collect", json={"code": "ABC234"})
    assert waiting.json() == {"paired": False}
    body = paired.json()
    assert body["paired"] is True and body["agent_id"] == "a1" and body["secret"] == "s1"
    assert body["wake"]["kind"] == 30078
    assert body["wake"]["topic"] == "chartremotely:a1"
    assert "fallback_poll_seconds" not in body["wake"]
