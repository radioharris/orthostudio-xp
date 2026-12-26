# native

`triangle4xp/`: Triangle 1.6 (J. R. Shewchuk) as modified by Oscar Pilote for Ortho4XP, plus
the OrthoStudio XP binary I/O modifications. Built with CMake. See `CHANGES.md` for the list of
modifications required by Triangle's licence.

`dsftool/`: DSFTool 2.3.0-b2 by Laminar Research (X-Plane Scenery Tools, MIT/X11), the macOS,
Windows and Linux binaries, shipped for the 8K test kit. See `dsftool/README.md`.

`levels/`: a small library of OrthoStudio XP's own for Live's textures and Build's night textures
(`orthostudio.live.imaging`). It gives numpy's very values, faster:

- a texture's smaller levels: the mean of four texels in linear light;
- the RGBA pixels the BC1 compressor reads: an opaque alpha added, the sides padded to a multiple
  of 4;
- the compressed blocks put in BC1's four-colour mode.
