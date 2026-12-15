# OrthoStudio XP Live

Aerial imagery under your aircraft wherever you fly, downloaded while you fly, with no tiles to
build first. OrthoStudio XP Live comes with OrthoStudio XP from version 2.0.

![Live's window in flight near Toulouse: on the left the map, the aircraft at its centre and the textures built around it coloured by how sharp they are, sharper still around the airports; on the right Live's state, the photo source and its zoom, the flight's altitude, speed and position, and the textures being built](images/live/flight.png)

This guide is for pilots: what Live does, what you do, and why it asks for so few settings.

## Contents

- [What it is](#what-it-is)
- [Compared with XPME and AutoOrtho](#compared-with-xpme-and-autoortho)
- [Getting started](#getting-started)
- [A flight, step by step](#a-flight-step-by-step)
- [A jump in flight](#a-jump-in-flight)
- [A pause in flight](#a-pause-in-flight)
- [The window](#the-window)
- [The zoom](#the-zoom)
- [The season](#the-season)
- [Ground grain up close (decals)](#ground-grain-up-close-decals)
- [Ground shine with a low sun](#ground-shine-with-a-low-sun)
- [Towns at night](#towns-at-night)
- [The sea, rivers and lakes](#the-sea-rivers-and-lakes)
- [Imagery sources, your own tiles, roads and forests](#imagery-sources-your-own-tiles-roads-and-forests)
- [The mesh, by region](#the-mesh-by-region)
- [Live's mesh, X-Plane's or another tool's](#lives-mesh-x-planes-or-another-tools)
- [What happens while you fly](#what-happens-while-you-fly)
- [Why there are no zoom by flight level, prefetch or waiting settings](#why-there-are-no-zoom-by-flight-level-prefetch-or-waiting-settings)
- [Where everything is, and the disk](#where-everything-is-and-the-disk)
- [If something goes wrong](#if-something-goes-wrong)
- [Limits](#limits)

## What it is

Live works as AutoOrtho and XPME do from the pilot's seat: you choose a flight anywhere, and the
ground is aerial imagery. The difference is where it sits.

- **No virtual disk.** AutoOrtho and XPME put a virtual disk between X-Plane and its textures (FUSE,
  or an NFS server on a Mac): X-Plane asks for a texture and waits while they download and build
  it. Live stands beside X-Plane: it builds the textures before X-Plane asks for them and puts them
  on the disk as ordinary files. There is nothing to install for it, no kernel extension, no
  driver.
- **X-Plane never waits while you fly.** It waits only while a flight or a new location chosen in
  flight loads, until the ground it shows first is built. In flight a texture that comes late is shown a little blurry,
  and sharper at the next look.
- **If Live stops, X-Plane flies on** over what is on the disk. Nothing is pulled from under it.
- **Light on the computer.** Live took about a third of one processor core in flight, a quarter of
  what XPME took on the same flight (measured below).
- **Faithful to the photos.** The textures are the photos as the source delivers them, without an
  added sharpening.

At the first start the app asks what you want to do: build your tiles, with OrthoStudio XP, or
fly now, with Live. Both are in one window, and you can go from one to the other at any time.

![The app's first question: Build my tiles, with OrthoStudio XP, or Fly now, with OrthoStudio XP Live, each with what it gives and what it costs](images/live/welcome.png)

## Compared with XPME and AutoOrtho

The same flight with each program, on the same Mac (Apple M4 Pro, 48 GB), on 8 and 9 October
2026: X-Plane 12 flown by OrthoStudio XP's test pilot along the same path, nothing downloaded
beforehand (empty caches), Bing Maps photos at ZL16 and ZL18 near airports: AutoOrtho with its
default settings, XPME at its "Normal resolution" with its user's other settings, Live with its
defaults. Around Toulouse, 20 minutes low over
the plain; then over the Pyrenees, 18 minutes from high ground down a valley (XPME 4.7.23 and Live
only).

| | XPME | OrthoStudio XP Live | AutoOrtho |
|---|---|---|---|
| Start, Toulouse: from the flight starting to load to its first image | 125 s | 56 s | 297 s |
| then frozen before flying | 77 s | 4 s | 41 s |
| Start, Pyrenees: load to first image, then frozen | 112 s, then 42 s | 45 s, then 4 s | |
| Processor in flight (cores, median) | 1.27 (Pyrenees 1.25) | 0.32 (Pyrenees 0.37) | 0.57 |
| Program's memory in flight, median / most | 2.5 / 6.7 GB | 2.9 / 4.8 GB | 3.8 / 5.3 GB |
| X-Plane's frame rate, Toulouse | 57.2 fps | 57.2 fps | 57.3 fps |
| X-Plane loading scenery in flight, Toulouse | 58 s and 44 s | 24 s and 20 s | one of 278 s |
| Downloaded, start / flight, Toulouse | 0.69 / 1.31 GB | 0.60 / 1.18 GB | 2.29 / 1.86 GB |
| Written to the disk, start / flight, Toulouse | 1.92 / 3.81 GB | 2.54 / 4.19 GB | 3.92 / 4.03 GB |

What the figures say:

- **The start.** X-Plane's own opening takes about 25 s with each. After it, Live had the ground
  ready about twice as fast as XPME and five times as fast as AutoOrtho, and X-Plane flew 4 s after
  the first image, where it stayed frozen 41 to 77 s with the others. With "Prepare my departure
  before starting the flight" (below), Live builds the start before X-Plane loads it, and X-Plane
  waits for nothing.
- **In flight**, the frame rate is the same with all three: none of them slows X-Plane down. When
  X-Plane loads the scenery of a new area, it takes half as long with Live, whose files are already
  on the disk.
- **The processor**: Live a third of a core, XPME more than one.
- **The disk**: Live writes more than XPME (over the Pyrenees, 8.3 GB against 4.7), its weak point:
  each texture is written whole as it gets sharper.
- **Sharpness**: on the same views, Live's screenshots measured 3 % less fine detail than XPME's,
  and AutoOrtho's 4.8 %. XPME sharpens its textures (3.7 to 6 % more detail than the photos
  themselves, and more contrast), where Live keeps the photos as they are.

One flight each: the large gaps (the start, the processor, the scenery loads) are clear, the gaps
of a few percent (sharpness, memory, writes) would want more flights before being taken as rules.

## Getting started

1. **The mesh, the ground's shape under the photos.** A new install flies on X-Plane's own
   mesh: nothing to download, Live makes each square from X-Plane's scenery as you fly. If you
   already have a mesh installed, Live's regions or AutoOrtho's, Live keeps flying on it. You can
   switch at any time in Settings, The mesh, by region (see [Live's mesh, X-Plane's or another
   tool's](#lives-mesh-x-planes-or-another-tools)); to fly on Live's own mesh, choose Live there,
   then install the regions you fly over before flying (**Install**).
2. **Choose the photos and the zoom**, at the top of Live's tab: the photo source (Bing Maps by
   default), the zoom away from airports and the zoom around them (ZL16 and ZL18 by default).
3. **Optionally, your SimBrief name** (Settings, Flight plan): Live then follows your plan in
   flight, and offers your last plan's departure to prepare. Only that name goes to simbrief.com:
   at each flight's start, and while Live's window is open (as it opens, when you come back to it,
   and every two minutes).

The first start after a region's squares were updated prepares them for X-Plane, once: Live's
state says so under Starting, naming the region. The first start of this version on a region an
older Live installed whole converts it to Live's new format, once, with X-Plane closed (a start
with X-Plane open is refused that once), nothing downloaded again, and says so the same way, with
a bar of how far it is; until then its row says so, with no download. An update an older Live had downloaded but not put in place yet, and an old mesh it kept,
are deleted then, freeing their room: Live always flies the server's latest mesh, **Update** (or
**Update all**) bringing the squares that changed.

## A flight, step by step

1. **Prepare my departure before starting the flight** (optional): type the airport (or `lat,lon`)
   and click Prepare. Live builds the ground around it now, before X-Plane loads the flight:
   X-Plane then passes its loading screen at once, and the map goes there. With your SimBrief name,
   the box already holds your last plan's departure ("Last SimBrief plan"); a newer plan made on
   simbrief.com is offered with "Load it". Prepare starts Live if it is not running yet: skip the
   next step then.
2. **Start Live.** To start as the very first time, the trash at the end of the buttons deletes
   the textures built, the photos downloaded, or both, after asking, as Settings' Delete does.
3. **Start X-Plane** (the button beside Live's), choose your flight and click Start Flight. X-Plane
   waits on its loading screen until the ground around your departure is built: a few seconds
   where you have flown before, a minute or two the first time in a new area. Live's window and a
   small panel over X-Plane count down the textures left, with the download
   rate, or « every photo in, building » once only the building is left; the bar never goes back.
   On X-Plane's mesh, the first time in an area, both first count down « Preparing the ground:
   24 squares » while Live makes the ground of the squares round you from X-Plane's own scenery,
   then the textures down to none.
   After a region update or a change of *Rivers
   and lakes*, both may then say « Preparing the ground: 36 squares » for a few seconds at the
   first flight, while the files X-Plane reads for the squares round you are made. X-Plane's own
   window looks frozen meanwhile: it is waiting, it has not crashed.
   ![Live preparing a departure from Munich: its state says it builds the ortho around EDDM, with a bar, the textures left, the seconds gone by and the download rate](images/live/departure.png)

4. **Fly**, anywhere. Another flight started from X-Plane's menu waits the same way. A new location
   chosen in flight from the Flight Configuration screen waits too: X-Plane stays paused on that
   screen, with Live's own loading window over it, the same as the plugin's, and goes on by itself
   once the ground there is built. On a Mac the pointer over X-Plane may turn into the spinning
   wheel meanwhile; on Windows X-Plane is not greyed. To skip a long cruise, jump ahead: see
   [A jump in flight](#a-jump-in-flight). To rest Live a while, Pause: see
   [A pause in flight](#a-pause-in-flight).
5. **Quit X-Plane, then Stop.** Live unchecks its scenery in X-Plane's list, where it is. Its small
   plugin stays in X-Plane, idle without Live. Stopped
   while X-Plane still runs, Live waits for X-Plane to quit first ("Leave it installed" stops
   waiting).

## A jump in flight

In cruise, **Jump ahead**, in the Flight card, moves the aircraft further on in one click: to 10 NM
before the top of descent of your SimBrief plan (time to set the descent up), to a point of the
plan, or some minutes along the route (at your ground speed). The list of points gives the
minutes to each ("DDM · 4 min"), with the top of climb and top of descent greyed in their place:
you see which points come before the descent and which after. Without a plan, the minutes go
straight ahead on your track; so they do with a plan of another flight, more than 54 NM from the
aircraft or flown the other way (its points greyed).

From X-Plane itself, without leaving the cockpit: **Plugins > OrthoStudio XP Live**, "Jump: 10 NM
before top of descent", "Jump: 10 minutes ahead", 30 or 60 minutes. Its items are greyed where
the window's buttons are, and so are the minutes that would go past your plan's destination; in
the window's language.

X-Plane then waits, still, as at a flight's start: Live builds the ground at the destination, and
the plugin's panel over X-Plane and Live's window count the textures left ("Jump to TOD: loading
the ortho"). Then the aircraft is there, at the same height and speed, its vertical speed, pitch
and bank kept, on the route's track. The wait is a start's: a minute or two the first time in an
area, a few seconds where you have flown.

- The **DIRECT TO**: in a ToLiss A319, A320 or A321, Live makes it itself in the MCDU, as you would
  (DIR, the point, then DIR TO INSERT), to your plan's next point past the jump's destination, not
  its top of climb or top of descent; the aircraft then reverts to NAV. The window says when it is
  made, or that it could not be. In other aircraft make it yourself: with NAV or LNAV on, the
  aircraft would turn back toward the leg it left. The keys Live presses are in the plugin's
  `direct_to.txt`, one block an aircraft family: another aircraft can be added there. Fuel and time
  do not change: it is a jump, not a flight.
- The ground under the aircraft **sharpens within 15 to 45 s** after the jump, as X-Plane reads
  its textures again; they are all built before the move.
- A jump is made **above 10,000 ft**, in flight, X-Plane neither paused nor in a replay; the window
  says why its buttons are greyed.
- Live checks the destination's **ground**: where its highest ground comes within 1,000 ft of the
  aircraft, the jump is refused and the aircraft stays where it is. With Live's mesh the refusal
  comes at once; on X-Plane's mesh it may come once the ground there is built. Where Live has
  neither a region of its mesh nor a square it makes from X-Plane's scenery, the ground is not
  checked.
- Never while an **online network's client** is loaded (xPilot, swift): moving the aircraft breaks
  the networks' rules.
- A point behind you, or past your plan's destination, is refused.
- It needs the X-Plane plugin of this version of Live, which Live puts in X-Plane as it starts
  with X-Plane closed: if X-Plane was running then, quit X-Plane, stop and start Live, then start
  X-Plane.

## A pause in flight

**Pause**, beside Stop, rests Live in flight: away from the computer in a long cruise, or the
processor and the internet line left to something else for a while. It is there while Live
follows the aircraft, not while a flight starts or a jump is under way; pressed again it reads
**Resume**. From the first second the jumps wait (« Pause asked: Resume first. »), greyed in
X-Plane's Plugins menu too.

- **First, Live finishes.** It builds what X-Plane will show on the ground it has loaded around
  the aircraft, as sharp as X-Plane will show it, along your SimBrief route while you fly it, else
  straight ahead on your track, and builds again the textures that miss some of their photos. The
  window counts them down: « Pausing: 120 textures to finish ». So no texture without its photo,
  the neutral colour, shows near the aircraft during the pause. Without internet, Live waits for
  the photos: Resume and Stop stay at hand.
- **Then Live is paused**: nothing is downloaded or built and no night lights are made. Where
  X-Plane loads new ground meanwhile, it shows its own scenery there, with its own roads. After a
  **turn**, the aircraft crosses Live's ground on another way than the one finished: Live first
  builds what X-Plane will show there (« Pausing: … » again), then pauses again.
- **Resume**: Live builds ahead of the aircraft again. The ground X-Plane loaded during the pause
  keeps X-Plane's own scenery until the aircraft leaves it; Jump ahead brings Live's photos at
  once.
- A **new flight**, Prepare, or a new location chosen in flight ends the pause by itself: the
  start goes as any start, X-Plane waiting on its loading screen.
- Where X-Plane's **own scenery is not installed** around the aircraft (a part of the world left
  out of X-Plane, where Live lays its own mesh), the pause waits so that the flight does not stop:
  the window reads « Pause waiting », Live lays its ground and builds as usual, and it finishes
  and pauses by itself once X-Plane has its own scenery all around again. Over a part of the world
  X-Plane lacks altogether, Live works on all along.
- **Stop** during the pause stops Live as usual.

## The window

Live and OrthoStudio XP are one app, in one window. At the top, Build | Live shows one side or the
other, with what the other is doing in a word beside its name (build under way, in flight), and
the tabs of the side shown. The language, the theme, Quit, and at the foot the text size and the
zoom, are there once for both. A build started while Live streams, or a flight while a build runs,
asks first: a build takes a lot of processor time and may slow X-Plane down.

**Live's tab** is laid out as OrthoStudio XP's Plan: the map on the left, as tall as the screen,
and on the right:

- **The state**: Ready, Starting, X-Plane waiting with a countdown, Following the aircraft, Live
  paused, with what to do next. Under it the photo source and its zoom on one line (chosen before
  Start, locked while Live runs, what each choice does in its hover), the departure to prepare,
  and Live's buttons: Start Live, Start X-Plane, Stop, Pause ([A pause in
  flight](#a-pause-in-flight)), and a trash at their end to delete what Live keeps.
- **Flight**: whether X-Plane sends its position; the altitude, the ground speed and the position;
  how far X-Plane's image is sharp (from your screen's width and field of view), the SimBrief plan
  while the aircraft follows it, the camera when it is away from the aircraft, and the departure;
  then **Jump ahead** ([A jump in flight](#a-jump-in-flight)).
- **Textures**: what they are doing (all built, building, late: some X-Plane may be showing on
  the squares it holds are not built yet, queued or on their way, downloads refused or failing,
  photos from Bing Maps while your source fails)
  and the download rate; four boxes, a texture's steps: to download (not begun), downloading
  (the pieces awaited and what was received), to encode (and how many are being encoded), ready
  since the start;
  the textures built by size; Live's disk space.
- Under them, the **checks**: what Live needs (X-Plane, a mesh under where you fly, no other program
  streaming ortho, its plugin), with a button to the regions where a mesh is missing; and the
  **log**.

**The map** shows the photos of your source, the borders and airports, the aircraft along its
heading (and the camera in external views, a dashed line to it with the distance from the aircraft
to the ground under it, its height in it, as X-Plane counts it to choose the textures' levels), your
SimBrief route while you fly it (or with "Show my
SimBrief route"), and the textures already built, coloured by how sharp they are on the ground:
ZL19 violet (about 20 cm a pixel), ZL18 blue (40 cm), ZL17 green (85 cm), ZL16 amber (1.7 m), ZL15
orange, grey blurrier. Zoomed out, the squares of Live's mesh on your disk are shaded. Point at a
texture and a bar over the map says what it is: its photos, its tile, its pixels, its disk, when
Live last had it in reach ("Details" hides the bar). Your own tiles are framed, as on the Plan.
The squares of other tools' meshes are drawn too: see [In front of Live](#the-mesh-by-region). The legend lies on
the map, as on the Plan: how sharp the textures are, then under "Show" a box for each layer (the
regions installed, your tiles, other tools' meshes behind or in front of Live, the route, the
borders, the airports) to hide it or show it again. The chevron of each group folds its lines
away; the chevron in its corner folds the whole legend, and its "Legend" button brings it back;
the page remembers each choice. The map follows the
aircraft, and comes to it when a flight starts (about 60 km across); drag it away in flight
to look elsewhere, and "Follow the aircraft" brings it back. The next flight is followed again by
itself. Prepare brings the map to the departure, as close as a flight's start.

**The Settings tab**, the most needed first: the X-Plane folder (one setting with Build's), the
mesh's regions, Live's disk space (with what the textures and the imagery take, and a button to
delete either) and Live's folder; then what the flight shows: the roads, forests and buildings,
your own tiles, the season, the night lights, the water's edge, the ground grain up close; then
the flight plan and what the app opens on. They apply with Save, at the next start.

![Live's Settings: where X-Plane is installed, the mesh by region with what each downloads and an Install button, the disk space, the season and the night lights](images/live/settings.png)

## The zoom

One list, five choices: a zoom away from airports and a zoom around them (for the mesh's airport
textures), as AutoOrtho's two. X-Plane picks by itself, by distance, which version of a texture it
shows; the zoom sets the sharpest version there is, the one seen up close.

- **15/17, lighter**: one zoom below the package's, 2048 px textures: less sharp up close, the
  least to download.
- **16/16, airports as the rest**: the package's zoom away from airports, and nothing sharper
  around them: the same photos there as everywhere else, less to download than 16/18.
- **16/18, standard** (the default): the package's own zooms, 4096 px textures.
- **16/19, sharper airports**: 8192 px textures around airports, where you fly low; the rest as
  in 16/18.
- **17/19, sharpest**: 8192 px textures everywhere.
- **One above** (ZL17, ZL19), a texture is 8192 px: sharper near the ground only, within about
  15 km of the aircraft and of its path at ZL17 (about 4 km at ZL19 around
  airports). It takes more memory: with less than 32 GB, the
  window says X-Plane may stutter and recommends the default. Live fetches those 8192 px photos
  only where the aircraft will pass near enough the ground for the screen to show them: about
  13,000 ft over the ground for ZL17 photos in the Alps, a quarter of that for ZL19 ones round
  airports, lower towards the poles, higher towards the equator, on a wider image or with a
  narrower field of view. Higher, X-Plane shows the 4096 px photos.
- **A new zoom** applies at the next start of Live, X-Plane closed, at once: each texture takes its
  new size only when X-Plane comes near it, round your departure or ahead of the aircraft, keeping
  what it built and downloading nothing. Textures where you never fly again are never touched, and
  going back to your earlier zoom before flying near them loses none of their sharp photos.

Downloads, estimated around Lyon at 250 kt: with ZL16 and 18, about 1 GB at the start and 7 GB an
hour; with ZL17 and 19, about 1.4 GB and 13 GB.

To see where X-Plane really shows the 8192 px: `tint_8192 = true` in `live.toml`, in OrthoStudio
XP's own folder (`~/.orthostudio`), builds that level washed with pink from the next start. Set it
back to `false` after, and delete the textures: they are built again, their sharpest photos
downloaded again.

## The season

The photos are mostly taken in summer. Live can give them the colours of another season
(Settings, Season), as measured on satellite photos of the same places through the year:

- **Spring**: what is green a little yellower.
- **Summer**: the photos as delivered.
- **Autumn**: what is green a little yellower and paler.
- **Winter**: what is green turns olive. No snow: white cannot be made from a summer photo
  without looking wrong.

The changes are discreet because the real ones are: most of a season's change is field by field
(a crop grown, harvested, ploughed), which no colour can guess, and in the south of France summer
is the driest season. The light of the season, a lower sun in winter, is X-Plane's own. The
sliders go further for those who want more.

**Follow the date of the flight in X-Plane** (the default): Live reads the date you chose in
X-Plane when you click Start Flight, and takes its astronomical season there: spring from 20
March, summer from 21 June, autumn from 23 September, winter from 21 December. South of the equator
the seasons are the other way round, and between the tropics the photos stay as delivered (summer).
Untick it to have always the season you choose.

Each season has five sliders: brightness, contrast, saturation, temperature (colder or warmer) and
vegetation (greener, or yellow and russet: only what is green in the photo, never fields, roofs,
roads or water). A preview shows a place you flew over, from the photos Live keeps, as delivered
and in the season; "Another place" shows another one, "Live's values" sets the season back.

The season is chosen when a flight starts and never changes in flight: X-Plane reads each texture
once. When the season changes, Live builds the textures again as you fly: the far ones from the
photos it keeps, the sharpest ones (4096 and 8192 px) downloaded again, as on a first flight there,
since Live does not keep their photos. That start takes as long as a first one. Your own scenery
keeps its colours.

## Ground grain up close (decals)

X-Plane 12's decals: a fine grain X-Plane draws over the photo seen from very low, which softens
its blur. Live writes the one chosen in its settings on the land of its squares (the `DECAL_LIB`
line of each land terrain file it places), from OrthoStudio XP's list: `maquify_2_green_key`
by default, Ortho4XP's, shrubby vegetation on the green and stony dirt elsewhere, the one
OrthoStudio XP's tiles have; `grass_and_stony_dirt_1`, long grass on the green, a finer grain;
or none. The photo laid on the water near the shores takes it too, so that the grain goes on where
the photo does instead of stopping at the shore, as with Ortho4XP: the sea's, and that of rivers and
lakes with soft banks (*Water's edge*). Rivers and lakes evenly see-through take none, nor the
water far from the shore, which is X-Plane's alone. A new choice takes effect at the next start:
the terrain files of the squares flown already are made again as X-Plane comes, not while X-Plane
runs. The first start after an update from a version whose water had no grain makes them again
the same way, once.

## Ground shine with a low sun

With the sun low ahead, X-Plane makes the ground shine. *Ground shine with a low sun* says how
little the land of Live's squares does, from 0.5, as X-Plane's own ground around it, to 1.0, the
most matte: the higher the number, the less it shines. It is seen near the ground, looking toward
the sun; from a few thousand feet up it hardly shows. The water keeps X-Plane's shine. A new value takes
effect at the next start, as the decal's: the terrain files of the squares flown already are made
again as X-Plane comes. The first start after the update that brought it makes them again once.

## Towns at night

X-Plane 12's own ground glows at night where it is a town; a photo replaces that ground, and
without more a town on Live's photos is black at night but for X-Plane's roads and buildings.
With "Night lights" on (the Settings tab, on by default), Live gives each texture of its land a
night texture that X-Plane adds to the photo in the dark: street lamps along X-Plane's own roads,
orange and white, all lit in towns and villages and few in the open country, as NASA's Black
Marble sees them, and windows along the town's streets. Between the lights, the photo is as X-Plane lights it at
night.

- Nothing is made by day. From two hours before sunset in X-Plane, by its time at the aircraft,
  until sunrise, each texture Live builds gets its night texture, the sharp ones near the
  aircraft first, so that X-Plane does not find a texture without its night; X-Plane fades them
  in by itself at dusk (at Nice on 11 November: nothing at 17:25, lit at 17:50, full at 18:15).
- By day the ground names no night texture either: with one for each of its photos, black by day,
  X-Plane opened twice as many textures each time it loaded more scenery, and stuttered twice as
  much while it did (a Windows PC, 11 December 2026, against the night lights off). From two hours
  before sunset the ground names them again, the squares Live has ready too. X-Plane reads a
  square's ground once, when it loads it: a square it loaded more than two hours before sunset
  and still holds at night stays dark until X-Plane loads it again, which takes hours in one place
  (parked, hovering, Live paused).
- In flight they are made by one process of its own, at the priority of the processes that build
  the photos.
- A jump of X-Plane's clock from day into the night in flight (its menu, its time commands)
  leaves the ground X-Plane read by day dark, even where its night textures were made on an
  earlier flight: only the ground it loads after the jump is lit. A start at night and a dusk in
  real time find them all made.
- A start at night waits for the night textures X-Plane reads round the airport, as it waits for
  its photos, three minutes at most once the photos are built: a team of processes makes them
  while the photos are built, and ends once the start waits for none (at LSGG, 8,685 night
  textures in about a minute; replayed on the same start, its 8 processes took 2.6 to 3.8 GB at
  most together for those seconds, as Activity Monitor counts it). Whether it is night there is known exactly once X-Plane loads the flight:
  before, Live takes the time X-Plane saved with the start, its time zone's, and counts it night
  if it may be.
- Those made are kept from one flight to the next, while Live's disk space holds them: a start
  where you flew at night before waits only for those it lacks. They are made again where X-Plane's
  roads, NASA's map or the lights' strength (below) changed.
- Far away they are made small first, as the photos are. Seen from far, a town has about the same
  light as up close, or a little less, up to a third less round airports (computed): for towns
  that show from farther, choose "Strong" (below).
- Live stays within its disk space, each file counted as the disk takes it: the night textures
  made take a part of it, those with lights only (none is made by day; those made stay on the
  disk), and X-Plane's roads kept for them 5 % of it, 1 GB at most. On a Mac and on Linux the
  night textures take about a tenth of what Live keeps at its usual zooms (ZL16 and above, a
  seventh at most), up to a quarter at ZL15 and half at ZL14; the sea and the forests take
  nothing. On Windows Live keeps its night textures compressed, in more than ten times less
  space; those made before are compressed once, at a start whose state says so. Live counts them
  as on a Mac, never less than they take. With the same night textures on a tile of Nice, flown three times each way at
  2704 x 1756 on an M4 Pro, frame times did not change beyond their spread from one flight to the
  next. On a Windows PC (16 GB), two pairs of night flights at Nice with the lights on and off took
  0.6 to 0.9 ms more a frame with them (3 to 5 %), and Live about 0.6 of a core more in flight,
  half a core of it the night's own process (2026-11-11).

"Soft", "Normal" (the default) or "Strong": the same lamps fainter or brighter; with "Strong",
towns show from farther. A new strength
shows from the next start: Live makes its night textures again as night comes, the nearest first.
"No": no night texture, the terrain files naming none; the night textures and the roads kept for
them are deleted. A change between on and off takes effect at the next start with X-Plane not
running, as the decal's: the terrain files flown already are made again as X-Plane comes. So does
the night itself after an update from a version without it: Live started while X-Plane runs
lights nothing until then. Your own tiles built with *Night textures* ([build.md](build.md))
follow the strength chosen here, "No" included, as soon as it is saved; X-Plane shows it there
once it loads them again.

## The sea, rivers and lakes

Near the shore, Live's photo fades into X-Plane's water, so that the sea shows X-Plane's waves and
reflections and the beach the photo's sand. Each texture with water has a mask saying where. Given
to X-Plane beside the photo, that mask came a few seconds after it: for 2 to 5 s each time a new
photo appeared, the water showed large light triangles. Live now gives the water a photo of its
own, the « water photo », with the mask inside it: X-Plane has both at once, and the triangles are
gone (measured on the Rhône, X-Plane started cold, 2026-11-17). The water photo is half the side
of the land's, 2048 px at most, which looks the same at the bank; Live makes it from the land's
own photo, so the bank keeps its colours and the season's, and it counts in Live's disk space
(about 5.6 MB a sharp one).

**Water's edge** (the Settings tab): how the photo meets rivers and lakes on Live's squares. With
X-Plane's mesh or another tool's, see what changes with them below; with another tool's, its
answers are greyed while no region of Live's is installed.

- **Default (recommended)**: the photo lies evenly see-through over rivers and lakes: no mask, no
  water photo for them.
- **Soft banks**: the photo fades into the water near their banks, as on the sea. For that Live
  adds one more image on every river and lake: graphics memory goes up where water abounds, by
  about 0.7 GB over a city among lakes. Best left off on a graphics card short of memory.

On Live's mesh the sea, and lakes over 200 km², always fade softly. The choice applies to the
regions of the new
mesh, whose rivers and lakes are drawn apart from the sea: update them in « The mesh, by region ».
Regions installed before have every water body drawn as the sea, so each gets its water photo
whatever the choice. A new choice takes effect at the next start with X-Plane not running, as the
decal's: the terrain files flown already are made again as X-Plane comes. The first start after
the update makes the water photos of the textures already built round the start, a few seconds
more, once.

**Soft banks downloads the masks of rivers and lakes.** Each square keeps them apart, and only Soft
banks downloads them: for Europe, about 3.2 GB more. Under « Soft banks », the Settings say how much they add to download for the squares you
have. Chosen, they come with a region's download. For the squares already on the disk, the
region's **Install** downloads the masks alone; a square made before its masks came keeps X-Plane's
water until Live's next start with X-Plane closed, which makes it again with them. Soft banks
chosen while X-Plane is open applies at Live's next start with X-Plane closed. Once downloaded,
the masks stay: choosing the default again leaves them on the disk, unused, and choosing Soft
banks again downloads nothing.

## Imagery sources, your own tiles, roads and forests

**Sources.** OrthoStudio XP's: Bing Maps, Esri, EOX, the countries' own (Spain's PNOA, the
Netherlands' PDOK...), and the sources you added in OrthoStudio XP's Plan; plus two AutoOrtho
offers, Esri's Firefly (the same photos as Esri, softer colours) and NAIP (the United States).
Google, Yandex and Apple are not offered: their terms forbid taking their photos outside their own
applications. A country's source has nothing past its border: there, and wherever it has no
imagery, Live takes Bing Maps. A piece the source sends fully or partly see-through, as USGS does
at sea and over some military bases, counts as no imagery. The source's credit and licence are at
the foot of the map.
Bing Maps is also every other source's backup: a photo your source fails to give after every try,
and every photo while its server refuses your connection or does not answer, comes from Bing Maps,
so that the ground does not stay the plain green-grey in flight. Live goes back to your source as
soon as it answers; a texture built with Bing's photos shows Bing's colours until Live builds it
again from your source. Bing's photos are never kept. Where a source of the whole world has no photo
(the sea, a zoom it does not have), its own coarser photos stand in, not Bing's. Bing Maps itself
has no backup. Textures already built keep their photos: deleting them (the trash after Live's
buttons, the photos kept) builds them all again with a new source.

**Your own tiles first, or Live everywhere.** Where you built a tile with OrthoStudio XP (or
imported one from Ortho4XP), Settings, "Your own tiles", chooses what X-Plane shows:

- "Yours first" (the default): your tile, and Live downloads nothing there: at a start from your
  home airport, X-Plane waits for none of it. The map frames them, and the checks list them. At
  their edges the ground can show a small step: OrthoStudio XP's tiles stand on X-Plane's relief,
  Live's mesh on viewfinderpanoramas'.
- "Live everywhere": Live's photos and mesh there too, with no step. Choosing it moves Live's line
  once above your tiles in X-Plane's scenery list ("Yours first" moves it back under them); your
  tiles come back whenever Live stops, its line unchecked then. Taken at the next start, since
  X-Plane reads its list as it starts. The map shows Live's textures on your tiles then, Live
  stopped too: what its next flight shows.

Another photo scenery listed above Live's line (Orbx TrueEarth, a regional one) shows on its
squares with either setting, and Live downloads nothing there. To see Live's photos there instead,
move Live's line above it, by hand or with xOrganizer: it stays there.

Another tool's mesh checked in X-Plane's scenery list above Live, its tool not running, shows
nothing: its terrain files name photos only that tool provides, and X-Plane stops when it reads
it. Live leaves its squares alone there too, and its checks, its map and
`LogLive.txt` say so: uncheck it or move it out of `Custom Scenery`, and choose its folder under
**Mesh** or "Other meshes" (below), where Live lays its photos on it.

**Live's place in X-Plane's scenery list.** The first time, Live lists its scenery at the bottom,
right above the first mesh: under your tiles, simHeaven X-World, the airports and any other photo
scenery, which X-Plane then draws over or instead of Live's ("Live everywhere": above your tiles).
After that Live moves its line only when you change "Your own tiles": moved by hand in
`scenery_packs.ini` or with xOrganizer, it stays there, Live running or stopped (stopped, the line
is unchecked). Live lists it at its first place again when the line is gone: X-Plane started while
it was still checked (Live crashed, was left installed, or the app was quit during a flight), or
while Live's folder was out of reach (its disk unplugged).

A tile you build or import goes with your other tiles, above Live's line with "Yours first"; with
"Live everywhere", under Live's line once Live has listed it, so that Live's photos show there
(unless you moved the lines by hand: a tile built over an imported Ortho4XP tile of its square
goes right above that one).

A tile you build, take out or put back in OrthoStudio XP while Live runs counts from the next
flight: once X-Plane is closed, Live sees X-Plane's list of sceneries change and looks for your
tiles again, with their roads and forests, within five seconds.

**Roads, forests and buildings.** Where Live shows its photos, X-Plane no longer draws its own:
X-Plane keeps them in the same file as its ground. Live brings them back as "overlays", X-Plane's
own roads, forests and buildings cut out of X-Plane 12's scenery for every square of its mesh
(18,232 squares; the 1,042 others, the far north, the Caspian Sea and a few islands, have no
X-Plane scenery at all), except on your own tiles and where another overlay pack is on
(AutoOrtho's, Ortho4XP's). simHeaven X-World and Global Forests need nothing: each of their packs
listed above Live hides what it replaces (roads, forests or buildings), as over X-Plane's own
scenery; one switched off hides nothing, and X-Plane's stay. "No" leaves the overlays out.

## The mesh, by region

The Settings' « The mesh, by region » starts with **Mesh**: X-Plane's own, recommended, another
tool's ([Live's mesh, X-Plane's or another tool's](#lives-mesh-x-planes-or-another-tools)), or
Live's own, described here.

Live lays its photos on OrthoStudio XP's mesh: the ground's shape and the textures' outlines, made
by OrthoStudio XP's engine with the relief of viewfinderpanoramas.org (Jonathan de Ferranti), in
six regions: Europe, North America (Greenland and the Canadian Arctic in), South America, Africa,
Asia, and Australia and the Pacific (Hawaii and Easter Island in). Together they cover all the land
of the world but Antarctica: 19,295 squares.

**Region by region, before you fly.** Live flies on the regions you downloaded (**Install**,
below); nothing of the mesh is downloaded in flight. Each square of a region is one file of a few
megabytes (its roads, forests and buildings another, its masks of rivers and lakes a third with
Soft banks), checked as it comes. Live's mesh comes first on every square your regions have; a
square none has shows what is under Live's scenery there. AutoOrtho's regions and other tools'
meshes give the squares Live's mesh lacks. A jump X-Plane does not wait for (its map in flight)
can land on squares not ready yet: X-Plane shows its own ground there until it loads them again, and Live's log names those squares. A region installed since the last start
comes in at Live's next start with X-Plane closed: where it takes a square another mesh gave, Live
does not start while X-Plane is open, which may be reading that mesh; squares added to a region
already there wait for that start too, a start with X-Plane open keeping the squares as they were.

**When a square does not come.** When the server fails a moment for every file (no
connection, a time out, a transfer cut, a busy server), the region's download tries again by
itself, a few times over two or three minutes. A file missing on the server or arrived damaged, a disk full or
refusing the files (Live keeps 2 GB free), or Live's key refused stops the download at once, its
row saying why: **Install** or **Update** again goes on from there, nothing downloaded twice. Where
a square's mesh is missing, another mesh you have gives it, else X-Plane shows its own scenery.

**A whole region.** Download the regions you fly over before flying. The list folds away under
its title, which says how many regions have squares on the disk (« 2 on the disk »): it opens by
itself when something needs you (a download running, stopped or failed, the list not come), and
otherwise follows the mesh, open on Live's and folded on X-Plane's, as the page opens and as you
choose, then stays as you left it; a search in the Settings opens it while you type. The panel lists
the six, each with what it downloads (Europe: 16.30 GB), or, for one with squares on the disk,
how many and their size (« 212 squares on the disk, 1.90 GB », in megabytes under a gigabyte). A
region not there, or short of squares (a download stopped), says how much it still takes, with
**Install**; a region whole but some of whose squares were made again on the server says « Update:
800 MB », with **Update**, and
the folded list says how many regions have one (« 2 updates ») and opens by itself; once the whole
region is there and current, « Up to date », and no button. With two updates or more, **Update
all** queues them all. Live downloads several squares at once, as many as your line takes. The
bar shows the download, and the line under it what it has downloaded, the pace and the squares
done. **Stop** stops it, keeping what came, and the same button again goes on from there.
You may fly while it downloads: the squares already on the disk fly, and those it brings meanwhile
come into Live's scenery at its next start with X-Plane closed. Its roads, forests and buildings
come with it, unless "Roads, forests and buildings" says "No", and its masks of rivers and lakes
once you chose Soft banks.

**Delete** (click twice, with Live stopped and X-Plane closed: X-Plane reads its roads, forests and
buildings) deletes the region's squares and their roads, forests and buildings, freeing their room;
X-Plane shows its own ground on them until you install the region again. To fly on AutoOrtho's
mesh, or another tool's, rather than Live's, choose « Another tool's » under **Mesh** and its
folder (for AutoOrtho, `Custom Scenery/z_autoortho/scenery` in X-Plane's folder): that mesh then
comes first wherever it has a square ([Live's mesh, X-Plane's or another
tool's](#lives-mesh-x-planes-or-another-tools)).

**Updates.** When squares are made again on the server (a new world), Live always takes the
server's latest: **Update** downloads only the squares made again, the region's line saying how
much that is. An update that ends with Live stopped and X-Plane closed installs its new files at
once, the window counting the squares (« Installing the newer mesh: Europe, 1,200 of 2,574
squares. »). A square X-Plane may be reading is never replaced while it runs: with X-Plane open or
Live running as the update ends, its new file waits, the panel saying « Update ready », and takes
its place at Live's next start
with X-Plane closed, counted the same way under « Starting » (one found damaged then is deleted,
and the region offers **Update** again). The top of the
window says it too, over both screens (under the new version's banner when there is one), with
no need to open the Settings: « A newer mesh is ready: Europe, 2.00 GB to download. », its
**Update** queuing every region due as **Update all** does (greyed while Live runs: in flight the
download would slow the photos), and beside it why the last try stopped (a full disk). Once no
region waits for its Update, it shows the download's progress while it runs, « The newer mesh
waits its turn: Europe. » while it is queued, then, where it could not install as it ended, « The
newer mesh is downloaded: Europe, in place at Live's next start, X-Plane closed. » until that
start.
When the meshes Live streams onto changed since its last start (squares put in place
again, a region deleted, another tool's mesh or an AutoOrtho region changed, a disk holding a
mesh not connected, the first start after an update that lays Live's scenery out anew, river masks
come for squares already there), Live does not start while X-Plane is open, which may be reading
those of
before: quit X-Plane, or connect that disk, then start. On Windows, a file another program holds
open cannot be replaced: that square waits for the next start, nothing else touched; one Live must
move as it starts makes it say so in one sentence and not start, until that program lets it go. A region may
sit on another disk, linked from Live's folder: the panel says where each one is. Live reads one
list on the server for its mesh; the Lives up to 2.5 keep theirs, and the two never mix. A Live
too old for the server's list says so (« This version of Live no longer reads the server's mesh:
update OrthoStudio XP to download it ») and downloads no mesh; what is on its disk flies.

**Several regions in a row.** Live downloads one region at a time, but you need not wait for one to
end before clicking the next: **Install** or **Update** while another download runs puts the
region in a queue. Its row says it waits and its place, with **Cancel** to take it out; each one starts as the
one before ends, whether that one ended well or not. **Stop** stops the download under way (an
install of its newer files goes to its end) and empties the queue; quitting the app does the same,
and the region goes on from where it stopped
the next time you click it. A region that fails, or cannot start at its turn (Live's folder
unplugged meanwhile), says why on its row; click its button again.

A region AutoOrtho installed on its own is still recognised, and left as it is; Live no longer
offers to install AutoOrtho's. In a terminal, `python -m orthostudio.live regions list`,
`regions install eur` and `regions remove eur` still handle AutoOrtho's regions.

**Other meshes.** Live takes several mesh formats, AutoOrtho's and XPME's alike. A mesh of a
continent or of the world is chosen as **Mesh** ([Live's mesh, X-Plane's or another
tool's](#lives-mesh-x-planes-or-another-tools)); "Other meshes" is for a few squares: your own
patch (an airport's valley), the copy another streamer downloads or AutoOrtho's own pack moved
out of `Custom Scenery`, standing in where Live has no other mesh, or put in front of the mesh
chosen on their squares. Under "Other meshes", type its folder then Enter, or click **Choose…**.
It goes at the bottom of the list, saved at once; add as many folders as you have. The list folds
away under its title as the regions' does, saying how many folders and squares in front of Live
(« 1 folder · 1 in front »), and opens by itself for a folder not there or with no mesh, or a pack
left aside you may have meant. Live looks at the
packs in each, down to three folders below, whatever their names, and tells ground from overlays as
X-Plane does. Ground whose terrain files name photos is a mesh, and so is ground naming them in
its DSFs alone with its water masks in `_textures` (XPME's); Live leaves aside a tile that has
its own photos, ground with no photos to lay (X-Plane's own scenery, HD Mesh's land classes, Live's
own regions), and a copy of a region it already has (AutoOrtho's Europe in X-Plane and another copy
of it there). As its roads, forests and buildings it takes X-Plane's own, the overlays AutoOrtho's
pack holds, or another tool's overlay pack named « …Overlays » (XPME's): of those packs, the one
that covers most of the folder's mesh, copies included. An
airport, simHeaven, a Landmark or Global Forests lying in the same folder is not taken (one whose
name ends in « Overlays » or « Overlay » is weighed as the others), and a mesh
moved without its roads has none from there. Each folder has a box in the list: its name, how many
squares it gives (not those a folder higher in the list has) and how many of them are in front of
Live ("37 squares · 1 in front"), **↑** and **↓**; its path under them; then only what calls for
you: the folder not there (a disk unplugged), no mesh Live can use, no square given or all of them
behind Live's mesh, and a tile with its photos, a pack without terrain files or one that cannot be
read, left aside; then its buttons. Pointing at its name tells what it uses, its roads or that it
takes none from the folder (chosen one folder too deep, say), and every pack it leaves aside. Under
the list, with two folders or more: "The higher folder wins where two share a square."; then
"Changes apply at Live's next start, X-Plane closed." Choose the folder that holds both the mesh
and its roads: for AutoOrtho's pack moved, the one holding `z_autoortho` and `yAutoOrtho_Overlays`. The
same folder is not added twice: written another way (with `~`, a slash more), reached through a
link, or, on a Mac, in other capitals; a folder whose disk is unplugged is told apart by how it is
written alone.

Live's regions come first (after another tool's mesh chosen under **Mesh**), then AutoOrtho's in
X-Plane, then these folders in the list's order, for the mesh and for the roads alike; only the mesh
of the squares you put in front of Live comes first (below). Where two folders have the same square,
the higher one in the list gives it, in front of Live or behind: **↑** and **↓** move a folder up or
down. A folder that is not there (its disk unplugged) does not stop Live: its line says so, and its
squares come from the next folder that has them, else from Live's mesh. **Remove** puts the squares
a folder gives back behind Live, as **All behind** does (below), then makes Live forget the folder;
its files stay where they are. A folder that is not there gives no square, so Live cannot know which
of the squares in front were its own: its **Remove** leaves them in front of Live, and the text
under the list says so while one of the squares in front comes from no folder there; plug its disk
in first to put them back behind Live. Nothing in those folders is changed. Their meshes and their
roads are taken at Live's start, and kept until the next one: pointing at the folder's name says
"Used from Live's next start" until then. Each start says in Live's log what each folder's box says,
and a little more: the squares it gives, none included, what it takes there or why it takes nothing,
the folder not there included, and every pack it leaves aside, by name, whatever the case; when they
are the only mesh, the window and the start then say so. On Windows, the ground and the roads of a
square from a folder on another disk or a network drive are copied as the square is made. At night
their towns are lit too, along X-Plane's own roads, but without NASA's night map, which comes with
Live's regions: every street lamp is on, a little dimmer, out in the open country too.

**In front of Live.** A mesh of your own, its relief fixed by hand around an airport, can replace
the mesh chosen (Live's, X-Plane's or another tool's) on the squares you choose, with Live's photos
laid on it: on Live's map, the squares of
the folders are drawn in their own colour, dashed while they come behind Live, framed and shaded
once in front of it, and pointing at one names the folder it comes from; click one to put it in
front of Live, click it again to put it back (a double-click only zooms in).
**All in front** and **All behind** do it at once for every square a folder gives: not those a
folder higher in the list has, which stay as they are. The mesh chosen stays everywhere else, and
the roads, forests and buildings do not change. While every square a folder gives is behind Live,
its box says so; a folder whose squares a folder higher in the list has all says it gives none,
its two buttons greyed out. A change
applies at Live's next start, with X-Plane closed (a start while X-Plane runs is refused, saying
so), and so does a square's mesh saved again, its relief fixed once more. A square no folder has
is simply not taken. A folder left checked in X-Plane's own scenery list above Live stops X-Plane
there (above).

Where no mesh has a square, X-Plane shows its own scenery, without photos: where a region of Live's
mesh has it, Live says so, in its window and in a small panel in X-Plane ("Live: no mesh here:
install North America in the Live window"; a region installed since Live started is used from
its next start with X-Plane closed), from the map of OrthoStudio XP's regions (`meshmap.json`). Over the open sea,
where no region has any mesh, Live says nothing. The map shades the squares of Live's mesh on your disk
(« Live's mesh on the disk »), each as a region's download brings it (every square
of a region an older Live installed whole, until Live's next start with X-Plane closed reads it by
square).

## Live's mesh, X-Plane's or another tool's

At the top of « The mesh, by region », in the Settings, **Mesh** chooses the ground under Live's
photos:

- **X-Plane** (recommended): X-Plane 12's own relief (a point every 90 m) and airports, the ground
  you fly on without Live, under Live's photos. Nothing is downloaded for the mesh: each square is
  made on your computer from the scenery X-Plane has, as you fly towards it, and kept for your next
  flights. X-Plane's own roads, forests and buildings come with it.
- **Live**: Live's mesh, its relief finer, a point every 30 m where viewfinderpanoramas has it,
  else every 90 m; downloaded by region before you fly ([The mesh, by
  region](#the-mesh-by-region)).
- **Another tool's**: a mesh of a continent or of the world you already have on your disk, from
  another tool, in AutoOrtho's format or in XPME's. Type its folder or click **Choose…**: the
  folder of its packs, or one above them, down to three folders below (XPME's data folder holds
  `XPME_Europe` and the others). Nothing is downloaded for it. Below the folder, a line says what
  Live takes there: how many squares, and the roads, forests and buildings it holds (an overlay
  pack named « …Overlays », such as XPME's « Road/Building Overlays », lying in the same folder),
  or that it holds none. Live takes every pack in the folder, whatever the other tool shows of
  them: to fly only one (`XPME_Europe`), choose a folder that holds that pack and its overlays
  alone.

**Which one at first.** A new install starts on X-Plane's mesh: nothing to download before your
first flight. If a mesh is already installed, regions of Live's or of AutoOrtho's, Live's meshes
stay, the ones you installed. Other meshes' folders do not count. Live chooses once, at its first
start, and writes it in its settings: installing a region later changes nothing, only your choice
here does. While Live cannot see them, Live's folder on a disk not plugged in or X-Plane not
found, it chooses nothing: it chooses when its window opens, or a setting is saved, where it sees
them.

The choice applies at Live's next start with X-Plane closed, as any change of the mesh: after a
switch, Live does not start while X-Plane is open.

**What changes with another tool's mesh.**

- Its mesh comes first wherever it has a square; where it has none, Live's regions on your disk
  give the square, else X-Plane shows its own scenery there, without Live's photos. Its squares
  show on Live's map (« The mesh chosen »).
- Nothing is written in the other tool's folder: Live makes the files the mesh needs in its own
  folder, as for its own mesh, and takes the mesh's water masks as they are. The first start after
  choosing it reads the mesh's squares once, later starts only those an update of the mesh
  changed.
- Its roads, forests and buildings come first, those it holds; then Live's where its regions are
  installed. Without either, the mesh's squares have none, as in the other tool without its
  overlays; simHeaven, listed above Live in X-Plane, draws its own over any mesh as usual.
- The sea is the mesh's, with its own masks; its rivers and lakes are evenly see-through, as in
  the other tool: Soft banks does not apply on its squares (it has no river masks).
- The other tool must not run at the same time: Live does not start beside another program
  streaming ortho.
- Its folder not there (its disk unplugged), or holding no mesh Live can use, Live does not start
  and says why, rather than flying on another mesh without a word.

**What changes with X-Plane's mesh.**

- The hills, the valleys and the airports are X-Plane's, the same as without Live: its flattened
  airports and its runways, its own roads, forests and buildings.
- The photos stop at X-Plane's shoreline: the sea, the rivers and the lakes are X-Plane's own
  water. With Soft banks, its water fades into the photo by the shores, the sea and the big lakes
  too, through Live's masks, nothing to install: each square's are downloaded as you fly, about
  1 MB a square, kept with the square in Live's disk space and deleted with it. A square whose
  masks are not on the disk yet keeps X-Plane's shores until Live's next start with X-Plane
  closed; X-Plane never waits for them in flight, and a start waits for them 20 seconds at most.
  Where they cannot be downloaded, the shores stay X-Plane's. Water that OpenStreetMap does not
  have gets no fade. Nearly every other shore then has a water photo, the sea's too: graphics
  memory goes up more than on Live's mesh, by about 1.4 GB over a land of lakes, and the frames
  stay as smooth. Best left off on a graphics card short of memory.
- At night, the street lamps follow NASA's night map only where a region of Live's is on your
  disk; elsewhere every street lamp is on, a little dimmer, out in the open country too.
- A start, or **Prepare my departure**, makes the squares round the departure before X-Plane loads
  the flight, as it builds their textures.

**How much X-Plane has.** With X-Plane's mesh, a line under the choice says when X-Plane's own
scenery lacks continents on your computer: some of them (« X-Plane's own scenery is installed for
some continents only: the map shows in red where there is no mesh. »), or all, with what to do;
nothing when every continent is there. A continent counts once X-Plane has most of its land. To add
scenery, run X-Plane's installer, choose **Add or remove scenery** and tick the areas; or install
Live's region there: on X-Plane's mesh, a region of Live's fills the squares X-Plane's scenery
lacks.

**Where neither is there.** A square with neither X-Plane's scenery nor a region of Live's has no
mesh: Live says so in its window, under its state when a start lands there, naming both ways to fill
it, and in short in a small panel in X-Plane (« Live: no mesh here: add Europe (X-Plane or Live) »).

**The regions stay.** The regions' list is still there, folded as X-Plane is chosen, to switch
back to Live's mesh or to fill the squares X-Plane's scenery lacks.

**On the map.** With X-Plane's mesh chosen, Live's map shades the squares X-Plane's scenery covers
on your computer (« X-Plane's scenery on this computer ») and, in red, those with no mesh at all
(« No mesh: neither X-Plane's scenery nor a Live region »), zoomed out as the regions are, each with
its box under « Show ».

**On the disk.** The squares made count in Live's disk space with the textures. When room is
needed, the squares used longest ago are deleted first, never one X-Plane may be reading, and made
again when you fly there. Deleting the textures in the Settings deletes them too, all but those
round where you last flew.

## What happens while you fly

Every two seconds Live reads where the aircraft is, where it is heading, how fast, and whether it
climbs or descends. It looks two minutes ahead along the track (along your SimBrief route while
you follow it), turning with the aircraft while it turns. For every texture within 300 km it
works out how sharp X-Plane will want it when the aircraft passes closest, at the height it will
have by then. The camera does not count: X-Plane takes the textures for the aircraft alone. What
is missing is downloaded and built, the most urgent first. X-Plane picks the new file up by
itself the next time it wants that texture sharper.

X-Plane decides how sharp a texture must be from the distance between the aircraft and the
texture's centre, in rings. For a normal texture (about 7 km across), as measured on a 2,704 px
wide image with a 65° field of view (the first measures in flight, 12 % farther since a start
measured on the ground in October):

| distance from the aircraft to the texture's centre | what X-Plane reads | imagery |
|---|---|---|
| 130 to 230 km, when X-Plane loads the area | 256 px | ZL12 |
| 81 km | 512 px | ZL13 |
| 43 km | 1024 px | ZL14 |
| 24 km | 2048 px | ZL15 |
| under 14 km | 4096 px | ZL16 |

On a wider screen, or zoomed in, X-Plane reads sharp textures farther, and Live builds them farther
too; the Flight card says how far for yours. Airport textures (about 1.8 km across) follow the same
law four times closer.

**X-Plane's texture quality.** Live builds the zoom you chose, 15/17, 16/16, 16/18, 16/19 or 17/19, whatever
X-Plane's texture quality, and the map shows what it built. At High, X-Plane shows every texture one
size smaller (measured on 13 November 2026): with 16/18, 2048 px under 14 km, which is ZL15 on the
ground, made from the ZL16 photos, and one zoom lower around airports too. For the zoom you chose,
set Texture Quality to Maximum in X-Plane (Settings, Graphics): Live's window says so under the zoom
when X-Plane is below Maximum. Raised in flight, X-Plane finds the sharper sizes already built. The window reads X-Plane's
own setting, not the one of its VR settings, which X-Plane uses in VR.

External views read nothing more: X-Plane takes each texture's levels for the aircraft, when it
loads a flight and then as the aircraft moves, and a camera taken away, even kilometres out near the
ground, shows what it took for the aircraft (measured with X-Plane 12.4.4-b4 on 20 October 2026).
Far from the aircraft the ground looks a
little blurry there. A level X-Plane took before Live built it shows the neutral colour, green-grey,
once a camera comes close enough to show it, until X-Plane loads that area again. At a flight's
start, the whole airport and its surroundings (its ZL18 textures, about 7 km across) are built at
4096 px before X-Plane goes on, whatever the runway or the stand: a camera taken anywhere over the
airport finds them sharp.

**The plugin.** To make X-Plane wait at a start, Live puts a small plugin in X-Plane, where it
stays. It holds X-Plane on its loading screen as long as the ortho keeps arriving, and lets it go when everything there is built, when nothing has downloaded for a minute
(no internet, or every source refusing, Bing Maps too: `LogLive.txt` says why), or when you click Stop.
A photo that does not come there is waited for and asked again: once no photo has come for 10
seconds, what is still missing takes the zoom below's photos, and X-Plane goes on; a hole only
where even those do not come.
It never holds X-Plane in flight. In an X-Plane started without Live it stays idle, with one
exception: Live's line left checked (Live crashed, or was left installed), it takes Live's scenery
out of that X-Plane, which would show neutral textures, and the line loses its place. A new
location chosen in flight loads no aircraft, so the plugin hears nothing to hold X-Plane at: Live
pauses X-Plane itself, the instant X-Plane writes the new start in its preferences, and lets it go once everything
there is built, or at once if Live stops. On Windows the plugin asks Windows not to grey X-Plane as
« Not Responding » meanwhile. In flight it shows
Live's notices in a small panel (no mesh under the aircraft), and measures X-Plane's frames: Live
logs a frame of 100 ms or more as a stutter, with what it was doing then. While X-Plane flies, Live
builds at most four textures at once, at a low priority: X-Plane's threads always go first. The
textures X-Plane is already reading are the exception: they go first, so that X-Plane does not
wait for them while it loads scenery. A 4096 px texture takes about 0.2 s of one core on an
Apple Silicon Mac (measured on 10 December 2026): its photos decoded, its smaller levels made by a
small library of Live's own, every level compressed. Without that library (an installation that
lost a file, a checkout that has not built it), Live refuses to start and says what to do.

## Why there are no zoom by flight level, prefetch or waiting settings

AutoOrtho's settings are there to manage X-Plane's wait: since X-Plane is blocked while AutoOrtho
downloads, you choose how much to download, how long X-Plane may wait before it gets a blurry
texture instead, and how far ahead to guess. It is a trade between sharpness and freezes, and you
set it. Live has no wait to manage, and X-Plane itself says how sharp it wants each texture:

| AutoOrtho setting | In OrthoStudio XP Live |
|---|---|
| Minimum zoom | Not needed: the far view is the 256 px level X-Plane reads when it loads an area. |
| Maximum zoom, zoom near airports | One list on Live's tab beside the photo source: 15/17, 16/16, 16/18, 16/19 or 17/19. Below 15 is not offered, nor 18 away from airports (16,384 px textures). |
| Zoom by flight level | Not needed: X-Plane already reads less sharp when the ground is farther away, and Live follows it, counting the aircraft's height above an airport's textures (right over an airport in cruise, it builds them no sharper than X-Plane reads them from there, 1024 px at 16/18, and sharper as you descend). The 8192 px photos stop where the aircraft passes too high for the screen to show them (about 13,000 ft over the ground for ZL17 photos in the Alps). |
| Prefetch radius, look-ahead, interval | Built in and measured: 300 km around, two minutes ahead along the track (along a SimBrief route while you fly it), bent with a turn, the rings with an 11 % margin, at a start, in flight and standing alike, and nothing for external views (X-Plane takes the textures for the aircraft alone). |
| Maximum wait, time budget, fallbacks | Not needed: X-Plane waits only while a flight loads, until everything it reads there is built. In flight it never waits. |
| Cache sizes, workers, pipelines | Internal. |

What you choose: the photo source, the zoom, and how much disk Live may take.

## Where everything is, and the disk

Live's folder is `~/.orthostudio/live` (`%USERPROFILE%\.orthostudio\live` on Windows), unless its
settings choose another, on the computer's own disk or one of the same kind: APFS on a Mac, NTFS on
Windows, ext4 on Linux, never Mac OS Extended, exFAT or FAT32.

- `pack`: the scenery X-Plane reads, linked into Custom Scenery as `z_osxp_live` (its line
  unchecked while Live is stopped).
  The files X-Plane looks for are there; the textures are built for real where you have flown, and
  a neutral placeholder that takes no space elsewhere (a disk-usage tool counts every placeholder
  whole: they share one file).
  Its `textures_night` folder holds the night textures, black and sharing one file until
  made.
- `chunks.sqlite`: the downloaded imagery, so that it is not downloaded twice. The photos of the
  sharpest levels (4096 and 8192 px) are kept in the textures themselves instead: a texture made
  coarser for the disk, then built sharp again, downloads them again.
- `regions`: the squares of Live's mesh on the disk, by region, each with the night lights'
  density grids of its squares in its `night` folder; with X-Plane's mesh, the squares made from
  X-Plane's scenery, with their roads, forests and buildings.
- `overlays`: the roads, forests and buildings of Live's squares, linked as `y_osxp_live_overlays`
  and listed right above Live's pack, put back there at every start: X-Plane reads none listed
  under it.

The textures (with the squares of X-Plane's mesh made on your computer) and the imagery share one
disk space, 20 GB by default, set in the Settings tab, and
never under 10 GB at 16/18 nor 20 GB at 16/19 and 17/19: a smaller space is raised to it, and the
window says so (a 20-minute flight took about 4 GB of textures at 16/18 and 12 GB at 17/19). Past
it, Live makes the textures seen longest ago coarser, only where nothing can show it, and drops the
imagery used longest ago. The same tab deletes the textures (built again when flown over) or the
imagery (downloaded again when needed).

On Windows, Live keeps its folder out of Windows Search, whose indexing of its many files kept the
indexer busy for whole flights. Microsoft Defender checks each new file Live writes, which took
about one core for a while at Live's first start. To spare it, add Live's folder as an exclusion
(Windows Security, Virus & threat protection, Manage settings, Exclusions, Add an exclusion,
Folder): a security setting for you to choose, which Live never changes itself.

To switch Live off, put `enabled = false` in `live.toml`, in OrthoStudio XP's own folder
(`~/.orthostudio`, `%USERPROFILE%\.orthostudio` on Windows).

## If something goes wrong

- To take Live out of X-Plane for good: on Windows, uninstalling OrthoStudio XP does it for the
  X-Plane named in the Settings (with X-Plane closed). Elsewhere, or for another X-Plane, quit
  X-Plane, then delete the folder `Resources/plugins/OrthoStudio XP Live` and, in `Custom Scenery`,
  `z_osxp_live` and `y_osxp_live_overlays`: they are links, and deleting them deletes nothing in
  Live's folder. X-Plane drops their lines at its next start.
- Live keeps its log in `LogLive.txt`, at the top of your X-Plane folder, beside X-Plane's own
  `Log.txt`: send both when something went wrong. An error of Live itself is written there too,
  with its details, and the window shows its words. It is written again each time Live's window
  opens, so send it before opening Live again; the ten before are kept in Live's `log` folder.
  The window's Log has a button that shows it in the Finder (File Explorer on Windows).
- Live works with the X-Plane that Build uses: the one named under *Where is X-Plane 12 installed?*,
  in Live's Settings or Build's (it is one setting), or the first one detected when none is named.
  If the window shows another X-Plane than the one you fly, name yours there. Stop Live and quit
  X-Plane first: Live then unchecks its scenery in the X-Plane you leave.
- If Live stops, X-Plane goes on flying over what is on the disk. If the streamer stops on an
  error, the window says so with the error, and the plugin lets X-Plane go on.
- If the app crashes or is ended by force (Activity Monitor, Task Manager), the processes that
  build Live's textures and download its photos end with it a moment later, rather than staying
  in memory until the computer restarts.
- If a texture comes late, X-Plane shows it a little blurry and sharpens it at its next ring.
- If the computer stopped while Live was saving the list of the textures it built (a power cut,
  a crash), Live starts with no list: `LogLive.txt` says so, and the textures around the aircraft
  are built again as X-Plane needs them. Nothing to delete by hand.
- If the photo source refuses your connection (access denied) or does not answer, Live says so under
  the source, takes the photos from Bing Maps meanwhile (the textures read "Photos from Bing
  Maps") and goes back to your source as soon as it answers: nothing to do.
- If Bing Maps is the source, or fails too, the textures read "Downloads refused" or "Downloads
  failing": if your internet connection works, stop Live, choose another source, start it again.
- Quit X-Plane before Stop: Live unchecks its scenery when it stops, and waits for X-Plane to quit
  first.
- Quitting the app while Live streams asks first, in the window.
- If you go back to a version older than 2.6 on a Live folder a later one has used, delete your
  regions in it and install them again with it: it does not read regions square by square.

## Limits

- On X-Plane's mesh, where X-Plane's scenery is installed, Live's regions on the disk filling the
  rest. On Live's own mesh, only over land, where it has squares: the six regions cover all the
  land of the planet but Antarctica, each installed before flying (Install), with the internet
  once.
- Flown with X-Plane 12 on macOS, Windows and Linux.
- Your own tiles have night lights only when built with *Night textures* ([build.md](build.md)),
  and a region installed without its density grids lights its towns evenly.
- External views add nothing: X-Plane takes the textures for the aircraft alone, so a camera taken
  far shows the ground there as sharp as the aircraft's distance allows, a little blurry. Live
  notes how far external views take the camera, flight after flight, for information.
- From a checkout of the repository, `uv run python -m orthostudio.live ui` opens the window and
  `stream` runs Live in a terminal; on a Mac the plugin is compiled the first time, which needs
  Xcode's command-line tools (`xcode-select --install`).
