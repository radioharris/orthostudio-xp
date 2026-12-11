# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""OrthoStudio XP: ortho-scenery builder for X-Plane 12."""

import os as _os
import time as _time

# numpy's matrix library on one thread in every process the program starts, set before numpy
# loads: OpenBLAS (Windows, Linux; a Mac's numpy uses Accelerate) reserves buffers per core it
# never needs, the program's matrix products being small. A value set before the start is kept.
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "3.0.0"

STARTED_AT = _time.time()
"""When this process reached OrthoStudio XP's own code, Python's own start behind it: what a start
says in ``serve.log`` counts from here (:mod:`orthostudio.startclock`)."""
