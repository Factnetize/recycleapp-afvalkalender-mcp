#!/usr/bin/env python3
"""
RecycleApp.be MCP Server
========================
Exposes RecycleApp.be waste-collection data to Hermes (or any MCP client)
via two tools:

  - get_collections  : full list of upcoming (and recent) waste pickups
  - get_next_pickup  : just the next upcoming pickup

Configuration is loaded once at startup from a JSON file pointed to by
$RECYCLE_CONFIG (default: ~/.config/recycle/config.json). All address
parameters (street, postcode, house number, city, language) live there,
so the agent never has to ask for them.

Run directly for a stdio MCP session, e.g.:

    RECYCLE_CONFIG=/path/to/config.json uv run recycle_mcp.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests
from mcp.server import Server
from mcp.server.stdio import stdio_server
import mcp.types as types


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "recycle" / "config.json"
SUPPORTED_LANGUAGES = {"nl", "fr", "en", "de"}


class ConfigError(ValueError):
    """Raised when the config file is missing or invalid."""


def load_config(path: Path) -> dict[str, Any]:
    """Read and validate the config file. Returns a normalised dict."""
    if not path.exists():
        env_cfg = _config_from_env()
        if env_cfg is not None:
            return _normalise(env_cfg, "environment variables")
        raise ConfigError(
            f"Config file not found: {path}\n"
            f"Create it with at minimum: postcode, city, street, house_number "
            f"(or set the environment variables postcode, city, street, house_number)"
        )

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file is not valid JSON: {exc}") from exc
    return _normalise(raw, f"config file {path}")


_ENV_KEYS = ("postcode", "city", "street", "house_number", "language",
             "lookahead_days", "lookback_days", "cache_ttl_seconds")


def _config_from_env() -> dict[str, Any] | None:
    """Config from environment variables (handy for Docker), or None if the four
    required ones (postcode, city, street, house_number) are not all set."""
    raw = {k: os.environ[k] for k in _ENV_KEYS if os.environ.get(k)}
    if all(raw.get(k) for k in ("postcode", "city", "street", "house_number")):
        return raw
    return None


def _normalise(raw: dict[str, Any], source: str) -> dict[str, Any]:
    # Required fields
    missing = [k for k in ("postcode", "city", "street") if not raw.get(k)]
    if missing:
        raise ConfigError(
            f"Config from {source} is missing required fields: {', '.join(missing)}"
        )

    # Normalise / default
    language = (raw.get("language") or "nl").lower()
    if language not in SUPPORTED_LANGUAGES:
        raise ConfigError(
            f"Unsupported language '{language}'. "
            f"Choose one of: {sorted(SUPPORTED_LANGUAGES)}"
        )

    house_number = str(raw.get("house_number", "")).strip()
    if not house_number:
        raise ConfigError("Config file must include a non-empty 'house_number'")

    return {
        "postcode": str(raw["postcode"]).strip(),
        "city": str(raw["city"]).strip(),
        "street": str(raw["street"]).strip(),
        "house_number": house_number,
        "language": language,
        "lookahead_days": int(raw.get("lookahead_days", 90)),
        "lookback_days": int(raw.get("lookback_days", 7)),
        "cache_ttl_seconds": int(raw.get("cache_ttl_seconds", 3600)),
    }


# ---------------------------------------------------------------------------
# RecycleApp.be client
# ---------------------------------------------------------------------------

class RecycleClient:
    """Thin wrapper around the RecycleApp.be public API.

    Resolves zipcode → city → street → collections once per cache window
    and returns normalised Python dicts.
    """

    BASE_CONFIG_URL = "https://www.recycleapp.be/config/app.settings.json"

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "application/json",
                "x-consumer": "recycleapp.be",
            }
        )
        self._cache: list[dict[str, Any]] | None = None
        self._cache_at: datetime | None = None
        self._lock = threading.Lock()

    def get_collections(self) -> list[dict[str, Any]]:
        """Return the full list of collections within the configured window."""
        self._refresh_if_stale()
        assert self._cache is not None
        return self._cache

    def get_next_pickup(self) -> dict[str, Any] | None:
        """Return the next future collection, or None if nothing is scheduled."""
        today = date.today().isoformat()
        for item in self.get_collections():
            if item["date"] >= today and not item.get("is_cancelled"):
                return item
        return None

    def _refresh_if_stale(self) -> None:
        with self._lock:
            ttl = self.cfg["cache_ttl_seconds"]
            stale = (
                self._cache is None
                or self._cache_at is None
                or (datetime.now() - self._cache_at).total_seconds() > ttl
            )
            if stale:
                self._cache = self._fetch_collections()
                self._cache_at = datetime.now()
                print(
                    f"[recycle-mcp] cache refreshed: {len(self._cache)} items",
                    file=sys.stderr,
                )

    def _fetch_collections(self) -> list[dict[str, Any]]:
        taal = self.cfg["language"]
        postcode = self.cfg["postcode"]
        city = self.cfg["city"]
        street = self.cfg["street"]
        house = self.cfg["house_number"]

        # 1. Discover API base from app settings
        cfg_resp = self._session.get(self.BASE_CONFIG_URL, timeout=10)
        cfg_resp.raise_for_status()
        endpoint = f"{cfg_resp.json()['API']}/public/v1"

        # 2. Resolve postcode → city id
        zip_resp = self._session.get(
            f"{endpoint}/zipcodes", params={"q": postcode}, timeout=10
        )
        zip_resp.raise_for_status()
        city_id: int | None = None
        for item in zip_resp.json().get("items", []):
            for name in item.get("names", []):
                if isinstance(name, dict) and name.get(taal) == city:
                    city_id = item["id"]
                    break
            if city_id:
                break
        if not city_id:
            raise ValueError(
                f"Configured city not found for the configured postcode (lang={taal}); "
                "check city/postcode in the recycle config.json"
            )

        # 3. Resolve street
        street_query = street.strip().lower()
        street_resp = self._session.post(
            f"{endpoint}/streets",
            params={"q": street_query, "zipcodes": city_id},
            timeout=10,
        )
        street_resp.raise_for_status()
        street_id: int | None = None
        for item in street_resp.json().get("items", []):
            names = item.get("names", {})
            if not isinstance(names, dict):
                continue
            if names.get(taal, "").strip().lower() == street_query:
                street_id = item["id"]
                break
        if not street_id:
            raise ValueError(
                "Configured street not found in the configured city; "
                "check street in the recycle config.json"
            )

        # 4. Fetch collections in the configured window
        today = date.today()
        start = today - timedelta(days=self.cfg["lookback_days"])
        end = today + timedelta(days=self.cfg["lookahead_days"])

        coll_resp = self._session.get(
            f"{endpoint}/collections",
            params={
                "zipcodeId": city_id,
                "streetId": street_id,
                "houseNumber": house,
                "fromDate": start.isoformat(),
                "untilDate": end.isoformat(),
                "size": 200,
            },
            timeout=10,
        )
        coll_resp.raise_for_status()
        items = coll_resp.json().get("items", [])

        # 5. Parse, filter, normalise
        parsed: list[dict[str, Any]] = []
        for raw in items:
            ts = raw.get("timestamp") or ""
            if not ts:
                continue

            exception = raw.get("exception") or {}
            is_replaced = bool(exception.get("replacedBy"))
            is_cancelled = bool(exception.get("cancelled"))

            if is_replaced:
                continue

            fraction_obj = raw.get("fraction", {}).get("name", {})
            fraction = fraction_obj.get(taal, "Onbekend") if isinstance(fraction_obj, dict) else "Onbekend"
            is_night = "nacht" in fraction.lower() or "night" in fraction.lower()

            replaces_date: str | None = None
            exception_reason: str | None = None
            replaces = exception.get("replaces") if exception else None
            if isinstance(replaces, dict):
                replaces_date = (replaces.get("timestamp") or "").split("T")[0] or None
            reason_obj = exception.get("reason") if exception else None
            if isinstance(reason_obj, dict):
                exception_reason = reason_obj.get("name", {}).get(taal)

            parsed.append(
                {
                    "date": ts.split("T")[0],
                    "fraction": fraction,
                    "is_night": is_night,
                    "is_cancelled": is_cancelled,
                    "exception_reason": exception_reason,
                    "replaces_date": replaces_date,
                }
            )

        parsed.sort(key=lambda x: x["date"])
        return parsed


# ---------------------------------------------------------------------------
# MCP server wiring
# ---------------------------------------------------------------------------

def _format_human(collections: list[dict[str, Any]], language: str) -> str:
    """Render the collection list as a friendly multilingual summary."""
    if not collections:
        return "Geen ophalingen gevonden in de opgegeven periode." if language == "nl" \
            else "No collections found in the requested period."

    today = date.today().isoformat()
    upcoming = [c for c in collections if c["date"] >= today and not c.get("is_cancelled")]
    past = [c for c in collections if c["date"] < today]

    lines: list[str] = []
    if upcoming:
        lines.append(f"📦 Komende ophalingen ({len(upcoming)}):" if language == "nl"
                     else f"📦 Upcoming collections ({len(upcoming)}):")
        for c in upcoming[:20]:
            marker = " 🌙" if c["is_night"] else ""
            note = ""
            if c.get("replaces_date"):
                note = f" (vervangt {c['replaces_date']})" if language == "nl" \
                    else f" (replaces {c['replaces_date']})"
            elif c.get("exception_reason"):
                note = f" — {c['exception_reason']}"
            lines.append(f"  • {c['date']} — {c['fraction']}{marker}{note}")
    if past:
        lines.append("")
        lines.append(f"🕘 Recent (al geweest, {len(past)}):" if language == "nl"
                     else f"🕘 Recent (past, {len(past)}):")
        for c in past[-5:]:
            lines.append(f"  • {c['date']} — {c['fraction']}")
    return "\n".join(lines)


_PII_MASK = "[ADDRESS]"
_PII_FIELDS = ("postcode", "city", "street", "house_number", "lat", "lon")


def _mask_address(cfg: dict[str, Any]) -> dict[str, Any]:
    """Address sub-dict with identifying fields masked for LLM context.

    By design the live address never reaches the model, so
    postcode/city/street/house_number are replaced with ``[ADDRESS]``.
    """
    return {
        "postcode": _PII_MASK,
        "city": _PII_MASK,
        "street": _PII_MASK,
        "house_number": _PII_MASK,
    }


def _redact(text: str, cfg: dict[str, Any]) -> str:
    """Strip address values from free text (error messages, request URLs) before it
    reaches the model. requests' HTTPError embeds the full URL incl. ?q=<street>."""
    text = re.sub(r"(?i)\b(q|zipcodes?|zipcodeId|streetId|houseNumber)=[^&\s'\"]*",
                  r"\1=" + _PII_MASK, text)
    for key in ("street", "postcode", "city"):
        value = str(cfg.get(key) or "").strip()
        if value:
            text = re.sub(re.escape(value), _PII_MASK, text, flags=re.I)
    return text


def _mask_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Copy of cfg with address + coordinates masked; non-PII keys untouched."""
    out = dict(cfg)
    for key in _PII_FIELDS:
        if key in out:
            out[key] = _PII_MASK
    return out


_READ_ONLY = types.ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


def _recycle_tools() -> list[types.Tool]:
    """Tool catalogue, independent of the mcp runtime version."""
    return [
        types.Tool(
            name="get_collections",
            title="List waste collections",
            description=(
                "List the waste-collection dates (PMD, GFT, restafval, papier, glas, "
                "night collections, ...) for the one Belgian address configured in the "
                "server's local config file. Read-only: it only queries the public "
                "RecycleApp.be API (results are cached for cache_ttl_seconds, default "
                "1 hour) and never changes anything. "
                "Use this for an overview or a calendar ('what is picked up this month?'). "
                "For just the next pick-up, use get_next_pickup instead. "
                "Returns JSON: {address: masked as [ADDRESS], count, items: [{date "
                "(YYYY-MM-DD), fraction, is_night, is_cancelled, exception_reason, "
                "replaces_date}], summary (readable text in the configured language)}. "
                "Items are sorted by date. Cancelled pick-ups are left out unless "
                "include_past is true. On failure it returns {error, tool, arguments} "
                "with the address redacted."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "include_past": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "If true, return everything in the cached window, including "
                            "pick-ups of the last lookback_days (default 7) and cancelled "
                            "ones, and ignore limit. If false (default), only upcoming, "
                            "non-cancelled pick-ups."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "default": 20,
                        "minimum": 1,
                        "maximum": 100,
                        "description": (
                            "Maximum number of upcoming items to return (1-100, default "
                            "20). Only applies when include_past is false."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            annotations=_READ_ONLY,
        ),
        types.Tool(
            name="get_next_pickup",
            title="Get next waste pick-up",
            description=(
                "Get the single next waste pick-up for the configured Belgian address. "
                "Read-only, no side effects; uses the same hourly cache as "
                "get_collections. "
                "Use this for questions like 'when is garbage day?', 'wanneer wordt het "
                "vuilnis opgehaald?' or a daily reminder job. For a full list, use "
                "get_collections. "
                "Returns JSON: {found: true, next: {date (YYYY-MM-DD), fraction (e.g. "
                "PMD, GFT, restafval), is_night, is_cancelled, exception_reason, "
                "replaces_date}, summary} or {found: false, message} when nothing is "
                "scheduled within lookahead_days (default 90). Takes no parameters."
            ),
            inputSchema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY,
        ),
        types.Tool(
            name="get_config_summary",
            title="Show server config and cache status",
            description=(
                "Diagnostics: show the active, non-sensitive server settings and the "
                "cache state. Read-only and makes no network request. "
                "Use it to check why results look wrong (language, lookahead_days, "
                "lookback_days, cache_ttl_seconds, or an empty cache); do not use it to "
                "get pick-up dates (use get_next_pickup or get_collections). "
                "Returns JSON: {config: {postcode, city, street, house_number all "
                "masked as [ADDRESS], language, lookahead_days, lookback_days, "
                "cache_ttl_seconds}, cache_age_seconds (null if nothing fetched yet), "
                "cache_size}. If the server has no valid config file, it returns an "
                "error that explains how to create one. Takes no parameters."
            ),
            inputSchema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY,
        ),
    ]


def build_server(cfg: dict[str, Any] | None, client: RecycleClient | None,
                 config_error: str | None = None) -> Server:
    """Build the MCP server.

    When the config file is missing or invalid, cfg and client are None: the server
    still starts and lists its tools (so registries and clients can inspect it), and
    every tool call returns the setup error instead of crashing the process.
    """
    async def _list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=_recycle_tools())

    async def _call_tool(ctx, params) -> types.CallToolResult:
        """Dispatch naar de RecycleClient; payload-logic identiek aan de 0.x-implementatie."""
        name = params.name
        arguments: dict[str, Any] = params.arguments or {}
        if cfg is None or client is None:
            text = json.dumps(
                {"error": config_error or "Server is not configured.", "tool": name,
                 "arguments": arguments},
                ensure_ascii=False, indent=2,
            )
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)], isError=True
            )
        try:
            if name == "get_collections":
                include_past = bool(arguments.get("include_past", False))
                limit = int(arguments.get("limit", 20))
                all_items = client.get_collections()
                today = date.today().isoformat()
                if include_past:
                    items = all_items
                else:
                    items = [c for c in all_items if c["date"] >= today and not c.get("is_cancelled")]
                    items = items[:limit]
                human = _format_human(
                    all_items if include_past else items, cfg["language"]
                )
                payload = {
                    "address": _mask_address(cfg),
                    "count": len(items),
                    "items": items,
                    "summary": human,
                }
                text = json.dumps(payload, ensure_ascii=False, indent=2)

            elif name == "get_next_pickup":
                nxt = client.get_next_pickup()
                if nxt is None:
                    msg = ("Geen komende ophaling gevonden binnen de ingestelde periode."
                           if cfg["language"] == "nl"
                           else "No upcoming collection found within the configured window.")
                    payload = {"found": False, "message": msg}
                else:
                    payload = {"found": True, "next": nxt,
                               "summary": f"{nxt['date']} — {nxt['fraction']}"
                                        + (" 🌙" if nxt.get("is_night") else "")}
                text = json.dumps(payload, ensure_ascii=False, indent=2)

            elif name == "get_config_summary":
                payload = {
                    "config": _mask_config(cfg),
                    "cache_age_seconds": (
                        (datetime.now() - client._cache_at).total_seconds()
                        if client._cache_at else None
                    ),
                    "cache_size": len(client._cache) if client._cache else 0,
                }
                text = json.dumps(payload, ensure_ascii=False, indent=2)

            else:
                raise ValueError(f"Unknown tool: {name}")

        except Exception as exc:  # noqa: BLE001 - report any failure to the LLM
            text = json.dumps(
                {"error": _redact(str(exc), cfg), "tool": name, "arguments": arguments},
                ensure_ascii=False, indent=2,
            )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)]
        )

    return Server(
        "recycle",
        on_list_tools=_list_tools,
        on_call_tool=_call_tool,
    )


async def main() -> None:
    config_path = Path(os.environ.get("RECYCLE_CONFIG", DEFAULT_CONFIG_PATH))
    print(f"[recycle-mcp] loading config from {config_path}", file=sys.stderr)
    cfg: dict[str, Any] | None = None
    client: RecycleClient | None = None
    config_error: str | None = None
    try:
        cfg = load_config(config_path)
    except ConfigError as exc:
        config_error = str(exc)
        print(f"[recycle-mcp] not configured: {exc}", file=sys.stderr)
    if cfg is not None:
        # Never log the address itself: stderr ends up in Hermes' mcp-stderr.log.
        print(f"[recycle-mcp] config OK (lang={cfg['language']})", file=sys.stderr)
        client = RecycleClient(cfg)
    server = build_server(cfg, client, config_error)

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
