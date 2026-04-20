"""
Weather MCP Server — exposes NWS weather data as MCP tools and resources.

Tools:
    get_alerts   — active weather alerts for a US state
    get_forecast — multi-day forecast for a lat/lon coordinate

Resources:
    config://app                — server identity
    config://app/weather        — API configuration
    config://app/weather/alerts — alerts endpoint details
"""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))

import sys
sys.path.insert(0, os.path.dirname(__file__))
import db

log = logging.getLogger("weather-mcp")

mcp = FastMCP("weather")

NWS_API_BASE = "https://api.weather.gov"
USER_AGENT = "weather-mcp/1.0"
REQUEST_TIMEOUT = 30.0

_http_client: httpx.AsyncClient | None = None


async def _get_client() -> httpx.AsyncClient:
    """Lazy-initialised, reusable async HTTP client."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=REQUEST_TIMEOUT,
        )
    return _http_client


async def nws_get(url: str) -> dict[str, Any]:
    """Perform a GET against the NWS API with DB caching; raises on failure."""
    await db.init_db()
    cached = await db.get_cached(url)
    if cached is not None:
        return cached
    client = await _get_client()
    response = await client.get(url)
    response.raise_for_status()
    data = response.json()
    await db.set_cached(url, data)
    return data


# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------

def _fmt_alerts(data: dict[str, Any]) -> str:
    features: list[dict] = data.get("features", [])
    if not features:
        return "No active alerts for this area."

    sections: list[str] = []
    for i, feature in enumerate(features, 1):
        p = feature.get("properties", {})
        sections.append(
            f"[{i}] {p.get('event', 'Unknown Event')}\n"
            f"    Severity : {p.get('severity', 'N/A')}\n"
            f"    Urgency  : {p.get('urgency', 'N/A')}\n"
            f"    Areas    : {p.get('areaDesc', 'N/A')}\n"
            f"    Headline : {p.get('headline', 'N/A')}\n"
            f"    Details  : {(p.get('description') or 'N/A')[:300]}"
        )
    header = f"Found {len(features)} active alert(s):\n"
    return header + "\n\n".join(sections)


def _fmt_forecast(data: dict[str, Any]) -> str:
    periods: list[dict] = data.get("properties", {}).get("periods", [])
    if not periods:
        return "No forecast periods available for this location."

    lines: list[str] = []
    for p in periods:
        lines.append(
            f"• {p.get('name', '?')}:  "
            f"{p.get('temperature', '?')}°{p.get('temperatureUnit', '')}  "
            f"Wind {p.get('windSpeed', '?')} {p.get('windDirection', '')}\n"
            f"  {p.get('detailedForecast', '')}"
        )
    return "\n\n".join(lines)


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_alerts(state: str) -> str:
    """Get active weather alerts for a US state.

    Args:
        state: Two-letter US state code (e.g. CA, TX, NY)
    """
    state = state.strip().upper()
    if len(state) != 2 or not state.isalpha():
        return f"Invalid state code '{state}'. Please provide a two-letter US state code."
    try:
        data = await nws_get(f"{NWS_API_BASE}/alerts/active/area/{state}")
    except httpx.HTTPStatusError as exc:
        log.warning("NWS alerts request failed: %s", exc)
        return f"NWS API returned {exc.response.status_code} for state '{state}'."
    except httpx.HTTPError as exc:
        log.warning("NWS alerts request error: %s", exc)
        return "Unable to reach the NWS API. Please try again shortly."
    return _fmt_alerts(data)


@mcp.tool()
async def get_forecast(latitude: float, longitude: float) -> str:
    """Get the weather forecast for a US location by coordinates.

    Args:
        latitude:  Latitude of the location  (e.g. 40.7128 for NYC)
        longitude: Longitude of the location (e.g. -74.0060 for NYC)
    """
    if not (-90 <= latitude <= 90) or not (-180 <= longitude <= 180):
        return "Coordinates out of range. Latitude must be -90..90, longitude -180..180."
    try:
        points = await nws_get(f"{NWS_API_BASE}/points/{latitude},{longitude}")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return "This location is not covered by the NWS (only US locations are supported)."
        return f"NWS API error ({exc.response.status_code}) while resolving location."
    except httpx.HTTPError:
        return "Unable to reach the NWS API. Please try again shortly."

    forecast_url = points.get("properties", {}).get("forecast")
    if not forecast_url:
        return "NWS did not return a forecast URL for this location."

    try:
        forecast = await nws_get(forecast_url)
    except httpx.HTTPError:
        return "Unable to fetch the forecast from NWS."
    return _fmt_forecast(forecast)


# ---------------------------------------------------------------------------
# MCP Resources
# ---------------------------------------------------------------------------

@mcp.resource("config://app")
async def app_config() -> dict[str, Any]:
    """Server identity and version metadata."""
    return {"name": "weather", "version": "1.0", "api_base": NWS_API_BASE}


@mcp.resource("config://app/weather")
async def weather_config() -> dict[str, Any]:
    """Weather API configuration details."""
    return {"api_base": NWS_API_BASE, "user_agent": USER_AGENT, "timeout": REQUEST_TIMEOUT}


@mcp.resource("config://app/weather/alerts")
async def alerts_config() -> dict[str, Any]:
    """Alerts endpoint configuration."""
    return {"endpoint": f"{NWS_API_BASE}/alerts/active/area/{{state}}"}


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s | %(levelname)s | %(message)s")
    mcp.run(transport="stdio")
