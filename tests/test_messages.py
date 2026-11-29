# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The author's messages to the app's users (orthostudio.messages): read from the host when due,
kept, shown newest first to the versions they name until their last day, read once for good."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from orthostudio import messages
from orthostudio.live import frame as frame_module


def message(ident: str = "a", day: str = "2026-11-29", **more) -> dict:
    return {
        "id": ident,
        "date": day,
        "title": {"en": "Title", "fr": "Titre"},
        "text": {"en": "Text", "fr": "Texte"},
        **more,
    }


@pytest.mark.parametrize(
    ("conditions", "version", "shown"),
    [
        (None, "2.6.0", True),
        (["<2.6.2"], "2.6.1", True),
        (["<2.6.2"], "2.6.2", False),
        (["2.6.1"], "2.6.1", True),  # a bare version: that one alone
        (["==2.6.1"], "2.6.10", False),
        ([">=2.6.0", "<=2.6.3"], "2.6.3", True),
        ([">=2.6.0", "<=2.6.3"], "2.7.0", False),
        (["<2.6"], "2.5.9", True),  # 2.6 read as 2.6.0
        (["<2.6.0"], "2.6.0rc2", True),  # a pre-release just before its final
        ([">2.5.0"], "2.6.0rc2", True),
        (["<2.6.0"], "not a version", False),
        (["< two"], "2.6.0", False),  # a condition that does not read: never shown
        ("<2.6.0", "2.5.0", True),  # one condition alone, as a list of one
        ("<2.6.0", "2.6.0", False),
    ],
)
def test_a_message_goes_to_the_versions_it_names(conditions, version, shown) -> None:
    assert messages.holds(conditions, version) is shown


def test_what_is_shown_newest_first_until_its_last_day() -> None:
    doc = {
        "messages": [
            message("old", "2026-11-01"),
            message("new", "2026-11-28", until="2026-11-30"),
            message("gone", "2026-11-20", until="2026-11-27"),
            message("later", "2026-11-28", versions=[">=9.0.0"]),
            message("http", link="http://example.com"),  # https only
            message("bad-day", "29/11/2026"),
            {"id": "no-text", "date": "2026-11-29", "title": {"en": "T"}},
            "not a message",
            message("fr", "2026-11-29", text={"en": "Only English"}),
        ]
    }
    got = messages.shown(doc, "2.6.0", today=date(2026, 11, 30))
    assert [m["id"] for m in got] == ["fr", "new", "old"]
    assert got[0]["text"] == {"en": "Only English", "fr": "Only English"}  # French falls back


def test_the_host_is_read_when_due_and_its_messages_kept(tmp_path: Path) -> None:
    path = tmp_path / messages.CACHE_NAME
    asked = []

    def get() -> object:
        asked.append(1)
        return {"messages": [message("a")]}

    assert messages.refresh(path, get, now=1_000_000.0) is True
    assert messages.refresh(path, get, now=1_000_000.0 + 60) is False  # not due yet
    assert len(asked) == 1
    later = 1_000_000.0 + messages.CHECK_EVERY_S
    assert messages.refresh(path, get, now=later) is False  # read again, the same
    assert len(asked) == 2
    assert messages.refresh(path, None) is False  # no host in this build: nothing read

    def offline() -> object:
        raise OSError("no network")

    much_later = later + messages.CHECK_EVERY_S
    assert messages.refresh(path, offline, now=much_later) is False
    assert [m["id"] for m in messages.load(path)["messages"]] == ["a"]  # kept from before
    # tried again an hour after a failed read, not at once
    assert messages.refresh(path, get, now=much_later + 60) is False
    assert len(asked) == 2
    messages.refresh(path, get, now=much_later + messages.RETRY_S)
    assert len(asked) == 3


def test_an_answer_without_its_list_keeps_what_was_kept(tmp_path: Path) -> None:
    path = tmp_path / messages.CACHE_NAME
    messages.refresh(path, lambda: {"messages": [message("a")]}, now=1_000_000.0)
    later = 1_000_000.0 + messages.CHECK_EVERY_S
    assert messages.refresh(path, lambda: {"oops": 1}, now=later) is False
    assert [m["id"] for m in messages.load(path)["messages"]] == ["a"]


def test_the_newest_shown_are_kept_whatever_the_file_s_order() -> None:
    """The messages that do not show are left out before the newest MAX_MESSAGES are kept: a
    file with its newest messages last, or many gone, still shows its newest."""
    old = [message(f"old-{i}", "2026-10-01") for i in range(messages.MAX_MESSAGES)]
    gone = [message(f"gone-{i}", until="2026-11-01") for i in range(messages.MAX_MESSAGES)]
    doc = {"messages": [*old, *gone, message("newest", "2026-11-29")]}
    got = messages.shown(doc, "2.6.0", today=date(2026, 11, 30))
    assert len(got) == messages.MAX_MESSAGES
    assert got[0]["id"] == "newest" and not any(m["id"].startswith("gone") for m in got)


def test_a_clock_set_back_reads_the_host_at_once(tmp_path: Path) -> None:
    """A read or a try kept at a time still to come (the computer's clock set back since) waits
    for nothing: the host is read at once, and from then on as usual."""
    path = tmp_path / messages.CACHE_NAME
    asked = []

    def get() -> object:
        asked.append(1)
        return {"messages": [message("a")]}

    messages.refresh(path, get, now=2_000_000.0)
    assert messages.refresh(path, get, now=1_000_000.0) is False  # read, the same
    assert len(asked) == 2
    assert messages.refresh(path, get, now=1_000_060.0) is False  # not due again
    assert len(asked) == 2

    def offline() -> object:
        raise OSError("no network")

    messages.refresh(path, offline, now=3_000_000.0)  # a failed try, also to come
    messages.refresh(path, get, now=1_000_000.0 + messages.CHECK_EVERY_S)
    assert len(asked) == 3


def test_a_host_without_the_file_has_no_messages(monkeypatch, tmp_path: Path) -> None:
    """The host answering 404 (no messages.json written yet): no messages, read as any answer,
    the next read after CHECK_EVERY_S, not RETRY_S."""
    import httpx

    from orthostudio.live import meshstore, osxpregions

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404 if request.url.path.endswith(messages.HOST_FILE) else 500)

    monkeypatch.setattr(osxpregions, "shipped_host", lambda: ("https://host.example", "t"))
    monkeypatch.setattr(
        meshstore, "client", lambda token="": httpx.Client(transport=httpx.MockTransport(answer))
    )
    get = messages.host_get()
    assert get is not None and get() == {"messages": []}
    path = tmp_path / messages.CACHE_NAME
    assert messages.refresh(path, get, now=1_000_000.0) is True  # none kept before: changed
    kept = messages.load(path)
    assert kept["messages"] == [] and kept["fetched"] == 1_000_000.0
    assert messages.refresh(path, get, now=1_000_000.0 + messages.RETRY_S) is False
    assert messages.load(path)["fetched"] == 1_000_000.0  # not read again an hour later
    messages.refresh(path, get, now=1_000_000.0 + messages.CHECK_EVERY_S)
    assert messages.load(path)["fetched"] == 1_000_000.0 + messages.CHECK_EVERY_S


def test_the_page_opened_reads_them_for_good(tmp_path: Path) -> None:
    path = tmp_path / messages.CACHE_NAME
    messages.refresh(path, lambda: {"messages": [message("a"), message("b", "2026-11-30")]})
    state = messages.page(path)
    assert state["unread"] == 2
    assert [(m["id"], m["read"]) for m in state["messages"]] == [("b", False), ("a", False)]
    after = messages.mark_read(path, ["b", "unknown", 3])
    assert after["unread"] == 1
    assert messages.load(path)["read"] == ["b"]  # what the host never sent is not kept
    # the host's next file keeps what was read
    messages.refresh(
        path,
        lambda: {"messages": [message("a"), message("b", "2026-11-30"), message("c")]},
        now=10**10,
    )
    assert messages.page(path)["unread"] == 2


def test_the_frame_s_bell_asks_the_kept_file(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / messages.CACHE_NAME
    monkeypatch.setattr(frame_module, "messages_path", lambda: path)
    messages.refresh(path, lambda: {"messages": [message("a")]})
    tools = frame_module.FrameTools(frame_module.Frame(Path("serve.log"), first="build"))
    assert tools.messages()["unread"] == 1
    assert tools.messages_read(["a"])["unread"] == 0


def test_the_bell_and_its_page_in_the_frame() -> None:
    page = (frame_module.FRAME_DIR / "frame.html").read_text(encoding="utf-8")
    assert 'id="frame-bell"' in page and 'id="frame-bell-count" hidden' in page
    assert '<dialog id="messages"' in page
    script = (frame_module.FRAME_DIR / "frame.js").read_text(encoding="utf-8")
    assert "textContent = m.text[lang] || m.text.en" in script  # plain text, never HTML
    assert "innerHTML" not in script
    assert 'a.target = "_blank"' in script  # opened in the system's browser
