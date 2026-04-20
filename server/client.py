"""
Interactive MCP weather client — connects to the weather MCP server via stdio
and uses Groq (Llama 3.3 70B) to interpret natural-language weather queries.

Usage:
    uv run python server/client.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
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

log = logging.getLogger("mcp-client")

SERVER_SCRIPT = os.path.join(os.path.dirname(__file__), "weather.py")
MODEL = "llama-3.3-70b-versatile"
MAX_TOOL_ROUNDS = 5

SYSTEM_PROMPT = (
    "You are a knowledgeable weather assistant. "
    "Use the available tools to fetch real-time weather information. "
    "For US state alerts use the two-letter state code. "
    "For forecasts use latitude and longitude. "
    "Always present data in a clear, well-structured format."
)


@dataclass
class ChatSession:
    """Manages conversation state and LLM interaction."""

    groq: Groq
    mcp: ClientSession
    tools: list[dict[str, Any]]
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    messages: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self):
        self.messages.append({"role": "system", "content": SYSTEM_PROMPT})

    async def send(self, user_text: str) -> str:
        """Send a user message, resolve any tool calls, return the final answer."""
        self.messages.append({"role": "user", "content": user_text})
        await db.save_message(self.session_id, "user", user_text)

        tools_used: list[dict[str, Any]] = []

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
                    tools_used=tools_used or None,
                )
                return answer

            for tc in msg.tool_calls:
                name = tc.function.name
                args = json.loads(tc.function.arguments)
                log.info("Tool call: %s(%s)", name, args)
                tools_used.append({"tool": name, "args": args})

                result = await self.mcp.call_tool(name, args)
                text = result.content[0].text if result.content else "No result"
                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": text,
                })

        return "Reached the maximum number of tool-call rounds without a final answer."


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


async def main():
    server_params = StdioServerParameters(
        command="uv",
        args=["run", "--with", "mcp", "mcp", "run", SERVER_SCRIPT],
    )

    await db.init_db()

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools_result = await session.list_tools()
            tool_names = [t.name for t in tools_result.tools]
            tool_defs = _build_tool_defs(tools_result.tools)

            print(f"Connected — tools: {', '.join(tool_names)}")
            print("Type 'quit' to exit.\n")

            chat = ChatSession(
                groq=Groq(api_key=os.getenv("groq_api_key")),
                mcp=session,
                tools=tool_defs,
            )

            while True:
                try:
                    user_input = input("You: ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if not user_input or user_input.lower() in ("quit", "exit"):
                    break

                try:
                    answer = await chat.send(user_input)
                    print(f"\nAssistant: {answer}\n")
                except Exception as exc:
                    log.exception("Error processing query")
                    print(f"\n[Error] {exc}\n")

    await db.close_db()
    print("Goodbye.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(name)s | %(message)s")
    asyncio.run(main())
