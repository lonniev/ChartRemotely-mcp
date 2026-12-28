"""ChartRemotely — Operator MCP for remote control of desktop charting apps.

Standard DPYC tools (check_balance, purchase_credits, Secure Courier,
Oracle, pricing, constraints) come from ``register_standard_tools`` in the
tollbooth-dpyc wheel. Only domain tools are defined here.

This operator drives nothing itself. It pairs agents running on patrons'
own machines and relays a narrow vocabulary to them, because desktop
charting applications have no automation surface to call.

Run locally:
    python -m chartremotely_mcp.server
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from mcp.types import Icon, TextContent
from starlette.requests import Request
from starlette.responses import JSONResponse
from tollbooth.credential_templates import CredentialTemplate, FieldSpec
from tollbooth.credential_validators import validate_btcpay_creds
from tollbooth.params import PatronNpub
from tollbooth.runtime import OperatorRuntime, register_standard_tools
from tollbooth.tool_identity import (
    CONSUMES_REMOTE,
    DELETES,
    READS,
    READS_REMOTE,
    REPLACES_REMOTE,
    STANDARD_IDENTITIES,
    WRITES,
    ToolIdentity,
)

from chartremotely_mcp import __version__, agents, displays, snapshot, wake
from chartremotely_mcp.store import AgentStore, AmbiguousDisplay, KeptSymbol, NoSuchDisplay

logger = logging.getLogger(__name__)

SITE_URL = "chartremotely.tollbooth-dpyc.com"
SHORTCUT_URL = f"https://{SITE_URL}/ChartRemotely.shortcut"

mcp = FastMCP(
    "chartremotely-mcp",
    version=__version__,
    website_url=f"https://{SITE_URL}",
    icons=[Icon(src="https://tollbooth-dpyc.com/dpyc-logo.png", mimeType="image/png")],
    instructions=(
        "ChartRemotely — put a security on a desktop chart anywhere in the "
        "world, by voice or by tool call. Monetized via Tollbooth DPYC "
        "Bitcoin Lightning micropayments.\n\n"
        "## What this is for\n"
        "Desktop charting applications have no API. This operator relays "
        "commands to a small agent running on your own Mac, which drives the "
        "chart through the accessibility layer. The agent dials out, so "
        "nothing on your network is exposed.\n\n"
        "## Getting started\n"
        "1. Install the agent: see github.com/lonniev/ChartRemotely-agent\n"
        "2. Run `chartremotely pair` on that machine — it prints a code\n"
        "3. Call chart_pair_agent(code, label) here to adopt it\n"
        "4. Call chart_get_shortcut for the Apple Shortcut (free)\n\n"
        "## Managing displays\n"
        "chart_agent_status lists your displays and when each was last seen; "
        "chart_forget_display removes one you no longer use. "
        "chart_snapshot_display returns a picture of what a display shows, "
        "and keeps it; chart_latest_snapshot shows one a display kept — the "
        "newest, a given symbol's newest, or one capture by its id. A display "
        "keeps the newest 6 captures of each of its last 20 symbols, "
        "encrypted, each for four hours; chart_agent_status lists them.\n"
        "The web app at https://chartremotely.tollbooth-dpyc.com does all of "
        "this from a browser.\n\n"
        "## Pricing\n"
        "Pairing, status, forgetting and the Shortcut are free — charging "
        "for setup taxes the wrong thing. chart_show_chart, chart_read_chart, "
        "chart_snapshot_display and chart_latest_snapshot are metered, and a display that does not "
        "answer costs nothing. Use `chart_check_price` to preview and "
        "`chart_check_balance` to see your balance.\n\n"
        "Every tool that takes an npub needs your connection to prove it: "
        "call chart_request_npub_proof, reply to the DM, then call "
        "chart_receive_npub_proof(patron_npub, nonce) once. Your connection "
        "then holds the npub; pass only npub."
    ),
)

# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------

# Frozen UUIDs — minted once at tool birth and never changed. Renaming a
# capability later leaves these intact so the pricing rows stay keyed.
SHOW_CHART_UUID   = "d5a28bfc-c75d-4d24-86ff-580587b653ab"
READ_CHART_UUID   = "26fe821a-9e92-4cd1-be2c-c20d1d6aaff8"
PAIR_AGENT_UUID   = "3a71987b-0e46-4344-9ef6-ab17d987b7ba"
AGENT_STATUS_UUID = "52aa883a-e561-4bce-aee8-171237fc23b3"
GET_SHORTCUT_UUID = "62681384-7298-4ece-869d-902834fc746f"
FORGET_DISPLAY_UUID = "737cdc6a-8ca4-4540-9c4d-512602657e09"
SNAPSHOT_UUID     = "5c2fd96f-4096-4529-adbe-683371e3b543"
LATEST_SNAPSHOT_UUID = "23b296eb-5c4c-44d0-9554-f9324619da35"

_DOMAIN_TOOLS = [
    ToolIdentity(
        tool_id=SHOW_CHART_UUID,
        capability="show_chart",
        category="write",
        title="Show a chart",
        behavior=REPLACES_REMOTE,
        intent="Put a security on a paired display",
    ),
    ToolIdentity(
        tool_id=READ_CHART_UUID,
        capability="read_chart",
        category="read",
        title="Read a chart",
        behavior=READS_REMOTE,
        intent="Report what a paired display is showing",
    ),
    ToolIdentity(
        tool_id=PAIR_AGENT_UUID,
        capability="pair_agent",
        category="read",
        title="Pair an agent",
        behavior=WRITES,
        intent="Bind a waiting agent to this npub",
    ),
    ToolIdentity(
        tool_id=AGENT_STATUS_UUID,
        capability="agent_status",
        category="read",
        title="Display status",
        behavior=READS,
        intent="List paired displays and when each was last seen",
    ),
    ToolIdentity(
        tool_id=FORGET_DISPLAY_UUID,
        capability="forget_display",
        category="write",
        title="Forget a display",
        behavior=DELETES,
        intent="Remove a paired display and its secret",
    ),
    ToolIdentity(
        tool_id=SNAPSHOT_UUID,
        capability="snapshot_display",
        category="read",
        title="Snapshot a display",
        behavior=CONSUMES_REMOTE,
        intent="Return a picture of what a paired display shows",
    ),
    ToolIdentity(
        tool_id=LATEST_SNAPSHOT_UUID,
        capability="latest_snapshot",
        category="read",
        title="Latest snapshot",
        behavior=READS,
        intent="Show the picture a display kept after its last chart change",
    ),
    ToolIdentity(
        tool_id=GET_SHORTCUT_UUID,
        capability="get_shortcut",
        category="read",
        title="Get the Shortcut",
        behavior=READS,
        intent="Return the Apple Shortcut for voice control",
    ),
]

TOOL_REGISTRY: dict[str, ToolIdentity] = {ti.tool_id: ti for ti in _DOMAIN_TOOLS}

runtime = OperatorRuntime(
    tool_registry={**STANDARD_IDENTITIES, **TOOL_REGISTRY},
    operator_credential_template=CredentialTemplate(
        service="chartremotely-operator",
        version=1,
        description="Operator credentials for BTCPay Lightning payments",
        fields={
            "btcpay_host": FieldSpec(
                required=True, sensitive=True,
                description="The URL of your BTCPay Server instance (e.g. https://btcpay.example.com).",
            ),
            "btcpay_api_key": FieldSpec(
                required=True, sensitive=True,
                description="Your BTCPay Server API key. Generate one under Account > Manage Account > API Keys.",
            ),
            "btcpay_store_id": FieldSpec(
                required=True, sensitive=True,
                description="Your BTCPay Store ID. Find it under Stores > Settings > General.",
            ),
        },
    ),
    patron_credential_template=CredentialTemplate(
        service="chartremotely",
        version=1,
        description="Per-patron secrets for ChartRemotely",
        fields={
            "agent_token": FieldSpec(
                required=False, sensitive=True,
                description=(
                    "The token your local agent listens with, from "
                    "`chartremotely token`. Supplying it lets the Shortcut "
                    "reach your display directly."
                ),
            ),
        },
    ),
    patron_credential_greeting=(
        "Hi — I'm ChartRemotely. You (or your AI agent) requested a "
        "credential channel to store a token for your display."
    ),
    operator_credential_greeting=(
        "Hi — I'm ChartRemotely, an MCP service for driving desktop charts "
        "remotely. You (or your AI agent) requested a credential channel."
    ),
    service_name="ChartRemotely",
    credential_validator=validate_btcpay_creds,
    # Connections authenticate as holders: each npub proven through one stays
    # with it, so tool calls pass only the npub.
    holder_auth_url="https://chartremotely-mcp.fastmcp.app",
)

tool = register_standard_tools(
    mcp,
    "chart",
    runtime,
    service_name="chartremotely",
    service_version=__version__,
)

# Durable, on the Neon schema the Authority wired during onboarding. It has
# to be: instances recycle, and a tool call and an agent's poll can land
# on different ones - so the database is both registry and message bus.
_STORE: AgentStore | None = None


async def store() -> AgentStore:
    global _STORE
    if _STORE is None:
        # vault() is a coroutine that bootstraps from the Authority on first
        # use - not a property. Passing the bound method yields an object
        # with no _execute, which fails at request time rather than import.
        created = AgentStore(neon_vault=await runtime.vault(), runtime=runtime)
        await created.ensure_schema()
        _STORE = created
    return _STORE


# ---------------------------------------------------------------------------
# Free tools — the on-ramp
# ---------------------------------------------------------------------------


@tool
async def pair_agent(
    code: str,
    label: str = "display",
    npub: PatronNpub = "",
) -> dict[str, Any]:
    """Adopt an agent that is waiting to be paired.

    Run `chartremotely pair` on the machine driving the display; it prints a
    short code. You prove the machine is yours — you never send a credential
    to it.

    Args:
        code: The pairing code the agent printed.
        label: What to call this display, e.g. "east wall". Used to address it later.
    """
    if err := await runtime.require_caller_proof(npub):
        return err
    try:
        agent = await (await store()).claim(code, npub, label)
    except KeyError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "display": agent.label, "agent_id": agent.agent_id}


@tool
async def agent_status(npub: PatronNpub = "") -> dict[str, Any]:
    """List the displays paired to you, when each was last seen, and the
    captures each has kept: by symbol, the most recently captured symbol
    first, and each symbol's captures newest first. Pass a capture's ``id``
    (or just a symbol) to chart_latest_snapshot to see it.

    ``last_seen`` is an ISO-8601 UTC timestamp of the display's last
    authenticated poll, or null if it has never polled."""
    if err := await runtime.require_caller_proof(npub):
        return err
    db = await store()
    owned = await db.for_npub(npub)
    kept = await db.kept_captures(npub)
    return {
        "displays": [
            {"label": a.label, "agent_id": a.agent_id,
             "last_seen": _iso(a.last_seen) if a.last_seen else None,
             "kept": [_kept_symbol(k) for k in kept.get(a.agent_id, [])]}
            for a in owned
        ],
    }


def _kept_symbol(k: KeptSymbol) -> dict[str, Any]:
    """One kept symbol as a caller sees it: its captures, and its newest's scale."""
    newest = k.captures[0]
    entry: dict[str, Any] = {"symbol": k.symbol, "name": agents.symbol_name(k.symbol),
                             "taken_at": _iso(newest.taken)}
    if newest.scale:
        entry["scale"] = newest.scale
    entry["captures"] = [{"id": c.capture, "taken_at": _iso(c.taken)} | (
        {"scale": c.scale} if c.scale else {}) for c in k.captures]
    return entry


@tool
async def forget_display(
    display: str,
    npub: PatronNpub = "",
) -> dict[str, Any]:
    """Remove one of your displays, and the secret it signed in with.

    Free. The machine stops receiving commands at once; pair it again with
    `chartremotely pair` if you want it back.

    Args:
        display: The display's name, or its agent_id when several share a name.
    """
    if err := await runtime.require_caller_proof(npub):
        return err
    try:
        agent = await (await store()).forget(npub, display)
    except LookupError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "forgot": agent.label, "agent_id": agent.agent_id}


@tool
async def get_shortcut(npub: PatronNpub = "") -> dict[str, Any]:
    """Get the Apple Shortcut for voice control.

    Import it, then say its name to Siri from any Apple device. The Shortcut
    ships without a token: paste yours into its one field after importing.
    A shared credential baked into a downloadable file is a published
    password, not a paywall.
    """
    return {
        "url": SHORTCUT_URL,
        "after_import": (
            "Open the shortcut, find the Get Contents of URL action, and put "
            "your token in the X-Token header field."
        ),
    }


# ---------------------------------------------------------------------------
# Metered tools
# ---------------------------------------------------------------------------


NO_ANSWER = "the display did not answer; is the agent running?"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


def _summary(display: str, taken: datetime, symbol: str | None, scale: str | None) -> str:
    """One line naming only what is known: display, symbol, scale, when."""
    parts = [display]
    if symbol and symbol != agents.UNLABELLED:
        parts.append(symbol)
    if scale:
        parts.append(scale)
    parts.append(f"captured {taken.astimezone(UTC):%Y-%m-%d %H:%M} UTC")
    return " · ".join(parts)


def _picture(agent: agents.Agent, jpeg: bytes, taken: datetime,
             symbol: str | None = None, scale: str | None = None,
             capture: str | None = None) -> ToolResult:
    """One picture of a display: a one-line text summary, the image, and its facts.

    The text comes first and stands alone. Images are the first thing a
    client drops when a long conversation compacts, and some clients cannot
    render one at all; the line survives both.
    """
    facts = {"ok": True, "display": agent.label, "agent_id": agent.agent_id,
             "taken_at": taken.astimezone(UTC).isoformat(timespec="seconds")}
    if symbol is not None:
        facts |= {"symbol": symbol, "name": agents.symbol_name(symbol)}
    if scale:
        facts["scale"] = scale
    if capture:
        facts["capture"] = capture
    return ToolResult(
        content=[TextContent(type="text", text=_summary(agent.label, taken, symbol, scale)),
                 Image(data=jpeg, format="jpeg").to_image_content()],
        structured_content=facts,
    )


async def _relay(npub: str, display: str, command: str) -> tuple[agents.Agent, str]:
    """Send one command to one of the caller's displays and await its reply.

    Raises ValueError for anything that is not the caller's to pay for - an
    unknown display, a wake that reached no relay, or one that never
    answered - because ``paid_tool`` rolls the debit back only when the
    body raises. Returning ``ok: False`` instead kept the fare for a
    command that went nowhere.
    """
    db = await store()
    try:
        agent = await db.resolve(npub, display or None)
    except LookupError as exc:
        raise ValueError(str(exc)) from None
    try:
        return agent, await db.send(agent.agent_id, command)
    except TimeoutError:
        raise ValueError(NO_ANSWER) from None


@tool
@runtime.paid_tool(SHOW_CHART_UUID)
async def show_chart(
    security: str,
    scale: str = "",
    display: str = "",
    npub: PatronNpub = "",
) -> dict[str, Any]:
    """Put a security on one of your displays.

    Args:
        security: Ticker or spoken company name — "PLTR", "Palantir", "john deere".
        scale: Time frame mnemonic: minute, scalp, quarter, half, hourly,
            swing, daily, weekly, ticks, micro. Omit to leave it unchanged.
        display: Which display, when several are paired. Omit if you have one.
    """
    agent, reply = await _relay(npub, display, f"set {security} | {scale}" if scale else security)
    return {"ok": not reply.startswith("ERR"), "display": agent.label, "result": reply}


@tool
@runtime.paid_tool(READ_CHART_UUID)
async def read_chart(
    display: str = "",
    npub: PatronNpub = "",
) -> dict[str, Any]:
    """Report what one of your displays is currently showing.

    Args:
        display: Which display, when several are paired.
    """
    agent, reply = await _relay(npub, display, "read")
    return {"ok": not reply.startswith("ERR"), "display": agent.label, "result": reply}


@tool
@runtime.paid_tool(SNAPSHOT_UUID)
async def snapshot_display(
    display: str = "",
    npub: PatronNpub = "",
) -> ToolResult | dict[str, Any]:
    """Take a picture of what one of your displays is showing, right now.

    The picture is also kept, sealed, as a new capture of the symbol the
    display is showing, beside the ones it keeps after each chart change. A
    display that is offline, or that cannot capture its chart, costs nothing.

    Args:
        display: Which display, when several are paired.
    """
    agent, reply = await _relay(npub, display, "snapshot")
    jpeg = snapshot.parse(reply)
    taken = datetime.now(UTC)
    symbol, scale, capture = await _keep_live(agent, reply)
    return _picture(agent, jpeg, taken, symbol, scale, capture)


#: How long a live picture waits to learn which symbol it shows. Short: the
#: picture is already in hand, and not knowing only files it as "Chart".
LABEL_TIMEOUT_SECONDS = 10


async def _keep_live(agent: agents.Agent,
                     image: str) -> tuple[str | None, str | None, str | None]:
    """Keep a live picture as a capture; returns (symbol, scale, capture id).

    The symbol comes from asking the display what it shows ("PLTR at half");
    a reply that is not that shape files the picture as "Chart". Keeping is
    a courtesy on top of the picture already paid for, so any failure here
    - no cipher, a display that goes quiet - keeps nothing and costs nothing
    extra; the picture is still returned.
    """
    db = await store()
    try:
        said = await db.send(agent.agent_id, "read", timeout=LABEL_TIMEOUT_SECONDS)
    except (TimeoutError, RuntimeError, ValueError):
        said = ""
    symbol, scale = agents.read_label(said)
    try:
        capture = await db.keep_capture(agent.agent_id, image, symbol, scale)
    except (RuntimeError, ValueError):
        return None, None, None
    return symbol, scale, capture


@tool
@runtime.paid_tool(LATEST_SNAPSHOT_UUID)
async def latest_snapshot(
    display: str = "",
    symbol: str = "",
    capture: str = "",
    npub: PatronNpub = "",
) -> ToolResult | dict[str, Any]:
    """Show a picture a display kept.

    A display keeps the newest 6 captures of each of its last 20 symbols,
    encrypted, each for four hours. None kept - or one older than that - costs
    nothing.

    Args:
        display: Which display, when several are paired.
        symbol: Which symbol's newest capture, e.g. "PLTR" (any case). Omit
            for the display's newest capture of any symbol.
        capture: One capture exactly, by the ``id`` chart_agent_status lists.
            Takes precedence over ``symbol`` alone.
    """
    db = await store()
    try:
        agent = await db.resolve(npub, display or None)
    except LookupError as exc:
        raise ValueError(str(exc)) from None
    wanted = agents.symbol_key(symbol) if symbol.strip() else None
    exact = agents.capture_key(capture) if capture.strip() else None
    kept = await db.latest(agent.agent_id, wanted, exact)
    if kept is None:
        what = ("no such capture" if exact
                else f"no picture of {agents.symbol_name(wanted)}" if wanted else "no picture")
        raise ValueError(f"{agent.label} has {what} from the last {agents.CAPTURE_TTL_WORDS}")
    return _picture(agent, snapshot.parse(kept.data_url),
                    datetime.fromtimestamp(kept.taken, UTC), kept.symbol, kept.scale,
                    kept.capture)


# ---------------------------------------------------------------------------
# Agent transport — plain HTTP, because an agent is not an MCP client.
# Every route is agent-initiated: the operator never connects to a patron.
# ---------------------------------------------------------------------------


@mcp.custom_route("/agent/open", methods=["POST"])
async def agent_open(request: Request) -> JSONResponse:
    """An unpaired agent asks for a code to show its owner."""
    return JSONResponse({"code": await (await store()).open_code(),
                         "expires_in": agents.CODE_TTL_SECONDS})


@mcp.custom_route("/agent/collect", methods=["POST"])
async def agent_collect(request: Request) -> JSONResponse:
    """Has anyone adopted me yet?"""
    body = await request.json()
    claimed = await (await store()).collect(str(body.get("code", "")))
    if claimed is None:
        return JSONResponse({"paired": False})
    agent_id, secret = claimed
    return JSONResponse({"paired": True, "agent_id": agent_id, "secret": secret,
                         "wake": await wake.details_for(agent_id, runtime)})


@mcp.custom_route("/agent/poll", methods=["POST"])
async def agent_poll(request: Request) -> JSONResponse:
    """Claim a waiting command, or answer empty, without holding the request.

    An idle agent is woken by a Nostr kind-30078 wake and then polls once.
    The response still carries ``id`` and ``command`` when work is waiting.
    ``wake`` is always present so a paired agent can refresh relays and
    the operator key without a second round trip.
    """
    body = await request.json()
    db = await store()
    agent = await db.authenticate(str(body.get("agent_id", "")), str(body.get("secret", "")))
    if agent is None:
        return JSONResponse({"error": "unknown agent"}, status_code=403)
    await db.touch(agent.agent_id)
    command = await db.next_for(agent.agent_id)
    payload = dict(command or {})
    payload["wake"] = await wake.details_for(agent.agent_id, runtime)
    return JSONResponse(payload)


@mcp.custom_route("/agent/snapshot", methods=["POST"])
async def agent_snapshot(request: Request) -> JSONResponse:
    """An agent's picture of its chart, taken just after the chart changed.

    Checked like any reply from a patron's machine, then kept sealed as a
    new capture of the symbol it names (``symbol``, optional: without
    one it is kept as a plain "Chart"), with the scale it states (``scale``,
    optional; dropped when not scale-shaped). Nothing is stored when it
    cannot be encrypted.
    """
    body = await request.json()
    db = await store()
    agent = await db.authenticate(str(body.get("agent_id", "")), str(body.get("secret", "")))
    if agent is None:
        return JSONResponse({"error": "unknown agent"}, status_code=403)
    image = str(body.get("image", ""))
    try:
        snapshot.parse(image)
        key = agents.symbol_key(body.get("symbol"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    try:
        await db.keep_capture(agent.agent_id, image, key, agents.scale_label(body.get("scale")))
    except RuntimeError:
        return JSONResponse({"error": "pictures cannot be stored right now"}, status_code=503)
    return JSONResponse({"kept": True})


#: Longest command or display name /agent/forward carries. A spoken command
#: is a few words; anything longer is not one.
FORWARD_CMD_MAX = 200
FORWARD_DISPLAY_MAX = 64


def _spoken(value: object, limit: int) -> str | None:
    """``value`` trimmed, when it is printable text of 1..limit characters; else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if 0 < len(text) <= limit and text.isprintable() else None


_COUNT_WORDS = {2: "Two", 3: "Three", 4: "Four"}


def _which_one(candidates: list[agents.Agent]) -> str:
    """The ambiguity, as a sentence to be SPOKEN: display names only, never ids.

    Distinct names become a question ("Which one: Mac mini or Mac studio?").
    Names that are the same when said aloud cannot be told apart by voice at
    all, so the reply says that and where to rename one.
    """
    by_key: dict[str, list[agents.Agent]] = {}
    for a in candidates:
        by_key.setdefault(displays.display_key(a.label), []).append(a)
    for same in by_key.values():
        if len(same) > 1:
            count = _COUNT_WORDS.get(len(same), str(len(same)))
            return (f"{count} displays are named {same[0].label}; "
                    f"rename one at {SITE_URL}.")
    names = [same[0].label for same in by_key.values()]
    return f"Which one: {', '.join(names[:-1])} or {names[-1]}?"


@mcp.custom_route("/agent/forward", methods=["POST"])
async def agent_forward(request: Request) -> JSONResponse:
    """One display hands a command to another of the SAME owner's displays.

    The Mac that heard "Hey Siri" names the display it was told, verbatim;
    the lookup is by agent_id or by a loosely matched name (see
    ``displays.match``), among the caller's owner's displays and nobody else's. The command is relayed
    opaque, like any other, and the target's reply comes back to be spoken.

    Unmetered: the caller is an authenticated agent, not a patron's tool call.
    """
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "bad JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "bad JSON"}, status_code=400)
    db = await store()
    caller = await db.authenticate(str(body.get("agent_id", "")), str(body.get("secret", "")))
    if caller is None:
        return JSONResponse({"error": "unknown agent"}, status_code=403)
    display = _spoken(body.get("display"), FORWARD_DISPLAY_MAX)
    command = _spoken(body.get("cmd"), FORWARD_CMD_MAX)
    if display is None or command is None:
        return JSONResponse({"error": "a display name and a command are required, "
                                      f"at most {FORWARD_DISPLAY_MAX} and {FORWARD_CMD_MAX} "
                                      "printable characters"}, status_code=400)
    try:
        target = await db.resolve(caller.npub, display)
    except NoSuchDisplay as exc:
        return JSONResponse({"error": f"no display named {display!r}", "displays": exc.names},
                            status_code=404)
    except AmbiguousDisplay as exc:
        return JSONResponse({"error": _which_one(exc.candidates),
                             "candidates": [{"label": a.label, "agent_id": a.agent_id}
                                            for a in exc.candidates]}, status_code=409)
    except LookupError:
        return JSONResponse({"error": f"no display named {display!r}", "displays": []},
                            status_code=404)
    if target.agent_id == caller.agent_id:
        # The caller was told its own name: it runs the command itself.
        return JSONResponse({"self": True, "display": target.label})
    try:
        reply = await db.send(target.agent_id, command, timeout=agents.FORWARD_TIMEOUT_SECONDS)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "display": target.label},
                            status_code=503)
    except TimeoutError:
        return JSONResponse({"error": f"{target.label} did not answer", "display": target.label},
                            status_code=504)
    return JSONResponse({"display": target.label, "reply": reply})


@mcp.custom_route("/agent/result", methods=["POST"])
async def agent_result(request: Request) -> JSONResponse:
    """The agent's reply to one relayed command."""
    body = await request.json()
    db = await store()
    agent = await db.authenticate(str(body.get("agent_id", "")), str(body.get("secret", "")))
    if agent is None:
        return JSONResponse({"error": "unknown agent"}, status_code=403)
    ok = await db.deliver(str(body.get("id", "")), str(body.get("reply", "")))
    return JSONResponse({"accepted": ok})


if __name__ == "__main__":
    mcp.run()
