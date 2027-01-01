# OrthoStudio XP manual: clouds and settings profiles

What came with 1.4.0 and since, step by step, with where to click. The rest of the app is described in the
[README](../README.md) and in [how it works](how-it-works.md).

- [Replacing the clouds of a tile](#replacing-the-clouds-of-a-tile)
- [Settings profiles](#settings-profiles)

## Replacing the clouds of a tile

Aerial photos are sometimes taken under a few clouds, and a tile built from them shows the clouds
on the ground in X-Plane. OrthoStudio XP finds them and puts in their place the ground of another
source that was clear there: Bing, Esri, EOX, or a national source such as PDOK in the
Netherlands. You choose which clouds go and which source takes each one; the tile keeps your choice
in every build after. What the map shows is what X-Plane shows.

### 1. Open the tile's clouds

In the **Library**, on the line of a tile built by OrthoStudio XP, press the cloud in its **Clouds**
column (just after the app starts, a spinner turns in the column's heading while it is read). Its
badges count the tile's clouds: replaced, in blue above, and waiting for **Apply**, in amber below;
its tooltip says them in words. The Plan's map comes over the tile, drawn as X-Plane draws it, from
the tile's own files: nothing is downloaded. Any tile built by OrthoStudio XP can have its clouds
replaced, whatever version built it.

![The Library: the tile +24-102 with its cloud's badges, 3 replaced, 1 waiting for Apply and 17 found, and the bin in its Clouds column](images/manual/clouds-library.png)

### 2. Look for the clouds

Press **Quick search**, or **Fine search** to find the small clouds too, in about twice the time
(it is greyed on a tile built no finer than the quick search reads). The first time, the app asks
to download the tool that finds the clouds: about 110 MB, OpenCV included, depending on the
system. It is downloaded once and runs on your computer: nothing is sent anywhere. Until then the
tile is not drawn on the map: the tool draws it too.

The search reads the tile (the fine one a second time in more detail, where the tile is sharp enough
to hold small clouds), then tries every other source covering the tile under each cloud: whether it
has a picture there, whether it is clear, and how well its ground fits the photo around the cloud.
The quick search takes about half a minute to a minute and a half, the fine one about one and a
half to two and a half minutes. The panel shows where it is; **Stop** ends it. It keeps at most
200 clouds, the largest: a cloud it left out can be outlined by hand (5).

### 3. Choose what to replace

Each cloud found is outlined in yellow on the map and listed in the panel with its size and its
source, for instance *EOX · clear · fit 93 %*: what it has there and how well it fits, the best
first, and beside it the source's level. Beside the panel's
title, the source the tile's own photo comes from. A source showing
the same photo as the tile, which would bring the cloud back, or with no picture there, is greyed.

- Every cloud comes **unticked**. The tool can take something pale for a cloud, such as light,
  muddy water near a coast: look before you tick. The eye beside a cloud brings the map to it.
- **Tick** a cloud, or click its outline on the map (its tooltip says what a click does; its row
  comes to the middle of the list; ticked in the list, the map goes to it when it is not on the
  map): its source's images
  are fetched at the tile's own sharpness, in a few seconds, and the count above the list says one
  more to replace. Its outline turns to the accent colour. If the tool that finds clouds is not on
  your computer yet, the app asks first; say no, and the cloud stays ticked, waiting for its
  images.
- To take another source, choose it in the cloud's menu: it is ticked with it, and the map goes to
  the cloud to show its new images when it is not on the map; zoomed in on a part of it, the map
  stays where it is.
- Beside the source, the cloud's **level**: **Auto**, the best photo whatever its level, or a level
  from the tile's (ZL16 for a ZL16 tile) down to ZL11. Some sources show another photo at a coarser
  level, blurred but without clouds: Esri World Imagery at ZL11 over a tropical forest, for
  instance; where no sharp photo is clear, Auto finds them by itself. In Auto, the source list
  shows what the search found and the photos you took; a level's other tries come back when you
  choose that level again. Choose a level and every
  source is tried under the cloud at that level, in a few seconds (a minute or more for a large
  cloud at a fine level; **Stop** ends it): the source list then says what
  each has there, the best is taken and its images fetched. Choose another source and it stays at
  that level: to try EOX at ZL12, choose ZL12, then EOX. Stopped, the cloud stays as it was;
  *Discard changes*, or a new search finding it again while it is unticked, puts it back to Auto. The cloud's place looks as
  blurred as its level.
- **Tick all** and **Untick all**, above the list, tick or untick every cloud at once. Whatever
  you click, a spinner turns on it, in the cloud's line or in the button, until the app has
  answered; for a cloud, the same spinner goes on until its images are made, and a click on it
  stops them. While two clouds' images or more are being fetched, **Stop all (3)** beside them,
  with the number of clouds at work, stops every one at once.
- A spinner says that a cloud's images are being fetched, beside its name, and on the map a label
  where its number is (the number hidden meanwhile), "Cloud 5: downloading the images"; a click on
  the spinner beside its name stops it. When several clouds work at once (Tick all), only **Stop all
  (n)** turns, with how many are left. Ticking a cloud or choosing its source makes it the current
  one, framed in the list. A found cloud shows its number inside it; one too small to see at the
  map's zoom has a pin you can click.
- A source that did not answer or refused for now says so in the line, and stays the cloud's
  source: **Get its images** asks it again.

![The clouds of +24-102 outlined in yellow on the map, Cloud 1 framed in the list with its sources, the best first](images/manual/clouds-found.jpg)

### 4. Before and After

The banner over the map has two views:

- **After**: what X-Plane shows, read from the tile's own textures, or what it will show once you
  press Apply: where Apply will change a texture, the clouds it lays there are drawn over it.
- **Before**: the tile with no cloud replaced.

When what the tile shows changes, its picture is drawn again; meanwhile the map keeps the last
one, and the sentence over the map says **Drawing the tile…** with a spinner (after Build again,
the map waits for the new one). You can go on clicking. On a large tile, a picture never drawn
before, or After with ticked clouds just after the app starts, can take half a minute. If a
picture cannot be drawn, the panel says why after "The tile's picture:", and the app tries again
30 seconds later.

![After: three clouds ticked, Cloud 1 replaced by Esri Clarity's clear ground, "What X-Plane will show after Apply", Apply (3 changes)](images/manual/clouds-after.jpg)

![Before: the same place with its cloud, "The tile with no cloud replaced"](images/manual/clouds-before.jpg)

**Back to the Plan** closes the clouds and brings the Plan's steps back.

### 5. A cloud the search missed: outline it

Press **Outline a cloud** in the banner, then click around the cloud on the map, point by point.
Double-click the last point, or press Enter, to close it; Escape gives up. The outline is tried
under the sources at once, then takes the place of the unticked clouds found under it and comes in
the list ticked with the best, named *Outline* with the next number (*Outline 20* after 19 clouds
found), with a bin to take it out. Stop it while its sources are tried, and it goes: the clouds
found under it stay.

### 6. Apply

Nothing changes in X-Plane until you press **Apply (3 changes)**. The app says what will change,
and what waits (a cloud whose images are not in yet stays out). Apply does not build the tile: it
changes only the pixels under the clouds in its textures, in a few seconds, and the panel shows
how far it is. The rest of the tile stays exactly as built. It is all or nothing: if a texture
cannot be replaced, nothing changes and the app says why. Quit X-Plane first if it shows the tile:
while it runs, Apply, Restore and Forget are refused whenever they would change a texture, and
nothing changes.

While the tile is being built, waits in the queue, or is being filed in the Library, its clouds
are shown as they are, and nothing can be changed: they are back once that is over. A build of
the tile waits a moment for a task of its clouds to end first (Apply ends what it began, the
others stop).

**Discard changes** puts the list back to what the tile holds.

### 7. Afterwards

The tile keeps its clouds replaced: every build of it after, from the Plan, the Library, Works or
the command line, lays them again on the same photo as soon as it has finished the tile, without
waiting for the build's other tiles. In the Library, the cloud's badges say how many it has
replaced (above) and how many changes wait for Apply (below); its tooltip says both in words.

A cloud is chosen on a photo. Build the tile from another source or at another level, change the
colours of the tile or of a zone near the cloud, or let its source send new images, and the photo
under the cloud is another one. The build then puts the photo back there, as photographed, and
the cloud's line says why. It stays ticked: get its images again on the new photo, and one
**Apply** replaces it again. Go back to the first settings, and the next build lays it again by
itself, as long as you did not use **Apply** or **Restore** on that tile in between. The Plan,
and the question of **Build again** in the Library, say it before such a build.

**Restore the original photos** asks, then puts every texture back as built, in a few seconds,
and unticks the clouds; your list stays, to tick them again later. Deleting a tile keeps its list
of clouds: built again, it gets them back, as all the rest. To start again from nothing, **Forget
the clouds** beside it, or the bin in the tile's Clouds cell in the Library, puts the original
photos back and erases the tile's list of clouds with their images.

### 8. Many tiles at once

In the **Library**, tick the tiles, then open **Clouds** in the bar over the table:

- **Find** runs the quick search on each tile ticked that was never searched, several at once
  (four on a computer with 32 GB of memory or more, fewer below). A tile already searched is left
  as it is, its clouds there to look at. Then open each tile's clouds, tick and **Apply** as above.
- **Find and apply…** does the same, then replaces at once every cloud a clear source was found
  under, without showing them first; a tile already searched is not searched again. It asks
  first, since the tool sometimes takes pale ground or muddy water for a cloud: **Restore the
  original photos**, in a tile's clouds, puts it back. A cloud it could not replace (its images
  failed, or no source was clear enough at the tile's level) is left unticked, counted in the
  tile's badge: open the tile to look at it, or run Find and apply again.
- **Forget…** asks, then forgets the clouds of the tiles ticked, one after the other, as the bin
  does: the original photos back and the lists of clouds erased. A line under the bar says which
  of how many.

While it works, a line under the bar says each tile at work and its step, then how many wait, with
**Stop** for all of them, and a yellow note says it takes several minutes a tile and the whole
processor: better not to build tiles or fly in X-Plane meanwhile. The searches run several at
once; the images are got one tile at a time. In the Clouds column, a tile waiting has its cloud
dimmed and one at work a spinner; a badge counts the clouds found that wait for your look (0 when
a search found none, no badge when the tile was never searched), and the tooltip says the last
failure, if any. The rest of the app can be used meanwhile.

![The Library during a search of four Amazon tiles: the line "Clouds: -03-051 search 62 % · -02-051 search 57 % · …" with Stop, the yellow note, a spinner in the Clouds cell of each tile at work, and the 200 clouds found in the tile already searched](images/manual/clouds-batch.png)

**Stop**, or quitting the app, ends them all: a tile searched keeps its clouds, one still searching
or waiting is not searched, and one stopped before its Apply is left as it was, nothing ticked.
Four tiles of the Amazon, 200 clouds each, three of them never searched, took seven and a half
minutes on an Apple M4 Pro.

## Settings profiles

A profile is a set of settings kept under a name, to build some tiles one way and others another:
sharp, with every airfield, for the mountains you fly low over; light for the plains you cross.

### 1. Make a profile

In **Settings**, change the answers you want, or start from a preset. Then press **Save as a new
profile…** beside **Save**. The bar asks for a name: type it and press **Create the profile**.

![The bar asking the new profile's name, "Everyday", with Create the profile and Cancel](images/manual/profile-new.png)

The settings saved until then stay in a profile of their own, called *Main* the first time.

### 2. The profile in use

The top of Settings shows the profile in use. Choose another in the list to work on it; **Rename**
and **Delete** act on the one shown. **Save** says which profile it writes into, for instance
*Save in "Everyday"*.

![The top of Settings: the profile Sharp airports in use, with Rename and Delete, above the presets](images/manual/profile-settings.png)

A profile keeps the look of the tiles: every question, the photo colours and the finer settings.
What belongs to the computer is the same for all of them: the X-Plane folder, the data folder,
SimBrief, the map data, the patches folder, the update check and the memory a build may take.
Deleting a profile deletes only its settings, never a tile.

### 3. Build with a profile

In step 1 of the **Plan**, **Settings profile** sets the build's imagery source, detail level and
every other setting. You can still change the source or the level for one build. When they no
longer match the profile's, a line says what the profile holds, and **Use them** takes them back.

![Step 1 of the Plan: the profile Sharp airports chosen, the level changed to ZL15, and the line "The profile Sharp airports is set to ZL17" with Use them](images/manual/profile-plan.png)

Works names the profile each build used.
