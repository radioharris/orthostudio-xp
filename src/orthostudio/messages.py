# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The author's messages to the app's users: the frame's bell (``live/ui/frame``), its red dot
counting those not read yet, and their page, newest first (the user's design, 2026-11-28).

The author writes :data:`HOST_FILE` beside Live's mesh on its host, which serves it as it serves
the mesh, to Live's token (``live.osxpregions.shipped_host``); a host without it yet has no
messages. The app reads it at most every :data:`CHECK_EVERY_S`, or :data:`RETRY_S` after a failed
read, and keeps it in :data:`CACHE_NAME` in the OrthoStudio XP home with the messages already read,
so that a start with no network still shows them and a message once read stays read. Nothing of the
user is sent: a read of one file.

The host's file, every field but ``link``, ``until`` and ``versions`` required::

    {"messages": [{"id": "2026-11-29-esri", "date": "2026-11-29",
                   "title": {"en": "...", "fr": "..."}, "text": {"en": "...", "fr": "..."},
                   "link": "https://...", "until": "2026-12-31", "versions": ["<2.6.2"]}]}

Plain text only, shown as such; a link only to an https address, opened in the system's browser.
``until``: shown through that day. ``versions``: every condition must hold for this build's
version (``<``, ``<=``, ``>``, ``>=``, ``==`` or a bare version for ``==``; a pre-release counts
just before its final, as ``update`` reads it), one condition alone read as a list of one. A
message that does not read is left out alone.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from orthostudio import __version__
from orthostudio.fsutil import atomic_write_text
from orthostudio.update import running_order, version_tuple

HOST_FILE = "messages.json"
CACHE_NAME = "messages.json"
CHECK_EVERY_S = 6 * 3600
"""Each app asks at most four times a day: a word on the host's state reaches the users the same
day, for a few hundred reads a day of a small file."""
RETRY_S = 3600.0  # after a failed read: no network, the host out of reach
MAX_MESSAGES = 50
MAX_TEXT = 2000
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONDITION = re.compile(r"^(<=|>=|<|>|==)?\s*(\d+(?:\.\d+){0,3})$")


def _day(text: object) -> date | None:
    if not isinstance(text, str) or not _DAY.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _words(value: object) -> dict[str, str] | None:
    """A title or text: its English, its French where given (else the English)."""
    if not isinstance(value, dict):
        return None
    en = value.get("en")
    if not isinstance(en, str) or not en.strip() or len(en) > MAX_TEXT:
        return None
    fr = value.get("fr")
    fr = fr if isinstance(fr, str) and fr.strip() and len(fr) <= MAX_TEXT else en
    return {"en": en.strip(), "fr": fr.strip()}


def holds(conditions: object, version: str = __version__) -> bool:
    """Whether ``version`` meets every condition of a message's ``versions`` (one written alone,
    as a list of one); False for a condition that does not read, or a version that does not."""
    if conditions is None:
        return True
    if isinstance(conditions, str):
        conditions = [conditions]
    current = running_order(version)
    if not isinstance(conditions, list) or current is None:
        return False
    for condition in conditions:
        match = _CONDITION.match(condition.strip()) if isinstance(condition, str) else None
        target = version_tuple(match.group(2)) if match else None
        if target is None:
            return False
        width = max(len(current[0]), len(target))
        have = (current[0] + (0,) * (width - len(current[0])), current[1])
        want = (target + (0,) * (width - len(target)), True)
        op = match.group(1) or "=="
        if not {
            "<": have < want,
            "<=": have <= want,
            ">": have > want,
            ">=": have >= want,
            "==": have == want,
        }[op]:
            return False
    return True


def readable(raw: object) -> dict[str, Any] | None:
    """One message of the host's file as the page shows it, or None when it does not read."""
    if not isinstance(raw, dict):
        return None
    ident, day = raw.get("id"), _day(raw.get("date"))
    title, text = _words(raw.get("title")), _words(raw.get("text"))
    if not isinstance(ident, str) or not 0 < len(ident) <= 64 or day is None:
        return None
    if title is None or text is None:
        return None
    link = raw.get("link")
    if link is not None and not (
        isinstance(link, str) and link.startswith("https://") and len(link) <= 500
    ):
        return None
    until = raw.get("until")
    if until is not None and _day(until) is None:
        return None
    return {
        "id": ident,
        "date": day.isoformat(),
        "title": title,
        "text": text,
        "link": link,
        "until": until,
        "versions": raw.get("versions"),
    }


def shown(doc: dict[str, Any], version: str = __version__, today: date | None = None) -> list:
    """The messages this build shows from the kept file, newest first: those that read, not past
    their ``until``, for this version, the newest :data:`MAX_MESSAGES` of them."""
    today = today or date.today()
    out = []
    for raw in doc.get("messages") or []:
        message = readable(raw)
        if message is None:
            continue
        until = _day(message["until"]) if message["until"] else None
        if until is not None and until < today:
            continue
        if not holds(message["versions"], version):
            continue
        out.append(message)
    out.sort(key=lambda m: (m["date"], m["id"]), reverse=True)
    return out[:MAX_MESSAGES]


def load(path: Path) -> dict[str, Any]:
    """The kept file: the host's messages, when they were read and tried, those read here."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _save(path: Path, doc: dict[str, Any]) -> None:
    with contextlib.suppress(OSError):
        atomic_write_text(path, json.dumps(doc, ensure_ascii=False))


_lock = threading.Lock()


def refresh(path: Path, get: Callable[[], object] | None, now: float | None = None) -> bool:
    """Read the host's file again when the kept one is older than :data:`CHECK_EVERY_S` (or
    :data:`RETRY_S` after a failed read), or read at a time still to come (the clock set back):
    ``get`` returns the host's answer, parsed, or raises. Whether the kept messages changed.
    ``get`` None: no host in this build, nothing read."""
    if get is None:
        return False
    now = time.time() if now is None else now
    with _lock:
        doc = load(path)
    fetched, tried = float(doc.get("fetched") or 0.0), float(doc.get("tried") or 0.0)
    if 0 <= now - fetched < CHECK_EVERY_S or 0 <= now - tried < RETRY_S:
        return False
    try:
        answer = get()
        messages = answer.get("messages") if isinstance(answer, dict) else None
        if not isinstance(messages, list):
            raise ValueError("no list of messages")
    except Exception:
        with _lock:
            doc = load(path)
            doc["tried"] = now
            _save(path, doc)
        return False
    with _lock:
        doc = load(path)
        changed = doc.get("messages") != messages
        doc.update(messages=messages, fetched=now, tried=now)
        _save(path, doc)
    return changed


def page(path: Path, version: str = __version__) -> dict[str, Any]:
    """What the frame's bell and page show: the messages, newest first, each said read or not,
    and how many are not."""
    with _lock:
        doc = load(path)
    read = set(doc.get("read") or [])
    messages = [
        {k: m[k] for k in ("id", "date", "title", "text", "link")} | {"read": m["id"] in read}
        for m in shown(doc, version)
    ]
    return {"messages": messages, "unread": sum(not m["read"] for m in messages)}


def mark_read(path: Path, ids: object) -> dict[str, Any]:
    """The page opened: ``ids``, the messages it showed, read for good. The bell's state after."""
    if isinstance(ids, list):
        with _lock:
            doc = load(path)
            read = [i for i in doc.get("read") or [] if isinstance(i, str)]
            known = {m.get("id") for m in doc.get("messages") or [] if isinstance(m, dict)}
            read += [i for i in ids if isinstance(i, str) and i in known and i not in read]
            doc["read"] = read[-500:]
            _save(path, doc)
    return page(path)


def host_get() -> Callable[[], object] | None:
    """How this build reads the host's file: Live's host and token, as the mesh is read; a host
    without the file yet (404) gives no messages. None when the build carries no host."""
    from orthostudio.live.osxpregions import shipped_host

    url, token = shipped_host()
    if not url:
        return None

    def get() -> object:
        from orthostudio.live import meshstore

        with meshstore.client(token) as client:
            answer = client.get(f"{url}/{HOST_FILE}")
            if answer.status_code == 404:
                return {"messages": []}
            answer.raise_for_status()
            return answer.json()

    return get
