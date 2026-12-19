# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The downloader of Live's photos (orthostudio.live.downloader): its connections renewed when they
stop answering (Calabria, 2026-10-19)."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import ClassVar

import pytest

from orthostudio.live import downloader as downloader_module
from orthostudio.live.cache import IMAGE, NO_IMAGERY
from orthostudio.live.downloader import BACKUP, FAILED, Downloader


class Answer:
    status_code = 200
    content = b"\xff\xd8 a photo"
    headers: ClassVar[dict] = {}


class DeadSession:
    """Connections open and asked on, never answering: curl's requests on them hung until their
    own timeout, and the next went on the same connection."""

    def __init__(self) -> None:
        self.closed = False

    async def get(self, url, headers=None):
        while not self.closed:
            await asyncio.sleep(0.02)
        raise ConnectionError("the session closed")

    async def close(self) -> None:
        self.closed = True


class Refused(Answer):
    status_code = 403
    content = b""


class LiveSession:
    """Answering every request with ``answer``; while ``up`` is False, refusing every connection
    (the source answers nothing)."""

    up = True
    answer: ClassVar[type] = Answer

    def __init__(self) -> None:
        self.asked = 0

    async def get(self, url, headers=None):
        self.asked += 1
        if not LiveSession.up:
            raise ConnectionError("curl: (7) Failed to connect: Connection refused")
        return LiveSession.answer()

    async def close(self) -> None:
        pass


class Sessions(Downloader):
    """Its sessions taken from a list: a dead one first, then good ones."""

    made: ClassVar[list] = []

    def _new_session(self):
        session = DeadSession() if not Sessions.made else LiveSession()
        Sessions.made.append(session)
        return session


def test_dead_connections_are_renewed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(downloader_module, "DEAD_S", 0.3)
    monkeypatch.setattr(downloader_module, "WATCH_S", 0.05)
    Sessions.made = []
    came: list = []
    done = threading.Event()
    lines: list[str] = []

    def on_piece(key, status, body) -> None:
        came.append((key, status))
        done.set()

    d = Sessions("BI", on_piece, max_in_flight=4, fallback=None, log=lines.append)
    try:
        t0 = time.monotonic()
        d.submit((16, 34000, 23000), 0.0)
        assert done.wait(5), "the piece never came: the dead session was kept"
        assert came == [((16, 34000, 23000), IMAGE)]
        assert time.monotonic() - t0 >= 0.3  # after DEAD_S without an answer
        assert d.renewed == 1 and Sessions.made[0].closed
        assert any("new ones opened" in line for line in lines)
    finally:
        d.close()


def test_a_quiet_time_is_not_a_dead_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing asked for a while (the aircraft over the sea), then a piece: answered on the same
    connections, never taken for dead ones."""
    monkeypatch.setattr(downloader_module, "DEAD_S", 0.3)
    monkeypatch.setattr(downloader_module, "WATCH_S", 0.05)
    Sessions.made = [None]  # good sessions only
    came = threading.Event()
    d = Sessions("BI", lambda key, status, body: came.set(), max_in_flight=4, fallback=None)
    try:
        time.sleep(0.6)  # quiet, longer than DEAD_S
        d.submit((16, 34000, 23000), 0.0)
        assert came.wait(5)
        time.sleep(0.2)
        assert d.renewed == 0
    finally:
        d.close()


# --- a chosen source that answers nothing at all, said; downloads failing now


def _source():
    from orthostudio.live.providers import Provider

    return Provider(code="SRC", name="Source", url_template="http://source/{zoom}/{x}/{y}",
                    max_zl=19)  # fmt: skip


def _answers():
    """on_piece, and ``wait(n)``: the next n answers it got."""
    import queue

    got: queue.Queue = queue.Queue()

    def wait(n: int) -> list:
        return [got.get(timeout=10) for _ in range(n)]

    return (lambda key, status, body: got.put((key, status, body))), wait


def _until(test, timeout: float = 30.0) -> bool:
    end = time.monotonic() + timeout
    while not test() and time.monotonic() < end:
        time.sleep(0.02)
    return test()


def _on_good_sessions(monkeypatch: pytest.MonkeyPatch, **limits: float) -> None:
    for name, value in {"WATCH_S": 0.05, **limits}.items():
        monkeypatch.setattr(downloader_module, name, value)
    Sessions.made = [None]  # good sessions only, answering as LiveSession says


def test_a_source_that_answers_nothing_is_said_until_it_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REFUSED_IN_A_ROW requests in a row refused and no answer for DEAD_S: the chosen source
    answers nothing, said once in the log and to the window, downloads failing, until it answers
    again."""
    _on_good_sessions(monkeypatch, DEAD_S=0.5, REFUSED_IN_A_ROW=4)
    monkeypatch.setattr(LiveSession, "up", False)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = Sessions(
        _source(),
        on_piece,
        max_in_flight=8,
        attempts=1,
        fallback=None,
        backup=None,
        log=lines.append,
    )
    try:
        for x in range(6):
            d.submit((16, x, 7), float(x))
        wait(6)
        assert _until(lambda: d.unanswered() is not None)
        assert d.unanswered() == "Source" and d.failing()
        said = [line for line in lines if "does not answer" in line]
        assert len(said) == 1 and "curl: (7)" in said[0]
        assert "stop Live and choose another source" in said[0]
        monkeypatch.setattr(LiveSession, "up", True)
        d.submit((16, 9, 7), 0.0)
        assert wait(1)[0][1] == IMAGE
        assert _until(lambda: d.unanswered() is None)
        assert "  Source answers again" in lines
    finally:
        d.close()


def test_a_quiet_time_then_a_moment_the_line_stops_is_not_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An answer, a quiet time longer than DEAD_S, then a few requests failing: counted from when
    they began, not from the answer before the quiet time; said only once they fail for DEAD_S.
    DEAD_S 1 s: a failed try waits 0.5 s before its piece counts as failed."""
    _on_good_sessions(monkeypatch, DEAD_S=1.0, REFUSED_IN_A_ROW=4)
    on_piece, wait = _answers()
    d = Sessions(_source(), on_piece, max_in_flight=8, attempts=1, fallback=None, backup=None)
    try:
        d.submit((16, 0, 7), 0.0)
        wait(1)  # an answer
        time.sleep(1.2)  # a quiet time
        monkeypatch.setattr(LiveSession, "up", False)  # the line drops a moment
        t0 = time.monotonic()
        for x in range(1, 5):
            d.submit((16, x, 7), float(x))
        wait(4)
        assert not _until(lambda: d.unanswered() is not None, timeout=0.2)
        x = 5
        while time.monotonic() - t0 < 1.3:  # failing on: said DEAD_S after they began
            d.submit((16, x, 7), float(x))
            wait(1)
            x += 1
        assert _until(lambda: d.unanswered() is not None, timeout=1.0)
    finally:
        d.close()


def test_silent_through_a_quiet_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Silent, a quiet time longer than DEAD_S, then requests failing still: silent all along,
    never « answers again » without an answer."""
    _on_good_sessions(monkeypatch, DEAD_S=1.0, REFUSED_IN_A_ROW=4)
    monkeypatch.setattr(LiveSession, "up", False)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = Sessions(
        _source(),
        on_piece,
        max_in_flight=8,
        attempts=1,
        fallback=None,
        backup=None,
        log=lines.append,
    )
    try:
        x, t0 = 0, time.monotonic()
        while time.monotonic() - t0 < 1.3:
            for i in range(8):
                d.submit((16, x + i, 7), float(x + i))
            wait(8)
            x += 8
        assert _until(lambda: d.unanswered() is not None, timeout=1.0)
        time.sleep(1.5)  # a quiet time, the source still answering nothing
        for i in range(8):
            d.submit((16, 999 + i, 7), 0.0)
        wait(8)
        time.sleep(0.3)
        assert d.unanswered() == "Source" and d.failing()
        assert not [line for line in lines if "answers again" in line]
    finally:
        d.close()


def test_a_refusal_is_the_refusal_s_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """403s in a row: refusing this computer, said as such, never « does not answer »."""
    _on_good_sessions(monkeypatch, DEAD_S=0.2)
    monkeypatch.setattr(LiveSession, "answer", Refused)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = Sessions(
        _source(),
        on_piece,
        max_in_flight=64,
        attempts=1,
        fallback=None,
        backup=None,
        log=lines.append,
    )
    try:
        n = downloader_module.REFUSED_IN_A_ROW + 8
        for x in range(n):
            d.submit((16, x, 7), float(x))
        wait(n)
        time.sleep(0.4)
        assert d.refusing() == ["Source"] and d.unanswered() is None
        assert not [line for line in lines if "does not answer" in line]
    finally:
        d.close()


def test_downloads_failing_now_whatever_came_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """Failing: a piece failed within FAILING_S and none came in it, whatever came before."""
    _on_good_sessions(monkeypatch, FAILING_S=0.3)
    on_piece, wait = _answers()
    d = Sessions(_source(), on_piece, max_in_flight=2, attempts=1, fallback=None, backup=None)
    try:
        assert not d.failing()
        d.submit((16, 1, 7), 0.0)
        wait(1)
        monkeypatch.setattr(LiveSession, "up", False)
        time.sleep(0.35)  # what came is older than FAILING_S
        d.submit((16, 2, 7), 0.0)
        wait(1)
        assert d.downloaded == 1 and d.failing()
        monkeypatch.setattr(LiveSession, "up", True)
        d.submit((16, 3, 7), 0.0)
        wait(1)
        assert not d.failing()
    finally:
        d.close()


def test_not_failing_while_pieces_come() -> None:
    """The chosen source answering nothing while pieces keep coming: downloads are not
    failing."""
    Sessions.made = [None]
    d = Sessions(_source(), lambda *a: None, max_in_flight=2, fallback=None)
    try:
        d._silent_now = True
        assert d.failing()  # nothing came
        d._came_at = time.monotonic()  # a piece just came
        assert not d.failing()
    finally:
        d.close()


# --- Bing as the backup where the chosen source fails (orthostudio.live.providers.backup_for)


class BackupPhoto(Answer):
    content = b"\xff\xd8 a photo of the backup"


class ServerError(Answer):
    status_code = 500
    content = b""


class NoImagery(Answer):
    status_code = 404
    content = b""


Hang = object()  # a server that never answers within a test


class Routed:
    """Each server as the test says: the chosen source's answer (None: no answer at all, the
    connection refused; Hang: none for a long while), and the backup's; every address asked
    kept."""

    source: ClassVar = Answer
    backup: ClassVar = BackupPhoto
    asked: ClassVar[list] = []

    async def get(self, url, headers=None):
        Routed.asked.append(url)
        answer = Routed.backup if url.startswith("http://backup/") else Routed.source
        if answer is Hang:
            await asyncio.sleep(60)
        if answer is None or answer is Hang:
            raise ConnectionError("curl: (7) Failed to connect: Connection refused")
        return answer()

    async def close(self) -> None:
        pass


class RoutedDownloader(Downloader):
    """Its sessions all Routed, each one made counted (a probe's own)."""

    made: ClassVar[list] = []

    def _new_session(self):
        RoutedDownloader.made.append(Routed())
        return RoutedDownloader.made[-1]


def _backup():
    from orthostudio.live.providers import Provider

    return Provider(code="BK", name="Backup", url_template="http://backup/{zoom}/{x}/{y}",
                    max_zl=19)  # fmt: skip


def _routed(monkeypatch: pytest.MonkeyPatch, source, **limits: float) -> None:
    for name, value in {"WATCH_S": 0.05, **limits}.items():
        monkeypatch.setattr(downloader_module, name, value)
    monkeypatch.setattr(Routed, "source", source)
    monkeypatch.setattr(Routed, "backup", BackupPhoto)
    Routed.asked = []
    RoutedDownloader.made = []


def _asked_of_source() -> int:
    return sum(url.startswith("http://source/") for url in Routed.asked)


def test_a_piece_the_source_fails_comes_from_the_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    """The source failing a piece every try: the backup's photo, as BACKUP, counted; no piece
    failed, downloads not failing, the source not taken for down."""
    _routed(monkeypatch, ServerError)
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=2, attempts=1, fallback=None, backup=_backup()
    )
    try:
        d.submit((16, 1, 7), 0.0)
        assert wait(1) == [((16, 1, 7), BACKUP, BackupPhoto.content)]
        assert _asked_of_source() == 1  # its every try first
        assert d.backups == 1 and d.failed == 0 and not d.failing()
        assert d.backing() is None
    finally:
        d.close()


def test_bing_fills_a_source_where_its_map_says_it_has_no_photo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """geoportail.lu with Bing beside it: where its map says it has no photo, Bing's piece, the
    source not asked; along its border, the source's piece with its white filled from Bing's;
    inside its country, its piece as it is, Bing not asked."""
    import io

    import numpy as np
    from PIL import Image

    from orthostudio.live.providers import empty_map, registry

    def jpeg(colour, white=None) -> bytes:
        im = Image.new("RGB", (256, 256), colour)
        if white is not None:
            im.paste((255, 255, 255), white)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=95)
        return out.getvalue()

    class Half(Answer):
        content = jpeg((60, 90, 40), (128, 0, 256, 256))

    class Blue(Answer):
        content = jpeg((20, 40, 200))

    _routed(monkeypatch, Half)
    monkeypatch.setattr(Routed, "backup", Blue)
    x0, y0, cells = empty_map("Lux")
    photo, border, none = (
        (16, x0 + int(c), y0 + int(r)) for r, c in (np.argwhere(cells == v)[0] for v in (0, 1, 2))
    )
    on_piece, wait = _answers()
    d = RoutedDownloader(
        registry()["Lux"], on_piece, max_in_flight=2, attempts=1, fallback=_backup(), backup=None
    )
    try:
        got = {}
        for key in (photo, border, none):
            Routed.asked = []
            d.submit(key, 0.0)
            ((k, status, body),) = wait(1)
            got[k] = status, body, [u.startswith("http://backup/") for u in Routed.asked]
        assert got[photo] == (IMAGE, Half.content, [False])  # Bing not asked
        assert got[none] == (IMAGE, Blue.content, [True])  # the source not asked
        status, body, asked = got[border]
        assert (
            status == IMAGE and asked == [False, True] and body not in (Half.content, Blue.content)
        )
    finally:
        d.close()


def test_a_border_piece_bing_cannot_fill(monkeypatch: pytest.MonkeyPatch) -> None:
    """A border piece of geoportail.lu whose Bing piece fails: the source's, as BACKUP, never kept;
    where Bing has no photo either: the source's, as IMAGE."""
    import io

    import numpy as np
    from PIL import Image

    from orthostudio.live.providers import empty_map, registry

    class Half(Answer):
        out = io.BytesIO()
        im = Image.new("RGB", (256, 256), (60, 90, 40))
        im.paste((255, 255, 255), (128, 0, 256, 256))
        im.save(out, "JPEG", quality=95)
        content = out.getvalue()

    x0, y0, cells = empty_map("Lux")
    r, c = np.argwhere(cells == 1)[0]
    border = (16, x0 + int(c), y0 + int(r))
    for bing, status in ((ServerError, BACKUP), (NoImagery, IMAGE)):
        _routed(monkeypatch, Half)
        monkeypatch.setattr(Routed, "backup", bing)
        on_piece, wait = _answers()
        d = RoutedDownloader(
            registry()["Lux"],
            on_piece,
            max_in_flight=2,
            attempts=1,
            fallback=_backup(),
            backup=None,
        )
        try:
            d.submit(border, 0.0)
            assert wait(1) == [(border, status, Half.content)]
        finally:
            d.close()


def test_no_imagery_is_never_the_backups(monkeypatch: pytest.MonkeyPatch) -> None:
    """No imagery from a source of the whole world: its coarser photos stand in, never another
    source's colours; the backup is not asked."""
    _routed(monkeypatch, NoImagery)
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=2, attempts=1, fallback=None, backup=_backup()
    )
    try:
        d.submit((16, 1, 7), 0.0)
        assert wait(1) == [((16, 1, 7), NO_IMAGERY, None)]
        assert Routed.asked and not [url for url in Routed.asked if "backup" in url]
    finally:
        d.close()


def test_a_backup_without_the_piece_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """The source failing a piece and the backup without it: a failure, never no imagery, which
    Live would keep as the source's own answer."""
    _routed(monkeypatch, ServerError)
    monkeypatch.setattr(Routed, "backup", NoImagery)
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=2, attempts=1, fallback=None, backup=_backup()
    )
    try:
        d.submit((16, 1, 7), 0.0)
        assert wait(1) == [((16, 1, 7), FAILED, None)]
        assert d.failed == 1 and d.backups == 0
    finally:
        d.close()


def test_while_the_source_refuses_this_computer_every_piece_is_the_backups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REFUSED_IN_A_ROW refusals: every piece from the backup at once, said in the log and to the
    window (backing); the source probed every PROBE_S on connections of its own, nothing asked
    meanwhile; letting this computer in again, it is back with nothing asked, its own photos
    again, said."""
    _routed(monkeypatch, Refused, PROBE_S=0.4)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=64, attempts=1, fallback=None, backup=_backup(),
        log=lines.append,
    )  # fmt: skip
    try:
        n = downloader_module.REFUSED_IN_A_ROW + 8
        for x in range(n):
            d.submit((16, x, 7), float(x))
        assert {status for _, status, _ in wait(n)} == {BACKUP}
        assert d.refusing() == ["Source"] and d.backing() == "Backup"
        said = [line for line in lines if "refuses this computer" in line]
        assert len(said) == 1 and "its photos are asked of Backup meanwhile" in said[0]
        before, sessions = _asked_of_source(), len(RoutedDownloader.made)
        for x in range(10):
            d.submit((16, 100 + x, 7), float(x))
        assert {status for _, status, _ in wait(10)} == {BACKUP}
        time.sleep(1.0)  # nothing asked: the probes go on, every PROBE_S
        probes = _asked_of_source() - before
        assert probes >= 1  # never a piece asked of it, but the probes
        # each probe on connections of its own (the source's may be dead): one more if a probe
        # began between the two counts
        assert probes <= len(RoutedDownloader.made) - sessions <= probes + 1
        monkeypatch.setattr(Routed, "source", Answer)  # this computer let in again
        assert _until(lambda: not d.down())  # by a probe, nothing asked
        assert d.refusing() == [] and d.backing() is None
        assert "  Source answers again" in lines
        d.submit((16, 201, 7), 0.0)
        assert wait(1)[0][1] == IMAGE
    finally:
        d.close()


@pytest.mark.parametrize(
    ("down", "reason"), [(None, "curl: (7)"), (ServerError, "HTTP 500")], ids=["silent", "errors"]
)
def test_while_the_source_answers_nothing_every_piece_is_the_backups(
    monkeypatch: pytest.MonkeyPatch, down, reason: str
) -> None:
    """The source answering nothing at all, or nothing but server errors as one down does: once
    said, every piece from the backup at once but a probe every PROBE_S; downloads not failing,
    the source's reason kept; the backup's photos said however long nothing is asked; the source
    answering again, its photos again."""
    _routed(monkeypatch, down, DEAD_S=0.3, REFUSED_IN_A_ROW=4, PROBE_S=0.4, FAILING_S=0.2)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=8, attempts=1, fallback=None, backup=_backup(),
        log=lines.append,
    )  # fmt: skip
    try:
        x, t0 = 0, time.monotonic()
        while d.backing() is None and time.monotonic() - t0 < 5:
            d.submit((16, x, 7), float(x))
            assert wait(1)[0][1] == BACKUP  # each failed piece the backup's already
            x += 1
        assert d.unanswered() == "Source" and d.backing() == "Backup" and not d.failing()
        assert reason in d.last_error  # the source's reason, kept through the backup's photos
        time.sleep(0.3)  # nothing asked for longer than FAILING_S
        assert d.backing() == "Backup" and d.down()
        said = [line for line in lines if "does not answer" in line]
        assert len(said) == 1 and "its photos are asked of Backup meanwhile" in said[0]
        before = _asked_of_source()
        for i in range(10):
            d.submit((16, 100 + i, 7), float(i))
        assert {status for _, status, _ in wait(10)} == {BACKUP}
        assert _asked_of_source() - before <= 2  # the probes only
        monkeypatch.setattr(Routed, "source", Answer)
        assert _until(lambda: not d.down())  # by a probe, nothing asked
        assert d.backing() is None and d.unanswered() is None
        assert "  Source answers again" in lines
        d.submit((16, 200, 7), 0.0)
        assert wait(1)[0][1] == IMAGE
    finally:
        d.close()


def test_with_no_internet_at_all_no_backup_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    """The source and the backup answering nothing: downloads failing, no backup said (backing
    None)."""
    _routed(monkeypatch, None, DEAD_S=0.3, REFUSED_IN_A_ROW=4, FAILING_S=0.3)
    monkeypatch.setattr(Routed, "backup", None)
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=8, attempts=1, fallback=None, backup=_backup()
    )
    try:
        x, t0 = 0, time.monotonic()
        while d.unanswered() is None and time.monotonic() - t0 < 5:
            d.submit((16, x, 7), float(x))
            assert wait(1)[0][1] == FAILED
            x += 1
        assert _until(lambda: d.failing())
        assert d.unanswered() == "Source" and d.backing() is None
    finally:
        d.close()


def test_the_backup_refusing_beside_a_working_source_is_not_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backup refusing this computer while asked only for the pieces a working source fails:
    said in the log as nothing to act on, nothing in the window."""
    _routed(monkeypatch, ServerError)
    monkeypatch.setattr(Routed, "backup", Refused)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=64, attempts=1, fallback=None, backup=_backup(),
        log=lines.append,
    )  # fmt: skip
    try:
        n = downloader_module.REFUSED_IN_A_ROW + 8
        for x in range(n):
            d.submit((16, x, 7), float(x))
        assert {status for _, status, _ in wait(n)} == {FAILED}
        assert d._refusals["Backup"] >= downloader_module.REFUSED_IN_A_ROW
        assert d.refusing() == [] and d.backing() is None
        said = [line for line in lines if "Backup refuses this computer" in line]
        assert len(said) == 1 and "asked only for the pieces Source fails" in said[0]
        assert "choose another source" not in said[0]
    finally:
        d.close()


class Busy(Answer):
    status_code = 503
    content = b""
    headers: ClassVar[dict] = {"retry-after": "30"}


def test_a_source_s_pause_never_holds_the_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    """The source answering 503 with a long Retry-After: its own requests wait, never the
    backup's."""
    _routed(monkeypatch, Busy)
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=2, attempts=1, fallback=None, backup=_backup()
    )
    try:
        t0 = time.monotonic()
        d.submit((16, 1, 7), 0.0)
        assert wait(1)[0][1] == BACKUP
        assert time.monotonic() - t0 < 5  # never the source's 30 s
    finally:
        d.close()


def test_a_piece_beyond_the_source_s_zoom_stays_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """The source down, a piece deeper than its zoom: no imagery as always, nothing asked of
    anyone, and never the piece a probe asks the source for."""
    _routed(monkeypatch, Refused)
    d = RoutedDownloader(
        _source(), lambda *a: None, max_in_flight=2, attempts=1, fallback=None, backup=_backup()
    )
    try:
        d._refusals["Source"] = downloader_module.REFUSED_IN_A_ROW  # down
        assert asyncio.run_coroutine_threadsafe(d._fetch((20, 1, 7)), d._loop).result(5) == (
            NO_IMAGERY, None,
        )  # fmt: skip
        assert d._last_key is None and not Routed.asked
    finally:
        d.close()


@pytest.mark.parametrize("first, then", [("refused", "silent"), ("silent", "refused")])
def test_the_backup_s_answer_counts_only_since_the_source_fell(
    monkeypatch: pytest.MonkeyPatch, first: str, then: str
) -> None:
    """The backup's photo for a piece the working source failed, then the source falling (refusing,
    or answering nothing) before the backup answers again: its earlier answer counts for nothing
    (backing None). The backup answering since, the source falling the other way too keeps it
    (backing kept); back, said once."""
    _routed(monkeypatch, ServerError, REFUSED_IN_A_ROW=4, PROBE_S=0.1)
    lines: list[str] = []
    on_piece, wait = _answers()
    d = RoutedDownloader(
        _source(), on_piece, max_in_flight=64, attempts=1, fallback=None, backup=_backup(),
        log=lines.append,
    )  # fmt: skip

    def fall(how: str) -> None:
        if how == "silent":  # nothing heard for long, as _get counts it
            dead = time.monotonic() - 2 * downloader_module.DEAD_S
            d._unanswered, d._heard = downloader_module.REFUSED_IN_A_ROW, dead
            assert _until(lambda: d.unanswered() == "Source")
        else:  # refusing the pieces asked of it, or its probes once it is down
            monkeypatch.setattr(Routed, "source", Refused)
            for x in range(downloader_module.REFUSED_IN_A_ROW):
                d.submit((16, 100 + x, 7), float(x))
            assert _until(lambda: d.refusing() == ["Source"])

    try:
        d.submit((16, 1, 7), 0.0)
        assert wait(1)[0][1] == BACKUP and d._backup_answers  # the backup answered
        monkeypatch.setattr(Routed, "backup", Hang)  # its answers do not come in time
        fall(first)
        assert d.backing() is None  # the backup's answer from before the fall: nothing
        d._backup_answers = True  # the backup answers meanwhile
        fall(then)
        assert d.backing() == "Backup"
        monkeypatch.setattr(Routed, "source", Answer)  # back, by a probe
        assert _until(lambda: not d.down())
        assert _until(lambda: "  Source answers again" in lines)
        time.sleep(0.2)
        assert lines.count("  Source answers again") == 1
    finally:
        d.close()


def test_bing_backs_up_every_source_but_itself() -> None:
    from orthostudio.live.providers import backup_for, provider

    assert backup_for(provider("BI")) is None
    for code in ("Arc", "NL"):  # a source of the whole world, one of a country
        assert backup_for(provider(code)).code == "BI"


def test_the_window_hears_of_the_backup_from_the_downloads_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The downloads' process (downloader.serve) passes BACKUP pieces on, and with its counters
    the backup's name while the photos come from it, and their count."""
    import multiprocessing

    from orthostudio.live import texture

    _routed(monkeypatch, Refused, PROBE_S=60.0)
    monkeypatch.setattr(downloader_module.Downloader, "_new_session", lambda self: Routed())
    # its own process's signals, which a thread may not set: served here in a thread
    monkeypatch.setattr(texture, "worker_ignores_ctrl_c", lambda lower=True: None)
    asks_in, asks_out = multiprocessing.Pipe(duplex=False)
    back_in, back_out = multiprocessing.Pipe(duplex=False)
    options = {"max_in_flight": 64, "attempts": 1, "fallback": None, "backup": _backup()}
    served = threading.Thread(
        target=downloader_module.serve, args=(_source(), options, asks_in, back_out), daemon=True
    )
    served.start()
    try:
        assert back_in.poll(10) and back_in.recv() == ("ready", None)
        n = downloader_module.REFUSED_IN_A_ROW + 8
        asks_out.send(("asks", [((16, x, 7), float(x)) for x in range(n)]))
        statuses: list[int] = []
        counters: dict = {}
        end = time.monotonic() + 10
        while (len(statuses) < n or not counters.get("backing")) and time.monotonic() < end:
            if back_in.poll(0.1):
                pieces, _lines, counters = back_in.recv()
                statuses += [status for _, status, _ in pieces]
        assert statuses == [BACKUP] * n
        assert counters["backing"] == "Backup" and counters["backups"] == n
        assert counters["down"] is True
    finally:
        asks_out.send(("stop", None))
        served.join(timeout=10)
