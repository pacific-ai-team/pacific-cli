"""Shows a headless Claude Code run the way its own terminal would, for a recording.

``claude -p --output-format stream-json --verbose`` prints one JSON event per
line: what the model said, each tool it called and what came back, and the
result. This reads those events on stdin and prints them as a person watching
would want them: the model's words, with the markdown it writes drawn rather
than shown, each command it ran, and the start of each command's output. A command is printed when its output arrives, with that
output under it: Claude Code may run several at once, and their outputs come
back in any order.

It also keeps two things for demo.sh, each in a file it is given: the
session's id, and the last approval link a command printed. With
``--open-links`` it opens each new approval link in the presenter's browser,
off screen, as soon as a command prints it: Claude Code is then waiting for
that approval, and the person approves it without anything typed on screen.

Only the Python standard library, and nothing newer than Python 3.8: it runs
under the ``python3`` macOS ships.

    claude -p "..." --output-format stream-json --verbose \\
        | python3 claude_stream.py --link-file l --open-links
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Callable, Optional, TextIO

#: How much of one command's output is shown before it is cut short.
SHOWN_OUTPUT_LINES = 14
#: A link the egress prints for a request held for a person's approval.
APPROVAL_LINK = re.compile(r"https?://\S+/approvals/requests/[A-Za-z0-9._~-]+")
#: The markdown in the model's words that is drawn: **bold** and `code`.
INLINE_MARKUP = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`")
#: A line that opens or closes a fenced block.
FENCE = re.compile(r"^\s*```")
#: A heading, drawn in bold without its hashes.
HEADING = re.compile(r"^#{1,6}\s+")
#: The marker of a list item; the item's later lines hang under its text.
LIST_ITEM = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
#: Before each thing that happens. A plain circle: some renderers draw the
#: record symbol Claude Code uses as an emoji.
BULLET = "●"

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
CYAN = "\033[36m"


def open_in_browser(link: str) -> None:
    """The presenter's browser, off screen: macOS ``open``, else ``xdg-open``. Nothing is printed."""
    for opener in ("open", "xdg-open"):
        found = shutil.which(opener)
        if found:
            subprocess.Popen(
                [found, link], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return


class ClaudeStreamPrinter:
    """Prints a stream of Claude Code events, and remembers the session and the last approval link."""

    def __init__(
        self,
        out: TextIO,
        *,
        session_file: Path | None,
        link_file: Path | None,
        width: int,
        open_link: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._out = out
        self._session_file = session_file
        self._link_file = link_file
        self._width = width
        self._open_link = open_link
        self._opened: set[str] = set()
        # Calls whose output has not arrived, by Claude Code's id for each.
        self._waiting: dict[str, str] = {}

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
            self._flush_waiting()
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
                self._flush_waiting()
                self._print("")
                self._print(self._said_text(text))
        elif kind == "tool_use":
            call_id = block.get("id")
            if isinstance(call_id, str) and call_id:
                self._waiting[call_id] = self._call(block)
            else:
                self._print_call(self._call(block))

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

    def _print_call(self, call: str) -> None:
        self._print("")
        self._print(f"{GREEN}{BULLET}{RESET} {BOLD}{call}{RESET}")

    def _flush_waiting(self) -> None:
        """Calls still running when the model speaks or the run ends, shown without output."""
        for call in self._waiting.values():
            self._print_call(call)
        self._waiting.clear()

    def _answered(self, block: dict) -> None:
        call = self._waiting.pop(str(block.get("tool_use_id", "")), None)
        if call is not None:
            self._print_call(call)
        text = self._text(block.get("content"))
        links = APPROVAL_LINK.findall(text)
        if links:
            self._approval(links[-1])
        lines = text.rstrip("\n").splitlines() or ["(no output)"]
        shown = lines[:SHOWN_OUTPUT_LINES]
        colour = RED if block.get("is_error") else DIM
        for index, line in enumerate(shown):
            lead = "  ⎿  " if index == 0 else "     "
            self._print(f"{colour}{lead}{line}{RESET}")
        if len(lines) > len(shown):
            self._print(f"{DIM}     … {len(lines) - len(shown)} more lines{RESET}")

    def _approval(self, link: str) -> None:
        """Keep the link, and open it once: the same request may print it again."""
        if self._link_file is not None:
            self._link_file.write_text(link, encoding="utf-8")
        if self._open_link is not None and link not in self._opened:
            self._opened.add(link)
            self._open_link(link)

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

    def _said_text(self, text: str) -> str:
        """The model's words as its own terminal draws them: **bold** in bold,
        `code` in cyan, a fenced block's fences dropped, a heading's hashes
        dropped, and every line wrapped under the bullet."""
        lines: list[str] = []
        fenced = False
        for line in text.splitlines():
            if FENCE.match(line):
                fenced = not fenced
            elif fenced:
                lines.extend(self._wrapped([(line, CYAN)], hang=0))
            elif HEADING.match(line):
                lines.extend(self._wrapped([(HEADING.sub("", line), BOLD)], hang=0))
            else:
                item = LIST_ITEM.match(line)
                lines.extend(
                    self._wrapped(self._marked(line), hang=item.end() if item else 0)
                )
        return f"{CYAN}{BULLET}{RESET} " + "\n".join(
            ("  " + line) if line else "" for line in lines
        ).lstrip(" ")

    @staticmethod
    def _marked(line: str) -> list[tuple[str, str]]:
        """One line as runs of text, each with the style its markdown asks for."""
        runs: list[tuple[str, str]] = []
        at = 0
        for match in INLINE_MARKUP.finditer(line):
            runs.append((line[at : match.start()], ""))
            if match.group(1) is not None:
                runs.append((match.group(1), BOLD))
            else:
                runs.append((match.group(2), CYAN))
            at = match.end()
        runs.append((line[at:], ""))
        return runs

    def _wrapped(self, runs: list[tuple[str, str]], *, hang: int) -> list[str]:
        """Styled runs wrapped to the width under the bullet, by the characters
        that show: a line keeps its own indent, and one that wraps continues
        ``hang`` columns in."""
        width = max(self._width - 2, 20)
        chars = [(char, style) for text, style in runs for char in text]
        indent = 0
        while indent < len(chars) and chars[indent][0] == " ":
            indent += 1
        words: list[list[tuple[str, str]]] = [[]]
        for char, style in chars[indent:]:
            if char != " ":
                words[-1].append((char, style))
            elif words[-1]:
                words.append([])
        lines: list[list[list[tuple[str, str]]]] = [[]]
        used = indent
        for word in words:
            if not word:
                continue
            if lines[-1] and used + 1 + len(word) > width:
                lines.append([])
                used = hang
            used += len(word) + (1 if lines[-1] else 0)
            lines[-1].append(word)
        return [
            " " * (indent if index == 0 else hang)
            + " ".join(self._drawn(word) for word in line)
            for index, line in enumerate(lines)
        ]

    @staticmethod
    def _drawn(word: list[tuple[str, str]]) -> str:
        """One word, each run of one style drawn in it."""
        return "".join(
            f"{style}{''.join(char for char, _ in run)}{RESET}"
            if style
            else "".join(char for char, _ in run)
            for style, run in (
                (style, list(run)) for style, run in groupby(word, key=itemgetter(1))
            )
        )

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
    parser.add_argument(
        "--open-links",
        action="store_true",
        help="Open each new approval link in the browser, off screen",
    )
    arguments = parser.parse_args()
    printer = ClaudeStreamPrinter(
        sys.stdout,
        session_file=arguments.session_file,
        link_file=arguments.link_file,
        width=min(shutil.get_terminal_size((100, 30)).columns, 110),
        open_link=open_in_browser if arguments.open_links else None,
    )
    for line in sys.stdin:
        printer.event(line)


if __name__ == "__main__":
    main()
