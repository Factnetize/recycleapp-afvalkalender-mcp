# RecycleApp Afvalkalender MCP (Belgium waste calendar)

Never forget bin day again. An MCP server that gives your AI agent the Belgian waste collection schedule from [RecycleApp.be](https://www.recycleapp.be), so a scheduled job can send you a **Telegram reminder** the evening before pick-up (PMD, GFT, restafval, papier, night collections, holiday replacements).

Built for [Hermes Agent](https://factnetize.com/hermes-error-finder/) on Windows, but it works with any MCP client (Claude Desktop, Claude Code, Cursor, ...).

**Keywords (NL):** afvalkalender, ophaalkalender, Recycle! app, huisvuil, PMD, GFT, restafval, Telegram herinnering, MCP.  
**Keywords (EN):** Belgium waste collection calendar, RecycleApp, MCP server, Telegram reminder, Hermes Agent, cron.

## What it does

Three tools, all based on the address in your own local config:

| Tool | Purpose |
|---|---|
| `get_next_pickup` | The next collection: date, fraction, night flag, exception reason |
| `get_collections` | Upcoming (and optionally recent) collections. Params: `include_past`, `limit` |
| `get_config_summary` | Diagnostics and cache status |

Privacy by design: your address stays in a local `config.json`. It is **masked as `[ADDRESS]`** in every tool answer and in error messages, so it never reaches the language model or the logs.

## Install (Windows + Hermes)

1. Install [uv](https://docs.astral.sh/uv/) (Python 3.14 is pinned in `.python-version`).
2. Clone this repo and install dependencies:
   ```powershell
   git clone https://github.com/Factnetize/recycleapp-afvalkalender-mcp
   cd recycleapp-afvalkalender-mcp
   uv sync
   ```
3. Create your config (this file is git-ignored):
   ```powershell
   copy config.example.json config.json
   ```
4. Fill in `config.json`:
   - `postcode`: Belgian postcode
   - `city`: city name **in the chosen language**
   - `street`: street name **in the chosen language**
   - `house_number`: as a string, e.g. `"12A"`
   - optional: `language` (`nl`, `fr`, `en`, `de`), `lookahead_days` (90), `lookback_days` (7), `cache_ttl_seconds` (3600)
5. Register the server with Hermes:
   ```powershell
   hermes mcp add recycle --command uv --args "run --directory C:/path/to/recycleapp-afvalkalender-mcp recycle_mcp.py"
   ```
   Set `RECYCLE_CONFIG` to the full path of your `config.json` (or put it in `~/.config/recycle/config.json`).
6. Restart Hermes. The tools `mcp_recycle_get_next_pickup`, `mcp_recycle_get_collections` and `mcp_recycle_get_config_summary` appear.

## Docker (config via environment variables)

```bash
docker build -t recycle-mcp .
docker run -i --rm -v /path/to/config.json:/config/config.json recycle-mcp
# or without a file:
docker run -i --rm -e postcode=9000 -e city=Gent -e street=Veldstraat -e house_number=12A recycle-mcp
```

If no config file exists, the server reads `postcode`, `city`, `street`, `house_number` (and optionally `language`, `lookahead_days`, `lookback_days`, `cache_ttl_seconds`) from environment variables.

## Development

```bash
uv sync --group dev
uv run pytest
```

## Telegram reminder with a Hermes cron job

1. Connect Hermes to Telegram (bot token and chat id go in your Hermes `.env`, never in this repo; see `.env.example`).
2. Create a daily cron job at 18:00 with a prompt like this:

   > Call `get_next_pickup`. If the pick-up is tomorrow, send me a short Telegram message with the fraction and a reminder to put the bin out. If it is not tomorrow, send nothing.

3. Example message you receive:

   ```
   🗑️ Tomorrow: PMD (blue bag)
   Put it out tonight. 🌙 Night collection: before 22:00.
   ```

Step-by-step Hermes guides and fixes for common errors: [factnetize.com/hermes-error-finder/](https://factnetize.com/hermes-error-finder/) and more at [factnetize.com](https://factnetize.com).

## Nederlands (kort)

Een MCP-server voor de Belgische afvalkalender (RecycleApp.be). Combineer hem met een Hermes-cronjob en je krijgt de avond vooraf een Telegram-bericht wat er wordt opgehaald. Je adres blijft lokaal in `config.json` en wordt nooit naar het taalmodel gestuurd. Installatie: zie hierboven. Hulp bij Hermes: [factnetize.com](https://factnetize.com).

## Notes

- Uses the unofficial public RecycleApp.be web API. It can change without notice. Not affiliated with Recycle! or Fost Plus.
- Data is cached for one hour by default.

## License

MIT, see [LICENSE](LICENSE). Made by [Factnetize](https://factnetize.com).
