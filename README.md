# mcpex

A weather server and client built on the [Model Context Protocol (MCP)](https://modelcontextprotocol.io). It exposes real-time US weather data from the National Weather Service as MCP tools, and includes several client implementations that connect an LLM to those tools for natural-language weather queries.

## Project Structure

```
mcpex/
├── server/
│   ├── weather.py       # MCP server — tools & resources
│   ├── db.py            # Async PostgreSQL layer (history + cache)
│   ├── client.py        # Interactive chat client
│   ├── clientsee.py     # Rich terminal UI client
│   └── clientstdio.py   # Pipe-friendly stdin/stdout client
├── pyproject.toml
└── .env                 # API keys & DB connection (not committed)
```

## Setup

```bash
uv sync
```

Create a `.env` file in the project root:

```
groq_api_key=your_key_here
DATABASE_URL=postgresql://localhost:5432/mcpex
```

Create the PostgreSQL database:

```bash
createdb mcpex
```

Tables are created automatically on first run.

## Why PostgreSQL

This project uses PostgreSQL as its persistence layer because it provides a solid foundation to build on as the project grows:

- **Chat history** — every query and response is logged with session IDs, making it possible to review past conversations, build analytics, or add user accounts later.
- **API response caching** — NWS responses are cached with a 15-minute TTL, reducing redundant network calls and speeding up repeated queries.
- **Future-ready** — PostgreSQL handles structured data, full-text search, JSONB queries, geospatial extensions (PostGIS), and concurrent access out of the box. As new features are added (user preferences, saved locations, alert subscriptions, multi-user support), the database is already in place.
- **Graceful degradation** — if PostgreSQL is unavailable, the server and clients still work normally without persistence.

## MCP Server

The server provides two tools and three configuration resources via the NWS API.

**Tools:**

- `get_alerts` — active weather alerts for a US state (two-letter code)
- `get_forecast` — multi-day forecast for a latitude/longitude coordinate

**Resources:**

- `config://app` — server identity
- `config://app/weather` — API configuration
- `config://app/weather/alerts` — alerts endpoint details

### Run with MCP Inspector

```bash
uv run mcp dev server/weather.py
```

### Run standalone

```bash
uv run python server/weather.py
```

## Clients

All three clients connect to the weather server via stdio and use an LLM to interpret natural-language queries and decide which tools to call. Each client logs conversations to PostgreSQL for history tracking.

### Interactive (minimal)

```bash
uv run python server/client.py
```

### Rich UI (colored panels, tables, spinners)

```bash
uv run python server/clientsee.py
```

### Pipe-friendly (for scripting)

```bash
echo "Alerts in California" | uv run python server/clientstdio.py
```

Supports flags:

- `--json-out` — emit structured JSON per response (includes `session_id`)
- `--json-in` — accept `{"q": "..."}` objects from stdin
- `--verbose` — debug logging to stderr

## Database Schema

**`chat_history`** — stores every user and assistant message with session tracking and tool usage metadata.

**`weather_cache`** — caches raw NWS API responses keyed by URL with automatic 15-minute expiry.
