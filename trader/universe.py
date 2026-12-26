"""Yahoo's library, kept quiet. (The daily list of candidates that was built here is gone since r171.)"""
from __future__ import annotations

import contextlib
import io
import logging


@contextlib.contextmanager
def quiet():
    """Silence Yahoo's library output (it prints raw warnings like 'possibly delisted')."""
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield
