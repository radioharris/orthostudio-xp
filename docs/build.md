# Building tiles with OrthoStudio XP

A guide for pilots who build their own tiles: a few tips, what OrthoStudio XP gives, what to know
before a first build, how long a build takes, and how it compares with Ortho4XP. Installing the
app is in the [README](../README.md#getting-started); how a build works, step by step, and what it
keeps on the disk is in [how-it-works.md](how-it-works.md). To fly without building tiles, see
[OrthoStudio XP Live](live.md).

![The Plan page: the map of the Alps with the tiles already in X-Plane outlined in green, four tiles chosen in blue around Milan with two sharper zones drawn over them, and beside it the steps of a build](images/plan.png)

## Tips

### A lighter mesh

Build's tiles follow X-Plane's relief and the water closely, up to 3 million triangles a tile by
default. In VR or on a modest graphics card, X-Plane draws a lighter mesh faster. These settings
make the tiles lighter. They are under *More settings* in Settings: the first two in Terrain, the
last two in Lakes and rivers. Rebuild the tiles you fly over most after changing them.

| Setting | Default | Lighter | What you give up |
|---|---|---|---|
| Maximum triangles per tile | 3 | 1.5 | Coarser relief and shores, only on the tiles that went past 1.5 million (mountains, coasts, lake districts); a flat tile stays as it was (Marseille: 1.2 million). Build says when it caps a tile. |
| Terrain detail | 2 | 3 | Softer ridges, valleys and embankments, on every tile. |
| Smallest pond drawn as water | 0.001 km² | 0.01 km² | Ponds under a hectare become photo only: no X-Plane water, no reflections, nowhere for a seaplane. |
| Simplify lake and river outlines | 0 (exact) | a little more | Straighter shores, which may stray from the photo's. |

For scale, a square of Live's mesh holds about 1.9 million triangles, one of XPME's about 2.1
million.

### Windows: an antivirus exclusion

Microsoft Defender checks each file a build writes and each file X-Plane reads. Adding OrthoStudio
XP's data folder (`.orthostudio` in your user folder, or the one chosen in Settings) as an
exclusion spares that work: with Live's scenery, X-Plane's scenery loads took about 30 % less time
in a test. Windows Security › Virus & threat protection › Manage settings › Add or remove
exclusions › Add an exclusion › Folder. It is a security setting for you to choose: the app never
changes it.

## What you get

- **A map to choose from.** Click the squares you want or draw a rectangle over them, or type an
  airport or a tile's name, and draw sharper zones around airports or where you fly low. It shows
  the aerial imagery or the street map, the airports with their ICAO codes, the tiles you already
  have, and what the view is worth on the ground in the zoom levels a build works in.
- **The cost before you build**: disk space, download and time, then build and install in one
  click. Squares of open sea are left out and said, as there is nothing to build there.
- **Works, as it happens.** A bar for every step of every tile, the time left, errors that say what
  happened and what to do, and a button to fetch again only what is missing. Builds queue up, up to
  500 tiles each, and a long one does not grow in memory from tile to tile: each tile's tracing
  runs in a program of its own, which gives its memory back when it is done, and starts only when
  the memory its roads take is free. "Memory for building" sets how much of the computer a build
  may take (80, 70 or 60 %), never more than what the other apps leave free.
- **Settings in plain words.** Seven subjects (Photos and ground, Terrain, Airports, Roads and
  buildings, Coast and sea, Lakes and rivers, This computer), each with its answer in the list. A subject starts with questions about what you want to see in X-Plane, and
  keeps its finer settings under "More settings", with a plain label and their name in Ortho4XP.
  Three presets answer several questions at once, and a search finds a setting by either name.
  "Old layout" brings back the single page, with the same settings.
- **Settings profiles.** Keep a set of settings under a name ("Save as a new profile…"), then choose
  it in the Plan for each build: its source, detail level and every other setting come with it.
  Folders, X-Plane, the map data, SimBrief, the patches folder, the update check, the memory a
  build takes and the clouds' share of the processor stay the same for every profile; Works names
  the profile each build used.
- **A Library.** Every tile on the computer, its size, whether X-Plane shows it and what it was
  built with, searched, sorted and opened in its folder. Take a tile out of X-Plane and back,
  delete it, file it on any disk and bring it back into the workshop
  ([docs/workshop.md](workshop.md)), and build the tiles you tick again after an update.
  Every action works on all the tiles you tick at once, and *Show* keeps to the tiles whose files are missing or the squares listed
  twice. Tiles moved by hand are found again, one or a whole folder at once. Tiles built with
  Ortho4XP are listed too, and never deleted.
- **Installation handled.** Each tile goes into Custom Scenery in the order X-Plane needs, with its
  roads, forests and buildings (X-Plane's, kept with simHeaven X-World, which hides what it
  replaces; or X-Plane's roads alone, or none) and a backup of `scenery_packs.ini`.
- **Map data in seconds.** The airports, roads, coastline and water of every tile of the planet
  come from OrthoStudio XP's own library (OpenStreetMap, updated regularly),
  and from the public Overpass servers when the library cannot answer. A tile OpenStreetMap would
  put under the sea, a building or a river island tagged as a coastline, stays land where X-Plane
  has land.
- **Relief from X-Plane 12 itself**, nothing to download, or a finer one: Copernicus, the USGS
  over North America, Canada's lidar, ANADEM over South America, or your own elevation files at
  their own resolution. Works says which relief a build actually read, and a tile outside a
  source's coverage is refused, never built flat.
- **The colours of the photos, seen on the map**: as delivered, toned down, or by your own numbers,
  for everything, one square or one zone. Changing them builds a tile again without downloading
  anything.
- **Clouds replaced.** The cloud button in the Library opens a built tile on the map, drawn as
  X-Plane draws it once the cloud detection tool is downloaded. *Quick search* (or *Fine search*,
  for the small ones) looks for them and tries every other source covering the tile under each; you
  tick those to replace, each with the clear source you choose, and the map shows the result before
  anything changes. Where no sharp photo is clear, it also tries each source at its coarser levels,
  down to ZL11, where some show another photo, blurred but without clouds; a cloud's level can be
  chosen by hand too. *Apply* changes, in a few seconds, only the pixels under the clouds in the
  finished tile, and every later build of the tile lays them again on the same photo; *Restore the
  original photos* puts the textures back as built. On the tiles ticked in the Library, *Find* runs
  the quick search on each one never searched, several at once, while you do something else, each
  tile's cell then showing how many clouds wait for a look; *Find and apply…* replaces them at once
  too, without a look (asked first); *Forget…* puts their photos back. The detection tool (OmniCloudMask's networks and OpenCV, about 110 MB) is not
  in the installer: it is downloaded once, when you ask. On Windows and Linux, *Clouds: half of
  the processor* (Settings, This computer, More settings) makes the search and *Apply* use about half of
  the processor, more slowly, for a computer that crashes or runs too hot meanwhile.
- **Roads without bumps.** The ground flattened under the roads can be smoothed along them over
  100 or 250 m, so that X-Plane's roads no longer bump over the small waves of the relief, on
  whichever relief you build with. Off by default, as in Ortho4XP. The road bands can also get the
  rounded ends of Ortho4XP 1.30, which take the bumps out of crossroads; off by default, since in
  a big city at high road levels they double the time and memory of the tracing. With the limit
  of road points raised, a big city's roads are traced in pieces on several cores: Atlanta at the
  service roads in a minute and a half instead of 23, in a tenth of the memory.
- **The grain of the ground.** One of X-Plane 12's decals over the photos, the one you choose;
  turning it on, off or to another writes a tile's terrain files again, and nothing else.
- **The shine of the ground.** With the sun low ahead, how little the ground shines: from 0.5, as
  X-Plane's own ground, to 1.0, the most matte; a new value writes a tile's terrain files again,
  and nothing else.
- **Towns at night.** Tick *Night textures* in the Plan and the tiles you build get Live's night
  lights: street lamps along X-Plane's roads, floodlit car parks and pitches. They are as bright as
  Live's *Night lights* are set, and follow them at once when you change them there, Live's *No*
  included. A tile takes a little more disk space; built again with the box unticked, it loses
  them, and built again from the Library, it keeps them. Tiles imported from Ortho4XP have none.
  - A tile already built gets them, or loses them, from the Library: tick it, then *Night* in the
    bar, *Add night textures* or *Remove night textures*. Nothing else of the tile changes and
    no photo is downloaded again: it takes seconds, not a build. If its night textures come from an
    older version, *Build again* draws the new ones.
  - The floodlights of every tile are in one pack, `yOrthoStudio_Lights`, which OrthoStudio XP
    keeps as the tiles in X-Plane's list say, listed right under the airports: scenery listed above
    it would hide them. Unchecked in that list, it stays unchecked. If you turn the lights off while
    X-Plane runs, the floodlights stay until you quit X-Plane, or until OrthoStudio XP next opens.
- **The tiles of a flight plan.** Your last SimBrief plan, or a plan file from Little Navmap
  (`.lnmpln`) or exported for X-Plane (`.fms`), chooses the tiles along its route, within 15 km or
  the radius you set in its box.
- **Hand-made mesh patches**, those published for Ortho4XP included, read as they come.
- **Airports out of the water.** Water OpenStreetMap draws inside an aerodrome, under or against
  its runways, taxiways and aprons, becomes land, so taxiway bridges, piers and aerodromes in a
  tidal bay no longer sink under the sea; seaplane bases keep their water.
- **Shores without blue needles.** Water closer than a metre to the shore is shallow, as the shore
  is, so X-Plane no longer draws its deep seabed at the edge of a lake.
- **Rivers that keep their water (experimental).** A fourth way for the coast to fade, *Like a
  sandy beach, but rivers keep their water*: the sea and wide water fade as the sandy beach does,
  and a river narrower than twice the fade's width fades from each bank to its middle, which stays
  X-Plane's water, where the sandy beach covers it from bank to bank. Both banks fade alike.
- **A cache, and a tab to see it.** An unchanged tile builds again in a fraction of a second, a
  new zone builds again only what it touches, and imagery is never downloaded twice. *Disk space*
  shows what the data folder holds and, box by box, what freeing each part changes and what would
  be downloaded again: the downloaded images and relief, what is used to rebuild the tiles filed
  elsewhere, the textures kept a second time of the tiles on another disk, and the data kept for
  older versions.
- **Your disk of choice.** Tiles are built in the workshop, the data folder chosen in Settings, then
  filed wherever you want; an unplugged disk is said as such, and nothing is written in its place.
- **Text as large as you need.** `− 100 % +` zooms the whole page and `Aa` makes the text alone
  larger; the window opens where you left it.

How it works, what it keeps on disk and how to clean it:
[how-it-works.md](how-it-works.md). Replacing a tile's clouds and keeping settings as
profiles, step by step: [manual.md](manual.md).

| What it will cost | Works |
|---|---|
| ![Step 3 of the Plan: what the build will download, compute and take on the disk, tile by tile](images/cost.png) | ![A finished build of six tiles: every step of every tile, then the final report](images/works.png) |

| Library | Settings |
|---|---|
| ![The Library: tiles built by OrthoStudio XP and others imported from Ortho4XP, whether X-Plane shows them, their size, and the disk space used](images/library.png) | ![Settings: three presets, the subjects, and the questions of the one chosen](images/settings.png) |

## Before a first build

OrthoStudio XP works with the X-Plane 12 of the same computer: it takes the relief, roads, forests
and buildings from X-Plane's scenery and adds the tiles to its Custom Scenery. The part of the
world you build must be installed in X-Plane 12, whose installer lets you choose which parts: step
3 of the Plan says when a square's is not. The regions of X-Plane's demo (Maui to Kauai, the coast
of Oregon and Washington, south-east Alaska), which its installer keeps in `X-Plane 12 Demo Areas`,
are read there. It finds X-Plane by
itself; when it cannot (X-Plane in an unusual folder, or a virtual machine whose X-Plane is on the
host), step 3 of the Plan says so, and its button opens the Settings question where you choose
the folder.

An antivirus with a behaviour-based ransomware protection (Trend Micro's, for one) may take a build
for ransomware and stop it: a build writes thousands of files in a few minutes, compressed
textures that look as random as encrypted files do, replaces files by writing new ones, and adds
links and a line to `scenery_packs.ini` in X-Plane's folder. If yours does, allow OrthoStudio XP
in its settings: the program is in `%LOCALAPPDATA%\Programs\OrthoStudio XP` on Windows, and its
data in `.orthostudio` in your user folder (or the data folder chosen in Settings).

## Build times, measured

Measured on 10 October 2026 with OrthoStudio XP 1.0, on a MacBook Pro (Apple M4 Pro, 14 cores,
48 GB of memory) and a home connection measured at 418 to 485 Mbit/s down before and after each
build, with the tile of Geneva, `+46+006`, and a new user's settings: Bing imagery, X-Plane's own
relief, its roads, forests and buildings. Every step, the data folder and the command:
[benchmarks/build-times-1.0.md](benchmarks/build-times-1.0.md).

| A first build, nothing in the cache | ZL16 | ZL18 |
|---|---:|---:|
| The whole tile | **53 s** | **6 min 27 s** |
| Textures | 213 | 2,902 |
| Images downloaded | 733 MB | 8.5 GB |
| On the disk, cache included | 3.8 GB | 41 GB |

| The steps of that first build | ZL16 | ZL18 |
|---|---:|---:|
| Map data (from the library) | 2.7 s | 2.9 s |
| Relief (X-Plane's own) | 4.5 s | 4.8 s |
| Roads, water and airports traced | 7.0 s | 7.4 s |
| Mesh | 3.5 s | 3.7 s |
| Water masks | 0.9 s | 0.9 s |
| DSF | 2.4 s | 3.0 s |
| Roads, forests and buildings for X-Plane, alongside | 3.2 s | 3.4 s |
| Imagery, downloaded and compressed | 34 s, at 21.7 MB/s | 6 min 4 s, at 23.2 MB/s |

The steps before the imagery run partly side by side, so the imagery starts after 19 s at ZL16
and 20 s at ZL18.

| The same tile afterwards | Time | Downloaded |
|---|---:|---:|
| Built again, nothing changed | **under 0.1 s** | nothing |
| Other colours for the photos | 14 s | nothing |
| Decals turned on, or another decal | 0.2 s | nothing |
| A ZL18 zone drawn around the airport | 6.6 s | 20 MB |
| Another relief (Copernicus) | 40 s | the relief, no image |
| Stopped halfway through, then started again | 17.6 s to finish | the 373 MB left |

Stopped after 38 s and started again, the tile downloaded 360 MB, then 373 MB: the 733 MB of a
build that was not stopped. OrthoStudio XP runs the steps of all the tiles as a graph over every
core, downloads over HTTP/2 with up to 128 requests in flight, compresses textures in-process,
and files every result under what produced it: it finds by itself the steps whose inputs did not
change, and does not run them again.

**Twelve tiles at once, 1.3.0 against 1.2.1.** Around Atlanta, Bing at ZL16 and Copernicus
relief, with heavy settings (roads flattened down to the service roads with rounded
ends, 2 000 000 road points, a denser mesh with `curvature_tol` 1 and `limit_tris` 5), the terrain
of the twelve tiles was done in 8.8 min instead of 38.0 on the same Mac, which held 19.4 GB of
memory at most instead of 41.6, and a Windows PC of 16 GB built them in 31.6 min where 1.2.1 ran
out of memory. Along the coast of Brittany: 3.8 min instead of 8.3 on the Mac, 11.6 instead of
25.7 on the PC. Measured on 29 and 30 October 2026; every step and the conditions:
[benchmarks/build-times-1.3.md](benchmarks/build-times-1.3.md).

## Compared with Ortho4XP

A measured comparison, made in September 2026 on the same Mac against Ortho4XP's code of March
2026: [benchmarks/ortho4xp-comparison.md](benchmarks/ortho4xp-comparison.md).

Other differences in use:

| | Ortho4XP | OrthoStudio XP |
|---|---|---|
| Settings | 57 parameters in its configuration window, named as in its code | questions in plain words, three presets, every parameter still there, the finer ones under "More settings" |
| Errors | messages in its log | coded errors with a remedy, on the step that failed |
| An image piece that does not arrive | tried at a lower zoom level, then filled with white, and said in the log | asked for again after a pause, from another server; a tile still missing some is not installed |
| Progress | a bar per step of the tile being built, and the log | a bar per step of every tile, the whole build's progress and time left |
| Installation | a link created from its tile map (Ctrl+click); the order in `scenery_packs.ini` is left to X-Plane and to you | from the page in one click, in the order X-Plane needs, with a backup, reversible |
| Several tiles | built one after the other (batch build) | built side by side, with sharper zones spanning tiles |

Ortho4XP remains the reference, and does things OrthoStudio XP does not do:

- **many more imagery sources**: 71 definitions, mostly national, against 13 checked ones here (a
  source of your own can be added in the page), and a **combined** layer that stitches several of
  them into a single texture, each with its own extent, priority and colour filter, where
  OrthoStudio XP uses one source per tile, or per zone drawn inside it;
- **a richer treatment of the imagery**: sharpness, blur and per-channel levels with gamma, beside
  the brightness, contrast and colour OrthoStudio XP applies when it encodes the textures;
- **X-Plane 11** as well, where OrthoStudio XP builds for X-Plane 12 only.

Its colour filters (`.flt`) and its hand-made mesh patches (`Patches`) are here since 0.1.3 and
0.1.4: patches written for Ortho4XP are read as they are, and the colours are set for everything
you build, for one square, or for a zone. Ortho4XP has also been used for years by a large
community on Windows, Linux and macOS; OrthoStudio XP's first version came out in September 2026.
