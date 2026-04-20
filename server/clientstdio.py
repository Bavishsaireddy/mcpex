"""
Pipe-friendly MCP weather client — reads queries from stdin, writes structured
JSON responses to stdout, and logs diagnostics to stderr.

Designed for scripting and automation:

    echo "Alerts in Texas" | uv run python server/clientstdio.py
    cat questions.txt     | uv run python server/clientstdio.py > answers.json
    echo '{"q":"Forecast for 40.7,-74.0"}' | uv run python server/clientstdio.py --json-in
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import uuid
from dataclasses import dataclass, field
from typing import Any

from dotenv import load_dotenv
from groq import Groq
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))

sys.path.insert(0, os.path.dirname(__file__))
import db

log = logging.getLogger("mcp-stdio")

SERVER_SCRIPT = os.path.join(os.path.dirname(__file__), "weather.py")
MODEL = "llama-3.3-70b-versatile"
MAX_TOOL_ROUNDS = 5

SYSTEM_PROMPT = (
    "You are a helpful weather assistant. "
    "Use the available tools to answer weather questions. "
    "For US state alerts use the two-letter state code. "
    "For forecasts use latitude and longitude."
)


# ---------------------------------------------------------------------------
# Chat engine
# ---------------------------------------------------------------------------

@dataclass
class ChatSession:
    groq: Groq
    mcp: ClientSession
    tools: list[dict[str, Any]]
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    messages: list[dict[str, Any]] = field(default_factory=list)
    tool_trace: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self):
        self.messages.append({"role": "system", "content": SYSTEM_PROMPT})

    async def send(self, user_text: str) -> str:
        self.messages.append({"role": "user", "content": user_text})
        await db.save_message(self.session_id, "user", user_text)
        self.tool_trace.clear()

        for _ in range(MAX_TOOL_ROUNDS):
            response = self.groq.chat.completions.create(
                model=MODEL,
                messages=self.messages,
                tools=self.tools,
                tool_choice="auto",
                max_tokens=4096,
            )
            msg = response.choices[0].message
            self.messages.append(msg.model_dump())

            if not msg.tool_calls:
                answer = msg.content or ""
                await db.save_message(
                    self.session_id, "assistant", answer,
                    tools_used=self.tool_trace.copy() or None,
                )
                return answer

            for tc in msg.tool_calls:
                name = tc.function.name
                args = json.loads(tc.function.arguments)
                log.info("tool_call: %s %s", name, json.dumps(args))

                result = await self.mcp.call_tool(name, args)
                text = result.content[0].text if result.content else ""

                self.tool_trace.append({"tool": name, "args": args, "result_len": len(text)})
                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": text,
                })

        return "Max tool-call depth reached."


def _build_tool_defs(tools) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description or "",
                "parameters": t.inputSchema,
            },
        }
        for t in tools
    ]


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _emit_json(obj: dict):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _emit_plain(text: str):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pipe-friendly MCP weather client")
    parser.add_argument(
        "--json-in", action="store_true",
        help='Read JSON objects from stdin (expects {"q": "..."})',
    )
    parser.add_argument(
        "--json-out", action="store_true",
        help="Emit responses as JSON objects with metadata",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable debug logging on stderr",
    )
    return parser.parse_args()


async def main():
    args = _parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(name)s | %(message)s",
        stream=sys.stderr,
    )

    server_params = StdioServerParameters(
        command="uv",
        args=["run", "--with", "mcp", "mcp", "run", SERVER_SCRIPT],
    )

    await db.init_db()

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            tools_result = await session.list_tools()
            tool_defs = _build_tool_defs(tools_result.tools)
            tool_names = [t.name for t in tools_result.tools]
            log.info("Connected. Tools: %s", tool_names)

            chat = ChatSession(
                groq=Groq(api_key=os.getenv("groq_api_key")),
                mcp=session,
                tools=tool_defs,
            )

            for line in sys.stdin:
                raw = line.strip()
                if not raw:
                    continue

                if args.json_in:
                    try:
                        query = json.loads(raw).get("q", raw)
                    except json.JSONDecodeError:
                        query = raw
                else:
                    query = raw

                try:
                    answer = await chat.send(query)
                except Exception as exc:
                    log.exception("Query failed")
                    if args.json_out:
                        _emit_json({"query": query, "error": str(exc)})
                    else:
                        _emit_plain(f"[error] {exc}")
                    continue

                if args.json_out:
                    _emit_json({
                        "session_id": chat.session_id,
                        "query": query,
                        "answer": answer,
                        "tools_used": chat.tool_trace.copy(),
                    })
                else:
                    _emit_plain(answer)

    await db.close_db()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    asyncio.run(main())
