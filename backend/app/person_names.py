"""Checks for the names people give themselves (account display names).

A display name is shown across the app, including in places that build labels from text,
so it is limited to ordinary name characters: no angle brackets and no control characters.
"""

from __future__ import annotations

import re

_NOT_ALLOWED = re.compile(r"[<>\x00-\x1f\x7f]")

NAME_CHARACTERS_MESSAGE = "Names can't contain < or > or control characters."


def has_disallowed_characters(value: str) -> bool:
    """True when ``value`` holds a character that a person's name may not use."""
    return bool(_NOT_ALLOWED.search(value))
