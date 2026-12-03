# OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
# Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE.
"""The tests' local HTTP servers, each answering in a thread of its own."""

from __future__ import annotations

import socketserver
import threading


def serve(server: socketserver.BaseServer) -> threading.Thread:
    """``server`` answering in a daemon thread that looks for its stop often, so that
    ``shutdown`` returns at once."""
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    return thread
