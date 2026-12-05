"""OpenCV thread control that means the same thing on every OpenCV parallel framework (release 0.9.0rc1 follow-up).

OpenCV's ``setNumThreads`` is interpreted by the parallel framework the build uses:

- Windows wheels (Concurrency), Linux wheels (pthreads): any count is applied; ``0`` = sequential (one thread);
  a negative value restores the system default.
- macOS wheels (Apple GCD): **only** ``0`` (sequential) and the default are honoured; a positive count is ignored.

So a request is translated once, here, for every caller: automatic -> ``-1`` (default), one thread -> ``0``
(sequential: exactly one thread everywhere, including GCD), N >= 2 -> ``N``. The caller still verifies the result
with ``getNumThreads()``; nothing here reports a value that was not applied.
"""
from __future__ import annotations

from typing import Optional

import cv2 as _cv2


def parallel_framework(cv=_cv2) -> Optional[str]:
    """The OpenCV build's parallel framework (e.g. 'GCD', 'pthreads', 'Concurrency', 'TBB'), or None if unknown."""
    try:
        for line in cv.getBuildInformation().splitlines():
            if "Parallel framework" in line:
                return line.split(":", 1)[1].strip() or None
    except Exception:  # an unusual build or a test double
        return None
    return None


def apply(requested: Optional[int], cv=_cv2) -> int:
    """Apply a requested thread count (None = automatic default) and return what OpenCV reports afterwards."""
    if requested is None:
        cv.setNumThreads(-1)
    elif requested <= 1:
        cv.setNumThreads(0)  # sequential = exactly one thread; the only explicit count GCD honours
    else:
        cv.setNumThreads(int(requested))
    return cv.getNumThreads()


def limitation(requested: Optional[int], cv=_cv2) -> Optional[str]:
    """Why a requested count cannot be applied by this OpenCV build, if that is known in advance."""
    if requested is not None and requested >= 2 and (parallel_framework(cv) or "").upper() == "GCD":
        return (f"this OpenCV build uses Apple GCD, which cannot limit OpenCV to {requested} threads; "
                "use automatic or 1 on macOS")
    return None
