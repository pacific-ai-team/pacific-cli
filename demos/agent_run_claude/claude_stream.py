"""Shows a headless Claude Code run the way its own terminal would, for a recording.

``claude -p --output-format stream-json --verbose`` prints one JSON event per
line: what the model said, each tool it called and what came back, and the
result. This reads those events on stdin and prints them as a person watching
would want them: the model's words, each command it ran, and the start of
each command's output.

It also keeps two things for demo.sh, each in a file it is given: the
session's id, so the next prompt continues the same conversation, and the
last approval link a command printed, so the presenter's browser can open it.

Only the Python standard library, and nothing newer than Python 3.8: it runs
under the ``python3`` macOS ships.

    claude -p "..." --output-format stream-json --verbose \\
        | python3 claude_stream.py --session-file s --link-file l
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import textwrap
from pathlib import Path
from typing import TextIO

#: How much of one command's output is shown before it is cut short.
SHOWN_OUTPUT_LINES = 14
#: A link the egress prints for a request held for a person's approval.
APPROVAL_LINK = re.compile(r"https?://\S+/approvals/requests/[A-Za-z0-9._~-]+")

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
CYAN = "\033[36m"


class ClaudeStreamPrinter:
    """Prints a stream of Claude Code events, and remembers the session and the last approval link."""

    def __init__(
        self,
        out: TextIO,
        *,
        session_file: Path | None,
        link_file: Path | None,
        width: int,
    ) -> None:
        self._out = out
        self._session_file = session_file
        self._link_file = link_file
        self._width = width

    def event(self, line: str) -> None:
        """One line of the stream. A line that is not an event is shown as it is."""
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if line.strip():
                self._print(line.rstrip("\n"))
            return
        if not isinstance(event, dict):
            return
        session = event.get("session_id")
        if isinstance(session, str) and session and self._session_file is not None:
            self._session_file.write_text(session, encoding="utf-8")
        kind = event.get("type")
        if kind == "assistant":
            for block in self._blocks(event):
                self._said(block)
        elif kind == "user":
            for block in self._blocks(event):
                if block.get("type") == "tool_result":
                    self._answered(block)
        elif kind == "result":
            self._ended(event)

    @staticmethod
    def _blocks(event: dict) -> list[dict]:
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return []
        return [block for block in content if isinstance(block, dict)]

    def _said(self, block: dict) -> None:
        kind = block.get("type")
        if kind == "text":
            text = str(block.get("text", "")).strip()
            if text:
                self._print("")
                self._print(self._bullet(text, colour=BOLD))
        elif kind == "tool_use":
            self._print("")
            self._print(f"{GREEN}⏺{RESET} {BOLD}{self._call(block)}{RESET}")

    @staticmethod
    def _call(block: dict) -> str:
        """A tool call as one line: the command a Bash call ran, else the tool's name."""
        name = str(block.get("name", "tool"))
        arguments = block.get("input")
        if name == "Bash" and isinstance(arguments, dict):
            return f"Bash({arguments.get('command', '')})"
        if name == "Skill" and isinstance(arguments, dict):
            return f"Skill({arguments.get('skill', arguments.get('command', ''))})"
        return name

    def _answered(self, block: dict) -> None:
        text = self._text(block.get("content"))
        link = APPROVAL_LINK.findall(text)
        if link and self._link_file is not None:
            self._link_file.write_text(link[-1], encoding="utf-8")
        lines = text.rstrip("\n").splitlines() or ["(no output)"]
        shown = lines[:SHOWN_OUTPUT_LINES]
        colour = RED if block.get("is_error") else DIM
        for index, line in enumerate(shown):
            lead = "  ⎿  " if index == 0 else "     "
            self._print(f"{colour}{lead}{line}{RESET}")
        if len(lines) > len(shown):
            self._print(f"{DIM}     … {len(lines) - len(shown)} more lines{RESET}")

    @staticmethod
    def _text(content: object) -> str:
        """A tool result's text, whether it came as a string or as blocks."""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        return ""

    def _ended(self, event: dict) -> None:
        if event.get("is_error") or event.get("subtype") not in (None, "success"):
            reason = event.get("result") or event.get("subtype") or "it stopped"
            self._print(f"{RED}Claude Code ended early: {reason}{RESET}")

    def _bullet(self, text: str, *, colour: str) -> str:
        wrapped = [
            textwrap.fill(
                paragraph, width=max(self._width - 2, 20), subsequent_indent="  "
            )
            for paragraph in text.splitlines()
        ]
        body = "\n  ".join(wrapped)
        return f"{CYAN}⏺{RESET} {colour}{body}{RESET}"

    def _print(self, text: str) -> None:
        self._out.write(text + "\n")
        self._out.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--session-file", type=Path, help="Where to keep the session id"
    )
    parser.add_argument(
        "--link-file", type=Path, help="Where to keep the last approval link"
    )
    arguments = parser.parse_args()
    printer = ClaudeStreamPrinter(
        sys.stdout,
        session_file=arguments.session_file,
        link_file=arguments.link_file,
        width=min(shutil.get_terminal_size((100, 30)).columns, 110),
    )
    for line in sys.stdin:
        printer.event(line)


if __name__ == "__main__":
    main()
