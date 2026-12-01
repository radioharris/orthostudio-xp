# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""Coded errors with a remedy.

Every failure or silent degradation that OrthoStudio XP can meet has a stable code
(``DOMAIN_SNAKE_CASE``), an English message, a remedy for the user, a severity and
an action. This module is the executable registry.

Usage::

    raise OsxpError("DEM_DOWNLOAD_FAILED", context={"tile": "+43+005", "url": url})

    try:
        ...
    except Exception as exc:
        emit(render_json(exc))
"""

from __future__ import annotations

import enum
import errno
import json
import re
import string
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePath
from types import MappingProxyType
from typing import Any

__all__ = [
    "CODE_PATTERN",
    "DOMAINS",
    "REGISTRY",
    "SCHEMA_VERSION",
    "Action",
    "ErrorSpec",
    "OsxpError",
    "Severity",
    "by_domain",
    "codes",
    "disk_trouble",
    "render_json",
    "spec_for",
    "store_trouble",
    "wrap",
]

SCHEMA_VERSION = 1

DOMAINS: tuple[str, ...] = (
    "OSM",
    "DEM",
    "MESH",
    "MASK",
    "IMG",
    "TEX",
    "DSF",
    "XP",
    "CFG",
    "NET",
    "SYS",
    "ZONE",
    "CLOUD",
)

CODE_PATTERN = re.compile(r"^(" + "|".join(DOMAINS) + r")_[A-Z0-9]+(?:_[A-Z0-9]+)*$")


class Severity(enum.StrEnum):
    """How much the outcome of the node is affected."""

    BLOCKING = "blocking"
    DEGRADED = "degraded"
    INFO = "info"


class Action(enum.StrEnum):
    """What the scheduler does with the node that raised the error."""

    STOP = "stop"
    CONTINUE = "continue"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    """Registry entry: default message and remedy templates for one code."""

    code: str
    severity: Severity
    action: Action
    message: str
    remedy: str

    @property
    def domain(self) -> str:
        """Domain prefix of the code (``OSM`` for ``OSM_LAYER_UNAVAILABLE``)."""
        return self.code.split("_", 1)[0]


_B, _D, _I = Severity.BLOCKING, Severity.DEGRADED, Severity.INFO
_S, _C = Action.STOP, Action.CONTINUE


def _spec(code: str, severity: Severity, action: Action, message: str, remedy: str) -> ErrorSpec:
    return ErrorSpec(code, severity, action, message, remedy)


_SPECS: tuple[ErrorSpec, ...] = (
    # ---------------------------------------------------------------- OSM
    _spec(
        "OSM_MIRROR_UNREACHABLE",
        _I,
        _C,
        "Overpass mirror {mirror} did not answer ({reason}).",
        "Another server is tried at once, and the whole list again after a pause.",
    ),
    _spec(
        "OSM_MIRROR_REJECTED",
        _I,
        _C,
        "Overpass mirror {mirror} rejected the query with HTTP {status}.",
        "Waiting {delay} s before retrying on another mirror; reduce parallel OSM requests if "
        "it persists.",
    ),
    _spec(
        "OSM_MIRROR_RATE_LIMITED",
        _I,
        _C,
        "Map data server {mirror} is not taking more requests from you for now ({delay}).",
        "These servers count requests per internet address, and a whole region is hundreds of "
        "them: wait a few minutes and build again, or build fewer tiles at a time. Another "
        "server is tried meanwhile.",
    ),
    _spec(
        "OSM_RESPONSE_TRUNCATED",
        _I,
        _C,
        "Overpass answer for layer {layer} was truncated (no closing tag).",
        "The query is retried; a truncated cached file is deleted and fetched again.",
    ),
    _spec(
        "OSM_RESPONSE_ERROR",
        _I,
        _C,
        "Overpass returned an error body for layer {layer} ({reason}).",
        "The bounding box is split into smaller queries and retried.",
    ),
    _spec(
        "OSM_LAYER_UNAVAILABLE",
        _B,
        _S,
        "OSM layer {layer} for tile {tile} could not be obtained from any mirror.",
        "Build again: a new build asks every source and every server afresh. If it keeps "
        "failing, the public servers are having a bad day; wait a while, or build fewer tiles "
        "at a time. The tiles already finished are kept.",
    ),
    _spec(
        "OSM_LIBRARY_KEY_REFUSED",
        _I,
        _C,
        "The prepared map library at {url} refused the key (HTTP {status}).",
        "This version's key is no longer accepted: the map data is downloaded from the public "
        "servers instead, which is slower but gives the same scenery. Updating OrthoStudio XP "
        "brings a current key.",
    ),
    _spec(
        "OSM_LIBRARY_UNREACHABLE",
        _I,
        _C,
        "The prepared map library at {url} did not answer ({reason}).",
        "The map data is downloaded from the public servers instead, which is slower but gives "
        "the same scenery. Nothing to do.",
    ),
    _spec(
        "OSM_LIBRARY_INCOMPLETE",
        _D,
        _C,
        "The prepared map library lists {layer} of tile {tile} and did not serve it ({reason}).",
        "The library is left alone for the rest of this build and the map data comes from the "
        "public servers. If it keeps happening, the library is being rebuilt: build again later.",
    ),
    _spec(
        "OSM_PREPARED_SET_ASIDE",
        _I,
        _C,
        "{source} failed twice ({reason}); the rest of this build reads its map data live.",
        "Nothing to do: the scenery is the same, the download is slower. A folder or an address "
        "in Settings that names nothing is the usual cause.",
    ),
    _spec(
        "OSM_PREPARED_FOLDER_MISSING",
        _I,
        _C,
        "The map data folder {path} does not exist, so nothing is read from it.",
        "Point the setting at the folder that holds the prepared layers, or clear it: an empty "
        "setting sends every tile to the public servers, which is what happens now anyway.",
    ),
    _spec(
        "OSM_CACHE_UNREADABLE",
        _D,
        _C,
        "Cached OSM file {path} is unreadable.",
        "Delete that file and build the tile again; it is downloaded afresh.",
    ),
    _spec(
        "OSM_CACHE_WRITE_FAILED",
        _I,
        _C,
        "OSM cache file {path} could not be written ({reason}).",
        "Free disk space or fix permissions on the cache directory; the build continues.",
    ),
    _spec(
        "OSM_COAST_ON_LAND",
        _D,
        _C,
        "The OSM coastline of tile {tile} would make it all sea where X-Plane draws land "
        "({share} of it): it is ignored, the tile is land.",
        "Nothing to do. To help others, check the natural=coastline way near {where} in "
        "OpenStreetMap: it is usually a building, an island in a river or a lake.",
    ),
    _spec(
        "OSM_COAST_OPEN_END",
        _B,
        _S,
        "OSM coastline stops inside tile {tile} at {points}.",
        "Fix the coastline in OpenStreetMap at the given positions, then build this tile again.",
    ),
    _spec(
        "OSM_COAST_ORIENTATION",
        _B,
        _S,
        "OSM coastline of tile {tile} has a way with water on the wrong side.",
        "Reverse the faulty coastline way in OpenStreetMap, then build this tile again.",
    ),
    _spec(
        "OSM_COAST_TRIPLE_JUNCTION",
        _B,
        _S,
        "OSM coastline of tile {tile} has a triple junction near lat={lat} lon={lon}.",
        "Fix the junction in OpenStreetMap, then build this tile again.",
    ),
    _spec(
        "OSM_WAY_NOT_CLOSED",
        _I,
        _C,
        "OSM way {osm_id} used as a polygon is not closed; skipped.",
        "Nothing to do; the feature is listed in the decision report.",
    ),
    _spec(
        "OSM_WAY_INVALID",
        _I,
        _C,
        "OSM way {osm_id} is an invalid polygon; skipped.",
        "Nothing to do; correct the geometry in OSM if the feature matters.",
    ),
    _spec(
        "OSM_RELATION_INVALID",
        _I,
        _C,
        "OSM relation {osm_id} yields an invalid polygon; skipped.",
        "Nothing to do; the relation is listed in the decision report.",
    ),
    _spec(
        "OSM_WATER_MERGE_FAILED",
        _B,
        _S,
        "Inland water polygons of tile {tile} could not be merged ({reason}).",
        "Build the tile again; if the water still cannot be merged, send serve.log with a report.",
    ),
    _spec(
        "OSM_LAKE_TREATED_AS_SEA",
        _I,
        _C,
        "Water body {name} ({area_km2} km2) exceeds max_area and is rendered like the sea.",
        "Raise max_area (Settings, Advanced) to keep the orthophoto on this lake.",
    ),
    _spec(
        "OSM_AIRPORT_TAG_INVALID",
        _D,
        _C,
        "Aerodrome element near {point} has an unusable geometry; airport skipped.",
        "Check the aerodrome element in OSM near the given point.",
    ),
    _spec(
        "OSM_AIRPORT_BOUNDARY_INVALID",
        _D,
        _C,
        "Boundary of airport {airport} is an invalid polygon; runways only are used.",
        "Fix the aerodrome outline in OSM; runways are still flattened.",
    ),
    _spec(
        "OSM_AIRPORT_TOO_SMALL",
        _I,
        _C,
        "Airport {airport} is below the size threshold and is ignored.",
        "Nothing to do; listed in the decision report.",
    ),
    _spec(
        "OSM_AIRPORT_SMOOTHING_INVALID",
        _D,
        _C,
        "Airport {airport} carries smoothing_pix={value}, outside {range}; the tile setting "
        "apt_smoothing_pix is used instead.",
        "Fix the smoothing_pix tag of the aerodrome in OSM, or remove it.",
    ),
    _spec(
        "OSM_RUNWAY_REJECTED",
        _D,
        _C,
        "A runway of airport {airport} was rejected ({reason}) and is not flattened.",
        "Edit the airports layer in JOSM, or tag the runway way custom=yes to bypass the check.",
    ),
    _spec(
        "OSM_AIRPORT_SURFACE_INVALID",
        _I,
        _C,
        "A {surface} area of airport {airport} is not a valid polygon; skipped.",
        "Nothing to do; listed in the decision report.",
    ),
    _spec(
        "OSM_AIRPORT_INFO_UNAVAILABLE",
        _D,
        _C,
        "Airport list of tile {tile} is unavailable; airport cover and refinement are skipped.",
        "Rebuild the vector stage of the tile.",
    ),
    _spec(
        "OSM_PATCH_INVALID",
        _D,
        _C,
        "Patch file {path} is invalid ({reason}); the tile is built without it.",
        "Fix the patch file and rebuild the tile.",
    ),
    # ---------------------------------------------------------------- DEM
    _spec(
        "DEM_DOWNLOAD_FAILED",
        _B,
        _S,
        "Elevation data for cell {cell} could not be downloaded from {source} ({reason}).",
        "Check the source for this cell; place a .hgt or GeoTIFF file manually in the "
        "elevation directory, or choose another source.",
    ),
    _spec(
        "DEM_TILE_UNAVAILABLE",
        _B,
        _S,
        "No elevation data for tile cell {cell} from source {source} ({reason}); OrthoStudio XP "
        "does not build a flat tile.",
        "With the X-Plane relief (the default), install this region of the X-Plane 12 Global "
        "Scenery with the X-Plane installer. Otherwise choose another relief source, or give "
        "your own elevation file (custom_dem).",
    ),
    _spec(
        "DEM_OVERLAY_UNAVAILABLE",
        _D,
        _C,
        "No elevation data from {source} over cell {cell}: the relief laid under it is used "
        "alone there.",
        "Nothing to do: the source covers part of the country only (Canada's lidar), and the "
        "base relief answers for the rest.",
    ),
    _spec(
        "DEM_FILE_TOO_LARGE",
        _D,
        _C,
        "Elevation file {path} holds {points_m} million points, which take {need_gb} GB of memory "
        "to read, more than half of this computer's {ram_gb} GB{advice}.",
        "Use a computer with more memory for this tile, or a coarser copy of the file.",
    ),
    _spec(
        "DEM_OVERLAY_NOT_REFINED",
        _D,
        _C,
        "Your own file for cell {cell} ({own}, {own_m} m between two points) was laid on the "
        "{base_m} m grid of {source}: at its own resolution the relief of this square would take "
        "{need_gb} GB of memory, more than half of this computer's {ram_gb} GB.",
        "Name the file itself as your own elevation file in Settings, which reads it at its own "
        "resolution, or use a computer with more memory for this tile.",
    ),
    _spec(
        "DEM_OVERLAY_COARSER",
        _D,
        _C,
        "Your own file for cell {cell} ({own}) has {own_m} m between two points, where {source} "
        "has {base_m} m: the finer of the two is used, so {source} answers over this square.",
        "Nothing to do. Put a file at least as fine as the relief you chose in the folder, or "
        "choose a coarser relief, if you want your own file to answer here.",
    ),
    _spec(
        "DEM_VIEW_COARSER",
        _D,
        _C,
        "viewfinderpanoramas has no 30 m relief over cell {cell}: its 90 m is used there.",
        "Nothing to do: viewfinderpanoramas has 30 m over part of the world only.",
    ),
    _spec(
        "DEM_NEIGHBOUR_UNAVAILABLE",
        _D,
        _C,
        "Elevation data for neighbouring cell {cell} is unavailable; the tile border uses the "
        "tile's own data.",
        "Provide the neighbour DEM to remove a possible seam at the border.",
    ),
    _spec(
        "DEM_SOURCE_MANUAL_DOWNLOAD",
        _B,
        _S,
        "Elevation source {source} requires a manual download; {expected_name} is missing.",
        "Download the file manually into the elevation directory, or switch to "
        "Viewfinderpanoramas.",
    ),
    _spec(
        "DEM_FILE_UNREADABLE",
        _B,
        _S,
        "Elevation file {path} is unreadable ({reason}).",
        "Delete the file so it is downloaded again, or replace it with a valid one.",
    ),
    _spec(
        "DEM_RASTER_LIBRARY_MISSING",
        _B,
        _S,
        "Raster {path} needs the optional raster library, which is not installed.",
        "Convert the DEM to .hgt, or to an uncompressed GeoTIFF.",
    ),
    _spec(
        "DEM_NODATA_UNDECLARED",
        _I,
        _C,
        "Raster {path} declares no nodata value; -32768 is assumed.",
        "Nothing to do unless holes appear; declare nodata in the raster.",
    ),
    _spec(
        "DEM_EPSG_UNDECLARED",
        _I,
        _C,
        "Raster {path} declares no CRS; EPSG:4326 is assumed.",
        "Nothing to do if the raster is in geographic coordinates.",
    ),
    _spec(
        "DEM_EPSG_UNSUPPORTED",
        _B,
        _S,
        "Raster {path} is in EPSG:{epsg}; only EPSG:4326 is supported.",
        "Reproject the DEM to EPSG:4326 (for example gdalwarp -t_srs EPSG:4326).",
    ),
    _spec(
        "DEM_VOIDS_FILLED_WITH_ZERO",
        _D,
        _C,
        "{count} nodata pixels of cell {cell} were set to 0 m.",
        "If this is not sea: from 10,000 voids in a cell no setting fills them, so use a DEM "
        "without voids for this cell; with fewer, set fill_nodata to nearest.",
    ),
    _spec(
        "DEM_CELL_ASSUMED_OCEAN",
        _I,
        _C,
        "Cell {cell} is marked as ocean in the world bitmap; elevation is 0 m.",
        "Provide a DEM file for the cell if it is not open sea.",
    ),
    _spec(
        "DEM_CACHE_STALE",
        _B,
        _S,
        "Cached elevation of tile {tile} does not match the current DEM settings.",
        "Rebuild the vector stage of the tile.",
    ),
    # ---------------------------------------------------------------- MESH
    _spec(
        "MESH_INPUT_MISSING",
        _B,
        _S,
        "Input {path} for the mesh stage of tile {tile} is missing.",
        "Run the build; OrthoStudio XP orders the stages itself.",
    ),
    _spec(
        "MESH_TILE_ASSUMED_SEA",
        _D,
        _C,
        "Tile {tile} has no coastline and a flat DEM; the whole tile is seeded as sea.",
        "Check the DEM and the coastline of this tile; force land with sea_seed = none.",
    ),
    _spec(
        "MESH_QUALITY_RELAXED",
        _D,
        _C,
        "Triangle4XP could not meet min_angle={min_angle} on tile {tile}; retried with 0.",
        "Check the OSM layers reported as invalid for this tile.",
    ),
    _spec(
        "MESH_TRIANGULATION_FAILED",
        _B,
        _S,
        "Triangle4XP failed on tile {tile} (exit code {returncode}).",
        "Close other programs to free memory, then build this tile again. If it happens again, "
        "send serve.log with a report naming the tile.",
    ),
    _spec(
        "MESH_ALTITUDE_MISSING",
        _D,
        _C,
        "{count} points of airports, roads or patches on tile {tile} had no altitude; they keep "
        "the height of the ground.",
        "Nothing to do for this tile. Send serve.log with a report naming the tile: the map data "
        "of one of its airports or roads needs a fix in OrthoStudio XP.",
    ),
    _spec(
        "MESH_TRIANGLE_BUDGET_REACHED",
        _I,
        _C,
        "Triangle budget of {limit_tris} M reached on tile {tile}; the mesh is coarser than "
        "curvature_tol asks.",
        "Raise limit_tris or curvature_tol for this tile.",
    ),
    _spec(
        "MESH_WEIGHT_MAP_INCOMPLETE",
        _D,
        _C,
        "Coastline refinement map of tile {tile} is incomplete ({reason}).",
        "The coastline layer of the vector stage is reused; nothing to do.",
    ),
    # ---------------------------------------------------------------- MASK
    _spec(
        "MASK_NEIGHBOUR_MESH_MISSING",
        _D,
        _C,
        "Neighbour tile {neighbour} has no mesh; masks of tile {tile} may show a hard edge at "
        "that border.",
        "Build the neighbouring tile with this one, or this one again once the neighbour is "
        "built: its masks then follow the shore across that border.",
    ),
    _spec(
        "MASK_NEIGHBOUR_MESH_UNREADABLE",
        _D,
        _C,
        "Neighbour mesh {path} is unreadable; skipped for the masks of tile {tile}.",
        "Rebuild the neighbour mesh.",
    ),
    _spec(
        "MASK_STALE",
        _D,
        _C,
        "Masks of tile {tile} were built for another mesh or other parameters.",
        "Rebuild the masks of the tile.",
    ),
    _spec(
        "MASK_DISTANCE_MISSING",
        _D,
        _C,
        "Distance mask {mask} is missing; bathymetry of tile {tile} is flat there.",
        "Distance masks are enabled automatically with XP12 water; rebuild the masks.",
    ),
    _spec(
        "MASK_FILE_UNREADABLE",
        _B,
        _S,
        "Mask file {path} is unreadable ({reason}).",
        "Delete the file and rebuild the masks of this tile.",
    ),
    _spec(
        "MASK_CUSTOM_EXTENT_INVALID",
        _B,
        _S,
        "Custom mask extent {extent} is missing or unreadable.",
        "Check the extent name and its PNG in the Extents directory.",
    ),
    # ---------------------------------------------------------------- IMG
    _spec(
        "IMG_TILE_PLACEHOLDER",
        _I,
        _C,
        "Provider {provider} returned a placeholder for chunk {chunk}; parent used.",
        "Nothing to do; the area has no imagery at this zoom level.",
    ),
    _spec(
        "IMG_TILE_PARENT_FALLBACK",
        _I,
        _C,
        "Chunk {chunk} missing at ZL{zl}; replaced by its parent {levels} level(s) above.",
        "Nothing to do; listed in the decision report.",
    ),
    _spec(
        "IMG_TILE_MISSING",
        _D,
        _C,
        "Chunk {chunk} of texture {texture} could not be obtained from {provider}.",
        "The texture is marked incomplete; use Retry missing textures once the provider is back.",
    ),
    _spec(
        "IMG_TILE_CORRUPTED",
        _I,
        _C,
        "Provider {provider} sent an undecodable image for chunk {chunk}.",
        "Retried; if it persists the provider is degraded.",
    ),
    _spec(
        "IMG_BAD_CONTENT_TYPE",
        _D,
        _C,
        "Provider {provider} answered {content_type} instead of an image for chunk {chunk}.",
        "The source needs a token or is no longer served; choose another source in the Plan, "
        "and use Checks to see which sources answer.",
    ),
    _spec(
        "IMG_CACHE_INCOMPLETE",
        _D,
        _C,
        "Cached texture {texture} contains {count} missing chunk(s).",
        "Retry missing textures downloads only the missing chunks.",
    ),
    _spec(
        "IMG_COLOR_FILTER_FAILED",
        _I,
        _C,
        "Colour filter {filter} failed on texture {texture}; the texture is kept unfiltered.",
        "Check the filter definition.",
    ),
    _spec(
        "IMG_COMBINED_NO_DATA",
        _D,
        _C,
        "Combined provider {provider} has no layer with data for {texture}.",
        "Add a fallback layer to the .comb file or change the provider for this zone.",
    ),
    _spec(
        "IMG_EXTENT_UNTESTABLE",
        _D,
        _C,
        "Coverage of extent {extent} could not be tested ({reason}); treated as no data.",
        "Check the extent files in the Extents directory.",
    ),
    _spec(
        "IMG_EXTENT_DATA_MISSING",
        _B,
        _S,
        "Extent {extent} needs OSM data that is absent or empty.",
        "Download the extent data as documented, or remove the layer.",
    ),
    _spec(
        "IMG_LOCAL_TILE_MISSING",
        _D,
        _C,
        "Local imagery file {path} of provider {provider} is absent.",
        "Check the local imagery directory of the provider.",
    ),
    _spec(
        "IMG_CUSTOM_URL_MODULE_INVALID",
        _D,
        _C,
        "Token plugin {path} could not be loaded ({reason}); its providers are unavailable.",
        "Fix or remove the token plugin.",
    ),
    # ---------------------------------------------------------------- TEX
    _spec(
        "TEX_NIGHT_GRIDS_FAILED",
        _B,
        _S,
        "The night lights' grids of the region {region} could not be downloaded ({reason}).",
        "Check the internet connection, then try again: each region's grids are downloaded once.",
    ),
    _spec(
        "TEX_MISSING",
        _B,
        _S,
        "{count} texture(s) referenced by the DSF of tile {tile} are missing.",
        "Use Retry missing textures; the DSF is installed only once every texture exists.",
    ),
    _spec(
        "TEX_ENCODE_FAILED",
        _B,
        _S,
        "DDS encoding of {texture} failed with {encoder} ({reason}).",
        "This texture is not built. Run osxp doctor, which says which encoders this machine "
        "has, and install one it names.",
    ),
    _spec(
        "TEX_ENCODER_UNAVAILABLE",
        _B,
        _S,
        "No DDS encoder is available ({reason}).",
        "Run osxp doctor, which says which encoders this machine has, and install one it names.",
    ),
    _spec(
        "TEX_GEOTIFF_TOOL_MISSING",
        _D,
        _C,
        "GeoTIFF export needs GDAL, which is not installed.",
        "Install GDAL for GeoTIFF export; DDS output is unaffected.",
    ),
    # ---------------------------------------------------------------- DSF
    _spec(
        "DSF_GLOBAL_SCENERY_MISSING",
        _B,
        _S,
        "X-Plane 12's own scenery for {tile} was not found (its Global Scenery DSF).",
        "Install the region with {tile} with X-Plane's installer (Add or Remove Scenery); if "
        "it is installed, set the X-Plane directory.",
    ),
    _spec(
        "DSF_GLOBAL_SCENERY_COPY_FAILED",
        _B,
        _S,
        "X-Plane 12's own scenery for {tile} could not be read ({reason}).",
        "Check that the disk of the X-Plane folder is connected and that OrthoStudio XP may read "
        "it; if the file is damaged, reinstall the region with {tile} with X-Plane's installer "
        "(Add or Remove Scenery).",
    ),
    _spec(
        "DSF_SOURCE_DECOMPRESS_FAILED",
        _B,
        _S,
        "Global Scenery DSF for {tile} could not be decompressed ({reason}).",
        "Reinstall Global Scenery for this tile in X-Plane.",
    ),
    _spec(
        "DSF_SOURCE_CORRUPTED",
        _B,
        _S,
        "Global Scenery DSF for {tile} is not a valid DSF file.",
        "Reinstall Global Scenery for this tile in X-Plane.",
    ),
    _spec(
        "DSF_ACTIVATION_FAILED",
        _B,
        _S,
        "Final DSF of tile {tile} could not be moved into place ({reason}).",
        "Close X-Plane or unlock the file, then run Install again.",
    ),
    _spec(
        "DSF_POOL_OVERFLOW",
        _B,
        _S,
        "A vertex pool of tile {tile} exceeds 65535 entries.",
        "Send serve.log with a report of what you were building; the README says where it is on "
        "each system.",
    ),
    _spec(
        "DSF_MESH_OUTSIDE_TILE",
        _B,
        _S,
        "Mesh cell ({til_x}, {til_y}) at ZL{mesh_zl} of tile {tile} is outside the tile.",
        "The mesh must be clamped to the 1x1 degree tile; rebuild the mesh of this tile.",
    ),
    _spec(
        "DSF_OVERLAY_SOURCE_MISSING",
        _B,
        _S,
        "Overlay source DSF for {tile} was not found at {path}.",
        "Set the X-Plane directory or the overlay source scenery.",
    ),
    # ---------------------------------------------------------------- XP
    _spec(
        "XP_RUNNING",
        _B,
        _S,
        "X-Plane is running; the scenery cannot be installed now.",
        "Quit X-Plane, then run Install again.",
    ),
    _spec(
        "XP_DIR_NOT_FOUND",
        _B,
        _S,
        "X-Plane directory {path} was not found.",
        "Choose the X-Plane 12 folder in Settings (osxp doctor detects it).",
    ),
    _spec(
        "XP_GLOBAL_SCENERY_NOT_FOUND",
        _B,
        _S,
        "Global Scenery is not installed in {path}.",
        "Install Global Scenery from the X-Plane installer.",
    ),
    _spec(
        "XP_SCENERY_PACKS_UNWRITABLE",
        _B,
        _S,
        "scenery_packs.ini at {path} cannot be written ({reason}).",
        "Fix permissions on the file; the pack is built but not activated.",
    ),
    _spec(
        "XP_LINK_FAILED",
        _B,
        _S,
        "Link {link} to the scenery pack could not be created ({reason}).",
        "Enable Developer Mode on Windows or copy the pack into Custom Scenery.",
    ),
    _spec(
        "XP_PACK_ONLY_COPY",
        _B,
        _S,
        "The only folder of tile {tile} is inside X-Plane's own Custom Scenery ({path}), so "
        "taking it out of X-Plane would delete it.",
        "Move that folder somewhere else, then add the tile to X-Plane again from the Library. "
        "If you meant to remove the tile and its files, use Delete, which asks first.",
    ),
    _spec(
        "XP_PACK_CONFLICT",
        _I,
        _C,
        "Tile {tile} is also provided by pack {pack}.",
        "The order in scenery_packs.ini is adjusted; remove the duplicate pack if unwanted.",
    ),
    # ---------------------------------------------------------------- CFG
    _spec(
        "CFG_GLOBAL_FILE_MISSING",
        _I,
        _C,
        "No global configuration found at {path}; defaults are used.",
        "A default configuration is written.",
    ),
    _spec(
        "CFG_LINE_INVALID",
        _B,
        _S,
        "Configuration {path} line {line}: {reason}.",
        "Fix the line; OrthoStudio XP validates the whole configuration before building.",
    ),
    _spec(
        "CFG_TILE_FILE_MISSING",
        _I,
        _C,
        "No configuration found for tile {tile}; the global one is used.",
        "A tile configuration is created from the global one.",
    ),
    _spec(
        "CFG_TILE_WRITE_FAILED",
        _D,
        _C,
        "Configuration {path} could not be written ({reason}).",
        "Fix permissions on the file.",
    ),
    _spec(
        "CFG_ZONE_LIST_INVALID",
        _B,
        _S,
        "Zone {index} of tile {tile} is invalid: {reason}.",
        "Fix the zone definition; zones are validated and drawn before the build.",
    ),
    _spec(
        "CFG_PROVIDER_UNKNOWN",
        _B,
        _S,
        "Provider {provider} is unknown.",
        "Choose a source from the list in the Plan; Checks says which ones answer.",
    ),
    _spec(
        "CFG_PROVIDER_DEFINITION_INVALID",
        _B,
        _S,
        "Provider definition {path} is invalid (field {field}: {reason}).",
        "Fix the provider file or remove the provider.",
    ),
    _spec(
        "CFG_PROVIDER_OUT_OF_COVERAGE",
        _B,
        _S,
        "Imagery source {provider} covers {extent} only, not tile(s) {tiles}.",
        "Choose a source that covers these tiles: Bing Maps and Esri cover the whole world.",
    ),
    _spec(
        "SYS_TILES_OPEN_SEA",
        _I,
        _C,
        "{tiles}: open sea. X-Plane has no scenery there and draws its own water: OrthoStudio XP "
        "leaves it out.",
        "Nothing to do; to build something, choose squares with land.",
    ),
    _spec(
        "CFG_DATA_DIR_INVALID",
        _B,
        _S,
        "The data folder {path} cannot be used: {reason}.",
        "Choose a folder on a disk of this computer formatted APFS or Mac OS Extended (Mac), "
        "NTFS (Windows) or ext4 (Linux); a folder shared over a network or with a virtual machine "
        "will not do, whatever its disk's format.",
    ),
    _spec(
        "CFG_DATA_DIR_MISSING",
        _B,
        _S,
        "The data folder {path} was not found.",
        "Plug in the disk it is on, or choose another folder in Settings.",
    ),
    _spec(
        "CFG_SIMBRIEF_USER_MISSING",
        _B,
        _S,
        "No SimBrief name is set.",
        "Settings asks for your SimBrief name, the one you sign in with.",
    ),
    _spec(
        "CFG_SIMBRIEF_USER_UNKNOWN",
        _B,
        _S,
        "SimBrief does not know {user}.",
        "Check the name in Settings: it is your SimBrief name, or your pilot ID.",
    ),
    _spec(
        "CFG_SIMBRIEF_NO_PLAN",
        _B,
        _S,
        "SimBrief has no flight plan for {user}.",
        "Generate a flight plan on simbrief.com, then try again.",
    ),
    _spec(
        "CFG_SIMBRIEF_PLAN_EMPTY",
        _B,
        _S,
        "The last SimBrief plan says nothing of where it goes.",
        "Generate a flight plan on simbrief.com, then try again.",
    ),
    _spec(
        "CFG_PLAN_FILE_INVALID",
        _B,
        _S,
        "The flight plan {file} could not be read: {reason}.",
        "Choose a plan saved by Little Navmap (.lnmpln) or exported for X-Plane (.fms).",
    ),
    _spec(
        "CFG_LATLON_INVALID",
        _B,
        _S,
        "Tile coordinates {lat},{lon} are outside the supported range.",
        "Enter integer tile coordinates with latitude in [-85, 84] and longitude in [-180, 179].",
    ),
    _spec(
        "CFG_VALUE_INVALID",
        _B,
        _S,
        "Parameter {name} has an invalid value {value}.",
        "Set {name} to a value of type {type} in range {range}.",
    ),
    _spec(
        "CFG_DEM_SOURCE_INVALID",
        _B,
        _S,
        "Elevation source {source} is unknown or unreadable.",
        "Choose a source from the list or a readable raster path for custom_dem.",
    ),
    _spec(
        "CFG_BUILD_DIR_UNWRITABLE",
        _B,
        _S,
        "Output directory {path} cannot be written ({reason}).",
        "Fix permissions on the directory or choose another output directory.",
    ),
    # ---------------------------------------------------------------- NET
    _spec(
        "NET_OFFLINE",
        _B,
        _S,
        "No network: none of the required hosts can be reached.",
        "Check the network connection, then build again: what was already downloaded is kept.",
    ),
    _spec(
        "NET_CONNECTION_FAILED",
        _I,
        _C,
        "Connection to {host} failed ({reason}).",
        "Retried with backoff.",
    ),
    _spec(
        "NET_SIMBRIEF_FAILED",
        _B,
        _S,
        "SimBrief could not be reached ({reason}).",
        "Try again in a moment; if it keeps failing, SimBrief itself may be down.",
    ),
    _spec(
        "NET_TIMEOUT",
        _I,
        _C,
        "Request to {host} timed out after {timeout} s.",
        "Retried; a slow host is hedged with a second request.",
    ),
    _spec(
        "NET_RATE_LIMITED",
        _D,
        _C,
        "Host {host} is rate limiting requests (HTTP {status}).",
        "Requests to the host are slowed down; wait or use another provider.",
    ),
    _spec(
        "NET_FORBIDDEN",
        _B,
        _S,
        "Host {host} refused the request (HTTP 403).",
        "Downloads from the host are paused; wait before retrying and check the provider's "
        "terms of use.",
    ),
    _spec(
        "NET_SERVER_ERROR",
        _I,
        _C,
        "Host {host} answered HTTP {status}.",
        "Retried with backoff.",
    ),
    _spec(
        "NET_UNEXPECTED_STATUS",
        _D,
        _C,
        "Provider {provider} answered HTTP {status} for {url}.",
        "Use Checks to see whether that source answers, or choose another one in the Plan.",
    ),
    # ---------------------------------------------------------------- SYS
    _spec(
        "SYS_DISK_FULL",
        _B,
        _S,
        "Not enough disk space on {volume}: {needed} needed, {free} free.",
        "Free disk space or lower the cache quota.",
    ),
    _spec(
        "SYS_WRITE_FAILED",
        _B,
        _S,
        "{path} could not be written ({reason}).",
        "Fix permissions on the path.",
    ),
    _spec(
        "SYS_TOOL_MISSING",
        _B,
        _S,
        "Required tool {tool} is missing or not executable.",
        "Run osxp doctor; reinstall the tool or the OrthoStudio XP bundle.",
    ),
    _spec(
        "SYS_ROSETTA_MISSING",
        _B,
        _S,
        "{tool} is an x86_64 binary and Rosetta 2 is not installed.",
        "Install Rosetta 2 only if you opt for this fallback tool; OrthoStudio XP does not need "
        "it.",
    ),
    _spec(
        "SYS_RESOURCE_MISSING",
        _B,
        _S,
        "Bundled resource {path} is missing.",
        "Reinstall OrthoStudio XP; the bundle is incomplete.",
    ),
    _spec(
        "SYS_STORE_NEWER",
        _B,
        _S,
        "The cache in {path} was made by a newer version of OrthoStudio XP (its format {found}; "
        "this version reads up to {expected}).",
        "Use that newer version again, or empty that folder to start afresh: the tiles are not "
        "in it, and a build downloads and computes again what it needs.",
    ),
    _spec(
        "SYS_STORE_UNREADABLE",
        _B,
        _S,
        "The data in {path} is damaged: OrthoStudio XP cannot read it.",
        "Empty that folder to start afresh: the tiles are not in it, and a build downloads and "
        "computes again what it needs.",
    ),
    _spec(
        "SYS_INTERNAL_ERROR",
        _B,
        _S,
        "Internal error: {type}: {detail}",
        "Send serve.log with a report of what you were building; the README says where it is on "
        "each system.",
    ),
    _spec(
        "SYS_CANCELLED",
        _I,
        _S,
        "Build cancelled by the user.",
        "Nothing to do; the build resumes from the last completed node.",
    ),
    _spec(
        "SYS_BUILD_INTERRUPTED",
        _B,
        _S,
        "OrthoStudio XP stopped during this build: closed by force, a crash or a power cut.",
        "What was built is kept: Build again goes on from there.",
    ),
    _spec(
        "SYS_BUILD_NOT_STARTED",
        _B,
        _S,
        "OrthoStudio XP stopped before this build could start: closed by force, a crash or a "
        "power cut.",
        "Nothing was built: Build again starts it.",
    ),
    _spec(
        "SYS_UPSTREAM_FAILED",
        _I,
        _S,
        "Node {node} skipped: {root} failed with {code}.",
        "Fix the upstream failure and relaunch; finished nodes are reused.",
    ),
    _spec(
        "SYS_OUT_OF_MEMORY",
        _B,
        _S,
        "Stage {stage} of tile {tile} ran out of memory.",
        "Close other applications, then build again; on the command line, --workers lowers the "
        "parallelism.",
    ),
    _spec(
        "SYS_WORKING_DIR_INVALID",
        _B,
        _S,
        "Directory {path} is not an Ortho4XP installation.",
        "Point import-ortho4xp to the root of the Ortho4XP directory.",
    ),
    _spec(
        "SYS_PACK_NOT_OSXP",
        _B,
        _S,
        "{path} was not built by OrthoStudio XP ({reason}), so OrthoStudio XP does not delete it.",
        "Nothing was deleted. Uninstall takes the tile out of X-Plane without deleting anything; "
        "to delete the folder itself, delete it by hand.",
    ),
    _spec(
        "SYS_FOLDER_GONE",
        _B,
        _S,
        "{folder} is not there.",
        "Nothing was changed. Choose the folder again.",
    ),
    _spec(
        "SYS_FOLDER_IN_CUSTOM_SCENERY",
        _B,
        _S,
        "{folder} is inside X-Plane's Custom Scenery.",
        "Nothing was changed. Choose a folder outside X-Plane: X-Plane reads OrthoStudio XP's "
        "tiles through a link.",
    ),
    _spec(
        "SYS_FOLDER_IN_TILE",
        _B,
        _S,
        "{folder} is inside the folder of tile {tile}: deleting that tile would take it away.",
        "Nothing was changed. Choose a folder outside every tile's folder.",
    ),
    _spec(
        "SYS_FOLDER_IS_ATELIER",
        _B,
        _S,
        "{folder} is inside the workshop: a tile filed there could be erased by a build or by "
        "Free space.",
        "Nothing was changed. Choose another folder, or the workshop's Tiles folder itself.",
    ),
    _spec(
        "SYS_TILE_COPY_DIFFERS",
        _B,
        _S,
        "The copy of {file} for tile {tile} did not give back what was read: the copy was taken "
        "away, and the tile is where it was.",
        "Check the disk of that folder, then try again.",
    ),
    _spec(
        "SYS_TILE_NAME_TAKEN",
        _B,
        _S,
        "{folder} is already there, and it is not this tile's build, whole.",
        "Nothing was changed. Choose another folder, or move or delete that one first.",
    ),
    _spec(
        "SYS_TILE_DISK_ABSENT",
        _B,
        _S,
        "The folder tile {tile} is filed in, {folder}, is not there: its disk is likely not "
        "connected. The tile was not put there.",
        "Connect its disk, then build the tile again; or take it out of the selection.",
    ),
    _spec(
        "SYS_PUT_BACK_XP_RUNNING",
        _B,
        _S,
        "X-Plane is running: the new version of tile {tile} waits in the workshop, and the one "
        "in {folder} is untouched.",
        "Quit X-Plane, then build the tile again: what was built is reused, only the copy is "
        "made again.",
    ),
    _spec(
        "SYS_REBUILD_XP_RUNNING",
        _B,
        _S,
        "X-Plane is running and shows tile {tile}: its files are not rewritten while it runs. "
        "Nothing of the tile was changed.",
        "Quit X-Plane, then build the tile again: what was built is reused.",
    ),
    _spec(
        "SYS_TILE_NOT_WHOLE",
        _B,
        _S,
        "The folder {folder} of tile {tile} is not whole, or holds another build than the "
        "Library's.",
        "Nothing was changed. Build the tile again, then file it.",
    ),
    _spec(
        "SYS_TILE_IN_CUSTOM_SCENERY",
        _B,
        _S,
        "The folder of tile {tile}, {folder}, is inside X-Plane's Custom Scenery.",
        "Nothing was changed. Put the tile's folder elsewhere, outside X-Plane, then find it "
        "again: X-Plane reads OrthoStudio XP's tiles through a link.",
    ),
    _spec(
        "SYS_TILE_INCOMPLETE",
        _B,
        _S,
        "The folder {folder} lacks files of tile {tile}: it is not the whole tile.",
        "Nothing was changed. Copy the whole folder of the tile again, then find it again.",
    ),
    _spec(
        "SYS_TILE_NOT_IN_FOLDER",
        _B,
        _S,
        "No tile {tile} in {folder}: neither its own folder, {name}, nor a folder holding it.",
        "Nothing was changed. Choose the folder named {name}, or the folder it is in.",
    ),
    _spec(
        "SYS_TILE_OTHER_BUILD",
        _B,
        _S,
        "{folder} holds another build of tile {tile} than the one the Library lists.",
        "Nothing was changed. Choose the folder this build was moved to.",
    ),
    # ---------------------------------------------------------------- ZONE
    _spec(
        "ZONE_INVALID",
        _B,
        _S,
        "Zone {zone} is invalid: {reason}.",
        "Fix or delete the zone on the map (or in the zones file); nothing that depends on it is "
        "saved or built until it is valid.",
    ),
    _spec(
        "ZONE_TOO_MANY",
        _B,
        _S,
        "Too many zones for {scope}: {count}, at most {limit}.",
        "Delete or merge zones: a tile takes at most 254 zone parts (a zone cut by the tile "
        "edges counts once per part) and the document at most 500 zones.",
    ),
    _spec(
        "ZONE_CONFLICT",
        _B,
        _S,
        "The zones file {path} was saved by another window or program since these zones were "
        "loaded.",
        "Reload the zones to see the saved ones, then make the change again; nothing was written.",
    ),
    # ---------------------------------------------------------------- CLOUD
    _spec(
        "CLOUD_TILE_NOT_READY",
        _B,
        _S,
        "Tile {tile} cannot have its clouds looked at now ({state}).",
        "Build the tile first, or wait for its build to end.",
    ),
    _spec(
        "CLOUD_XPLANE_RUNNING",
        _B,
        _S,
        "X-Plane is running and shows tile {tile}: its textures are not replaced while it runs. "
        "Nothing was changed.",
        "Quit X-Plane, then apply again.",
    ),
    _spec(
        "CLOUD_PUT_BACK",
        _I,
        _C,
        "{tiles}: this build makes the photos again, so the clouds you replaced there may show as "
        "photographed until their images are got again in the clouds mode.",
        "To keep them, build with the source, level and colours they were replaced with.",
    ),
    _spec(
        "CLOUD_TEXTURE_LOST",
        _B,
        _S,
        "Tile {tile}: a file its replaced clouds need is missing ({path}).",
        "Build the tile again: its textures come back as built, its clouds with them where they "
        "still fit; then apply or restore again.",
    ),
    _spec(
        "CLOUD_TEXTURE_UNREADABLE",
        _B,
        _S,
        "Tile {tile}: the texture {path} cannot be read now ({reason}).",
        "Nothing was changed. Try again in a moment; if it lasts, check that no other program "
        "holds the file.",
    ),
    _spec(
        "CLOUD_NOT_BUILT",
        _B,
        _S,
        "Tile {tile} has no built photo to look for clouds in: {reason}.",
        "Build the tile first: the search reads it as X-Plane draws it.",
    ),
    _spec(
        "CLOUD_UNKNOWN",
        _B,
        _S,
        "Cloud {cloud} is not in the cloud list of tile {tile}.",
        "Open the tile's clouds again to read its list as it is now; nothing was changed.",
    ),
    _spec(
        "CLOUD_NOT_NOW",
        _B,
        _S,
        "Tile {tile}: {action} cannot be done now, what the page showed has changed since.",
        "Look at the tile as it is now, then try again; nothing was changed.",
    ),
    _spec(
        "CLOUD_INVALID",
        _B,
        _S,
        "Cloud {cloud} of tile {tile} cannot be used: {reason}.",
        "Outline it again on the map; nothing was changed.",
    ),
    _spec(
        "CLOUD_DETECTOR_ASK",
        _B,
        _S,
        "Finding clouds needs the cloud detector, which is not on this computer yet "
        "(about {mb} MB).",
        "Download it once: it runs on this computer, nothing is sent anywhere.",
    ),
    _spec(
        "CLOUD_DETECTOR_MISSING",
        _B,
        _S,
        "The cloud detector could not be made ready: {reason}.",
        "Check the internet connection and try again; the detection tool (OpenCV and two "
        "networks) is downloaded once, when you ask for it.",
    ),
)


def _build_registry(specs: Iterable[ErrorSpec]) -> Mapping[str, ErrorSpec]:
    registry: dict[str, ErrorSpec] = {}
    for spec in specs:
        if not CODE_PATTERN.match(spec.code):
            raise ValueError(f"malformed error code: {spec.code!r}")
        if spec.code in registry:
            raise ValueError(f"duplicate error code: {spec.code!r}")
        if not spec.message.strip() or not spec.remedy.strip():
            raise ValueError(f"error code {spec.code!r} needs a message and a remedy")
        registry[spec.code] = spec
    return MappingProxyType(registry)


REGISTRY: Mapping[str, ErrorSpec] = _build_registry(_SPECS)


def codes() -> tuple[str, ...]:
    """All registered codes, sorted."""
    return tuple(sorted(REGISTRY))


def by_domain(domain: str) -> tuple[ErrorSpec, ...]:
    """Registered specs of one domain (``"OSM"``), in registry order."""
    if domain not in DOMAINS:
        raise ValueError(f"unknown error domain: {domain!r}")
    return tuple(spec for spec in REGISTRY.values() if spec.domain == domain)


def spec_for(code: str) -> ErrorSpec:
    """Spec of a registered code; raises ``ValueError`` for an unknown one."""
    try:
        return REGISTRY[code]
    except KeyError:
        raise ValueError(f"unknown error code: {code!r}") from None


class _SafeContext(dict[str, Any]):
    """Formatting mapping that leaves unknown placeholders in place.

    A card once read "OSM coastline of tile {tile} has a way with water on the wrong side",
    which is the program showing a user its own template (found in review, 2026-09-23). Hiding
    the gap here would only hide it: what a template names, its raise site must supply, and
    ``test_every_error_supplies_what_its_words_need`` reads the source and says so when one does
    not. Left visible, a gap that slips through is at least unmistakable.
    """

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


_FORMATTER = string.Formatter()


def _format(template: str, context: Mapping[str, Any]) -> str:
    return _FORMATTER.vformat(template, (), _SafeContext(context))


def _sanitize(value: Any) -> Any:
    """Turn a context value into plain JSON-compatible data."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): _sanitize(v) for k, v in value.items()}
    if isinstance(value, set | frozenset):
        return sorted(_sanitize(v) for v in value)
    if isinstance(value, list | tuple):
        return [_sanitize(v) for v in value]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


class OsxpError(Exception):
    """An error with a stable code, a remedy and a machine-readable context.

    ``message`` and ``remedy`` default to the registry templates rendered with
    ``context``; ``severity`` and ``action`` default to the registry values and may
    be overridden when the same situation is more or less serious in context (a
    missing neighbour DEM versus the tile's own DEM, for example).
    """

    __slots__ = ("action", "code", "context", "message", "remedy", "severity")

    def __init__(
        self,
        code: str,
        *,
        context: Mapping[str, Any] | None = None,
        message: str | None = None,
        remedy: str | None = None,
        severity: Severity | None = None,
        action: Action | None = None,
    ) -> None:
        spec = spec_for(code)
        self.code: str = spec.code
        self.context: dict[str, Any] = {str(k): _sanitize(v) for k, v in (context or {}).items()}
        self.message: str = message if message is not None else _format(spec.message, self.context)
        self.remedy: str = remedy if remedy is not None else _format(spec.remedy, self.context)
        self.severity: Severity = Severity(severity) if severity is not None else spec.severity
        self.action: Action = Action(action) if action is not None else spec.action
        super().__init__(self.message)

    @property
    def domain(self) -> str:
        """Domain prefix of the code."""
        return self.code.split("_", 1)[0]

    @property
    def spec(self) -> ErrorSpec:
        """Registry entry of this error."""
        return REGISTRY[self.code]

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"

    def __repr__(self) -> str:
        return (
            f"OsxpError({self.code!r}, severity={self.severity.value!r}, context={self.context!r})"
        )

    def __reduce__(self) -> tuple[Any, ...]:
        """Pickled as its fields and rebuilt from them (:func:`_rebuilt`): an error raised in a
        process pool's worker reaches its caller whole, its code, words and class kept."""
        fields = (self.code, self.context, self.message, self.remedy, self.severity, self.action)
        return _rebuilt, (type(self), *fields)

    def to_dict(self) -> dict[str, Any]:
        """Stable, JSON-compatible representation (schema version ``SCHEMA_VERSION``)."""
        cause = self.__cause__
        return {
            "schema": SCHEMA_VERSION,
            "code": self.code,
            "domain": self.domain,
            "severity": self.severity.value,
            "action": self.action.value,
            "message": self.message,
            "remedy": self.remedy,
            "context": dict(self.context),
            "cause": None if cause is None else f"{type(cause).__name__}: {cause}",
        }

    def to_json(self) -> str:
        """Compact JSON, keys sorted, UTF-8 kept as is."""
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _rebuilt(
    cls: type[OsxpError],
    code: str,
    context: Mapping[str, Any],
    message: str,
    remedy: str,
    severity: Severity,
    action: Action,
) -> OsxpError:
    """An error of class ``cls`` from the fields :meth:`OsxpError.__reduce__` pickled, a
    subclass's own ``__init__`` left out."""
    error = cls.__new__(cls)
    OsxpError.__init__(
        error,
        code,
        context=context,
        message=message,
        remedy=remedy,
        severity=severity,
        action=action,
    )
    return error


_DISK_FULL_ERRNOS = frozenset({errno.ENOSPC, errno.EDQUOT})


def disk_trouble(exc: BaseException) -> OsxpError | None:
    """The two failures of the machine the user can act on, said in his own terms.

    Everything that was not ours became ``SYS_INTERNAL_ERROR``, whose remedy is "report the
    error with a bug report". A full disk is the likeliest way a build of several gigabytes a
    tile ends, and a working folder on a drive remounted read-only is the second: the program
    asked the user to file a bug for both (found in review, 2026-09-23). Only the conditions
    that say plainly what happened are recognised here; anything ambiguous stays an internal
    error, which at least does not mislead.
    """
    if isinstance(exc, OSError):
        where = str(exc.filename or "")
        if exc.errno in _DISK_FULL_ERRNOS:
            return OsxpError(
                "SYS_DISK_FULL",
                context={"volume": where, "needed": "", "free": ""},
                message=(
                    f"There is no room left on the disk holding {where or 'the working folder'}."
                ),
                remedy="Free some space, or choose a working folder on another disk in Settings.",
            )
        if exc.errno == errno.EROFS:
            return OsxpError(
                "SYS_WRITE_FAILED",
                context={"path": where, "reason": "the disk is mounted read-only"},
            )
        if exc.errno in (errno.EACCES, errno.EPERM):
            # the commonest of the three: a network drive, an external disk, a folder belonging
            # to somebody else, or macOS refusing a folder the app was never granted. The words
            # say "use" rather than "write", because this reaches a read as well
            return OsxpError(
                "SYS_WRITE_FAILED",
                context={"path": where, "reason": "permission denied"},
                message=(
                    f"OrthoStudio XP is not allowed to use {where or 'the folder it was given'}."
                ),
                remedy=(
                    "Give yourself permission on that folder, or choose another working folder "
                    "in Settings."
                ),
            )
    text = str(exc)
    if type(exc).__name__ == "OperationalError":
        if "readonly database" in text or "attempt to write a readonly" in text:
            return OsxpError(
                "SYS_WRITE_FAILED",
                context={"path": "the working folder", "reason": "it cannot be written to"},
            )
        if "disk is full" in text:
            return OsxpError(
                "SYS_DISK_FULL",
                context={"volume": "", "needed": "", "free": ""},
                message="There is no room left on the disk holding the working folder.",
                remedy="Free some space, or choose a working folder on another disk in Settings.",
            )
    return None


def store_trouble(exc: BaseException) -> OsxpError | None:
    """A cache a newer version made, which this one refuses to open (``graph.store``
    ``COMPACT_VERSION``, the highest it reads), or one whose index cannot be read at all (no
    database any more, or a damaged one): said as such, where it was an internal error to report.
    Recognised by name, as the sqlite errors of :func:`disk_trouble`: this module imports nothing
    of the graph."""
    if type(exc).__name__ == "UnreadableIndexError":
        return OsxpError(
            "SYS_STORE_UNREADABLE",
            context={"path": getattr(exc, "root", ""), "detail": getattr(exc, "detail", "")},
        )
    if type(exc).__name__ != "IncompatibleIndexError":
        return None
    found, expected = getattr(exc, "found", 0), getattr(exc, "expected", 0)
    if not found > expected:
        return None
    return OsxpError(
        "SYS_STORE_NEWER",
        context={"path": getattr(exc, "root", ""), "found": found, "expected": expected},
    )


def wrap(exc: BaseException) -> OsxpError:
    """Return ``exc`` if it is an ``OsxpError``, else wrap it as ``SYS_INTERNAL_ERROR``."""
    if isinstance(exc, OsxpError):
        return exc
    known = disk_trouble(exc) or store_trouble(exc)
    if known is not None:
        known.__cause__ = exc
        return known
    wrapped = OsxpError(
        "SYS_INTERNAL_ERROR",
        context={"type": type(exc).__name__, "detail": str(exc)},
    )
    wrapped.__cause__ = exc
    return wrapped


def render_json(exc: BaseException) -> str:
    """JSON rendering of any exception for the API and the event stream."""
    return wrap(exc).to_json()
