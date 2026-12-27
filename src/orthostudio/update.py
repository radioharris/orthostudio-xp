# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Whether a newer OrthoStudio XP has been published: GitHub is asked when the app opens, then
once an hour while it stays open.

Nothing is downloaded or installed here. The page says that a version exists and links to its
release page, where the notes and the installers are; where the app can replace itself, the page's
*Install and relaunch* installs it (:mod:`orthostudio.self_update`). Until
now a user who did not read the forum stayed on the version he had, with bugs fixed since, and
nothing told him: a settings save that changed the source of a build under him, fixed in 0.1.9,
is one of them.

The answer is kept in :data:`CACHE_NAME` in the OrthoStudio XP home, so that Build's page and
Live's share it. Offline, refused or rate-limited, the answer is simply "nothing newer": the page
shows no banner rather than an error, since not knowing about a release is no fault of the user's.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from orthostudio.fsutil import atomic_write_text
from orthostudio.net import USER_AGENT

__all__ = [
    "CACHE_NAME",
    "CHECK_EVERY_S",
    "LATEST_PAGE",
    "ask",
    "check",
    "is_newer",
    "later",
    "latest_release",
    "release_page",
    "running_order",
    "say_later",
    "version_tuple",
]

REPOSITORY = "radioharris/orthostudio-xp"

LATEST_PAGE = f"https://github.com/{REPOSITORY}/releases/latest"
"""Leads to the page of the newest release that is neither a draft nor a pre-release. GitHub's API
says the same, but limits how often an address asks."""

CHECK_EVERY_S = 3600
"""How long an answer is kept while the app stays open."""

OPENED = time.time()
"""When this program started. An older answer is out of date."""

TIMEOUT_S = 6.0

CACHE_NAME = "update.json"


def version_tuple(text: object) -> tuple[int, ...] | None:
    """``"v0.1.9"`` or ``"0.1.9"`` as ``(0, 1, 9)``; None for anything else.

    Anything else includes a pre-release suffix: such a tag is never offered as an update.
    """
    if not isinstance(text, str):
        return None
    parts = text.strip().removeprefix("v").split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


_PRE_RELEASE = re.compile(r"(\d+(?:\.\d+)*)[-.]?(?:a|b|rc)\.?\d+")
"""A running version with a pre-release suffix, ``0.1.17rc1`` (the tag ``v0.1.17-rc.1``)."""


def _running(text: object) -> tuple[tuple[int, ...], bool] | None:
    """The version this build calls itself, and whether it is a pre-release.

    A build of a pre-release comes just before its final. Read the way a published version is
    read, it was no version at all, and such a build was never told of anything again, its own
    final included (2026-09-25).
    """
    plain = version_tuple(text)
    if plain is not None:
        return plain, False
    match = (
        _PRE_RELEASE.fullmatch(text.strip().removeprefix("v")) if isinstance(text, str) else None
    )
    numbers = version_tuple(match.group(1)) if match else None
    return None if numbers is None else (numbers, True)


def running_order(text: object) -> tuple[tuple[int, ...], bool] | None:
    """The version this build calls itself in the order of versions: its numbers, then False for
    a pre-release, which comes just before its final (True); None when it does not read."""
    running = _running(text)
    return None if running is None else (running[0], not running[1])


def is_newer(latest: object, current: object) -> bool:
    """Whether ``latest`` is a later version than ``current``; False when either is unreadable.

    ``latest`` must be a plain version, since a pre-release is never offered; ``current`` may be
    one, and then its final is newer than it.
    """
    a, running = version_tuple(latest), _running(current)
    if a is None or running is None:
        return False
    b, pre_release = running
    return a > b or (pre_release and a == b)


def release_page(version: str) -> str:
    """The release page of ``version``, built here rather than taken from GitHub's answer: the
    page only ever links to this repository's own releases, whatever an answer says."""
    return f"https://github.com/{REPOSITORY}/releases/tag/v{version}"


def latest_release(timeout: float = TIMEOUT_S) -> str | None:
    """The version of the latest published release, ``"0.1.10"``; None without an answer."""
    request = urllib.request.Request(LATEST_PAGE, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            page = answer.geturl()
    except (urllib.error.URLError, OSError, ValueError):
        return None
    numbers = version_tuple(page.rpartition("/releases/tag/")[2])
    return None if numbers is None else ".".join(str(n) for n in numbers)


def _read(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write(path: Path, fields: dict[str, Any]) -> None:
    """``fields`` written over what the file holds now, read again just before, so that what the
    other page wrote meanwhile is kept; the file is replaced whole, never left half written."""
    # a home that cannot be written asks again next time, which harms nobody
    with contextlib.suppress(OSError):
        atomic_write_text(path, json.dumps({**_read(path), **fields}))


def ask(
    path: Path,
    *,
    now: float | None = None,
    fetch: Callable[[], str | None] = latest_release,
) -> str | None:
    """Ask GitHub now for the latest version and keep it. Return None without an answer.

    A question without an answer is kept too, so that a machine offline does not ask each time.
    """
    answer = fetch()
    fields: dict[str, Any] = {"checked_at": time.time() if now is None else now}
    if answer is not None:
        fields["latest"] = answer
    _write(path, fields)
    return answer


def _due(path: Path, now: float) -> bool:
    """Whether the last question is older than this program or than :data:`CHECK_EVERY_S`."""
    asked = _read(path).get("checked_at")
    return not isinstance(asked, (int, float)) or not (
        max(OPENED, now - CHECK_EVERY_S) <= asked <= now
    )


def check(
    current: str,
    *,
    path: Path,
    may_ask: bool = True,
    now: float | None = None,
    fetch: Callable[[], str | None] = latest_release,
) -> dict[str, Any]:
    """What the page needs to say whether a newer version exists.

    ``{"current", "latest", "url", "available"}``. GitHub is asked only when due and with
    ``may_ask``. Otherwise the last answer is used.
    """
    now = time.time() if now is None else now
    latest = ask(path, now=now, fetch=fetch) if may_ask and _due(path, now) else None
    if latest is None:
        kept = _read(path).get("latest")
        latest = kept if version_tuple(kept) else None
    available = is_newer(latest, current)
    return {
        "current": current,
        "latest": latest,
        "url": release_page(latest) if available and latest else None,
        "available": available,
    }


def later(path: Path) -> str | None:
    """The version the pilot said *Not now* to, on either page: its banner stays hidden until a
    newer one is out."""
    said = _read(path).get("later")
    return said if version_tuple(said) else None


def say_later(path: Path, version: str) -> None:
    """*Not now* to ``version``, kept beside what GitHub said, for every page of the app."""
    if version_tuple(version):
        _write(path, {"later": version})
