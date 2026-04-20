"""
Rich-UI MCP weather client — a polished terminal experience using the Rich
library for panels, tables, spinners, and syntax-highlighted output.

Usage:
    uv run python server/clientsee.py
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
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))

sys.path.insert(0, os.path.dirname(__file__))
import db

log = logging.getLogger("mcp-client-rich")

SERVER_SCRIPT = os.path.join(os.path.dirname(__file__), "weather.py")
MODEL = "llama-3.3-70b-versatile"
MAX_TOOL_ROUNDS = 5

SYSTEM_PROMPT = (
    "You are a knowledgeable weather assistant. "
    "Use the available tools to fetch real-time weather information. "
    "For US state alerts use the two-letter state code. "
    "For forecasts use latitude and longitude. "
    "Always present data in a clear, well-structured markdown format "
    "with headings, bullet points, and bold emphasis where appropriate."
)

theme = Theme({
    "info": "cyan",
    "success": "bold green",
    "warning": "bold yellow",
    "tool": "bold magenta",
    "dim": "dim white",
})

console = Console(theme=theme)


# ---------------------------------------------------------------------------
# Chat engine (reusable from client.py, but with Rich hooks)
# ---------------------------------------------------------------------------

@dataclass
class ChatSession:
    groq: Groq
    mcp: ClientSession
    tools: list[dict[str, Any]]
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    messages: list[dict[str, Any]] = field(default_factory=list)
    on_tool_call: Any = None
    on_tool_result: Any = None

    def __post_init__(self):
        self.messages.append({"role": "system", "content": SYSTEM_PROMPT})

    async def send(self, user_text: str) -> str:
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
                tools_used.append({"tool": name, "args": args})

                if self.on_tool_call:
                    self.on_tool_call(name, args)

                result = await self.mcp.call_tool(name, args)
                text = result.content[0].text if result.content else "No result"

                if self.on_tool_result:
                    self.on_tool_result(name, text)

                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": text,
                })

        return "Reached the maximum number of tool-call rounds."


# ---------------------------------------------------------------------------
# Rich display helpers
# ---------------------------------------------------------------------------

def show_banner():
    banner = Text.assemble(
        ("Weather MCP Client\n", "bold cyan"),
        ("Powered by ", "dim"),
        ("Groq", "bold white"),
        (" · ", "dim"),
        ("Llama 3.3 70B", "bold white"),
        (" · ", "dim"),
        ("NWS API", "bold white"),
    )
    console.print(Panel(banner, border_style="cyan", padding=(1, 2)))


def show_tools_table(tools):
    table = Table(
        title="Available Tools",
        title_style="bold cyan",
        border_style="dim",
        show_lines=True,
        pad_edge=False,
    )
    table.add_column("Tool", style="bold magenta", min_width=16)
    table.add_column("Description", style="white")
    table.add_column("Parameters", style="dim")

    for tool in tools:
        desc = (tool.description or "").split("\n")[0]
        params = ", ".join(tool.inputSchema.get("properties", {}).keys())
        table.add_row(tool.name, desc, params or "—")

    console.print(table)
    console.print()


def show_tool_call(name: str, args: dict):
    args_str = ", ".join(f"[white]{k}[/]=[cyan]{v!r}[/]" for k, v in args.items())
    console.print(f"  [tool]⚡ {name}[/tool]({args_str})")


def show_tool_result(name: str, text: str):
    lines = text.strip().splitlines()
    preview = "\n".join(lines[:8])
    suffix = f"\n[dim]… +{len(lines) - 8} more lines[/]" if len(lines) > 8 else ""
    console.print(Panel(
        preview + suffix,
        title=f"[dim]{name} result[/]",
        border_style="dim",
        padding=(0, 1),
    ))


def show_answer(text: str, saved: bool = True):
    console.print()
    subtitle = "[dim]Saved to history[/]" if saved else None
    console.print(Panel(
        Markdown(text),
        title="[success]Assistant[/]",
        subtitle=subtitle,
        border_style="green",
        padding=(1, 2),
    ))
    console.print()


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
# Main loop
# ---------------------------------------------------------------------------

async def main():
    server_params = StdioServerParameters(
        command="uv",
        args=["run", "--with", "mcp", "mcp", "run", SERVER_SCRIPT],
    )

    await db.init_db()

    with Live(Spinner("dots", text="Connecting to weather server…", style="cyan"), console=console, transient=True):
        ctx = stdio_client(server_params)
        streams = await ctx.__aenter__()

    read_stream, write_stream = streams

    try:
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools_result = await session.list_tools()

            show_banner()
            show_tools_table(tools_result.tools)
            console.print("[dim]  Type [white]quit[/white] to exit.[/dim]\n")

            chat = ChatSession(
                groq=Groq(api_key=os.getenv("groq_api_key")),
                mcp=session,
                tools=_build_tool_defs(tools_result.tools),
                on_tool_call=show_tool_call,
                on_tool_result=show_tool_result,
            )

            while True:
                try:
                    user_input = console.input("[bold cyan]  You:[/] ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if not user_input or user_input.lower() in ("quit", "exit"):
                    break

                with Live(Spinner("dots", text="Thinking…", style="cyan"), console=console, transient=True):
                    try:
                        answer = await chat.send(user_input)
                    except Exception as exc:
                        console.print(f"  [warning]Error:[/] {exc}")
                        continue

                show_answer(answer)

    finally:
        await ctx.__aexit__(None, None, None)
        await db.close_db()

    console.print("[dim]  Goodbye.[/dim]\n")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
