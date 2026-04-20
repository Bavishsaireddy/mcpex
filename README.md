# mcpex

A weather server and client built on the [Model Context Protocol (MCP)](https://modelcontextprotocol.io). It exposes real-time US weather data from the National Weather Service as MCP tools, and includes several client implementations that connect an LLM to those tools for natural-language weather queries.

## Project Structure

```
mcpex/
├── server/
│   ├── weather.py       # MCP server — tools & resources
│   ├── client.py        # Interactive chat client
│   ├── clientsee.py     # Rich terminal UI client
│   └── clientstdio.py   # Pipe-friendly stdin/stdout client
├── pyproject.toml
└── .env                 # API keys (not committed)
```

## Setup

```bash
uv sync
```

Create a `.env` file in the project root with your API key:

```
groq_api_key=your_key_here
```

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

All three clients connect to the weather server via stdio and use an LLM to interpret natural-language queries and decide which tools to call.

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

- `--json-out` — emit structured JSON per response
- `--json-in` — accept `{"q": "..."}` objects from stdin
- `--verbose` — debug logging to stderr
