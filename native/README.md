# native

`triangle4xp/`: Triangle 1.6 (J. R. Shewchuk) as modified by Oscar Pilote for Ortho4XP, plus
the OrthoStudio XP binary I/O modifications. Built with CMake. See `CHANGES.md` for the list of
modifications required by Triangle's licence.

`dsftool/`: DSFTool 2.3.0-b2 by Laminar Research (X-Plane Scenery Tools, MIT/X11), the macOS,
Windows and Linux binaries, shipped for the 8K test kit. See `dsftool/README.md`.

`levels/`: Live's smaller levels of a texture (`orthostudio.live.imaging`), a small library of
OrthoStudio XP's own: the mean of four texels in linear light, numpy's very values, nine times
faster. Built with CMake, as Triangle4XP is.
