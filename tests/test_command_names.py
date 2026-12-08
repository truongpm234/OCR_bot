"""Every registered command name must be one Telegram accepts.

Telegram only allows ``[a-z0-9_]`` in a command name, and
``telegram.ext.CommandHandler`` raises ``ValueError`` at construction time when
it sees anything else. That raise happens at **import**, so a single accented
alias takes the whole bot down on startup — which is exactly what happened when
``/mẫu`` was registered alongside ``/top10``:

    ValueError: Command `mẫu` is not a valid bot command

The deploy failed, the process exited with status 1, and nothing in the test
suite caught it because no test ever built the handlers. These tests do.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import bootstrap, constants  # noqa: E402
from bot.handlers import commands  # noqa: E402

#: Telegram's rule, from ``telegram.ext.CommandHandler``.
VALID_COMMAND = re.compile(r"^[a-z0-9_]{1,32}$")


def _registered_command_names():
    """Every command name the bot registers, read from the source.

    Reading the source rather than the live ``Application`` keeps the test
    independent of the network and of the handler-building order.
    """
    source = Path(bootstrap.__file__).read_text(encoding="utf-8")
    names = []

    # CommandHandler("x", ...) and CommandHandler(["a", "b"], ...)
    for match in re.finditer(r"CommandHandler\(\s*(\[[^\]]*\]|\"[^\"]*\")", source):
        literal = match.group(1)
        names.extend(re.findall(r"\"([^\"]*)\"", literal))

    return names


def test_the_source_has_registered_commands():
    """Guard against the regex silently matching nothing."""
    assert len(_registered_command_names()) > 5


@pytest.mark.parametrize("name", sorted(set(_registered_command_names())))
def test_every_command_name_is_valid_for_telegram(name):
    """An accented alias crashes the bot at import, not at runtime."""
    assert VALID_COMMAND.match(name), (
        f"Command {name!r} is not a valid bot command. Telegram allows only "
        f"[a-z0-9_] — an accented alias raises ValueError at import and the "
        f"whole bot fails to start."
    )


def test_the_template_command_is_registered():
    """`/top10` is the documented name; `/mau` is the unaccented alias."""
    names = _registered_command_names()

    assert "top10" in names
    assert "mau" in names


def test_the_accented_alias_is_gone():
    """`/mẫu` cannot be registered; the unaccented spelling replaces it."""
    assert "mẫu" not in _registered_command_names()


def test_the_published_command_menu_is_valid():
    """`set_my_commands` rejects the same characters as the handler."""
    for command, description in constants.BOT_COMMANDS:
        assert VALID_COMMAND.match(command), f"BOT_COMMANDS has invalid {command!r}"
        assert description, f"{command!r} needs a description"


def test_the_handlers_can_actually_be_built():
    """The real failure was at construction time, so build one for real."""
    from telegram.ext import CommandHandler

    for name in _registered_command_names():
        CommandHandler(name, commands.top10_cmd)  # must not raise
