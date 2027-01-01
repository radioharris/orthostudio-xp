<div align="center">

# OrthoStudio XP

### Just fly. We'll handle the scenery.

Real photos under your aircraft, anywhere in X-Plane 12.<br>
Stream them as you fly, or build tiles to keep.

**[Download for Mac, Windows and Linux](https://github.com/radioharris/orthostudio-xp/releases/latest)**

<img src="docs/images/live/matterhorn.jpg" alt="A small aircraft flying towards the Matterhorn above Zermatt with Live's photos, the north and east faces in the morning sun, the glaciers and the valley below" width="100%">

</div>

## One app, two ways to fly

<table>
<tr>
<th width="50%"><b>Live</b>, stream and fly</th>
<th width="50%"><b>Build</b>, tiles to keep</th>
</tr>
<tr>
<td width="50%"><img src="docs/images/live/flight.png" alt="Live's window in flight after leaving Nice: the map with the aircraft on its route and the textures built around it, coloured by how sharp they are; beside it the state, the flight and the textures" width="100%"></td>
<td width="50%"><img src="docs/images/plan.png" alt="The Plan page: the map of the Alps with the tiles already in X-Plane outlined in green, four tiles chosen in blue around Milan with two sharper zones drawn over them, and beside it the steps of a build" width="100%"></td>
</tr>
<tr>
<td width="50%">Real photos ready ahead of your aircraft wherever you fly, with nothing to build first. X-Plane never waits in flight. It needs the internet for the photos; the ground is X-Plane's own, nothing to install first.</td>
<td width="50%">Your scenery, your quality, yours to keep. Choose the regions you fly over and build them once, at the best quality: nothing to download in flight, your tiles stay on your disk. It takes computing time and disk space.</td>
</tr>
<tr>
<td width="50%"><a href="docs/live.md">The guide to flying with Live</a></td>
<td width="50%"><a href="docs/build.md">The guide to building tiles</a></td>
</tr>
<tr>
<th width="50%">Live over the Mer de Glace</th>
<th width="50%">Live by night over Paris</th>
</tr>
<tr>
<td width="50%"><img src="docs/images/live/mer-de-glace.jpg" alt="A small aircraft over the Mer de Glace near Chamonix at the end of the day, the glacier winding between the Aiguilles, all the ground in aerial photos streamed by Live" width="100%"></td>
<td width="50%"><img src="docs/images/live/paris-eiffel-tower-night.jpg" alt="Paris at night with Live's night lights: the Eiffel Tower lit beside the Seine, the streets and bridges in orange and white light as far as the horizon" width="100%"></td>
</tr>
<tr>
<th colspan="2">Live by night over Los Angeles</th>
</tr>
<tr>
<td colspan="2"><img src="docs/images/live/los-angeles-night.jpg" alt="Los Angeles at night with Live's night lights, seen from above the sea: the coast, the streets and the freeways in orange and white light as far as the horizon" width="100%"></td>
</tr>
</table>

**Keep your favourite regions. Stream the rest.** Build your tiles where you want them, your
airport or your region, and Live takes care of the rest; X-Plane shows your tiles first.

## Built for pilots

✅ No virtual drive to set up: no FUSE, no WinFsp.<br>
✅ Live and tiles to keep, in one app.<br>
✅ Fly on X-Plane's own ground with nothing to install, or on Live's own mesh of the world.<br>
✅ Have a better mesh for a few places, like AutoOrtho's Alps HD? Put it in front, and Live lays its photos on it.<br>
✅ Patches made for Ortho4XP work in your tiles as they are.<br>
✅ One click picks the tiles along your SimBrief flight.<br>
✅ The photos in the colours of your flight's season, and towns lit at night.<br>
✅ Free and open source, on Mac, Windows and Linux.<br>
✅ New versions install in one click.

## Getting started

1. Download the installer of your system and install OrthoStudio XP.
2. Start Live, then X-Plane, and fly.

The details, system by system:

Requirements: X-Plane 12, and macOS 15 or later (Apple Silicon or Intel), Windows 10 or 11
(64-bit) or a 64-bit Linux. Download the installer of your system from the releases of this repository; each has
Python inside.

- **macOS**: open `OrthoStudio-XP-<version>-macos-arm64.dmg` on Apple Silicon, or
  `OrthoStudio-XP-<version>-macos-x86_64.dmg` on an Intel Mac, and drag *OrthoStudio XP* to
  Applications. The app is not signed yet, so macOS refuses to open it the first time: open
  *System Settings*, *Privacy & Security*, click *Open Anyway* next to OrthoStudio XP and confirm.
  If macOS says instead that the app is damaged, run this once in the Terminal:
  `xattr -dr com.apple.quarantine "/Applications/OrthoStudio XP.app"`.
- **Windows**: run `OrthoStudio-XP-<version>-windows-x64-setup.exe`. Not signed yet either: in the
  *Windows protected your PC* window, click *More info*, then *Run anyway*. It installs for your
  user alone, without administrator rights, and adds OrthoStudio XP to the Start menu. Its window
  is drawn by Microsoft's WebView2 Runtime: the installer offers it when the PC lacks it, and offers
  to update it when the PC's is too old (older than version 101), which Windows lets through
  only with an administrator's permission. Turned down, OrthoStudio XP opens in your browser.
- **Linux**: extract `OrthoStudio-XP-<version>-linux-x86_64.tar.gz` where you want to keep it, then
  run `./install.sh` in the extracted folder for an entry in the applications menu, or start
  `./orthostudio-xp` directly.

Opening OrthoStudio XP shows its page in a window of its own, which works like any window on your
system; opening it again brings that window back. It keeps a browser's habits: Cmd+F or Ctrl+F
finds text on the page, Cmd+R or Ctrl+R loads the page again, and Cmd or Ctrl with `+`, `-` and `0`
zooms the whole page, which it remembers. When a newer version is out, a line at the top of the
page says so, in Build and in Live alike. On macOS, Windows and Linux, *Install and relaunch*
downloads it and installs it: OrthoStudio XP quits, then opens again in its new version, your tiles
and settings kept; it asks first while a build or Live runs.
Where the app cannot replace itself (the Windows zip, a folder it cannot write), the line links to
its release page instead.
The version number beside the app's name is a button: click it to check for updates yourself.
Nothing is downloaded or installed unless you ask. The app checks when it opens, then every hour,
and Settings can turn that off.

On macOS and Windows, the bell in the window's top bar holds the author's messages to OrthoStudio
XP's users, newest first; a red dot counts those you have not read yet. The app only reads them, a
few times a day, and sends nothing about you.

Quitting stops the engine, and asks first when a
build is running: what was already built is kept, so building again carries on from there. On
Linux it opens in your browser instead, as every version has: the web view a window needs there is
built for your distribution's own Python, and OrthoStudio XP carries its own, so installing it
would change nothing. In a browser it stops by itself five minutes after the last page is closed,
with no build running or waiting. What it does, stage by stage, and how long each start took go
to `serve.log`, in
`~/Library/Logs/OrthoStudio XP` (macOS), `%LOCALAPPDATA%\OrthoStudio XP\Logs` (Windows) or
`~/.orthostudio/log` (Linux, beside the rest of what it keeps). Your tiles and settings stay in `~/.orthostudio` (the
tiles in the data folder chosen in Settings, if you chose one) when the app is removed.

Going back to an older version works as is, unless *Free space* deleted the data kept for older
versions: that version then refuses the data folder. Quit OrthoStudio XP and delete the `store`
folder inside the data folder (the folder *Disk space* names). Your tiles stay whole and in
X-Plane; that version calculates everything again to rebuild one, without downloading the images
again unless you deleted them.

If Live's nights look wrong in the older version, quit X-Plane and OrthoStudio XP and delete the
`pack` folder inside Live's folder (`~/.orthostudio/live` unless you chose another): Live makes it
again, without downloading again the photos it still has.

The floodlights of your tiles stay in X-Plane with the older version, even for a tile you remove.
To take them away, delete `yOrthoStudio_Lights` from X-Plane's `Custom Scenery` folder: the
newer version puts them back. If Live crashed before you went back, delete `y_osxp_live_lights`
there too.

At its first start the app asks what you want to do: build your tiles, or fly now with
OrthoStudio XP Live. Both are in its one window, Build | Live at the top. To
fly with Live: Start Live, then Start X-Plane; Live lays its photos on X-Plane's own ground, on
its own mesh (choose Live under Mesh in its Settings, then install its regions, Install), or on a
mesh you already have from another tool, for a continent or the world: Live takes several mesh
formats, AutoOrtho's and XPME's alike (choose « Another tool's » under Mesh, and its folder).
Meshes of a few squares fill the squares the mesh chosen lacks, one folder or several in the
order you choose (on Live's map, click their squares to fly them there in front of it, with
Live's photos). The steps are in
[docs/live.md](docs/live.md#a-flight-step-by-step).

OrthoStudio XP runs entirely on your computer: its screens are a page it serves itself, at
127.0.0.1, shown in a window of its own. The photos come straight from the imagery services. Only
Live's mesh, part of the map data and the author's messages come from OrthoStudio XP's own server.
Downloads go over HTTPS, except the relief of viewfinderpanoramas.org and a source you add yourself
with an `http://` address. Opened in a browser instead, the page may be called "not secure" because it
is not HTTPS, which is harmless here: it never leaves your computer.

### From the source

Requirements: Python 3.12 or later, [uv](https://docs.astral.sh/uv/), CMake and a C compiler.

```bash
git clone <this repository> orthostudio-xp
cd orthostudio-xp
uv sync --all-extras --all-groups
cmake -S native/triangle4xp -B native/triangle4xp/build -DCMAKE_BUILD_TYPE=Release
cmake --build native/triangle4xp/build --config Release
cmake -S native/levels -B native/levels/build -DCMAKE_BUILD_TYPE=Release
cmake --build native/levels/build --config Release
uv run osxp doctor          # checks Python, the encoder, the network client, X-Plane, the disk
uv run osxp serve --open    # the page, at http://127.0.0.1:8641
```

On macOS, `uv run python tools/package/checkout_app.py` makes `dist/OrthoStudio XP.app`, an app
that runs this checkout. `uv run python tools/package/build.py --check` builds and checks the
installer of the system it runs on.

Started again while it runs, OrthoStudio XP shows the running one, unless the code changed in
between (a pull, another branch, an edit): the one started before is then stopped and the new
code starts, a build running in it excepted.

Quit X-Plane before installing or removing tiles: OrthoStudio XP refuses to change the scenery while
it runs.

The same from a terminal, where `osxp` is the short name of the `orthostudio` command:

```bash
uv run osxp plan --tile +46+006                 # size and time before building
uv run osxp build --tile +46+006 --install      # build and install
uv run osxp library                             # the tiles OrthoStudio XP knows
uv run osxp uninstall +46+006                   # out of X-Plane, files kept
uv run osxp uninstall +46+006 --delete          # deleted for good
uv run osxp clean --all                         # give back all the space OrthoStudio XP can
```

<a id="build-times-measured"></a>

## Building tiles

OrthoStudio XP builds orthophoto tiles on the rules of Ortho4XP, with a different architecture
that builds them faster.

- **A map to choose from**: click the tiles you want, draw sharper zones around airports or where
  you fly low, or a coarser one where a source's sharper photos are cloudy, and see the cost (disk,
  download, time) before you build. The map fills the window, whatever your screen.
- **Fast**: a ZL16 tile with nothing in the cache in 53 s, an unchanged tile again in under 0.1 s
  (Apple M4 Pro, home connection of 418 to 485 Mbit/s).
- **Settings in plain words**, sorted by subject, three presets, and every Ortho4XP setting, the
  finer ones under "More settings".
- **Installation handled**: each tile in Custom Scenery in the order X-Plane needs, with its roads,
  forests and buildings, and a Library of every tile on the computer.
- **Towns at night**, if you tick it in the Plan: Live's night lights on the tiles you build, as
  bright as Live's are set; or later from the Library, on tiles already built, without building
  them again.

Its guide, with what you get, the measured build times and the comparison with Ortho4XP:
[docs/build.md](docs/build.md).

## Flying with Live

OrthoStudio XP Live works as XPME and AutoOrtho do from the pilot's seat, with
no virtual disk between X-Plane and its textures: it builds them beside X-Plane as ordinary files.

- **X-Plane never waits in flight.** It waits only on its loading screen at a flight's start; with
  the departure preloaded, not even there.
- **Jump ahead in flight**, from Live's window or X-Plane's Plugins menu: to 10 NM before your
  SimBrief plan's top of descent, a point of it, or some minutes along the route. X-Plane waits
  while the ground there is built, made early in cruise for the top of descent, then the aircraft is there, at the same height and speed; in
  a ToLiss Airbus, Live makes the DIRECT TO to the plan's next point in its FMS.
- **Pause in flight**: Live first finishes the ground X-Plane has loaded around the aircraft, then
  downloads and builds nothing but what a turn needs on it; X-Plane flies on, with its own scenery
  where it loads new ground, until you resume. Where X-Plane's own scenery is not installed around
  the aircraft, the pause waits and Live goes on, so that the flight does not stop.
- **If Live stops, X-Plane flies on** over what is on the disk.
- **If your photo source fails, Bing Maps takes over**: a source that refuses your connection or
  does not answer, Esri's or any other, gives way to Bing Maps until it answers again, and Live
  goes back to it by itself; the ground does not stay empty in flight while Bing answers.
- **Test the photo sources before you fly**: a button shows whether a source answers you, and how
  fast it is from your connection.
- **Measured on the same flight**: the ground ready about twice as fast as with XPME and five times
  as fast as with AutoOrtho, for a third of a processor core.
- **Your own tiles come first**: Live downloads nothing where you built one.
- **Your order of sceneries is kept**: Live lists itself the first time at the bottom, right above
  the mesh, and moves its line after that only when you change "Your own tiles": moved by hand or
  with xOrganizer, it stays (its roads line goes back right above it at every start).
- **Seasons**: the photos in the colours of the season of your flight's date in X-Plane, or of
  the one you choose.
- **Towns at night**: street lamps along X-Plane's roads, floodlit car parks and pitches; soft,
  normal or strong, or none.
- **Water at once**: on Live's mesh the photo fades into the sea from the first second, with no
  light triangles while it loads; rivers and lakes evenly see-through, or with soft banks, whose
  masks only those who choose them download.
- **X-Plane's ground or its own mesh**: by default Live lays its photos on X-Plane's own relief
  and airports, made on your computer as you fly from the scenery X-Plane has, nothing downloaded
  for the mesh. Or on its own mesh, by region: install the regions you fly over before flying
  (« Install »); nothing of the mesh is downloaded in flight, and a square no region on your disk
  has takes another mesh you have, else X-Plane's own ground. When the server's mesh changes,
  the top of Live's window says so, and « Update » downloads only the squares made again;
  « Delete » frees a region's room.
  To fly on a mesh you already have (AutoOrtho's, XPME's), choose « Another tool's » under
  « Mesh » and its folder: nothing to download.
- **Regions in a queue**: click the next region while one downloads: each starts as the one
  before ends.

Its guide, with the steps of a flight, the window and the measurements:
[docs/live.md](docs/live.md).

## Reporting a problem, asking for a feature

- **A problem**: open an issue in this repository
  ([New issue](https://github.com/radioharris/orthostudio-xp/issues/new/choose)) and choose "A
  problem with Build" or "A problem with Live". Its form asks for what helps find the cause: the
  version, your system, what you did and what you saw, a screenshot, and the log: `serve.log` for
  Build, `LogLive.txt` of that flight for Live, which holds Live's own errors too (where to find
  it, the ones before too, is in the form). The issues are kept for what goes wrong.
- **An idea or a request**: start a discussion in
  [Ideas](https://github.com/radioharris/orthostudio-xp/discussions/categories/ideas). Its form asks
  whether it is for Build or Live, what you would like, why, how you do it today, and examples.
  Others can vote for it and add what they need, so the ideas with the most votes are the
  roadmap's starting point.
- **A question**: ask it in
  [Q&A](https://github.com/radioharris/orthostudio-xp/discussions/categories/q-a); its form asks
  whether it is about Build or Live.
- **A pull request**: small fixes are welcome as they are. For anything larger, and always for the
  mesh, start a discussion in
  [Ideas](https://github.com/radioharris/orthostudio-xp/discussions/categories/ideas) first. The
  mesh is tied to the sea, lakes, rivers, airports and the squares around it.

Without a GitHub account, the comments on OrthoStudio XP's page on X-Plane.Org are read too.

## Imagery and responsible use

OrthoStudio XP downloads imagery from public map services for your personal use in X-Plane, as
Ortho4XP does. Their terms of use apply to you; many forbid redistributing the imagery. Do not share
or sell tiles built from them. You can add a source OrthoStudio XP does not ship (*My sources…* in
the Plan): you add it yourself, and its terms apply to you as well.

## Relationship to Ortho4XP and licences

OrthoStudio XP is a new program built on the rules of
[Ortho4XP](https://github.com/oscarpilote/Ortho4XP), which Oscar Pilote and its contributors have
refined for ten years: it makes the same kind of tiles, with a different architecture that builds
them faster. It would not exist without Ortho4XP.

OrthoStudio XP is Copyright (C) 2026 radioharris, licensed under the GNU GPL v3 or later (`LICENSE`,
`NOTICE`). `NOTICE` adds three terms that section 7 of the GPL v3 allows: the author's credit is
kept, a modified version carries a name of its own, and the licence gives no right to the name
OrthoStudio XP. They cover radioharris's own material, not what comes from Ortho4XP nor the
programs below, and each source file says so in its first two lines.

OrthoStudio XP ports the X-Plane domain rules of Ortho4XP (coastlines, airports, masks, DSF
encoding, provider definitions) into a new architecture. It is therefore a derivative work and is
licensed under the GPL v3, like Ortho4XP. Thanks to Oscar Pilote and the Ortho4XP contributors for
ten years of work on those rules. OrthoStudio XP does not need Ortho4XP: it never imports, runs or
reads it, and includes none of its files apart from two small data images (`world_tiles.png`,
`water_transition.png`) and the two programs below. The one link left is the import of the tiles
an Ortho4XP folder built, so they can be installed and removed from the Library (decision 0010).

Triangle4XP (Jonathan Shewchuk's Triangle, modified by Oscar Pilote) stays a separate program,
distributed free of charge with its sources and a notice of its modifications, as its licence
requires: see `native/triangle4xp/`. Its licence forbids including it in a commercial product
without the author's agreement.

DSFTool (Laminar Research's X-Plane Scenery Tools, MIT/X11 licence) comes with the app for the 8K
test kit (`tools/8k-test`): its macOS, Windows and Linux binaries are in `native/dsftool/`, with
their checksums. The overlays are cut out of X-Plane's own DSFs without it.

The cloud detector is the two networks of
[OmniCloudMask](https://github.com/DPIRD-DMA/OmniCloudMask) (DPIRD-DMA, MIT licence), converted for
OpenCV by `tools/clouds/export_detector.py`; its licence comes with the app. The networks and
[OpenCV](https://opencv.org) (Apache 2.0 licence, its own wheel from PyPI with its licences inside)
are not in the installer: the app downloads them once, at the user's word (about 110 MB), and checks
them against their digests.

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), under the Open
Database Licence (ODbL): OrthoStudio XP reads the airports, roads, coastline and water of each
tile from its own library, cut from OpenStreetMap's planet file, or from public Overpass servers when the library cannot
answer, to shape its terrain. Like the
imagery, the tiles built from them are for your own use.

The scenery OrthoStudio XP downloads has its own terms and the credits of its sources: see
[SCENERY-LICENCE.md](SCENERY-LICENCE.md).

The page's street map comes from [OpenFreeMap](https://openfreemap.org) (© OpenMapTiles, data ©
OpenStreetMap contributors), read through the engine so the page contacts nothing but its own
address. Base-map borders: Natural Earth (public domain). Map libraries: Leaflet (BSD-2-Clause)
and MapLibre GL (BSD-3-Clause), both vendored.

## Development

```bash
uv sync --all-extras --all-groups
uv run pytest -m "not network"   # the suite, on every core
uv run ruff check .
uv run mypy src
```

Tests marked `xplane` read the local X-Plane 12 install (never write to it) and skip without it.
Network tests (`-m network`) are never run in CI. No test needs Ortho4XP.

## Layout

```
src/orthostudio/  the package: graph and store, network, sources, vectors, mesh, masks,
                  imagery and textures, DSF, packs, install, API, web page (ui/), CLI
native/           Triangle4XP sources and build, DSFTool binaries
docs/build.md          the guide to building tiles
docs/live.md           the guide to flying with OrthoStudio XP Live
docs/how-it-works.md   the user's guide to what OrthoStudio XP does and keeps
docs/decisions/   architecture decision records
docs/benchmarks/  the measurements behind each design choice
tools/            network benchmarks, borders data, the installers (package/)
tests/
```

## Support OrthoStudio XP

OrthoStudio XP is free. If it brings you nicer flights and you feel like saying thanks,
a donation is very welcome: it pays for the coffee (and the occasional avgas) behind the
next versions. No pressure, though: reporting a problem or sharing an idea helps just as much.

[![Donate with PayPal](https://www.paypalobjects.com/en_US/i/btn/btn_donate_LG.gif)](https://paypal.me/radioharris)
