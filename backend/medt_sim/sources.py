"""Frame sources: synthetic (deterministic), video file, webcam (simulator-specific)."""
from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from .contracts import SourceConfig, SourceInfo, SyntheticSourceConfig, VideoSourceConfig, WebcamSourceConfig

VIDEO_EXTENSIONS = {".mov", ".mp4", ".avi", ".mkv", ".m4v", ".webm"}
# API-02: largest decoded frame accepted from any source (either orientation).
MAX_FRAME_DIM = 4096


class SourceError(RuntimeError):
    pass


@dataclass
class SourceFrame:
    image_bgr: np.ndarray
    source_index: Optional[int]  # frame index within the source (None for webcam)
    source_time_s: float  # on the basis given by time_basis
    time_basis: str = "synthetic_nominal_index"
    discontinuity: bool = False  # True if the source itself broke continuity (video loop wrap)


def check_frame_size(w: int, h: int, what: str) -> None:
    if w <= 0 or h <= 0:
        raise SourceError(f"{what} reported an invalid frame size {w}x{h}")
    if w > MAX_FRAME_DIM or h > MAX_FRAME_DIM:
        raise SourceError(f"{what} frame size {w}x{h} exceeds the supported maximum {MAX_FRAME_DIM}px per side")


class FrameSource:
    """Base class. ``read`` returns None at end of stream.

    Ownership (RT-03): exactly one capture worker calls ``read``; the worker closes the source when it exits
    (stop, EOF, error). ``close`` must be idempotent and safe to call from another thread only after the
    worker has exited (the engine guarantees this; on a join timeout it does NOT close the source).
    """

    kind = "base"
    seekable = False  # supports restart() and every_frame pacing
    nominal_fps: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None

    def open(self) -> None: ...

    @property
    def size(self) -> Optional[tuple[int, int]]:
        return (self.width, self.height) if self.width and self.height else None

    def read(self) -> Optional[SourceFrame]:
        raise NotImplementedError

    def restart(self) -> None:
        raise SourceError(f"{self.kind} source cannot restart")

    def close(self) -> None: ...

    def info(self) -> SourceInfo:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Synthetic
# ---------------------------------------------------------------------------


def _texture(rng: np.random.Generator, h: int, w: int) -> np.ndarray:
    noise = rng.integers(0, 256, size=(h, w), dtype=np.uint8)
    tex = cv2.GaussianBlur(noise, (0, 0), 2.0)
    tex = cv2.normalize(tex, None, 0, 255, cv2.NORM_MINMAX)
    return cv2.cvtColor(tex, cv2.COLOR_GRAY2BGR)


class SyntheticSource(FrameSource):
    """Deterministic scenes; frame i is a pure function of (config, i).

    * ``uniform``: constant mid-grey image (no edges, no motion).
    * ``static_shapes``: fixed black rectangles/circle on white (known edges, no motion).
    * ``translating_object``: static grey background, textured square moving
      horizontally by ``speed_px_per_frame`` (wraps around).
    * ``global_translation``: a textured scene shifted by ``speed_px_per_frame``
      in x every frame (whole-image motion, as from camera yaw).
    """

    kind = "synthetic"
    seekable = True

    def __init__(self, cfg: SyntheticSourceConfig):
        self.cfg = cfg
        self.nominal_fps = cfg.fps
        self._i = 0
        rng = np.random.default_rng(cfg.seed)
        w, h = cfg.width, cfg.height
        self.width, self.height = w, h
        self._bg_texture = _texture(rng, h, w * 2)
        side = max(16, min(w, h) // 4)
        self._obj = _texture(rng, side, side)

    def _render(self, i: int) -> np.ndarray:
        c, w, h = self.cfg, self.cfg.width, self.cfg.height
        if c.scene == "uniform":
            return np.full((h, w, 3), 128, dtype=np.uint8)
        if c.scene == "static_shapes":
            img = np.full((h, w, 3), 255, dtype=np.uint8)
            cv2.rectangle(img, (w // 8, h // 8), (w // 8 + w // 4, h // 8 + h // 4), (0, 0, 0), -1)
            cv2.rectangle(img, (w // 2, h // 2), (w - w // 8, h - h // 8), (40, 40, 40), -1)
            cv2.circle(img, (w * 3 // 4, h // 4), min(w, h) // 10, (0, 0, 0), -1)
            return img
        if c.scene == "translating_object":
            img = np.full((h, w, 3), 128, dtype=np.uint8)
            side = self._obj.shape[0]
            span = max(1, w - side)
            x = int(round(i * c.speed_px_per_frame)) % span
            y = (h - side) // 2
            img[y:y + side, x:x + side] = self._obj
            return img
        # global_translation: integer-pixel shift of a periodic texture
        shift = int(round(i * c.speed_px_per_frame)) % self._bg_texture.shape[1]
        return np.roll(self._bg_texture, -shift, axis=1)[:, :w].copy()

    def read(self) -> Optional[SourceFrame]:
        if self.cfg.frame_count is not None and self._i >= self.cfg.frame_count:
            return None
        i = self._i
        self._i += 1
        return SourceFrame(self._render(i), i, i / self.cfg.fps, "synthetic_nominal_index")

    def restart(self) -> None:
        self._i = 0

    def info(self) -> SourceInfo:
        c = self.cfg
        return SourceInfo(kind="synthetic", description=f"Synthetic: {c.scene}", width=c.width,
                          height=c.height, fps=c.fps, frame_count=c.frame_count, position=self._i)


# ---------------------------------------------------------------------------
# Video file
# ---------------------------------------------------------------------------


def media_dir() -> Path:
    env = os.environ.get("MEDT_SIM_MEDIA_DIR")
    if env:
        return Path(env).resolve()
    return (Path(__file__).resolve().parents[2] / "media").resolve()


def _valid_media(d: Path, name: str) -> Optional[Path]:
    """Single validation rule shared by listing and opening (API-02).

    The name must be a bare file name; after resolving symlinks/junctions the target must be a regular file
    *directly* inside the media directory with an allowed extension.
    """
    if not name or name != Path(name).name or name.startswith("."):
        return None
    try:
        p = (d / name).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if p.parent != d or not p.is_file() or p.suffix.lower() not in VIDEO_EXTENSIONS:
        return None
    return p


def list_media() -> list[str]:
    d = media_dir()
    if not d.is_dir():
        return []
    return sorted(e.name for e in d.iterdir() if _valid_media(d, e.name) is not None)


def resolve_media(name: str) -> Path:
    p = _valid_media(media_dir(), name)
    if p is None:
        raise SourceError(f"video {name!r} not found in media directory")
    return p


class VideoFileSource(FrameSource):
    kind = "video"
    seekable = True

    def __init__(self, cfg: VideoSourceConfig):
        if not cfg.file:
            raise SourceError("no video file selected")
        self.cfg = cfg
        self.path = resolve_media(cfg.file)
        self._cap: Optional[cv2.VideoCapture] = None
        self._lock = threading.Lock()
        self._next_index = 0
        self._last_pts: Optional[float] = None
        self.pts_available = True
        self.frame_count: Optional[int] = None

    def open(self) -> None:
        cap = cv2.VideoCapture(str(self.path))
        if not cap.isOpened():
            raise SourceError(f"could not open video {self.cfg.file!r}")
        fps = cap.get(cv2.CAP_PROP_FPS)
        self.nominal_fps = float(fps) if fps and fps > 0 else 30.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.frame_count = n if n > 0 else None
        self.width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        try:
            check_frame_size(self.width, self.height, f"video {self.cfg.file!r}")
        except SourceError:
            cap.release()
            raise
        self._cap = cap
        self._next_index = 0
        self._last_pts = None

    def read(self) -> Optional[SourceFrame]:
        ok, img = self._cap.read()
        disc = False
        if not ok:
            if not self.cfg.loop or self._next_index == 0:
                return None
            self.restart()
            ok, img = self._cap.read()
            if not ok:
                return None
            disc = True
        i = self._next_index
        self._next_index += 1
        # CV-03: CAP_PROP_POS_MSEC after read() is the presentation timestamp of the frame just read (verified
        # on IMG_4228.MOV / FFmpeg backend). Use it only while it is finite and strictly increasing; otherwise
        # fall back to the nominal index-derived time and label it as such.
        pts = self._cap.get(cv2.CAP_PROP_POS_MSEC)
        if self.pts_available and np.isfinite(pts) and pts >= 0 and (
                self._last_pts is None or disc or pts > self._last_pts):
            self._last_pts = pts
            return SourceFrame(img, i, pts / 1000.0, "video_pts", discontinuity=disc)
        self.pts_available = False
        return SourceFrame(img, i, i / self.nominal_fps, "video_nominal_index", discontinuity=disc)

    def restart(self) -> None:
        self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        self._next_index = 0
        self._last_pts = None

    def close(self) -> None:
        with self._lock:
            if self._cap is not None:
                self._cap.release()
                self._cap = None

    @property
    def is_open(self) -> bool:
        return self._cap is not None

    def info(self) -> SourceInfo:
        return SourceInfo(kind="video", description=f"Video: {self.cfg.file}", width=getattr(self, "width", None),
                          height=getattr(self, "height", None), fps=self.nominal_fps,
                          frame_count=self.frame_count, position=self._next_index)


# ---------------------------------------------------------------------------
# Webcam
# ---------------------------------------------------------------------------

_BACKENDS = {"auto": cv2.CAP_ANY, "dshow": cv2.CAP_DSHOW, "msmf": cv2.CAP_MSMF, "v4l2": cv2.CAP_V4L2}


def _backend_for(name: str) -> int:
    if name == "auto":
        return cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
    return _BACKENDS[name]


class WebcamSource(FrameSource):
    kind = "webcam"
    seekable = False

    def __init__(self, cfg: WebcamSourceConfig):
        self.cfg = cfg
        self._cap: Optional[cv2.VideoCapture] = None
        self._lock = threading.Lock()
        self.nominal_fps = cfg.fps
        self._t0 = time.perf_counter()

    def open(self) -> None:
        cap = cv2.VideoCapture(self.cfg.device_index, _backend_for(self.cfg.backend))
        if not cap.isOpened():
            cap.release()
            raise SourceError(f"camera {self.cfg.device_index} is not accessible")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.height)
        cap.set(cv2.CAP_PROP_FPS, self.cfg.fps)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # prefer fresh frames where supported
        except cv2.error:
            pass
        ok, img = cap.read()
        if not ok or img is None:
            cap.release()
            raise SourceError(f"camera {self.cfg.device_index} opened but returned no frames")
        self.width, self.height = img.shape[1], img.shape[0]
        try:
            check_frame_size(self.width, self.height, f"camera {self.cfg.device_index}")
        except SourceError:
            cap.release()
            raise
        reported = cap.get(cv2.CAP_PROP_FPS)
        self.reported_fps = float(reported) if reported and reported > 0 else None
        self._cap = cap

    def read(self) -> Optional[SourceFrame]:
        ok, img = self._cap.read()
        if not ok or img is None:
            raise SourceError("camera stopped delivering frames")
        if img.shape[1] != self.width or img.shape[0] != self.height:
            raise SourceError(f"camera changed resolution to {img.shape[1]}x{img.shape[0]} mid-stream")
        return SourceFrame(img, None, time.perf_counter() - self._t0, "host_monotonic_capture")

    def close(self) -> None:
        with self._lock:
            if self._cap is not None:
                self._cap.release()
                self._cap = None

    @property
    def is_open(self) -> bool:
        return self._cap is not None

    def info(self) -> SourceInfo:
        return SourceInfo(kind="webcam", description=f"Webcam {self.cfg.device_index}",
                          width=getattr(self, "width", None), height=getattr(self, "height", None),
                          fps=getattr(self, "reported_fps", None))


def probe_webcams(max_index: int = 4, backend: str = "auto") -> list[dict]:
    found = []
    for i in range(max_index + 1):
        cap = cv2.VideoCapture(i, _backend_for(backend))
        try:
            if cap.isOpened():
                ok, img = cap.read()
                found.append({"device_index": i, "readable": bool(ok),
                              "width": int(img.shape[1]) if ok else None,
                              "height": int(img.shape[0]) if ok else None})
        finally:
            cap.release()
    return found


def create_source(cfg: SourceConfig) -> FrameSource:
    if cfg.kind == "synthetic":
        return SyntheticSource(cfg.synthetic)
    if cfg.kind == "video":
        return VideoFileSource(cfg.video)
    if cfg.kind == "webcam":
        return WebcamSource(cfg.webcam)
    raise SourceError(f"unknown source kind {cfg.kind}")
