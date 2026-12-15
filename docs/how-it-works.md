# How OrthoStudio XP works

A guide for users: what OrthoStudio XP builds, the steps it goes through, what it keeps on disk and
how to get that space back.

## 1. The words

- **Tile**: a 1° × 1° square of the Earth, about 111 km north-south and 77 km east-west at 46° N.
  It is named after its south-west corner: `+46+006` is 46° N, 6° E (Geneva). X-Plane loads
  scenery tile by tile.
- **DSF** (Distributable Scenery Format): X-Plane's scenery file for one tile, a single binary file
  of about 40 MB for an OrthoStudio XP tile at ZL16 (`Earth nav data/+40+000/+46+006.dsf`). It holds
  the relief as a mesh of triangles and, for each triangle, the texture to lay on it. X-Plane ships
  one per tile in its default scenery; the DSF OrthoStudio XP builds replaces it. Like Ortho4XP, it
  stores each corner to about 20 cm; a triangle thinner than that which the rounding stands on its
  edge is left out, because X-Plane's flight model stops on such a vertical face. Every point of
  a runway, taxiway, apron or levelled road carries the height it is flattened to; a point that
  would come out with none keeps the height of the ground and the build log says so, because a
  missing height made X-Plane on Windows stop loading the tile (Alderney and Saint-Brieuc, 2026).
- **Texture**: one aerial image of 4096 × 4096 pixels, stored as DDS (compressed for the graphics
  card, with its smaller versions for distance). At ZL16 a texture covers about 7 km on a side,
  so a tile uses about 180 to 230 of them, about 1.4 GB. Each comes with a small `.ter` file
  that tells X-Plane how to lay it.
- **Image piece** (a *chunk* in the code): what the imagery provider actually sends, a
  256 × 256 image. A texture is 16 × 16 = 256 pieces, so a ZL16 tile is about 50,000 pieces,
  0.7 to 0.9 GB to download.
- **Zoom level (ZL)**: the sharpness of the imagery. Each level up halves the size of a pixel on the
  ground and multiplies the number of textures by four: ZL16 is about 2 m per pixel, ZL18 about
  40 cm. OrthoStudio XP builds a tile at one level and sharper *zones* where you draw them
  (airports, places you fly low). A zone sharpens whole squares of about 1 km, every one it
  covers a part of: everything you draw is at least at its level, and the sharp area ends on
  those squares' edges, up to a square beyond your outline (a small helipad where four squares
  meet sharpens the four). The Plan's map shows those squares, pale and dashed under each zone,
  and the list of zones says how many each takes, or that one takes none because the zones above
  it in the list already take every square it covers. A zone can also be less sharp than its tile:
  ZL11, the coarsest level, is there for its photo rather than its size, since some sources show
  another one at ZL11, blurred but with no clouds, where ZL12 shows cumulus (Esri World Imagery
  over tropical forest).
- **Overlay**: roads, buildings, forests, power lines and night lighting. They live in the same
  default DSF as the ground, so a photo tile that replaces the ground would lose them.
  OrthoStudio XP extracts them from X-Plane's own scenery into a shared pack,
  `yOrthoStudio_Overlays`, loaded above the photo tiles. Users of simHeaven X-World keep them:
  listed above OrthoStudio XP, each X-World pack hides what it replaces. The answer *None* to the
  Settings question on roads, forests and buildings builds no overlay, and a tile built again
  takes its old one out of X-Plane. A third answer, *X-Plane's roads, railways and power lines
  only*, leaves X-Plane's forests and buildings out: for a pack that brings its own but whose roads
  you would rather replace by X-Plane's (turn that pack's roads off then, or it hides X-Plane's).
  Bridges belong to the roads and stay. A
  `yOrthoStudio_Overlays` line you disable in X-Plane stays disabled. One thing is left behind on
  purpose: the line X-Plane 12 draws around airport grass to blend it into the terrain. Over a
  photograph it has nothing to blend and shows as an outline around every airfield, so it is
  dropped.

## 2. The steps

A build shows seven steps per tile on the Works screen. A tile's OSM step reads its
OpenStreetMap data when it does not have it yet. Where a prepared library covers the tile it takes
about a second, because the same questions have already been answered for that square and the
answers are files; at road level 5 a dense tile's small roads weigh tens of megabytes, and it
takes up to ten seconds or so, two or three of them downloading (Switzerland, 2026-09-25).
Elsewhere the public Overpass servers are asked, which is about 8 to 15 s a tile when they answer
(measured 2026-09-14), with the download rate shown in the step and the layers received in its
tooltip. The
library's table of contents comes whole the first time only: after that a build just asks whether
it changed, and the connections to the library stay open from one tile to the next. The relief
and the tracing of the roads, water and airports for the mesh have steps of their own, Relief and
Terrain: they take most of the time, 17 to 36 s of relief and 46 to 75 s of tracing on those
Swiss tiles at road level 5, and with them in one Data step a map read in two seconds from the
library read "Data 28 s" (2026-09-26). While a relief file downloads, Relief shows its speed as it
arrives; then the speed leaves the step and its tooltip says the file is being read: a USGS square
of 430 MB takes about half a minute to arrive at 16 MB/s and some 45 s more to read, and the speed
of the finished download, left in place, made those seconds look stuck (2026-09-29). Its bar fills with the file
as it arrives, then goes on by the time the reading takes.

Two places are looked in before those servers, in order: a folder of your own, if you named one in
Settings, and the prepared library this version carries. Each one is taken whole or not at all, and
each is checked against what it promised: a file that does not weigh what its index says, or whose
content does not hash to what the index announced, is refused and the tile goes to the next place.
Nothing is ever a dependency: every one of them can be missing, wrong or down, and the build simply
asks the servers as it always did. The library is baked once, at road level 5, and answers every
level: each tile is cut down to the roads your level asks for. A folder in Ortho4XP's shape answers
builds at road level 0 and 1 only, since its small roads do not say which road level fetched them.

A prepared library is behind the live map by design, and it is baked again regularly. A tile
whose coastline in the library would not close, which OpenStreetMap sometimes has for a few
hours, is taken from the servers instead, and one whose kept map data has such a coastline is
asked for again at its next build. A coastline can also be wrong the other way: a building, a
river island or a lake island tagged as a coastline in OpenStreetMap is read, as Ortho4XP reads
it, as an island in the open sea, and the whole tile around it becomes sea at 0 m. Tehran, Manaus,
Chengdu and Asuncion were drowned that way in October 2026. When a coastline would make a whole tile
sea, its sea is checked against X-Plane's own scenery: if X-Plane draws more than half of it as
land, the coastline is ignored, the tile is land, and Works says where that coastline is, so it
can be corrected in OpenStreetMap. There is
no button to skip it, on purpose: a build from the library is the fast one. The command line keeps
`--osm-refresh <anything>`, which skips both and goes to the servers. One tile downloads at a
time, since the servers refuse more, but the other tiles do not wait: each goes on with its relief
at once, and with the rest as soon as its own data is in. A server
that does not answer is left aside for the rest of the build, instead of being waited for by every
tile; a build you start again asks all of them once more, and says which one answered what when a
tile fails for want of map data.

| Step | What it does | Typical time (ZL16, one tile, M4 Pro) |
|---|---|---|
| **OSM** | Reads the OpenStreetMap airports, roads, coastline and water of the tile: from the prepared library, or from the public Overpass servers. | 1-4 s from the library, 8-15 s from Overpass when it answers |
| **Relief** | Reads the elevation: X-Plane 12's own scenery from the disk, or the files Settings asks for (Copernicus, USGS, Canada's lidar), downloaded the first time, however long a big one takes, and kept. | 5-30 s when Copernicus files are downloaded (measured 2026-09-26) |
| **Terrain** | Traces the lines the relief must follow (shores, flat runways, rivers, roads), then cuts the relief into triangles, finer where it matters: mountains, shores, airports. | 10-30 s: the tracing 5-20 s, up to a minute at road level 5, the mesh 4-10 s |
| **Coast** | Builds the water masks: soft transitions between the photo and X-Plane's water. | 1-4 s |
| **Imagery** | Downloads the image pieces, assembles them into textures, compresses them to DDS. | 30 s to 2 min if nothing is cached (the provider's speed and your connection decide), 10-15 s if the pieces are |
| **Assembly** | Writes the DSF, extracts the overlay, gathers everything in the tile's folder. | 5-15 s |
| **Install** | Links the tile into X-Plane's Custom Scenery (on Windows, a junction when the account may not make links) and writes its line in `scenery_packs.ini`. | under 1 s |

Several tiles are built at once: the relief of up to three tiles is computed at the same time,
the masks and DSFs of the others alongside, and the image encoding uses all the cores but two
(61 processes at most on Windows, which refuses more).
Downloads go through one network lane: one tile's imagery after the other, with up to 128
requests to the provider at the same time (a limit measured not to get throttled,
`docs/benchmarks/network.md`). A relief you chose to download (Copernicus, USGS) has a lane of
its own beside it, one tile at a time, so the images never wait for it. On a cold build the
imagery is most of the time, and the processor mostly waits for the provider.

**Which water.** The lakes, ponds, rivers and docks of OpenStreetMap become X-Plane's water, as in
Ortho4XP, with one exception: the rainwater basins OpenStreetMap marks as dry most of the year
(`water=basin` with `intermittent=yes`, often beside runways and motorways) keep the photo's ground,
where Ortho4XP draws water over the grass. A treatment basin, or a lake that dries in summer, stays
water. Water smaller than `min_area` (Settings, for experts) is left to the photo.

**Depth at the shore.** X-Plane 12 draws the depth of the water from a map of the seabed each tile
carries, and the mesh says, point by point, where the water is deep. A point of the water closer
than a metre to the shore is shallow, as the shore itself is. Without that rule, which Ortho4XP
does not have, a point a few centimetres off a straight shore took the full seabed at the shore:
on Groom Lake (Homey Airport, KXTA), where X-Plane has no lake and its seabed lies 200 m down, that
drew blue triangles and needles along the shore. The open water keeps its depth.

**Older X-Plane scenery files.** The seabed map and X-Plane's relief come from X-Plane's own
scenery file of each square. A file of an older X-Plane scenery, kept or copied from another
installation, may hold its seabed map at another size than its relief, or name a map it does not
hold, and X-Plane still draws it. OrthoStudio XP reads both all the same: each depth is kept below
the ground at its own place, and the tile carries the same maps as that file. Before, every build
of such a square stopped.

**Flat ground.** Runways, taxiways, aprons and the helipads of OpenStreetMap are made flat, as in
Ortho4XP. *Flatten OpenStreetMap's helipads* (Settings, for experts, Airports) leaves the helipads
on the relief's slope, for a scenery that places its own helipad there; the rest stays flat.

**Smooth roads.** Where the ground is flattened under the roads, it still follows the relief along
them, small waves included, and X-Plane's roads, laid on the ground, bump over them. *Smooth the
roads* (Settings, for experts, Roads) averages the height of each flattened road over 100 m
(light) or 250 m (strong), on whichever relief the tile is built. Light takes the bumps out and
moves the roads little; strong smooths longer waves too, but begins to flatten real slopes. Off
by default, as in Ortho4XP; a tile takes it at its next build, which makes its terrain again.

**Rounded road ends.** The flattened roads become bands with angular ends, as in Ortho4XP 1.40.
*Rounded road ends* (Settings, for experts, Roads) gives them the round ends of Ortho4XP 1.30,
which take out the bumps across a road where two roads meet. It costs nothing at the main roads;
in a big city at the service roads, where nearly every house has its driveway, it doubles the time
and memory the tracing takes (Atlanta: 25 min 38 s and 23.9 GB against 11 min 46 s and 14.5 GB). Off by
default, as in 1.1.0: a tile built with 1.1.0 keeps its terrain; one built with 1.2.0, which drew
them round, keeps it with the box ticked and makes it again angular otherwise.

**Each tracing in a program of its own.** The tracing of a tile runs in a program started for that
tile alone, beside the one that builds and downloads, and closed when the tracing is done. All the
memory it took goes back to the computer then, and the images of the batch keep downloading at full
speed while tracings run. Until 1.2.1 it ran inside the app: a row of 23 dense tiles at the service
roads ran out of 64 GB and went through once the app was started again, and the images came at 60 %
of the line while tracings ran. A tracing that runs out of memory stops its tile, and the tiles
that need it, with a message that says so; the rest of the batch goes on. A tracing waits for the
memory its roads take, counted in the tile's map data once it is downloaded: a country tile at the
service roads with round ends reserves 1.8 GB, Atlanta 6.4, about what they take on a Mac; on
Windows, where the same tracings take about a fifth less, 1.4 and 5.0. A big city
waiting for that memory is not overtaken by the smaller tiles: it starts as soon as the room is
there, and they follow beside it. The water masks reserve memory for the squares of photo where
there is sea or a large lake to mask, a little for a lake, nothing more inland, and start as many
workers as half of the memory holds: the heaviest fades (our own fade, the three steps, or any fade
with the shallow water near the shore) get two or three on a computer of 16 GB instead of eight:
measured on a tile of coasts and fjords, 2 to 4 seconds more a tile at the default mask level, 10
to 19 at level 16. The default fade keeps its eight. A DSF
reserves what its mesh takes, about 0.6 GB a million triangles, and the images start as many
encoders as the memory holds: two on a computer of 8 GB, six on 16, twelve on a large Mac. Until
1.2.1 every tracing counted 1.2 GB, and three big cities could start together whatever they took.

**How much memory a build takes.** "Memory for building" (Settings, For experts, This app) lets a
build reserve 80, 70 (the default) or 60 % of the computer's memory; the rest is room for X-Plane
opened during the build. Below that, a build takes only what is free when a step starts: what
X-Plane, the browser or the app itself already hold is left to them, and a tenth of the memory is
always left to the system. High may build faster on a computer of 16 GB or less: a big city and
the next tile then trace side by side. X-Plane opened during such a build may stutter until the
steps already started end, since a step keeps the memory it took. Until 1.2.1 a build reserved
60 % of the memory whatever the other apps held.

The tracings also have places of their own, so a tile is meshed as soon as it is traced, and its
images start as soon as it and its neighbours are meshed, while the other tiles are still being
traced. Until 1.2.1 every tile was traced before any was meshed, and the images waited for the
whole batch's terrain: on 25 tiles at the service roads, the first images started after 3 min 13 s
instead of 20 min 24 s, and the terrain was done after 8 min instead of 23.

**Why a tile's images wait for Coast, even with no water.** In Works, a tile's Imagery stays
"waiting" until its Coast step is done, and Coast waits for the tile's eight neighbours to be
meshed. The images need the tile's DSF, which says which images there are and which carry a water
mask; the DSF needs the masks; and the masks read the water of the neighbours, since a lake or a
coast can cross the edge of a square. Until the neighbours are meshed, OrthoStudio XP cannot know
that there is no water: with none, Coast then takes a second, and what the tile really waited for
is its neighbours' tracing and mesh. A tile at the edge of the batch waits only for the neighbours
being built with it. Coast runs one tile at a time beside the meshes, so a tile's images do not
wait for the rest of the batch to be meshed.

**Two tiles downloading at once.** The images go one tile after the other, but a tile whose
images only wait for a few pieces to be asked again (below) lends the line to the next tile
meanwhile, so that it does not stay idle: Works may then show two tiles' Imagery under way, the
first at its last percent. It finishes as soon as its pieces arrive.

**Big cities in pieces.** With the limit of road points raised above its 200 000 (Settings, for
experts, Roads), a big city at the service roads has a network too large to trace in one piece: the
roads of Atlanta, with two million points, took 23 minutes and close to 20 GB. Past 200 000
segments, the network is then cut into 64 squares, traced side by side on a few cores and put
together again: 1 min 27 s, and 2.1 GB for each of the four programs. The outlines of the flattened
roads move by half a metre, 2 m at a few points. At the default limit nothing changes, and no tile
is built again.

The images of each tile are downloaded and converted in a program of their own too, so the rest of
the work never holds the line back: while the terrain was built, the images of that batch came at
two thirds of a slow line, and now at its full speed, without asking for any of them twice. On a
fast line nothing changes but half a second a tile, the time that program takes to start.

**An image piece that does not arrive.** Out of tens of thousands of requests, a few can stall while
the others flow. Once the rest of the tile's imagery is done, OrthoStudio XP asks for them again
after a pause of 5 s, then 15 s, then 45 s, each time through another Bing server, and for at most
3 minutes per tile. Only a piece still missing after that leaves its texture incomplete: the tile is
then not installed, and *Retry the missing ones* fetches just those pieces. The final report counts
the pieces asked for again and those recovered.

While the imagery flows, a piece much later than the others is asked for a second time at once,
and the first answer wins. "Much later" is measured against the line itself: twice the time most
pieces took, and at least a second. Until 1.2.1 it was a second for every line, and on a slow line,
where every piece takes longer than that, nearly every piece was asked for twice and the line
carried half of what it could (a source at 0.3 MB/s, 2026-10-28).

**What a build really wrote and downloaded.** The final report in Works says, for each step and
in total, how much the build wrote on your disk and how much it downloaded: measured as it ran,
not estimated. A step taken from the data folder counts nothing, and neither does a link to what
the folder already holds (the tile's folder links to the images instead of copying them). What
is written includes the image pieces and relief files kept for later builds, and OpenStreetMap's
library index the first time it is read.

**What the Plan counts after an update.** When a new version only writes the X-Plane terrain of
your tiles differently, the images already prepared are kept as they are, and the Plan counts
only those that are not, and each step to run counts what it wrote the last time: *Build again…*
of tiles built before an update asks for the space it will really use, not for every image a
second time. When the new version also changes the map, the terrain and the water masks that
follow it are made again, and the Plan goes by your tile's last build with the same settings:
what your data folder holds is counted as reused. While it works this out, the Library shows a
spinner and *Working out the cost…* beside the tiles picked.

**When the disk may run short.** The Plan and *Build again…* say so, in amber, but never refuse
to build: the figure is an estimate. If the disk does fill up during a build, the build stops
cleanly with *Not enough disk space*, nothing it has done is lost, and started again once you
have made room it carries on from where it stopped.

**Progress and time left.** The percentage and the time left on the Works screen cover the whole
build, the OpenStreetMap downloads included. Each step weighs what it usually costs, the imagery
most of all. The download time starts from the speed your connection showed on your last builds
(read from their reports, the latest ones counting most), and the estimate corrects itself with the
speed the build actually shows, moving smoothly rather than jumping. A step reads *running* only
while it works, and *waiting* when part of it is done and the rest waits for its turn. A step far
past its usual time that has stopped moving says *longer than usual*, and the time left then reads
*longer than expected* rather than a range it can no longer keep. A tile's Vectors step once sat at
10 % for twelve minutes on a large airport while the time left still promised a few (2026-10-19).

**Every bar means something.** A step that counts what it does fills its bar with that: the map
layers received, the megabytes of a relief file, the images done. The steps that count nothing,
the meshing of the terrain, the coast masks, the writing of the X-Plane terrain, fill it with the
time they have run against the time they usually take on your computer, which OrthoStudio XP
learns from your builds: steadily, then slower if one takes longer than usual, never full before
it has ended. Terrain used to sit at 56 % for the forty seconds of a mesh, then jump (2026-09-29).
Hold the mouse over a step at work to read what it is doing, in a small bubble of two lines that
keeps up with it: the step and how far it is, then what it does in words. The system's bubble
blinked at each change of its words, four times a second (2026-10-02).

**Several builds.** One build runs at a time, and takes up to 500 tiles. A build started while
another runs waits in a queue and starts as soon as the one before it ends; the Plan stays open
to choose and queue more. A tile in
a build, under way or waiting, cannot be chosen again until that build ends, and its Library buttons
wait too: the end of the build decides what X-Plane shows of it. Tiles are deleted only between
builds. *Remove from the queue*, on the Works screen, cancels a build that has not started, and
*Quit* cancels the waiting builds with the one running.

**Finding a tile.** Above the list, *Search for a tile* keeps the builds that hold a tile whose
name has what you type, "+49" for every square of that band or "+49+011" for one, and shows the
tiles it found first in each row; in the build on screen, only the rows of those tiles stay. The
build's own numbers, its percentage and its time left, stay those of the whole build. Emptying
the field shows everything again. The Library has the same field above its table, and its headers
sort it: a click on *Tile*, *Imagery*, *In X-Plane*, *Size* or *Built by* sorts by that column in
its most useful order (south to north, the tiles in X-Plane first, the largest first...), a
second click reverses it, and an arrow shows the column the rows follow. The sort is kept from
one visit to the next. When the tiles are in more than one folder, the Library writes under each
tile the folder it is in: *Workshop* for the data folder's own tiles, else the folder itself
(`~/Ortho4XP/Tiles`, `D:\Tiles\Alps`), and a *Folder* list beside the search shows one folder's
tiles, each folder with how many it holds. A search that finds no tile in the folder chosen says
how many it finds in the others. It reads the list only, nothing on the disk.

A tile whose folder you moved yourself, with the Finder or the File Explorer, says *Not found*, with
*Find again…*: show its folder, or the folder you put it in, and the Library and every X-Plane of
the computer that showed it follow it there. X-Plane must be closed. Nothing of the tile is copied;
only its roads and forests, a small file left in the folder it came from, join it, so that taking it
out of X-Plane later takes them out too. Put the folder anywhere but inside X-Plane: X-Plane reads
it through a link. A tile on a disk that is not plugged in says *Disk not connected*: plug the disk
in, and it is back by itself; if you put it on another disk, *Find again…* takes it there. Its roads
and forests stayed on the disk away, where X-Plane no longer draws them once it is back: build the
tile again to have them, drawn even if you had turned that folder's roads off in X-Plane. Plug it in
before starting X-Plane: started without it, X-Plane takes the tile off its list, then puts it back
at the bottom, where another pack's mesh may hide it.

Many tiles moved at once are found again at once. *Find tiles in a folder…* at the top of the
Library takes the folder you put them in, or a data folder, whose `tiles` folder it reads, and
finds every tile OrthoStudio XP built there: each tile listed as *Not found* is found again, as
with *Find again…*, and each tile the list no longer knows is put back in it, the source, zoom level
and roads it was built with. The tiles in the workshop's own tiles folder need nothing: the Library
looks there by itself each time it opens, and when the app starts, so a data folder moved by hand
and chosen again in Settings, or a list lost, comes back with its map. A tile put back that X-Plane
does not show is out of X-Plane: tick it, then *Add*. A tile the list already has in another folder
is left aside, and so is a folder inside X-Plane's Custom Scenery or a folder missing files; the
line under the button names them. A tile whose roads and forests were lost on the way, deleted from
the list with *Delete…* for instance, comes back without them, and the line says so: build it again
to have them. With X-Plane open, a tile listed as *Not found* waits: quit X-Plane, then look
again.

**Many tiles at once.** Every tile of the Library has its box, but a tile a build is working on;
a click on a tile's name ticks it too. The
bar above the table does what a row's buttons do, to the ticked tiles on screen that it applies to
(a tile ticked, then hidden by the search, the folder or *Show*, stays ticked and is left alone).
Its buttons stand in three groups, each saying how many ticked tiles it takes: *X-Plane*, *Add* and
*Remove*; *Tiles*, *Build again…* and *File elsewhere…*; then apart at the right end *Remove from
the list…* for the tiles Ortho4XP built (taken out of X-Plane first; their files stay where they
are) and *Delete…* for those OrthoStudio XP built. *Delete…* and *Remove from the list…* ask first, saying
how many and which ticked tiles they leave aside. *Show* beside the search keeps to the tiles whose
files are missing, or to the squares listed twice, an Ortho4XP tile and an OrthoStudio XP one for
instance: tick them all, and one click takes the old ones off the list.

The workshop has a short page of its own, the steps and the limits: [workshop.md](workshop.md).
To file tiles yourself, tick them in the Library (*Pick all shown* takes every tile the search,
the folder and *Show* leave), then *File elsewhere…* and choose the folder, on any disk; the
workshop's own *Tiles* folder brings a tile back into the workshop. A question says
first what will happen: on the same disk the tiles are moved, at once; on another they are
copied, read back file by file, and only then taken out of the workshop, the cache staying there.
X-Plane must stay closed, and tiles are filed between builds. A line shows how far the copy is,
with *Stop*: the tile under way stays where it was. Then the Library and X-Plane follow the tiles
to their new folder, roads and forests included, and X-Plane keeps each line as you left it,
enabled or not.

To build tiles again after an update, without choosing them again in the Plan, tick them in the
Library and press *Build again…*. Each tile keeps its imagery source and its zoom level; the
zones, colours and settings are today's, as if you chose those tiles in the Plan. A question says
first how many tiles, what has to be downloaded and written on the disk, and how many X-Plane
shows; what the data folder already holds is reused (a data folder just changed in Settings holds
nothing yet, so everything is made again there). They are built together, in one build per imagery source,
like the Plan's *Build*: a tile X-Plane shows is built again in its own folder and stays in
X-Plane, updated, and one it does not show stays out.

**Clouds.** The cloud button, on a tile's line in the Library, opens the Plan's map on that tile
drawn as X-Plane draws it: from its own DSF and textures, the sea and the lakes at the share of the
photo X-Plane gives them (nothing of the tile is downloaded). *Quick search* reads it; *Fine search*
reads it a second time in more detail where it is sharp enough for small clouds, with
OmniCloudMask's two networks run by OpenCV on this computer (downloaded once, at your word, about
110 MB); each cloud comes with its shadow when it falls beside it. Every other source covering the
tile is then tried under each cloud: whether it has a picture there, the same photo as the tile
(ArcGIS sells Bing's in many places: never proposed, it would bring the cloud back), clear or
cloudy, and how well its ground fits the photo around the cloud. Under a cloud no source is clear
under, each one, the tile's own too, is also tried at its coarser levels down to ZL11: some show
another photo there, blurred but with no clouds (Esri World Imagery at ZL11, Bing at ZL12, Esri
Clarity at ZL13 over a tropical forest), offered as *Esri · ZL11* and taken only
where no sharp photo is clear; beside a cloud's source, its level can be chosen by hand. Nothing is
ticked for you. A tick
fetches the source's pieces at the tile's own sharpness and freezes them: the map's *After* shows
the tile's textures as X-Plane shows them, and where *Apply* will make one again, the clouds made
from those frozen pieces by the very code *Apply* lays them with, so it is what the texture gets;
laying never asks the source again. Your ticks wait in the tile's list until *Apply*, which changes
the finished tile alone, in a few seconds: in each texture a cloud reaches, only the blocks of
pixels under it are made again, at every level, every other block staying the build's, byte for
byte; the texture as built is kept beside it in the tile's `clouds/` folder (the same file on the
disk where it can be, a copy elsewhere), with the clouds laid in it written beside, for *Restore* to
put back. Inside each cloud the other source's ground takes the colours of the photo around it, with
a soft edge; where it has no picture, nothing is laid. The clouds are no part of the build: a build
of the tile, from the Plan, the Library, Works or the command line, places its own textures, then,
before it says it has finished the tile, lays the clouds again where the texture under each is the
one it was chosen on; another source or level, new images, other colours there, and the photo stays
as built, the cloud still ticked for one *Apply* to replace it again, or for a later build on the
first photo to lay it again by itself (unless *Apply* or *Restore* ran on the tile in between).
Deleting a tile keeps its list of clouds: built again, it gets them back. *Forget the clouds* (or
the bin in the Library's Clouds cell) puts the photos back and erases the tile's list, to start from
nothing.

With many tiles built, tick them in the Library and open the *Clouds ▾* menu of the bar over
the table. *Find* runs the quick search on each tile never searched, several at once (four on a
computer of 32 GB or more; a tile already searched is left as it is, its clouds there to look at):
then open each tile's clouds, tick and *Apply* as above. *Find and apply…* does the same, then
replaces at once the clouds a clear source was found under, without showing them first, a tile
searched before included: it asks first, since the detector sometimes takes pale ground or muddy
water for a cloud, and *Restore the original photos* puts a tile back. *Forget…* forgets the clouds
of the tiles ticked, asked first. A line under the bar says the tiles at work and how many wait,
with *Stop* for all of them; the work goes on while you use the rest of the app. In the Clouds
column, a tile waiting has its cloud dimmed, one at work a spinner, and a quiet badge at the
cloud's right corner counts the clouds found that wait for your look, 0 when a search found none
(no badge: never searched). Quitting stops the searches: the tiles searched keep their clouds,
those still waiting are not searched. A tile *Find and apply…* is stopped on before its *Apply*
is left as it was, and one whose *Apply* could not be done (X-Plane running) says why in its cell.

The search and *Apply* use every core of the processor. On Windows and Linux, *Clouds: half of the
processor* (Settings, For experts, This app) holds them to about half of it: they are slower,
and the computer works less hard, for one that crashes or runs too hot while it works on the
clouds. It is taken once OrthoStudio XP is quit and opened again (closing the window leaves it
running), and every profile shares it. A Mac does not offer it.

A tile filed elsewhere that you build again is built in the workshop, beside the cache, then put
back in its folder in place of the old version: moved there at once on the workshop's disk, copied
and read back on another, the old version taken away only once the new one is in place. Built again
unchanged, it is instant and nothing is copied; after its cache was freed, its images are downloaded
again, and nothing is copied either when they give the same tile. X-Plane keeps showing it from its
folder, its line as you left it, and the Library lists it once, there. Works says how far the copy
is in the Installation cell. If its disk is not connected, the tile is not built, and Works says
why. If you put its folder in the Trash, building it again brings it back to the workshop and into
X-Plane, with its roads; the roads of the folder you threw away go from the overlays pack beside it,
and that pack goes out of X-Plane when no tile's roads are left in it. With X-Plane open it is
built in the workshop but not installed, and the old roads stay: build it again once you have quit
X-Plane. A tile still filed is built all the same with X-Plane open, and put back once you have
quit X-Plane and built it again, which only copies. A tile of the workshop that X-Plane shows is
never rewritten while X-Plane runs: quit X-Plane, then build it again, what was built is reused.
macOS, Windows and Linux do the same.

The workshop keeps the cache of the tiles filed elsewhere, so that building them again is quick.
The *Disk space* tab shows it on a line of its own, with its own box: ticked,
what only those tiles need goes, their data and their downloaded images, and the workshop's disk
gets the room back. Their mesh stays, about 240 MB a tile: a neighbour built again reads it to draw
its shores along their border, which without it were drawn as if that tile did not exist. The tiles
themselves are not touched: they stay whole and in X-Plane, and building one again later downloads
its images again and prepares them. What a tile of the workshop uses
too stays, such as the images astride the border with a neighbour. A tile filed on the workshop's
own disk shares its textures and DSF with the cache, one file under two names: its cache goes all
the same, but those files stay, the tile's own, so their room does not come back and the line does
not count it.

**Tidying the list.** A build that has finished carries a small cross on the top right corner of
its row: it leaves the list, with its progress and its log, and the tiles it built stay where they
are. If it was the build on screen, the next one in the list takes its place. The trash above the
list does the same for every finished build at once. A build still running or waiting has no
cross: stop it first.

**Imagery sources.** Bing Maps and Esri cover the whole world and come first in every list, then
EOX's Sentinel-2 mosaic, the whole world too but at ZL14 at most, light for flying high; EOX
refuses images when asked too fast, and OrthoStudio XP then waits, slows down and asks again. It
serves about 60 images a second and refuses the rest (measured 2026-10-29), so OrthoStudio XP asks
for 50 at most, about 0.5 MB/s: much slower than Bing, whatever your line. Above ZL14 EOX only
enlarges its images, so the airports of an EOX tile are not made sharper than ZL14, whatever the
airports' level in Settings: at ZL18 each would cost minutes for not one more detail. The
other sources are a country's (the Netherlands, Spain, Luxembourg, Japan, the United States): the
list puts first those that cover the tiles you chose, and a source that misses a tile says so,
since its server has no image there. The United States' USGS has nothing sharper than ZL16,
so the Plan offers it up to ZL16. Whatever the source, a level or a zone
sharper than it holds, kept in your settings or zones from before, a tile built again from the
Library, or a zone drawn over another source's tiles, is built at the source's finest: the photos
are the same, without the extra size. *My sources…* adds a source OrthoStudio XP does not ship,
from the address of one of its tiles, tried on one tile first: you add it yourself, and its terms
of use apply to you. It is kept in `sources.toml` in OrthoStudio XP's folder, where you may also
give it `server_req_per_s = 3`: small servers often serve a few images and then block a caller
that asks too fast, and that line is the most requests a second OrthoStudio XP will start. What a
source of yours downloads is kept under its address as well as its name, so if you change its
address, or remove it and add another under the same name, the new address is the one asked.

**Settings.** The Settings screen asks what you want to see in X-Plane rather than naming technical
parameters: how much detail, sharper airports or not, how the coast fades into the sea, which water,
how much photo on lakes, where the relief comes from (X-Plane 12's own, the Copernicus relief at
1 arc-second, the USGS 3DEP at 1/3 arc-second over the United States, the USGS at 1 arc-second
over North America, Canada's lidar or the ANADEM terrain of South America over Copernicus, or your
own file), and whether OrthoStudio XP adds
X-Plane's
roads, forests and buildings. Three presets answer several questions at once; every other setting is
under *For experts*, with its name in Ortho4XP. While *Fade lakes and rivers like the sea* is
ticked there, the photo on lakes and rivers is greyed and says why: lakes and rivers then fade
as the sea does, with no fixed share of photo. With a coast in three steps it stays open, since
that fade takes the share for its middle band. A new install, and *Default values*, start with the
main airports made sharper, the answer the page recommends, where Ortho4XP leaves them as the rest.
The Plan recalls the answers in one sentence before you build, and works out the cost by itself as you choose: disk space, download and time, with
nothing to press first. *Build* waits only when the disk cannot hold the build, and says so.
The photos of the airports made sharper count too: for a tile built before, from their outline in
its OpenStreetMap data; for a tile never built, from X-Plane's own list of airports, their runways
and 250 m around, which comes close (1 037 photos against 1 150 on 18 tiles). Until 1.1.0 the Plan
of a tile never built left them out: 54 photos announced, 114 built (2026-10-15).
Answers count once saved: until then the Settings tab carries a dot, and the Plan and the Library's
*Build again…* say that a build uses the settings saved before.

**Settings profiles.** Settings can be kept under a name, to build some tiles one way and others
another: sharp and with every airfield for the mountains you fly low over, light for the plains you
cross. Change the answers you want, then press *Save as a new profile…* beside *Save*: the bar asks
for a name, and *Create the profile* keeps the answers under it. The settings saved until then stay
in a profile of their own, called *Main* the first time. From then on:

- the top of Settings shows the profile in use, with *Rename* and *Delete*; *Save* says which
  profile it writes into (*Save in "Mountains"*);
- step 1 of the Plan shows the list above the imagery source: choosing a profile there gives the
  build its source, its detail level and all its other settings, which you can still change for that
  build alone. Saving in Settings never changes step 1, even the profile's source or level: when
  step 1 no longer shows the profile's, a line under the list says what the profile holds, and *Use
  them* takes them;
- Works says, beside a build's source and level, which profile it used. *Build again* in Works makes
  the same build again, with the settings it had then; to build a tile with another profile, choose
  it again in the Plan.

Each profile keeps the look of the tiles: the questions, the presets' answers, the photo colours and
every expert setting. What belongs to the computer is the same for all of them: the X-Plane folder,
the data folder, SimBrief, the map data's folder and library, the patches folder, the update check
and the memory a build may take. While answers are not saved, the lists wait: changing profile
then would lose them, so save them or undo them first. Deleting a profile deletes only its settings,
never a tile; deleting the one in use makes another current, and the last one cannot be deleted. A
computer that never keeps a second profile sees nothing of this but the *Save as a new profile…*
button.

**Where X-Plane is.** OrthoStudio XP works with the X-Plane 12 installed on the same computer: it
takes the relief, roads, forests and buildings from X-Plane's own scenery, and adds the tiles to its
Custom Scenery. X-Plane's scenery is in `Global Scenery/X-Plane 12 Global Scenery`, except the
regions of its demo (Maui to Kauai, the coast of Oregon and Washington, south-east Alaska), which
its installer keeps in `Global Scenery/X-Plane 12 Demo Areas` only: OrthoStudio XP reads both, the
first when a square is in both. Until 0.1.11 it read only the first, and said Hawaii's scenery was
not installed to a user who had installed it all. It finds X-Plane by itself, first in the list
X-Plane's installer keeps, then in the
usual folders (`~/X-Plane 12` or `/Applications/X-Plane 12` on a Mac; `C:\X-Plane 12`, or
`X-Plane 12` on the desktop or in your user folder, on Windows). With more than one X-Plane 12 on
the computer it takes the first, names the others in Settings, and the Library says which one its
*In X-Plane* column speaks of: a user installed a tile into an X-Plane 12 they had forgotten,
and found nothing in the Custom Scenery of the one they fly. When it finds none, for example in
a virtual machine whose X-Plane is installed on the host, step 3 of the Plan says so before any
estimate, and its button opens the Settings question *Where is X-Plane 12 installed?*, where
*Choose the X-Plane folder…* opens the Finder's (or the File Explorer's) folder window: nothing is estimated
or built until the folder is known. Live works with the same folder, and its Settings ask the same
question: one answer for both.

**Starting and stopping.** OrthoStudio XP is a program that runs on your computer; nothing leaves
your computer except the downloads of imagery and map data. Open the OrthoStudio XP app to start it:
a window opens saying "Opening OrthoStudio XP…", then shows the page as soon as it is ready. Opened
again while it runs, the app brings its window back rather than opening a second one. *Quit*, at the
top right of the page, stops it, after asking when a build is running. Closing the window does not
stop OrthoStudio XP: the window goes out of sight, its icon stays in the Dock, a build goes on, and
a click on the icon brings the window back where you left it, as does *OrthoStudio XP* in the
*Window* menu, or Cmd+0. **Nothing closes the app but you**:
*Quit* in the page, or *Quit OrthoStudio XP* in its menu, in the Dock's menu or with Cmd+Q, which
all bring the window back in front and ask the same question, telling you when a build is running. Opened in a browser instead of a window,
where there is no icon to show that it runs, it still stops by itself five minutes after its last
page closed, with no build running or waiting.

**A new version.** When a newer OrthoStudio XP is out, a line at the top of the page says so,
Build's and Live's alike. On macOS, Windows and Linux, *Install and relaunch* installs it: a bar
shows the installation while the app is still open, then OrthoStudio XP quits, puts the new version
in place of the old one and opens again by itself, your tiles and settings kept: a few seconds later
on macOS and Linux, and on Windows once its installer, whose progress shows, has finished. While a
build or Live runs, it asks first, as *Quit* does: installing stops them, what is already built is
kept, and X-Plane flies on over the photos already made. *Cancel*, beside the bar, stops it. An
install that did not complete says why on the same line, the next time the app opens, and the old
version is still there. On Linux the new version takes the place of the folder you extracted, under
its name, and opens in your browser as before. Where the app cannot replace itself (an account of a
Mac that is not an administrator's, the Windows zip, a Linux folder you cannot write), the line
links to the release page instead, where you download the installer. *What's new* opens that page
too. *Not now* hides the line until the next version: at once on the page where you clicked it, and
on the other page the next time it is opened. The check asks GitHub once a day at most, and Settings
can turn it off.

**Messages.** On macOS and Windows, the bell in the window's top bar opens the author's messages to OrthoStudio XP's
users, newest first, each with its date, its title, its text and a link where it has one, opened in
your browser; a red dot on the bell counts those you have not read, and opening them reads them for
good. A message may be for some versions only, or until a given day. The app reads them from the
host of Live's mesh every six hours at most, keeps them for a start without network, and sends
nothing about you.

The window is drawn by the web view your system already carries, so the page is the same one a
browser would show. At the right end of the bar at its foot, `− 100 % +` zooms the whole page (Ctrl
or ⌘ with plus, minus and 0 do the same), and `Aa` beside it makes the text alone larger, at once.
The window opens where you left it, the size it had, and in the middle of the screen the first time
or when that screen is no longer there. On Linux the page opens in your browser instead: the web
view a window needs there is built for the distribution's own Python, and OrthoStudio XP carries its
own, so nothing a user installs would reach it. On Windows the window is drawn by Microsoft's
WebView2, which must be version 101.0.1210.39 or later: with an older one, as on a cloud PC whose
WebView2 had not been updated since 2022, the page opens in your browser too, and says how to update
it (Microsoft's installer, run as administrator), which the OrthoStudio XP installer also offers.
The `window` line of *Checks*, at the foot of the page, says so, and the page says it once at the
top. What the engine writes as it works goes to `serve.log`: `~/Library/Logs/OrthoStudio XP` on
macOS, `%LOCALAPPDATA%\OrthoStudio XP\Logs` on Windows, `~/.orthostudio/log` on Linux. It holds how
long each start took, part by part, with anything the page waited for more than a second. It also
holds what every stage of a build is doing, a line per tile every ten seconds, and the end of each
one; `OSXP_LOG_LEVEL=debug` asks for more. The app's launcher also takes a command: running
`orthostudio-xp build --tile +50+008 --provider BI --zl 16` builds from the command line and writes
the whole run to that same file. The app carries its own Python and its two helper programs,
Triangle4XP and DSFTool; removing the app leaves your tiles, cache and settings in `~/.orthostudio`
(and in the data folder, when you chose one).

## 3. What is on the disk

OrthoStudio XP keeps your settings and its lists in `~/.orthostudio` (or `$OSXP_HOME`), and what
takes space in its **data folder**: `~/.orthostudio` too, unless Settings name another folder under
*Where should the tiles and the downloaded imagery go?*, on an external disk for instance.
The status bar names that folder at its right end, and the button beside it shows it in the
Finder, the Windows File Explorer or the Linux file manager: `.orthostudio` starts with a dot,
which hides it in the Finder, and a user looked for their tiles there in vain (2026-09-22).
`~/.orthostudio` may itself be a link to another disk: the Library knows each tile by the folder
the link leads to, and lists it once whether it was built alone or added to X-Plane. A tile built
without installing, then built again with the install, had two rows until 2026-10-05; they become
one when the app starts.

```
~/.orthostudio/
  config.toml      settings;  zones.json  the zones drawn on the map;  sources.toml  your sources
  library.sqlite   the tiles OrthoStudio XP knows (the Library screen)
  jobs/            build journals
  airports.sqlite  X-Plane's airports and the box of their runways, for the Plan's search, its map
                   and its count of the airports made sharper
  update.json      the latest version GitHub named, and when it was asked (once a day at most)
                   and the version *Not now* was said to
  update/          the installer of a new version while *Install and relaunch* installs it, and
                   pending.json, the last install that did not complete and why
  messages.json    the author's messages as last read, when, and those you have read
  page.json        what the page keeps from one visit to the next: the map's boxes, the
                   Library's order, the flight plan of step 1...
  live-page.json   the same for Live's page
  frame.json       the language, the theme, the text size and the zoom of the app's window
  clouds/+46+006.json  the clouds of a tile you looked at: found or outlined, ticked, their source,
                   and those laid in the tile
  models/clouds-detector-1/  the cloud detector (64 MB) and  libs/opencv-<version>/  OpenCV,
                   downloaded once, when you first look for clouds

the data folder (~/.orthostudio unless Settings name another one)/
  chunks/          image pieces downloaded (raw material)          ≈ 0.75 GB per ZL16 tile
  store/           the cache: the result of every step            ≈ 3 GB per ZL16 tile
    orthostudio.osm/  orthostudio.dem/  orthostudio.vectors/       (small)
    orthostudio.mesh/  orthostudio.masks/  ...
    texture.dds/                 the finished textures (nearly all the space)
    tile.dsf/  tile.overlay/  tile.textures/  tile.pack/ ...
    index.sqlite                 what is in the store, and what each result was made from
  tiles/           the tiles ready for X-Plane                     ≈ no extra space
    zOrthoStudio_+46+006/
      Earth nav data/+40+000/+46+006.dsf
      terrain/*.ter   textures/*.dds   orthostudio.toml   tile_settings.cfg   CREDITS.txt
      clouds/          the textures showing replaced clouds as the build made them, the same
                       files on the disk, and the clouds laid in each (<digest>.json): Restore
                       puts them back, the cloud mode's Before shows them (only when a cloud
                       was applied)
                     orthostudio.toml: what the tile was built with (imagery, detail, relief
                     really read, zones, patches), which the Library and the Plan show
                     CREDITS.txt: who the imagery belongs to and what it is given under, so a
                     pack passed to somebody else carries its credit
    yOrthoStudio_Overlays/Earth nav data/+40+000/+46+006.dsf
  work/            build reports and temporary files
  osm/             the OpenStreetMap data downloaded
  mapcache/        base-map images of the page
  clouds/+46+006/  a tile's picture and its clouds' previews, for the cloud mode's map
  clouds/parts/    the clouds' images got from their sources, which Apply and later builds lay
  elevation/  dem/ relief files downloaded when the relief is not X-Plane's, and the ones found missing

X-Plane 12/Custom Scenery/
  zOrthoStudio_+46+006    →  link to <data folder>/tiles/zOrthoStudio_+46+006
  yOrthoStudio_Overlays   →  link to <data folder>/tiles/yOrthoStudio_Overlays
  scenery_packs.ini          the order X-Plane loads scenery in
```

Nothing takes its space twice. The files in a tile's folder are the same files as in the store
(hard links, not copies), and X-Plane sees a link to the tile's folder, not a copy of it.

**Another data folder.** Choose it in Settings, with *Choose the folder for the tiles…*; its disk must be able
to link one file into two places, as the store and the tiles share their textures: APFS or Mac OS
Extended on a Mac, NTFS on Windows, ext4 on Linux. exFAT and FAT32, the format many external disks
come in, cannot, nor can a folder shared over a network or with a virtual machine, whatever its
disk's format; each tile would take three times its space there, so such a folder is refused. For
a shared folder, the answer is a folder on the computer's own disk, never formatting the disk.
Typed, the folder is a full path (`E:\OrthoStudio` on Windows, not `E:` alone) to a folder that
exists: one not made yet is refused with the advice to make it first, and one whose disk is
unplugged with the advice to plug it in. A hard disk works, more slowly than an SSD: a build reads
and writes thousands of files at a time. OrthoStudio XP writes the downloaded image pieces without
forcing each one to the disk, and checks them whenever it reads them back (a damaged one is
downloaded again); on a hard disk under Windows, forcing every file made the images several times
slower (measured 2026-09-28). The textures and their small `.ter` files are not forced one by one
either: a tile's are forced as a group before the tile is handed to X-Plane, so X-Plane gets no
file a power cut could still spoil, and a build that follows one cut short by a power cut, a
crash of the system or a disk unplugged first checks what that build wrote since its last tile,
and makes again what did not reach the disk whole; Works counts the files as they are checked, a
matter of seconds on an SSD and of a minute or more on a hard disk. If the program itself is
stopped by force or crashes, its helper processes end with it rather than staying in memory, and
the build it was making is listed again in Works when it starts again, marked as stopped, with
*Build again* to go on from what it had built. A file another program holds at that moment
(an antivirus, a sync tool) cannot be forced under Windows: the tile goes on all the same, the
log names the file, and the next build checks it. At the start of the app, the Library reads nothing
of the tiles but their folders: a tile's size, its colours and what it was built with are
remembered, and read again when the tile is built again or changes, which is checked in the
background; a size not known yet shows no figure a moment while it is measured, and the store keeps
its own size up to date (on a hard disk the Plan and the Library waited minutes for these figures). The program itself starts faster
from an SSD.
Nothing is moved: the tiles built before stay where they are and keep working in X-Plane, and the
next ones go to the new folder, *Build again* included: it builds the same tiles with the same
choices in the folders Settings name now (the data folder, X-Plane's, the patches'), and while the
data folder's disk is unplugged it says so and starts nothing, as a new build does. Each folder has its own `yOrthoStudio_Overlays`, which Custom
Scenery lists as `yOrthoStudio_Overlays_2` (then `_3`...) when X-Plane shows the tiles of two
folders at once, so every tile keeps its roads, forests and buildings. A tile built again into the
new folder takes the place of its old build in X-Plane, and the old build stays in the Library,
where it can be deleted. When the disk is not plugged in, the status bar says so, the page's map
still shows without keeping its images, and nothing is estimated or built: nothing is written on
the computer's own disk instead. Unplugged during a build, the build stops and *Works* says just
that; plugged in again, everything reads it at once, and *Build again* goes on from what was done,
with no restart of the app. Pulled out at the very moment the cache's index is read, it can also
close OrthoStudio XP at once (the index's shared memory, which SQLite maps from that disk, is gone):
plug it back and open OrthoStudio XP again, nothing is lost. Should the cache's index itself be damaged (a disk that failed),
*Disk space* and the Plan say so, and emptying the store folder starts it afresh: the tiles are not
in it.

`tile_settings.cfg` lists the settings the tile was built with. The tiles Ortho4XP built keep their
own folders, `zOrtho4XP_<tile>` and `yOrtho4XP_Overlays`, which OrthoStudio XP never writes into.

**Before building a tile again.** When a square you choose is already built, step 1 of the Plan
says so, "+46+007 already built", with what it was built with folded under it, as in the Library.
What a build now would change is never folded: another imagery source, another detail level or
other colours, said in yellow under the tile's line, and the square's chip turns yellow too, so
the one a build would change is found at a glance among the chosen squares.

**The colours of the photos.** *Are the photo colours right for you?* takes aerial imagery as the
source delivers it, tones it down a little, a lot, or by your own numbers (brightness, contrast and
colour, under *For experts*). It is applied when the textures are encoded, which is the last step
that reads the downloaded images: changing your mind builds the tile again **without downloading
anything**, in about 15 s for a ZL16 tile. A user of the X-Plane.Org page asked for it after editing their
screenshots by hand (2026-09-18).

**Colours square by square, and zone by zone.** Settings answers for everything you build; step 1
of the Plan sets the colours of the squares you chose (with the same sliders and the same preview);
and a zone drawn inside a square can differ again in its own polygon. Each level inherits the one
above until it names its own, and a zone's colours are applied **to the ground it covers**, with a
soft edge of about forty metres so the join does not show: a zone of any size does what it looks
like it does. Changing your mind re-encodes the textures concerned and downloads nothing. **The map shows it**: a square or a
zone with its own colours is repainted where it is, so you judge the result on the ground you fly
over rather than on a thumbnail. Two buttons undo a choice: *Give the colours back to Settings*
clears everything, and *Go back to the colours already built* gives each square the colours of the
tile you already have on the disk -- the Library says which tiles no longer match, and this is how
you agree with them again without building anything.

**The grain of the ground.** Seen from very low, a photo is blurred: at ZL16 a pixel covers about
two metres of ground. Under *For experts*, *Light and ground*, *Fine ground detail at very low
height (decals)* has X-Plane lay a decal over it: a small image of grass, shrubs or stones repeated
on the ground and mixed with the photo according to its colours, unseen from higher up. *Ground
decal* chooses which one among those X-Plane 12 ships: Ortho4XP's `maquify_2_green_key.dcl` by
default (shrubs on what is green, stony dirt elsewhere), `grass_and_stony_dirt_1.dcl` for rough
grass instead of shrubs, or any other of the list the setdecal tool offers, less five names X-Plane
12 no longer has. Every terrain file of a tile names its decal, or none, and that line is all
setdecal changes; OrthoStudio XP writes it the same way. Turning the grain on or off, on the sea
too, or choosing another decal reaches the tiles already built at their next build, which writes
their terrain files again and nothing else: no download, no texture encoded again, under a second
a tile. The decal goes on land only unless *Fine ground detail on the sea too* is on; lakes and
rivers never have one.

**The shine of the ground.** With the sun low ahead, X-Plane makes the ground shine. *Ground shine
with a low sun*, in the same group, says how little it does, from 0.5 to 1.0 by tenths: 0.5, the
default, as X-Plane's own ground; 1.0 is the most matte. A new value reaches a tile already built
at its next build, its terrain files alone written again. The water keeps X-Plane's shine. Live
has the same choice in its own settings ([live.md](live.md#ground-shine-with-a-low-sun)).

**Towns at night.** *Night textures*, in step 1 of the Plan ([build.md](build.md) says what they
show), gives the tile Live's night lights, in its `textures_night` folder, made while the photos
download. They follow the strength of Live's *Night lights* as soon as it is saved, *No*
included, without building the tile again. A tile already built gets them, drawn the same way,
from the Library's *Night* menu, and *Remove night textures* takes them out; the rest of the tile
is not touched, and *Build again* keeps that choice. It waits while a build runs. Cut short (the
app quit, a crash), it leaves the tile as it was.

**What the map marks.** A square you already have in X-Plane is outlined in green, a square you
chose in blue. A square built and kept in the Library but not in X-Plane (*Build only*, or taken
out of X-Plane with its files kept) is outlined in dashed green; its line in the legend is a box
to tick, to hide them. A square Ortho4XP built, imported into the Library, is outlined in violet
the same way: solid in X-Plane, dashed when not. The colour says who built a square, the line
whether X-Plane has it; each of the four kinds has its line in the legend and its own box, the
squares in X-Plane too (hidden on the map, they stay in X-Plane). The map's own options, borders,
airports and the street map, are under *Show*, which folds away like the zones. The legend folds away with the chevron in its corner, and comes back with its
*Legend* button. Live's map has the same legend, drawn by the same code, with its own lines: how
sharp the textures are, then under *Show* a box for each layer it draws. Each square is framed just inside its own edges, so two neighbours in
different states each keep their own colour. A square both built and chosen, to build it again, keeps its green outline with the
blue one just inside it, and a thin line between them sets both off from the photo. Zoomed out on
the world, where a square is too small for both, it stays green: the map then shows which tiles
you have.

**How sharp is what you see.** The first line of the legend says what the map in front of you is
worth on the ground: *This view: Standard, about 2 m per pixel · ZL16*. It is the same scale a
build works in, so you can zoom the map until the photo looks the way you want your scenery to
look, read the level it names, and ask for that one. Below the levels a build offers it gives the
ground size alone.

The map zooms as deep as a build goes, ZL19, and no deeper. Some sources stop sooner, EOX at
ZL14: the map still lets you zoom past that, which is handy for clicking precisely, but it is then
enlarging the last photo it downloaded, not fetching a sharper one. The line says so, and names
the best that source really has, so you never ask for a level your source cannot give.

When the source you chose has nothing where you are looking, a yellow line at the bottom right of
the map says so once the view is drawn. A country's source outside its country says "Netherlands ·
PDOK does not cover this view.", the same at every zoom; a source with no photo this deep here,
like Esri Clarity past ZL18 over France, says "No imagery received". A source whose server
refuses your connection says that instead, "access denied": Esri's servers may block an internet
address for a while after a great many downloads, and another source works meanwhile. A build over
squares a source does not reach is refused outright, with the squares named.

**A street map, if you want one.** The legend has a box that swaps the aerial photo for
OpenStreetMap, to read towns, roads and names before choosing a square. The map comes from
OpenFreeMap, a free service that renders OpenStreetMap without a key; OrthoStudio XP serves it
through its own engine, so nothing on the page talks to another site, and what is downloaded is
kept in the map cache. The renderer it needs is loaded the first time you ask for the street map,
not before.

**Airports on the map.** The legend has a box for them: OrthoStudio XP knows about 39 000
aerodromes and draws those of the view, with their ICAO code, over the photo. Only the fields that
have a real code are drawn; the rest carry an identifier of X-Plane's own, which says nothing to a
pilot. It costs no download, the
list travels with the app, and it answers the question the aerial imagery often does not: is the
field I want inside this square? They appear from zoom 8 in, where there are few enough to read.

**The squares of a flight plan.** With your SimBrief name in Settings, one button in step 1 reads your last
flight plan, with the departure and arrival procedures it holds, so the line is the one you will fly.
The engine joins its points by great circles and chooses at once every square within the airport
field's radius (15 km unless you change it) of the departure, of the arrival and of the whole route:
a square seven kilometres beside the route is seen from the aircraft. The map is brought to the
route and draws the very line the squares were counted on; *Recenter* brings it back there once you
have moved away. The departure and arrival start at the
level of step 1 and the route at ZL14, the ground you fly over rather than land on; each has its
own list, and a tick before the route leaves its squares out if you want the two airports alone.
Squares X-Plane has no scenery for, open sea or a region not installed, are left out, since a
build would stop on them, and a route longer than one build takes stops at a square the box names.
A square of open sea you choose by hand is left out too: X-Plane has no scenery there and draws its
own water, with its depth, which a tile of photos would only make worse. The Plan says which, in a
line of its own, and builds the others; open sea alone has nothing to build, and the Plan says so.
A square with land whose region of X-Plane is not installed still stops the build, as before.
*Delete the flight plan* takes it away with its squares; those you chose by hand stay. The plan is
kept until then, in `page.json`, with your levels and the squares you took out, and its squares are
computed again at each visit, so a new version's rules apply to it. Only your name goes to
simbrief.com, only when you press the button. *Open a flight plan…*, beside it, takes a plan file
instead, saved by Little Navmap (`.lnmpln`) or exported for X-Plane (`.fms`), which Little Navmap
and most planners write: the same squares, the same line, nothing sent anywhere. The dialog opens
where Little Navmap last saved a plan the first time, then where you took the last plan from.

**Choosing many squares at once.** Hold Shift, press the mouse on the map and draw a rectangle:
every square inside it is chosen as you go, and drawing back the other way lets them go again. If
you start on a square already chosen, the rectangle takes them out instead. A line says how many
went in or out. A Shift+click without moving still puts a point of a free shape, as before.

**A zone alone builds nothing.** A build makes whole tiles -- that is how X-Plane cuts its scenery
-- so a zone drawn where no tile is chosen simply waits: it is saved with the others, its row says
*outside the selected tiles*, and *Add N tile(s)* beside it chooses the tiles it falls in. Nothing
is chosen for you: a zone can cover several tiles, and each tile is a download.

**Many zones.** The list of step 2 shows the zones of the tiles you chose, and the line under it
says how many others there are, with *Show them*: a helicopter pilot with a zone per landing site
sees those of the square being built, not all of them. The others stay on the map and are kept. A
zone you draw or click on the map is listed wherever it is. The order of the list still decides
where two zones overlap, and the arrows move a zone among those shown. The trash above the list
deletes the zones it shows, never those out of sight.

**Your own elevation files.** Many countries publish lidar surveys far finer than the worldwide
data, and enthusiasts republish them square by square (Sonny's models of Europe, for instance).
Settings' *Do you have elevation files of your own?* takes the folder they are in: each tile takes
the file of its own square from it, at any resolution, subfolders included. The files must be named
after their square, as the SRTM data are: `N47E011.hgt`, or `.tif`. If you keep several sets of the
same place, 3", 1" and 0.5" for instance, the finest file is used for each square, and a file finer
than the relief under it raises the whole tile rather than being read at the coarser step: what you
downloaded is what is built. The finest wins the other way round too: where the relief you chose is
sharper than your file, as the United States relief at a third of an arc-second is against a file
of one second, the relief answers and the report names the file it left aside. Tick *Use my files
even where they are coarser than the relief above* to have your files first on every square they
cover, whatever their resolution: they are then smoothed between their points over the finer grid,
not repeated in steps. In the Library,
*Built by* unfolds what a tile was built with: its *Relief* line names the file of yours the tile
stands on, "with your file N50E011.hgt over it", or says why it was not used, "93 m between
points, where Copernicus has 31 m". Where your folder has nothing, the relief you chose stays in charge, so
a collection that covers one country is no trouble. Change a file and the tiles that use it are built again; the rest are not. A single file
works too, under *My own elevation file*, and writing `{latlon}` in its path where the name of the
square goes (`/my-relief/{latlon}.hgt`) makes it one file per tile without naming a folder.
Whatever its size, a file is read at its own resolution, a lidar square at 4 m of 754 million points
included, as long as the computer has the memory: the mesh holds the relief twice, so such a square
asks about 6 GB, as it does of Ortho4XP. A file too big for this computer is refused with the
numbers, and Works says when a file of your folder could not be used, or had to be laid on a
coarser grid for want of memory, and which relief answered instead. A relief that fine also makes
the mesh finer: if it reaches the budget of triangles (*Maximum triangles per tile*, in the
advanced settings, 3 million by default, up to 5), Works says so.

**Lines that almost touch.** OpenStreetMap sometimes draws two shores, or a runway outline twice,
a few millimetres apart without joining them. Left that way, the mesh fills the sliver between them
with hundreds of thousands of needle-thin triangles, and X-Plane can stall while it lays an
airport's painted lines over them (Tokyo, `+35+139`, did with OrthoStudio XP 1.0.1 and with
Ortho4XP). A point closer than 5 cm to a line it does not end is therefore put on that line,
unless that would make two separate shores of the same water touch: the mesh looks the same,
without the needles, and a tile with no such point is built exactly as before.

The same slivers fooled the marks that say what each part of the mesh is. Each runway, lake or
flattened road gets one point inside it that tells the mesh "runway here", and the mark spreads
from that point until the outline stops it. At Haneda, where OpenStreetMap draws two runways twice,
one such point fell a millimetre outside its sliver: the whole of `+35+139` was taken for runway,
so its mountains were never cut finer and kept triangles over a kilometre long, up to a thousand
metres under the summits (Ortho4XP's tile too). OrthoStudio XP puts that point at least 10 cm
inside what it marks, and a sliver thinner than 20 cm gets none: elsewhere the tiles do not change.

**Airports and water.** X-Plane lays the pavement of its airports on the ground the tile gives
it. Where OpenStreetMap has water inside an airport, the bridges and piers of an airport built over
the sea, a canal under a runway, an aerodrome in a tidal bay, that pavement sank under the water's
surface (Tokyo Haneda's taxiway bridges, in Ortho4XP's tiles too). Much as XPME does, OrthoStudio
XP turns into land the water inside the aerodrome OpenStreetMap draws that its runways, taxiways
or aprons touch: the bridges are dry, and the photo of the place stays on the ground. A lake inside
an air base's fence that no runway touches stays a lake, a seaplane base keeps its water, and
elsewhere a tile comes out as it was.

**Hand-made mesh patches.** Under *For experts*, *Folder of hand-made mesh patches* takes a folder
of yours, with one directory per tile: `+46+006/my-relief.patch.osm`, the files JOSM writes. A patch
published for Ortho4XP fits as it is, with the tree it comes in
(`Patches/-20-050/-20-044/SBCF.patch.osm`): name that folder, or its `Patches`, or the tile's own
directory, whichever you have. *Choose…* opens the folder dialog; left empty, OrthoStudio
XP reads its own `patches` folder, `~/.orthostudio/patches`, which it makes empty when it starts
so that there is somewhere to drop them. A tile that has a
directory there is built with its patches, and editing a patch builds that tile again by itself; a
tile without one is built as before. *Build again* reads the folder Settings name at that moment,
after a restart of the app too. Settings names the tiles the folder has patches for, the Plan
says which of the tiles you chose will be built with them and which files, and the report of a build
lists the tiles it built with patches.

**With XPME, AutoOrtho or Ortho4XP tiles.** For each square X-Plane shows the ground of one pack
only: the OrthoStudio XP tile, listed above XPME, AutoOrtho and the other base meshes. But it draws
the roads, forests and buildings of every active pack that has the square, and XPME's, AutoOrtho's
and Ortho4XP's overlay packs have theirs: on such a square they come twice. The Library says so,
and one click leaves those roads to the other pack for these squares: OrthoStudio XP puts its own
aside in the tile's folder, where X-Plane does not read them, and touches nothing of the other
tool's. If that pack is switched off later, the Library says the square has no roads any more, and
one click takes OrthoStudio XP's back. The choice stays when the tile is removed from X-Plane, added
back or built again.

OrthoStudio XP does not need Ortho4XP: it never runs it and a build never reads an Ortho4XP folder.
It downloads its own OpenStreetMap data and elevation files. The only time it looks into an Ortho4XP
folder is when you import the tiles Ortho4XP built there, from the Library (*Find tiles in a
folder…*, which asks for the folder) or with `osxp import-ortho4xp <folder>`. The folder is
Ortho4XP's own, the one holding `Ortho4XP.py`, where its `Tiles` and the build folder it remembers
are read, or any folder holding ortho tiles, whatever it is called, such as a disk they were built on: a
user's `M:\XPTilesZL14` was refused until 0.1.14. They are listed beside
yours, can be installed and compared, and nothing is written into that folder. *Remove from the
list* takes an imported tile off the list again (once it is out of X-Plane), and leaves its files
where they are.

In `scenery_packs.ini`, OrthoStudio XP puts the overlays just above the photo tiles, both below
custom airports and object packs (such as simHeaven) and above the base meshes; with Live's
"Live everywhere", a new tile goes under Live's line (unless it goes right above an imported
Ortho4XP tile of its square, listed above Live's line by hand). Before its
first change it keeps the original as `scenery_packs.ini.bak`, and before every change the previous
version as `scenery_packs.ini.osxp-previous`.

## 4. Why a cache

Every result in the store is filed under a fingerprint of everything that produced it: the
settings, the input data, the version of the rule. A step whose fingerprint is already in the
store is not run again.

- Building an unchanged tile again takes a few seconds: every step is "already done".
- Changing one thing, a sharper zone around an airport for instance, runs again only the steps
  that depend on it: the textures of that zone and the assembly, not the relief.
- Image pieces already downloaded are never downloaded again, even for a different build.

Most of the time OrthoStudio XP saves in real use comes from here, where tiles are built, adjusted
and built again.

## 5. What stays after each action

| Action | Tile folder and X-Plane link | Cache (`store`) | Image pieces (`chunks`) | Relief (`elevation`) |
|---|---|---|---|---|
| Build | added | results added | pieces added | cells added |
| Remove from X-Plane (Library) | the link goes, the folder stays | stays | stays | stays |
| Add to X-Plane (Library) | the link comes back, at once | stays | stays | stays |
| Delete (Library, `osxp uninstall --delete`) | everything goes | what only this tile needed, unless used in the last 10 minutes | stays | stays |
| `osxp clean` | - | what no tile on disk needs, unless used in the last hour | stays | stays |
| `osxp clean --images` | - | same as `osxp clean` | emptied, with the map cache, but for the pieces of the tiles filed outside the workshop | stays |
| `osxp clean --relief` | - | same as `osxp clean` | stays | emptied |
| `osxp clean --filed` | - | same as `osxp clean`, and the cache of the tiles filed outside the workshop | theirs go | stays |
| `osxp clean --apart` | - | same as `osxp clean`, and the cache's copy of the images of the tiles on another disk or partition | stays | stays |
| `osxp clean --compact` | - | same as `osxp clean`, and the second form of the relief and the mesh: the cache keeps one form from then on | stays | stays |
| `osxp clean --all` | - | everything no tile on disk needs, however recent, the cache of the tiles filed outside the workshop, and the cache's copy of the images of the tiles on another disk | emptied, with the map cache | emptied |
| Free space (Disk space) | - | everything no tile on disk needs, however recent; what is used to rebuild the tiles filed elsewhere, the textures kept here of the tiles on another disk, and the data kept for older versions, each if you tick its box | emptied with the map cache if you tick the box, those of the tiles filed outside with their own box | emptied if you tick its own box |
| Clear the job list (Works) | stays | stays | stays; only the finished jobs' progress and logs (`jobs/`) go | stays |
| Remove one build from the list (Works) | stays | stays | stays; only that build's progress and log go | stays |

The delays protect a build that may be running at the same time, in the page or in a terminal: it
could still need a result it used a moment ago. *Free space* and `osxp clean --all` have no delay,
so they refuse to run while a build is in progress.

Deleting the downloaded images or relief changes nothing in the tiles, and costs nothing while
nothing has to be made again: a tile built again the same takes its textures and its relief back
from the cache, and downloads nothing. The images are downloaded again when a tile makes its
textures again at the same level: other colours, for the tile or a zone; a tile you had deleted;
another terrain for the tile (relief, water, coast, roads), all its photos, inland too, even
where every texture comes out the same; an update of OrthoStudio XP that makes the textures
differently. Another
level of detail or another imagery source needs new images whether these were deleted or not. The
relief is downloaded again only when a tile's relief must be worked out again: another relief in
Settings (its source, the small holes, your own file), a tile you had deleted, an update that works
it out differently. *Disk space* lists these cases under each box.

The store folder holds your tiles' images and DSFs too: on the workshop's disk a tile and the cache
share each of those files, one file under two names, which takes its room once. A file manager that
measures the folders one by one counts them twice, and the store folder then looks about as big as
the tiles again. The Library counts them once, in the tiles' sizes, and *Data kept* in the status bar
and *Disk space* show only what the cache adds; *Disk space* says by how much a file manager shows
the folder larger, under *Why does the Finder show more?*. Deleting those files by hand frees nothing while the tile is
there, and the cache would believe it still has them: use *Free space…*. A tile copied from another
disk, or whose cache was freed and made again, has its own copies, which do take their room.

A tile on another disk or partition than the cache holds its images as files of its own, the ones
X-Plane reads: no file can have a name on two disks. The cache keeps a second copy, so that
building the tile again takes them as they are. *Disk space* offers that copy in a box of its own,
*Delete the textures kept here of the N tiles on another disk*: ticked, the cache's copy goes, and
the tiles keep theirs. Building one of them again then makes its textures again from the
downloaded images: nothing is downloaded, and the textures come out the very same (measured on a
tile at ZL16 with 213 images: 9.8 s with the cache on the Mac's own disk, 42 s in a workshop whose
cache is on an external USB disk, every image identical to the byte, 2026-10-23). Its tracing,
mesh, relief and DSF stay in the cache. If you delete the downloaded images too, at the same time
or later, there is nothing left to prepare the images from: that build downloads them again, and
the provider may have changed them since, as the words under the box say. A user had moved their
`tiles` folder to another partition with a link, for room: every image was then on both, 358 GB
twice, and the cache filled the disk the move was to free (2026-10-23).

The cache counts on its own files only. It keeps nothing of where a tile's copies are, and takes
nothing back from them: a tile is yours, and you may move it, retouch it, unplug its disk or delete
it. A version for a few days of 2026-10 let the cache's copy go without being asked and took the
images back from the tile; a review found cases where a build ran from a copy that was no longer
there. A tile's folder is now never written from a source that has gone: a build whose results in
the cache were deleted meanwhile by another program (a terminal's `osxp clean` beside the app)
stops before touching the tile, which stays as it was.

The relief and the mesh of a tile are kept in two forms, OrthoStudio XP's and Ortho4XP's
(`Data<tile>.alt`, `Data<tile>.mesh`), the same numbers: the second is the one the versions before
this one read. Together they took 90 GB and 272 GB of a user's 1.1 TB cache, at ZL14 with a dense
mesh. *Disk space* offers to keep one, in a box of its own, *Delete the data kept for older
versions of OrthoStudio XP*: ticked, Ortho4XP's form goes, and the tiles built after keep
OrthoStudio XP's alone. Nothing is built again: the DSF reads the mesh's other form exactly as it
read the text, number for number, and comes out byte for byte the same. The note under the box
says what it costs: a version before this one, reinstalled one day, turns the data folder away as
it opens, before it builds anything. Going back to one means deleting the `store` folder inside the
data folder (README, *Getting started*): the tiles stay whole and in X-Plane, and that version
calculates everything again to rebuild one, without downloading the images again unless they were
deleted. Once done, the box stays ticked.

A tile of the workshop shares its photos and its DSF with the cache: one file under two names,
which takes its room once. A tile brought back from another disk, filed back or moved by hand,
arrives with copies, and holds them twice on the workshop's disk: *Disk space* says how much on a
line of its own, and every *Free space* makes each of them one file with the cache's again,
whatever the boxes, once both are read the same; a photo you retouched stays as it is. A build
does the same when it finds a photo of the same bytes in the tile.

Deleting a tile keeps its image pieces and its elevation cells on purpose: building the same area
again then skips the download, which is most of the time. The relief has its own box because it
weighs much less and comes back much faster: 40 MB a square from Copernicus, against 800 MB of
imagery at ZL16. To give everything back, tick every box of the *Disk space* tab and use *Free
space…* (it shows the sizes and asks first), or from a terminal:

```bash
osxp clean --all --dry-run   # says what would be freed, deletes nothing
osxp clean --all
```

Only the tiles still on disk are kept, with what they need. A tile built after a full clean
downloads its image pieces again.

## 6. Flying without tiles: OrthoStudio XP Live

From 2.0, OrthoStudio XP has a second way to get ortho in X-Plane: OrthoStudio XP Live
downloads the imagery while you fly, as AutoOrtho and XPME do, with no tile to build first, but
with no virtual disk between X-Plane and its textures: it builds them beside X-Plane as ordinary
files, so X-Plane waits only while a flight or a new location loads, never while you fly. At its
first start the app asks what you want to do, build your tiles or fly now with Live, and remembers
the answer; both are in its one window, Build | Live at the top. Its full guide, with a measured
comparison with XPME and AutoOrtho and why it has no zoom by flight level, prefetch or waiting
settings, is [live.md](live.md).

For a flight:

1. In Live's tab, choose the imagery source and the zoom (Live builds it whatever X-Plane's texture
   quality; below Maximum, X-Plane shows it less sharp, and the window says so under the zoom);
   optionally, type the departure and click
   Prepare, which builds the ground there before X-Plane loads the flight and brings the map
   there. Then click Start Live.
2. Start X-Plane (Live's Start X-Plane button), choose the flight and click Start Flight. X-Plane
   waits on its loading screen until the ortho around the aircraft is built: at once after a
   Prepare, a few seconds where you have flown before, a minute or two the first time in a new
   area. A photo that does not come is waited for and asked again, then replaced by the zoom
   below's: a hole only where even that does not come.
3. Fly. Live builds the textures ahead of the aircraft, and X-Plane never waits for it in flight.
   A new location chosen in flight from the Flight Configuration screen waits like a start: Live
   pauses X-Plane there, with its own loading window, until the ground is built. In cruise, Jump
   ahead (the Flight card, or X-Plane's Plugins > OrthoStudio XP Live) moves the aircraft to 10 NM
   before the SimBrief plan's top of descent, a point of the plan (listed with the minutes to
   each), or some minutes along the route (10, 30 or 60 in the menu): X-Plane waits as at a start
   until the ground there is built, then the aircraft is there, its height, speeds and attitude
   kept, on the route's track, and in a ToLiss Airbus Live makes the DIRECT TO to the plan's next
   point in its FMS (above 10,000 ft, never while an online network's client is loaded; see
   [A jump in flight](live.md#a-jump-in-flight)). Pause, beside Stop, rests Live in flight: it
   first finishes what X-Plane will show on the ground it has loaded, then downloads and builds
   nothing but what a turn needs there, X-Plane showing its own scenery where it loads new ground,
   until Resume or a new flight; where X-Plane's own scenery is not installed around the aircraft,
   the pause waits and Live goes on, so that the flight does not stop (see
   [A pause in flight](live.md#a-pause-in-flight)).
4. Quit X-Plane, then click Stop: Live unchecks its scenery in X-Plane's list, where it is. Its
   small plugin stays in X-Plane, idle without Live.

Live lists its scenery the first time at the bottom of X-Plane's list, right above the first mesh,
and moves it after that only when you change "Your own tiles": moved by hand or with xOrganizer,
it stays there.

At night Live lights the towns on its photos, street lamps and windows along X-Plane's roads: it
makes these lights from two hours before sunset in X-Plane, and X-Plane shows them from dusk.
Soft, Normal, Strong or No in its Settings (the guide's "Towns at night"). Those made are kept for
the next flights, on Windows compressed, in more than ten times less space.

Live lays its photos on X-Plane's own mesh, or on its own mesh of the world (**Mesh** in its
Settings, below). Its own comes by region (Europe, North America...), downloaded before flying
from its Settings tab (**Install**), a few megabytes a square, as many squares at once as your
line takes. On it, Live flies on the regions on the disk; where none has a square,
another mesh you have gives it (AutoOrtho's regions, a folder of another tool's), else X-Plane shows its own scenery there, and
Live says which region to install. A region downloaded while Live runs comes into
Live's scenery at its next start with X-Plane closed. Live always takes the server's latest mesh: when squares are made
again there, the region says « Update: 800 MB » and its **Update** downloads only those, and
installs them as it ends when Live is stopped and X-Plane closed, the window counting the squares; a
square X-Plane may be reading is never replaced while it runs: its new file waits (« Update ready »)
and takes its place at Live's next start with X-Plane closed, counted the same way. A region clicked
while another downloads waits in a queue and starts as the one
before ends. Stop, or quitting the app, stops the download and empties the queue; the region goes on
from there the next time you click it. Live's own mesh comes first, on every square its regions
have, unless another tool's mesh of a continent or the world is chosen as the mesh: then that one
comes first wherever it has a square, in AutoOrtho's format or in XPME's (nothing is written in
the other tool's folder), and its overlay pack, if it has one, gives its roads, forests and
buildings. AutoOrtho's regions, then other tools' meshes, give the squares it lacks. Those come from
folders listed in the same tab in an order (where two have a square, the higher one gives it), and
on the squares clicked on its map, put in front of Live, that mesh instead of Live's own, with
Live's photos; AutoOrtho's whole mesh is kept by choosing its folder as the mesh. Your own tiles
come first: where you built one, X-Plane shows it, and Live builds nothing there. A mesh without its
photos (AutoOrtho's, XPME's) checked above Live's line in X-Plane's list without its tool has none
there, and X-Plane stops on it: Live says to uncheck it and choose its folder under "Mesh" or "Other
meshes" instead.

On X-Plane's own mesh (the first of **Mesh**'s three choices), X-Plane's relief, airports, roads, forests
and buildings lie under Live's photos, each square made on your
computer from the scenery X-Plane has as you fly towards it, nothing downloaded for the mesh. The
photos then stop at X-Plane's shoreline, or with Soft banks fade into its water through Live's
masks, the sea's too, downloaded for each square as you fly (about 1 MB a square, kept and deleted
with it). At a start, the squares round the departure are made several at once, and X-Plane
waits on its loading screen until every square it shows and every texture there is built: its
loading panel counts the squares being made, then the textures. A region of Live's on the disk
fills the squares X-Plane's scenery lacks, and the Settings say when X-Plane's scenery lacks
continents, some (the
map shows in red where there is no mesh) or all, nothing when every continent is there. The squares made count
in Live's disk space with the textures, those used longest ago deleted first when room is needed
and made again when flown over. Live chooses once, when its window opens or a setting is saved
where it sees your disks and X-Plane: its own mesh where regions of Live's or of AutoOrtho's are
installed, else X-Plane's. The choice applies at Live's next start with X-Plane closed.

What it keeps is in its own folder, `~/.orthostudio/live` unless its settings name another, apart
from the data folder:

```
~/.orthostudio/live/
  pack/            the scenery X-Plane reads while Live runs (z_osxp_live in Custom Scenery)
  chunks.sqlite    the imagery downloaded, kept so as not to download it twice
  regions/         Live's own mesh, by region: the squares downloaded, 4 to 42 GB a whole region
  overlays/        the roads, forests and buildings of Live's squares
```

The textures and the imagery share one disk space, 20 GB by default, set in Live's Settings tab:
past it, Live makes the textures seen longest ago coarser and drops the imagery used longest ago.
The same tab deletes the textures (built again when flown over) or the imagery (downloaded again
when needed), and each region has its own Delete. `enabled = false` in `~/.orthostudio/live.toml`
switches Live off.
