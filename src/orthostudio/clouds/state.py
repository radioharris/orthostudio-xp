# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Every rule of the cloud mode, in one place: from two facts, the tile's
list (``cloudlist``) and what its folder shows (``tile.read_tile``), the state of the tile and of
each of its clouds; and from those states alone, everything the page shows and every action the
engine takes. The page decides nothing: it shows a :class:`View`. The routes check an action
against it and Apply is given what it asks (:attr:`View.asked`), which the view planned with
:func:`laying.plan_folder`, the very function Apply runs.

A cloud is, the first that holds, and one way only:

- its **source**: the one chosen by the user while it may be chosen there, else the best clear
  one (:func:`source_of`); never kept apart;
- its **images**: the newest got of that source when they can be laid on the tile, else those the
  tile shows of that source (images judged another way are none, ``sources.JUDGED``);
- what **Apply lays** for it: ticked, its images, else what the tile shows of it (it keeps its
  ground while new images are awaited); unticked, nothing; which of them can be laid is the
  folder's plan's to say (:func:`laying.plan_folder`), given them in that order;
- its **row**: a task of it, read only, held, another source, ready, back, waiting, found
  (:data:`ROWS`), from what the tile holds of it and what Apply lays;
- its **actions** (:func:`_actions`), of what the tile allows (:data:`TILE_STATES`).

The count, Apply's and Restore's words and what is useful come from the clouds' states and what
the folder shows alone.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from orthostudio.clouds.cloudlist import CloudList
from orthostudio.clouds.laying import FolderPlan, plan_folder
from orthostudio.clouds.picture import fine_level, map_level
from orthostudio.clouds.sources import (
    ASK_AGAIN,
    COARSEST,
    JUDGED,
    PROPOSABLE,
    code_of,
    level_of,
    read_at,
    tops_under,
)
from orthostudio.clouds.tile import TileClouds, held_by_id, same_laid, unready
from orthostudio.errors import OsxpError
from orthostudio.model import TileRef

__all__ = [
    "DRAFT",
    "LIST_EDITS",
    "STOP",
    "TASKS",
    "TILE_STATES",
    "WRITES",
    "CloudState",
    "View",
    "as_shown",
    "best_of",
    "levels_of",
    "library_cell",
    "possible",
    "proposable",
    "reading",
    "source_of",
    "tile_state",
    "tried",
    "unread_cell",
    "view",
]

# -- the tile ----------------------------------------------------------------------------------

DRAFT = frozenset({"tick", "untick", "choose"})
"""A cloud's tick and its source: what the next Apply does, changed even while one runs. The
names of every action are the same for the tile, its clouds, the routes, its tasks and the
page."""
LIST_EDITS = DRAFT | {"remove", "discard", "level"}
"""The list's own changes: they wait for the next Apply. Removing an outline and Discard are
read of what the tile shows, which an Apply under way changes: never beside one; nor a cloud's
level, whose sources are judged there on the tile's picture (``clouds_api.try_level``)."""
TASKS = frozenset({"find", "outline", "check"})
"""What reads the tile's folder (its picture, its textures)."""
WRITES = frozenset({"apply", "restore", "forget"})
"""What writes the tile's textures: Stop does not end them, they end what they began. Forget is
Restore, then the tile's list, pictures and parts erased (``cloudlist.erase``)."""
STOP = "stop"
"""Stop of every task of the tile Stop ends (Stop all)."""


@dataclass(frozen=True, slots=True)
class TileState:
    """What a tile's state allows, and whether something is under way (the page reads it
    again)."""

    allows: frozenset[str]
    busy: bool


TILE_STATES: Mapping[str, TileState] = {
    "data_away": TileState(frozenset(), False),
    "disk_away": TileState(frozenset(), False),
    "in_build": TileState(frozenset(), True),
    "queued": TileState(frozenset(), True),
    "filing": TileState(frozenset(), True),
    "deleting": TileState(frozenset(), True),
    "night": TileState(frozenset(), True),
    "not_built": TileState(frozenset(), False),
    "not_whole": TileState(frozenset(), False),
    "no_photo": TileState(frozenset(), False),
    "no_tool": TileState(LIST_EDITS | TASKS | WRITES | {STOP}, False),
    "ready": TileState(LIST_EDITS | TASKS | WRITES | {STOP}, False),
}
"""Every state of a tile, the first that holds in this order (:func:`tile_state`): the data
folder's disk away; the tile's disk away; something else holding its folder, the cloud mode none
of it: being built, waiting in the queue, being filed, being deleted, its night textures changing
by the Library's Night (no task of it starts, ``tasks.Tasks.start``; a build, a filing and a
deletion wait for those under way to end, ``Tasks.end``, and the night refuses a tile whose clouds
are at work); not built (no folder
of ours); not whole (a build cut short, files taken from it); no photo (no texture: the sea
alone, opening its mode was an internal error, a review, 2026-11-07); the tool that finds the
clouds not on this computer yet, which draws the tile too: all is allowed as ready, but the tile
is not drawn, and a search asks for the tool first (``CLOUD_DETECTOR_ASK``; an installed app,
which has no OpenCV until then, could not open the mode at all, a campaign, 2026-11-07); ready
(``tile.unready``). Its folder is read in the last five only, and kept in the last two."""


def tile_state(
    *,
    data_away: bool,
    disk_away: bool,
    taken: str | None,
    read: Callable[[], TileClouds | None],
    tool: bool = True,
) -> tuple[str, TileClouds | None]:
    """The tile's state (:data:`TILE_STATES`) and, ready or without the tool, what its folder
    shows; ``taken``: the state something else holds its folder in (``in_build``, ``queued``,
    ``filing``, ``deleting``, ``night``), else ``None``; ``read``: what its folder shows
    (``tile.read_tile``), read only when the states before do not hold; ``tool``: whether the
    tool that finds the clouds and draws the tile is on this computer (``opencv_ready``)."""
    if data_away:
        return "data_away", None
    if disk_away:
        return "disk_away", None
    if taken is not None:
        return taken, None
    shown = read()
    why = unready(shown)
    if why is not None:
        return why, None
    return ("ready" if tool else "no_tool"), shown


def possible(state: str, tasks: Collection[str] = ()) -> frozenset[str]:
    """What the tile allows in ``state`` while the tasks of the kinds ``tasks`` run: no Apply or
    Restore beside a task, nothing but the draft (:data:`DRAFT`) beside Apply or Restore."""
    can = TILE_STATES[state].allows
    if WRITES & set(tasks):
        return can & DRAFT
    return can - WRITES if tasks else can


# -- a cloud's source --------------------------------------------------------------------------


def got_of(c: Mapping[str, Any], code: str) -> Mapping[str, Any] | None:
    """The images got of the source ``code`` for the cloud ``c`` (its check), judged as they are
    now (``sources.JUDGED``): images judged another way are as if never got."""
    got = (c.get("checks") or {}).get(code)
    return got if got and got.get("judged") == JUDGED else None


def reading(c: Mapping[str, Any], code: str) -> Mapping[str, Any]:
    """What the source ``code`` has under the cloud ``c``, the newest said, its answer and its fit
    together, one for its line whatever the cloud's level (a line said cloudy in Auto and clear
    at ZL16, a review, 2026-11-14): its images got, else a level's try (``tries``, newer than the
    search: a new search lets them go), else the search's or the outline's try; empty when never
    asked. What a piece said (``sources.ASK_AGAIN``: no answer, refused, a page) is not what the
    source has: the try's stands, and the cloud's line says it, offering to ask again. A source
    is so left out by what it has there alone, never by a passing answer."""
    tried_there = (c.get("tries") or {}).get(code)
    layers = (got_of(c, code), tried_there, (c.get("screening") or {}).get(code))
    said = [x for x in layers if x and x.get("answer")]
    # what a piece said leaves the one before, at each layer (EOX refused under load in a level's
    # try showed refused in Auto over the search's clear, two reviews, 2026-11-14)
    return next((x for x in said if x["answer"] not in ASK_AGAIN), said[-1] if said else {})


def proposable(c: Mapping[str, Any], code: str, held: Mapping[str, Any] | None = None) -> bool:
    """Whether ``code`` may be the source of ``c`` (``sources.PROPOSABLE``): always the one whose
    images the tile shows of it (``held``)."""
    if held is not None and held["source"] == code:
        return True
    answer = reading(c, code).get("answer")
    return answer is None or answer in PROPOSABLE


def _ranked(c: Mapping[str, Any], codes: Iterable[str], tops: Mapping[str, int]) -> list[str]:
    """``codes`` in the order the sources under ``c`` are offered: the clear first, then the
    cloudy, then the others; each by how much blurrier it is read than asked (the cloud's level,
    else its source's sharpest for the tile, ``tops``: in Auto a source's own sharpest photo
    before a coarser one, a blurred photo only where no sharp one is clear; at a level, each
    source as sharp as it can be there), then by its fit, then by its name. The one order: the
    best is its first clear one (:func:`best_of`)."""
    order = {"clear": 0, "cloudy": 1}
    asked = c.get("level")

    def key(k: str) -> tuple[int, int, int, str]:
        said = reading(c, k)
        top, at = tops.get(level_of(k)[0]), read_at(k, tops)
        want = top if asked is None or top is None else min(asked, top)
        blur = 0 if want is None or at is None else max(0, want - at)
        return order.get(said.get("answer"), 2), blur, -int(said.get("fit") or 0), k

    return sorted(codes, key=key)


def tried(c: Mapping[str, Any], tops: Mapping[str, int]) -> list[str]:
    """The codes its level offers of those tried under ``c``: in Auto (none) what the search
    found and what was taken (its images got), a level's other tries left out (EOX, Bing and
    Esri Clarity at ZL12 all came into Auto once ZL12 was tried, a user, 2026-11-14); at a level,
    each source's there, of the search, its tries and its images got (``sources.code_of``)."""
    zl = c.get("level")
    said = [*(c.get("screening") or {}), *(c.get("checks") or {})]
    if zl is None:
        return list(dict.fromkeys(said))
    codes = dict.fromkeys([*said, *(c.get("tries") or {})])
    return [k for k in codes if k == code_of(level_of(k)[0], zl, tops)]


def best_of(c: Mapping[str, Any], tops: Mapping[str, int]) -> str | None:
    """Of the sources clear under ``c`` at its level (:func:`tried`), the first
    (:func:`_ranked`)."""
    clear = [k for k in _ranked(c, tried(c, tops), tops) if reading(c, k).get("answer") == "clear"]
    return clear[0] if clear else None


def source_of(
    c: Mapping[str, Any], held: Mapping[str, Any] | None, tops: Mapping[str, int]
) -> str | None:
    """The source of ``c``: the one the user chose while it may be chosen there, else the best
    at its level, else the one whose images the tile shows of it (``held``)."""
    chosen = c.get("chosen")
    if chosen and proposable(c, chosen, held):
        return chosen
    return best_of(c, tops) or (held["source"] if held is not None else None)


# -- a cloud -----------------------------------------------------------------------------------

ROWS = ("check", "outline", "frozen", "held", "another", "ready", "back", "waiting", "found")
"""A cloud's row, what Apply does with it (:func:`_row`): a task of it (getting its images, trying
an outline's sources), whatever the tile's state; the list read only; held (the tile shows it as
Apply lays it);
another (held, Apply lays other images); ready (not held, Apply lays it); back (held, Apply lays
nothing: as photographed); waiting (ticked, nothing new laid: it keeps what the tile shows of it);
found (unticked). Why it waits is said on any row it has one (``why``)."""


@dataclass(frozen=True, slots=True)
class CloudState:
    """One cloud as the mode shows it and Apply takes it."""

    cloud: Mapping[str, Any]
    source: str | None
    held: Mapping[str, Any] | None
    """What the tile shows of it."""
    lays: Mapping[str, Any] | None
    """What Apply lays for it."""
    row: str
    why: str | None
    """Why it waits (``waiting``): the key of its line."""
    actions: frozenset[str]
    task: Mapping[str, Any] | None = None
    tops: Mapping[str, int] = field(default_factory=dict)
    """The sharpest level each source is read at under it (``sources.tops_under``): the levels
    it may take, the level each line of its menu is read at."""

    @property
    def unasked(self) -> bool:
        """Whether its source was never asked for its images (``no_images``): a check that turned
        it to this source, the one asked answering worse there, asks them in turn; each source so
        once."""
        return self.why == "no_images"

    @property
    def toggle(self) -> str | None:
        """What a click on its outline does."""
        return next((a for a in ("tick", "untick") if a in self.actions), None)

    def page(self, previews: Mapping[str, Any] | None = None, alone: bool = True) -> dict[str, Any]:
        """Its row as the page shows it, with its preview in ``previews`` when After needs one;
        on the map, a found cloud's number (``numbered``); and while a task of it is under way
        and it is the one cloud at work (``alone``), a spinner beside its name that stops it, from
        its task's start to its end whatever its phase (``working``: two spinners one after the
        other, the first one going while the task began, a user, 2026-11-07), and once its task
        runs a label where its number is, its name and where its task is (``label``: "Cloud 5:
        downloading the images"). Several at work (Tick all), Stop all says it alone, by their
        number: their labels and spinners came and went all over the map and the list (a user,
        2026-11-07)."""
        c = self.cloud
        task = self.task
        working = alone and task is not None
        label = working and task.get("phase") != "waiting"
        return {
            "id": c["id"],
            "kind": c["kind"],
            "number": c["number"],
            "rings": c["rings"],
            "ha": c.get("ha", 0.0),
            "tick": bool(c["tick"]),
            "source": self.source,
            "state": self.row,
            "line": _line(self),
            "actions": sorted(self.actions),
            "toggle": self.toggle,
            "tip": f"clouds.tip_{self.toggle}" if self.toggle else None,
            "task": {k: v for k, v in task.items() if k != "was"} if task else None,
            "working": working,
            "label": label,
            "numbered": c["kind"] == "found",
            "preview": (previews or {}).get(c["id"]),
            "menu": _menu(c, self.source, self.held, self.tops),
            "levels": list(levels_of(self.tops)),
            "level": _asked(task) if _asked(task) is not None else _level(c, self.tops),
        }


def _options(
    c: Mapping[str, Any], held: Mapping[str, Any] | None, tops: Mapping[str, int]
) -> tuple[str | None, list[Mapping[str, Any]], str | None]:
    """The cloud's source, the images Apply may lay for it, the wanted first, and why it waits
    before the folder is planned: unticked, none; ticked, the newest images got of its source and
    those the tile shows of that source, then, while it waits for them, those the tile shows of
    it (its ground kept)."""
    source = source_of(c, held, tops)
    if not c["tick"]:
        return source, [], None
    if source is None:  # no source: nothing the tile shows of it either (``source_of``)
        return source, [], "no_source"
    got = got_of(c, source) or {}
    shows = held if held is not None and held["source"] == source else None
    mine = [e for e in (got.get("entry"), shows) if e is not None]
    ground = [held] if held is not None and shows is None else []
    return source, mine + ground, None if mine else got.get("answer") or "no_images"


def _why(
    options: Sequence[Mapping[str, Any]],
    lays: Mapping[str, Any] | None,
    source: str | None,
    wait: str | None,
    plan: FolderPlan | None,
) -> str | None:
    """Why the cloud waits: nothing of it can be laid, or its source has no images of it yet
    (``wait``), or the images of its source cannot be laid, the tile keeping its ground; each as
    the folder's plan says (``photo_<why>``)."""
    if plan is None:
        return wait
    if options and lays is None:
        return f"photo_{plan.dropped[options[0]['id']]}"
    if wait is not None:
        return wait
    if lays is not None and lays["source"] != source:
        return f"photo_{plan.dropped[lays['id']]}"
    return None


def _row(c: Mapping[str, Any], held: Any, lays: Any, why: str | None) -> str:
    """What Apply does with the cloud: from what the tile shows of it and what Apply lays."""
    if held is None:
        return "ready" if lays is not None else "waiting" if c["tick"] else "found"
    if lays is None:
        return "back"
    if same_laid(lays, held):
        return "waiting" if why is not None else "held"
    return "another"


_ASKS = frozenset({"no_images"}) | ASK_AGAIN
"""The waits asking the source may end: none got yet, an answer asking again may change; and
every photo that changed since (``photo_*``)."""


def _asks(why: str | None) -> bool:
    return why is not None and (why in _ASKS or why.startswith("photo_"))


def _actions(
    c: Mapping[str, Any], source: str | None, held: Any, why: str | None
) -> frozenset[str]:
    """What the cloud allows, before what the tile allows."""
    out = {"choose", "level", "untick" if c["tick"] else "tick"}
    if not c["tick"] and source is None:
        out.discard("tick")
    if _asks(why):
        out.add("check")
    if c["kind"] == "drawn" and held is None:
        out.add("remove")
    return frozenset(out)


def _line(s: CloudState) -> dict[str, Any] | None:
    """The words of the cloud's line, a key and its parameters, with its tone."""
    src = {"source": s.source}
    if s.row == "frozen" or (s.row == "found" and s.source is not None):
        return None
    if s.row == "found":
        return {"key": "clouds.row.no_source", "params": {}, "tone": "plain"}
    if s.row in ("check", "outline"):  # where its task is, the tile's tasks' own words
        phase = (s.task or {}).get("phase", "waiting")
        return {"key": f"clouds.phase.{phase}", "params": {}, "tone": "plain"}
    if s.why is not None:  # what it waits for, whatever Apply does meanwhile
        return {"key": f"clouds.row.waiting.{s.why}", "params": src, "tone": "warn"}
    if s.row in ("ready", "held"):  # its tick and its menu say it (a user, 2026-11-07)
        return None
    held = s.held["source"] if s.held is not None else None
    return {"key": f"clouds.row.{s.row}", "params": {**src, "held": held}, "tone": "plain"}


def levels_of(tops: Mapping[str, int]) -> tuple[int, ...]:
    """The levels a cloud's sources may all be read at (its level list, besides Auto): from the
    finest under it (``tops``, ``sources.tops_under``) down to ``sources.COARSEST``; none for a
    cloud no finer than that."""
    finest = max(tops.values(), default=0)
    return tuple(range(finest, COARSEST - 1, -1)) if finest > COARSEST else ()


def _asked(task: Mapping[str, Any] | None) -> int | None:
    """The level a try of the cloud is for, while it runs (its task's ``was``): its list showed
    the old one for the seconds the try took, and the list holds the new one at its end alone
    (``cloudlist.set_level``; two reviews, 2026-11-14)."""
    return ((task or {}).get("was") or {}).get("level")


def _level(c: Mapping[str, Any], tops: Mapping[str, int]) -> int | None:
    """The cloud's level as its list shows it: none in Auto; one finer than the cloud now has (a
    tile built again coarser) is its finest, as its sources are read (``sources.code_of``)."""
    zl = c.get("level")
    finest = levels_of(tops)
    return None if zl is None else min(zl, finest[0]) if finest else zl


def _menu(
    c: Mapping[str, Any], source: str | None, held: Any, tops: Mapping[str, int]
) -> list[dict[str, Any]]:
    """The cloud's menu of sources, beside its level (a user, 2026-11-14): the lines its level
    offers (:func:`tried`: in Auto the search's and those taken, at a level each source's there),
    and its own; each with what it has there, its fit, the level the tile reads it at
    (``sources.read_at``) and whether it may be chosen. A source's lines together from its
    sharpest, the sources in the order of their best line (:func:`_ranked`), so the best source
    first."""
    codes = list(dict.fromkeys([*tried(c, tops), *([source] if source else [])]))
    first: dict[str, int] = {}  # each source by its best line
    for i, code in enumerate(_ranked(c, codes, tops)):
        first.setdefault(level_of(code)[0], i)

    def place(code: str) -> tuple[int, int, str]:
        return first[level_of(code)[0]], -(read_at(code, tops) or 0), code

    items = []
    for code in sorted(codes, key=place):
        said = reading(c, code)
        items.append(
            {
                "source": code,
                "base": level_of(code)[0],
                "level": read_at(code, tops),
                "answer": said.get("answer"),
                "fit": int(said.get("fit") or 0),
                "proposable": proposable(c, code, held),
            }
        )
    return items


# -- the view ----------------------------------------------------------------------------------

COUNTS = (
    "replace",
    "another",
    "back",
    "waiting",
    "held",
    "textures",
    "remade",
    "changes",
    "working",
)


@dataclass(frozen=True, slots=True)
class View:
    """The tile as the mode shows it: its state, its clouds' states, what Apply lays."""

    tile: str
    state: str
    clouds: list[CloudState]
    allowed: frozenset[str]
    counts: Mapping[str, int]
    searching: bool
    busy: bool
    """Something under way: a build of the tile, or any task of it (the page reads it again)."""
    search: Mapping[str, Any] | None = None
    tasks: list[Mapping[str, Any]] = field(default_factory=list)
    """The tile's own tasks, each with what it allows (``actions``): a cloud's is in its row."""
    remade: frozenset[str] = frozenset()
    """The textures Apply makes again: every other one stays as X-Plane shows it."""
    bare: frozenset[str] = frozenset()
    """Of those, the ones After draws as the build made them (``FolderPlan.bare``): After shows
    every other one as X-Plane does."""
    asked: list[list[Mapping[str, Any]]] = field(default_factory=list)
    """What Apply is given, each cloud's images in the order they are wanted: the very plan the
    view made (``plan_folder``)."""
    previews: list[tuple[Mapping[str, Any], list[str]]] = field(default_factory=list)
    """The clouds After shows by a preview, each in the textures of it Apply makes again but those
    already showing it, the same images, over the clouds they keep (not :attr:`bare`): in every
    other texture, After shows what X-Plane does (:func:`as_shown`). A cloud whose images are
    being got is shown and counted as it was when that began (its task's ``was``): Apply waits
    for the task, and a source changed showed the photo with its cloud again for the seconds the
    new images took, a tick "waiting for its images" (a user, 2026-11-06 and 07)."""
    fine: bool = False
    """Whether a fine search may be asked: the tile's textures are finer than the map's level,
    which the quick search reads (``picture.fine_level``)."""

    def rows(self, previews: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """Every cloud's row as the page shows it (:meth:`CloudState.page`), a cloud's work shown
        by its own when it is the one at work."""
        alone = self.counts["working"] == 1
        return [s.page(previews, alone) for s in self.clouds]

    def cloud(self, cid: str) -> CloudState:
        for s in self.clouds:
            if s.cloud["id"] == cid:
                return s
        raise OsxpError("CLOUD_UNKNOWN", context={"tile": self.tile, "cloud": cid})

    def allows(
        self,
        action: str,
        cid: str | None = None,
        source: str | None = None,
        level: int | None = None,
    ) -> bool:
        """Whether ``action`` may be done now, of the tile or of the cloud ``cid`` (one gone
        allows nothing); ``choose`` of ``source``, one its menu offers; ``level`` of ``level``,
        Auto (``None``) or one of the tile's (:func:`levels_of`)."""
        if cid is None:
            return action in self.allowed
        s = next((x for x in self.clouds if x.cloud["id"] == cid), None)
        if s is None or action not in s.actions:
            return False
        if action == "level":
            return level is None or level in levels_of(s.tops)
        menu = _menu(s.cloud, s.source, s.held, s.tops)
        offered = {i["source"] for i in menu if i["proposable"]}
        return action != "choose" or source in offered

    @property
    def line(self) -> dict[str, Any] | None:
        """The tile's line: its state's, else that a search found none or none was made."""
        if self.state != "ready":
            return {"key": f"clouds.tile.{self.state}", "params": {}}
        if self.clouds or self.searching:
            return None
        return {"key": "clouds.none_found" if self.search else "clouds.not_looked", "params": {}}

    def views(self, picture: bool, drawing: Collection[str] = ()) -> dict[str, Any]:
        """The words of After and Before; none without a picture; those of the views whose
        picture is being drawn (``drawing``) say so."""
        if not picture and not drawing:
            return {"after": None, "before": None}
        after = "clouds.after_pending" if self.remade else "clouds.after"
        said = {"after": after, "before": "clouds.before"}
        return {k: "clouds.drawing" if k in drawing else w for k, w in said.items()}

    @property
    def to_apply(self) -> int:
        """What Apply changes, said in a number: the clouds it changes, else the textures it
        makes again (one showing clouds no file says, ``TileClouds.known``)."""
        return self.counts["changes"] or self.counts["remade"]

    def texts(self) -> dict[str, Any]:
        """The count line, Apply's button, the questions of Apply and Restore, and Restore's
        button while the tile shows replaced clouds; a texture to make again showing clouds no
        file says (``TileClouds.known``) counted as a change when no cloud's is."""
        c = self.counts
        n = self.to_apply
        line = [
            _k(f"clouds.pending.{k}", n=c[k]) for k in ("replace", "another", "back", "waiting")
        ]
        if not c["changes"]:
            line.append(_k("clouds.pending.remade", n=c["remade"]))
        count = [w for w in line if w["params"]["n"] > 0] or [_k("clouds.pending_none")]
        one = "_one" if n == 1 else ""
        told = [w for w in count if w["key"] != "clouds.pending.waiting"]
        waits = [_k("clouds.apply_waiting", n=c["waiting"])] if c["waiting"] else []
        return {
            "count": count,
            "apply": _k(f"clouds.apply{one}", n=n),
            # how many clouds work, a task Stop ends of each: Stop all is never a mystery (a user
            # saw it with nothing he had started, 2026-11-07)
            "stop_all": _k("clouds.stop_all", n=c["working"]),
            "restore": _k("clouds.restore") if c["textures"] else None,
            "forget": _k("clouds.forget"),
            "apply_question": {
                "title": _k(f"clouds.apply_title{one}", tile=self.tile, n=n),
                "lines": [*told, *waits, _k("clouds.apply_text")],
                "go": _k("clouds.apply_go"),
            },
            "restore_question": {
                "title": _k("clouds.restore_title", tile=self.tile),
                "lines": [_k("clouds.restore_text", n=c["held"])],
                "go": _k("clouds.restore_go"),
            },
            "forget_question": {
                "title": _k("clouds.forget_title", tile=self.tile),
                "lines": [_k("clouds.forget_text")],
                "go": _k("clouds.forget_go"),
            },
        }

    def library(self, failed: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The Library's Clouds cell, ``failed`` how its last search failed."""
        return library_cell(
            self.counts["held"],
            self.to_apply,
            self.allows("forget"),
            found=sum(1 for s in self.clouds if s.row == "found"),
            find=self.left_by("find") is None,
            apply=self.left_by("apply") is None,
            searched=self.search is not None,
            failed=failed,
        )

    def taken_by(self, action: str) -> list[str]:
        """The clouds an action asked of every cloud takes, each whose state allows it: Tick all,
        Untick all, and Find and apply's ticks."""
        return [s.cloud["id"] for s in self.clouds if self.allows(action, s.cloud["id"])]

    def left_by(self, action: str) -> str | None:
        """Why the Library's Find (``find``) or Find and apply (``apply``) leaves the tile, ``None``
        when it takes it: the one rule of both, for its cell and its request. Find takes a tile
        never searched (one searched is left as it is, a user's choice, 2026-11-14), Find and
        apply that and a searched one with a cloud a tick takes (a clear source judged under it)
        or something Apply lays (his choice, 2026-11-15); each while nothing of the tile is at
        work, nothing else holding its folder. Else: its state, ``busy``, then ``searched`` (Find)
        or ``nothing`` to lay (Find and apply)."""
        if not TILE_STATES[self.state].allows:
            return self.state
        if self.busy:
            return "busy"
        if self.search is None and self.allows("find"):
            return None
        if action == "apply" and (self.allows("tick") or self.allows("apply")):
            return None
        return "nothing" if action == "apply" else "searched"


def library_cell(
    replaced: int = 0,
    to_apply: int = 0,
    forget: bool = False,
    *,
    found: int = 0,
    find: bool = False,
    apply: bool = False,
    searched: bool = False,
    failed: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The Library's Clouds cell of a tile: the clouds it shows replaced, what Apply changes (the
    page says them in its own words, every one of them written out for the words' check), whether
    its clouds may be forgotten (``forget``: its row offers it, the cloud mode asks), the clouds
    a search found that wait for a look (``found``: unticked), whether the Library's Find and
    Find and apply take it (``find``, ``apply``: :meth:`View.left_by`), whether a search was made
    (``searched``: one that found nothing says so) and how its last search failed (``failed``, the
    error, until its next task)."""
    return {
        "replaced": replaced,
        "to_apply": to_apply,
        "forget": forget,
        "found": found,
        "find": find,
        "apply": apply,
        "searched": searched,
        "failed": failed,
    }


def unread_cell(free: bool, failed: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The Clouds cell of a tile with no list and no clouds laid, its folder not read (no other
    tile's textures are read for the column): never searched, so Find and Find and apply take it
    while it is ``free`` (nothing holding its folder, nothing of it at work), its state judged
    as they start (:meth:`View.left_by`)."""
    return library_cell(find=free, apply=free, failed=failed)


def _k(key: str, **params: Any) -> dict[str, Any]:
    return {"key": key, "params": params}


def _stops(task: Mapping[str, Any]) -> frozenset[str]:
    """What a task allows: Stop, when Stop ends it (``Task.stoppable``)."""
    return frozenset({"stop"}) if task["stoppable"] else frozenset()


def as_shown(shown: TileClouds, bare: frozenset[str] | None) -> dict[str, str]:
    """Of the textures showing clouds, those a picture draws as X-Plane shows them, with the
    clouds each shows: every one but those After draws as built (``bare``, ``View.bare``); none
    for Before (``None``), every texture then drawn as the build made it."""
    if bare is None:
        return {}
    return {n: s.clouds for n, s in shown.stamps.items() if n not in bare}


def view(
    cl: CloudList,
    shown: TileClouds | None,
    tile: TileRef,
    state: str,
    tasks: Sequence[Mapping[str, Any]] = (),
    under_way: bool = False,
    tops: Mapping[str, int] | None = None,
) -> View:
    """The tile ``tile`` in ``state``, its list ``cl`` and what its folder shows (``shown``,
    ``None`` when not read), its tasks (``Task.view``s) and whether anything of it is under way
    (``Tasks.busy``: a task, or what follows one): its view, decided here alone. ``tops``: the
    sharpest level each source is read at for the tile (``sources.tops``; none when its folder is
    not read), each cloud's its own under it (``sources.tops_under``)."""
    heights = dict(tops or {})
    under = tops_under(shown.textures, heights) if shown is not None else lambda _r: heights
    kinds = {t["kind"] for t in tasks}
    can = possible(state, kinds)
    of_cloud = {t["cloud"]: t for t in tasks if t.get("cloud")}
    holds = held_by_id(shown)
    wanted = []
    for c in cl.clouds:
        mine = under(c["rings"])
        source, options, wait = _options(c, holds.get(c["id"]), mine)
        wanted.append((c, source, holds.get(c["id"]), options, wait, mine))
    asked = [_as_it_was(w[3], of_cloud.get(w[0]["id"])) for w in wanted]
    plan = plan_folder(tile, shown, asked) if shown is not None else None
    kept = {e["id"]: e for e in (plan.laid if plan is not None else ())}
    clouds: list[CloudState] = []
    facts: list[str | None] = []
    actions: frozenset[str]
    remade = plan.remade if plan is not None else frozenset()
    bare = plan.bare if plan is not None else frozenset()
    again = {i for i, e in kept.items() if same_laid(holds.get(i), e)}  # shown, laid the same
    previews = [
        (e, sorted((bare if i in again else remade) & set(e["parts"]))) for i, e in kept.items()
    ]
    for c, source, held, options, wait, mine in wanted:
        lays = kept.get(c["id"])
        task = of_cloud.get(c["id"])
        was = task.get("was") if task is not None else None
        if was is not None:  # its images being got: planned and counted as it was, waiting them
            why, fact = wait, was["row"]
        else:
            why = _why(options, lays, source, wait, plan)
            fact = _row(c, held, lays, why) if plan is not None else None  # what Apply does
        if task is not None:
            row, actions = task["kind"], _stops(task)
        elif fact is None:  # the folder not read: the list read only
            row, actions = "frozen", frozenset()
        else:
            row, actions = fact, _actions(c, source, held, why) & can
        clouds.append(CloudState(c, source, held, lays, row, why, actions, task, mine))
        facts.append(fact)
    counts = _counts(facts, shown, remade, tasks)
    searching = "find" in kinds
    fine = shown is not None and fine_level(map_level(tile, shown.textures), shown.textures)
    idle = {
        "apply": not remade,
        "restore": counts["textures"] == 0,
        "forget": counts["textures"] == 0 and not cl.clouds and not cl.laid,
        "discard": counts["changes"] == 0 and counts["waiting"] == 0,
        "find": searching,
        "choose": True,  # a cloud's alone
        "level": True,
        "remove": True,
        # of every cloud: those each allows (Tick all, Untick all, their images)
        "tick": not any("tick" in s.actions for s in clouds),
        "untick": not any("untick" in s.actions for s in clouds),
        "check": not any("check" in s.actions for s in clouds),
        # every task Stop ends, while clouds' run (after Tick all, one by one was two hundred
        # clicks); one at work, its row's stops it: Stop all beside it was a second spinner (a
        # user, 2026-11-07)
        STOP: counts["working"] < 2,
    }
    allowed = frozenset(a for a in can if not idle.get(a, False))
    return View(
        tile.name,
        state,
        clouds,
        allowed,
        counts,
        searching,
        TILE_STATES[state].busy or bool(tasks) or under_way,
        cl.search,
        [{**t, "actions": sorted(_stops(t))} for t in tasks if not t.get("cloud")],
        remade,
        bare,
        asked,
        [(e, names) for e, names in previews if names],
        bool(fine),
    )


def _as_it_was(
    options: list[Mapping[str, Any]], task: Mapping[str, Any] | None
) -> list[Mapping[str, Any]]:
    """What the folder's plan may lay of a cloud (``options``); while its images are being got,
    what it laid when that began, or nothing (its task's ``was``), so that what After shows of it,
    the count and the words over the map say the same: a source changed showed the photo with its
    cloud for the seconds the new images took (a user, 2026-11-06), then the words said After was
    what X-Plane shows while it showed the cloud replaced (a review, 2026-11-07). Apply waits for
    the task (:func:`possible`)."""
    was = task.get("was") if task is not None else None
    if was is None:
        return options
    return [was["lays"]] if was["lays"] is not None else []


_COUNTED = {"ready": "replace", "another": "another", "back": "back", "waiting": "waiting"}
"""The rows the count counts, each under its name (``clouds.pending.<name>``)."""


def _counts(
    facts: Sequence[str | None],
    shown: TileClouds | None,
    remade: frozenset[str],
    tasks: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    """What Apply changes, the clouds' rows counted (``facts``: what Apply does with each, a task
    of it or not, :func:`_row`); what the folder shows, the clouds and the textures, and the
    textures Apply makes again, from the folder's plan; and the clouds whose task Stop ends
    (``working``)."""
    out = dict.fromkeys(COUNTS, 0)
    out["working"] = sum(1 for t in tasks if t.get("cloud") and _stops(t))
    for fact in facts:
        if fact in _COUNTED:
            out[_COUNTED[fact]] += 1
    out["held"] = len(shown.held) if shown is not None else 0
    out["textures"] = len(shown.stamps) if shown is not None else 0
    out["remade"] = len(remade)
    out["changes"] = out["replace"] + out["another"] + out["back"]
    return out
