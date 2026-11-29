"""Rich CLI output and questionary interactive prompts with clean non-TTY fallback."""

from __future__ import annotations

import os
import selectors
import sys
import termios
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TextIO

import questionary
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text


class InstallError(Exception):
    """Fatal installer error that exits with status 1."""


class UserAbort(Exception):
    """Clean user-initiated abort that exits with status 0."""


@dataclass(frozen=True)
class Colors:
    red: str = ""
    green: str = ""
    yellow: str = ""
    blue: str = ""
    bold: str = ""
    reset: str = ""

    @classmethod
    def detect(cls, stream: TextIO, env: dict[str, str] | None = None) -> Colors:
        environ = os.environ if env is None else env
        is_tty = hasattr(stream, "isatty") and stream.isatty()
        if is_tty and not environ.get("NO_COLOR") and environ.get("TERM") != "dumb":
            return cls(
                red="\033[0;31m",
                green="\033[0;32m",
                yellow="\033[1;33m",
                blue="\033[0;34m",
                bold="\033[1m",
                reset="\033[0m",
            )
        return cls()


class UI:
    """Rich-formatted CLI output with questionary prompts on real TTYs and plain stream fallback."""

    def __init__(
        self,
        *,
        assume_yes: bool = False,
        out: TextIO | None = None,
        err: TextIO | None = None,
        tty_in: TextIO | None = None,
        tty_out: TextIO | None = None,
        env: dict[str, str] | None = None,
        use_questionary: bool | None = None,
    ) -> None:
        self.assume_yes = assume_yes
        self.out = sys.stdout if out is None else out
        self.err = sys.stderr if err is None else err
        self._tty_in = tty_in
        self._tty_out = tty_out
        self._env = os.environ if env is None else env
        self.colors = Colors.detect(self.out, self._env)
        no_color = bool(self._env.get("NO_COLOR")) or self._env.get("TERM") == "dumb"
        self._out_console = Console(file=self.out, no_color=no_color, highlight=False, soft_wrap=True)
        self._err_console = Console(file=self.err, no_color=no_color, highlight=False, soft_wrap=True)
        self._force_questionary = use_questionary

    @staticmethod
    def _fd_supports_default_selector(fd: int) -> bool:
        """Check whether asyncio's DefaultSelector (kqueue on macOS) accepts fd."""
        sel = selectors.DefaultSelector()
        try:
            sel.register(fd, selectors.EVENT_READ)
            sel.unregister(fd)
            return True
        except (OSError, ValueError):
            return False
        finally:
            sel.close()

    def _can_use_questionary(self) -> bool:
        if self._force_questionary is not None:
            return self._force_questionary
        if self._tty_in is not None or self._tty_out is not None:
            return False
        if self._env.get("TERM") == "dumb":
            return False
        if not (
            hasattr(sys.stdin, "isatty")
            and sys.stdin.isatty()
            and hasattr(sys.stderr, "isatty")
            and sys.stderr.isatty()
        ):
            return False
        try:
            fd = sys.stdin.fileno()
        except (AttributeError, OSError, ValueError):
            return False
        return self._fd_supports_default_selector(fd)

    def info(self, msg: str) -> None:
        self._err_console.print(f"[green]\\[info][/green] {escape(msg)}", markup=True)

    def step(self, msg: str) -> None:
        self._err_console.print(f"[blue]\\[step][/blue] {escape(msg)}", markup=True)

    def warn(self, msg: str) -> None:
        self._err_console.print(f"[yellow]\\[warn][/yellow] {escape(msg)}", markup=True)

    def error(self, msg: str) -> None:
        self._err_console.print(f"[red]\\[error][/red] {escape(msg)}", markup=True)

    def println(self, msg: str = "") -> None:
        """Write raw unstyled line to stdout (preserves machine-readable output like age1...)."""
        self.out.write(f"{msg}\n")
        self.out.flush()

    def print_kv_table(self, title: str, rows: Sequence[tuple[str, str]]) -> None:
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold cyan", no_wrap=True)
        table.add_column()
        for key, value in rows:
            table.add_row(Text(key), Text(value))
        self._out_console.print()
        self._out_console.print(f"[bold]{escape(title)}[/bold]")
        self._out_console.print()
        self._out_console.print(table)
        self._out_console.print()

    def have_tty(self) -> bool:
        if self._tty_in is not None and self._tty_out is not None:
            return True
        if hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
            return True
        if not os.path.exists("/dev/tty"):
            return False
        try:
            fd = os.open("/dev/tty", os.O_RDWR)
            os.close(fd)
            return True
        except OSError:
            return False

    def _open_tty(self) -> tuple[TextIO, TextIO, bool]:
        if self._tty_in is not None and self._tty_out is not None:
            return self._tty_in, self._tty_out, False
        if (
            hasattr(sys.stdin, "isatty")
            and sys.stdin.isatty()
            and hasattr(sys.stderr, "isatty")
            and sys.stderr.isatty()
        ):
            return sys.stdin, sys.stderr, False
        # Open separate read/write handles; text mode "r+" fails on non-seekable TTYs.
        tty_in = open("/dev/tty", "r", encoding="utf-8", errors="replace")
        try:
            tty_out = open("/dev/tty", "w", encoding="utf-8", errors="replace")
        except OSError:
            tty_in.close()
            raise
        return tty_in, tty_out, True

    @staticmethod
    def _close_tty(tty_in: TextIO, tty_out: TextIO, should_close: bool) -> None:
        if not should_close:
            return
        try:
            tty_in.close()
        finally:
            if tty_out is not tty_in:
                tty_out.close()

    def write_tty(self, text: str) -> None:
        tty_in, tty_out, should_close = self._open_tty()
        try:
            tty_out.write(text)
            tty_out.flush()
        finally:
            self._close_tty(tty_in, tty_out, should_close)

    def select(
        self,
        question: str,
        choices: Sequence[tuple[str, str]],
        *,
        default: str | None = None,
        preamble: str = "",
    ) -> str:
        """Interactive single-choice menu (questionary arrow-keys on TTY, numbered fallback otherwise)."""
        if not choices:
            raise InstallError("select called with no choices")
        default_val = default if default is not None else choices[0][0]

        if self._can_use_questionary():
            if preamble:
                self._err_console.print(preamble)
            q_choices = [questionary.Choice(title=label, value=val) for val, label in choices]
            answer = questionary.select(question, choices=q_choices, default=default_val).ask()
            if answer is None:
                raise UserAbort()
            return str(answer)

        if not self.have_tty():
            if self.assume_yes:
                return default_val
            raise InstallError("no terminal available to choose; re-run with --yes")

        default_idx = 1
        lines: list[str] = ["\n"]
        if preamble:
            lines.append(preamble.rstrip("\n") + "\n\n")
        for idx, (val, label) in enumerate(choices, start=1):
            lines.append(f"  {idx}) {label}\n")
            if val == default_val:
                default_idx = idx
        lines.append("\n")
        self.write_tty("".join(lines))

        reply = self.prompt_value(question, str(default_idx))
        if reply.isdigit():
            pos = int(reply)
            if 1 <= pos <= len(choices):
                return choices[pos - 1][0]
        lowered = reply.lower()
        for val, _ in choices:
            if lowered == val.lower():
                return val
        raise InstallError(f"invalid selection: '{reply}'")

    def ask_yes_no(
        self,
        question: str,
        *,
        default: bool = False,
        assume_yes_value: bool = True,
    ) -> bool:
        if self.assume_yes:
            return assume_yes_value
        if self._can_use_questionary():
            answer = questionary.confirm(question, default=default).ask()
            if answer is None:
                raise UserAbort()
            return bool(answer)
        if not self.have_tty():
            return False
        hint = "[Y/n]" if default else "[y/N]"
        tty_in, tty_out, should_close = self._open_tty()
        try:
            tty_out.write(f"{self.colors.bold}{question}{self.colors.reset} {hint} ")
            tty_out.flush()
            line = tty_in.readline()
        finally:
            self._close_tty(tty_in, tty_out, should_close)
        reply = line.strip().lower()
        if not reply:
            return default
        return reply in ("y", "yes")

    def confirm(self, question: str) -> None:
        if self.ask_yes_no(question, default=False, assume_yes_value=True):
            return
        if not self.assume_yes and not self.have_tty():
            raise InstallError("no terminal available to confirm; re-run with --yes")
        raise UserAbort()

    def prompt_value(self, question: str, default: str) -> str:
        if self._can_use_questionary():
            answer = questionary.text(question, default=default).ask()
            if answer is None:
                raise UserAbort()
            reply = answer.strip()
            return reply if reply else default
        if not self.have_tty():
            if self.assume_yes:
                return default
            raise InstallError("no terminal available for prompt; re-run with --yes")
        tty_in, tty_out, should_close = self._open_tty()
        try:
            suffix = f" [{default}] " if default else " "
            tty_out.write(f"{self.colors.bold}{question}{self.colors.reset}{suffix}")
            tty_out.flush()
            line = tty_in.readline()
        finally:
            self._close_tty(tty_in, tty_out, should_close)
        reply = line.strip()
        return reply if reply else default

    def prompt_secret(self, prompt: str) -> str:
        if self._can_use_questionary():
            answer = questionary.password(prompt.rstrip(": ")).ask()
            if answer is None:
                raise UserAbort()
            return str(answer)
        if not self.have_tty():
            raise InstallError("no terminal available for secret input")
        tty_in, tty_out, should_close = self._open_tty()
        try:
            tty_out.write(f"{self.colors.bold}{prompt}{self.colors.reset}")
            tty_out.flush()
            fd: int | None = None
            old_attrs = None
            try:
                fd = tty_in.fileno()
                if os.isatty(fd):
                    old_attrs = termios.tcgetattr(fd)
                    new_attrs = list(old_attrs)
                    new_attrs[3] = new_attrs[3] & ~termios.ECHO
                    termios.tcsetattr(fd, termios.TCSADRAIN, new_attrs)
            except (AttributeError, OSError, termios.error):
                fd = None
                old_attrs = None
            try:
                line = tty_in.readline()
            finally:
                if fd is not None and old_attrs is not None:
                    termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
                tty_out.write("\n")
                tty_out.flush()
        finally:
            self._close_tty(tty_in, tty_out, should_close)
        return line.rstrip("\r\n")
