"""
HUD readers: turn a screenshot into game state using the YOLO models.

    coords = CoordinateReader.from_settings(settings)
    x, y, z = coords.read(frame)

    hud = HudReader.from_settings(settings)
    for wp in hud.waypoints(frame):
        print(wp.name, wp.distance, wp.arrow)

Model cascade for waypoints:  group -> panel -> components (name | distance)
                                              -> arrow (from the panel crop)
Model cascade for position:   minimap -> coordinate fields -> digits
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import cv2

from .screen import safe_crop
from .text import assemble_digits, parse_distance


def _load_yolo(path):
    from ultralytics import YOLO  # heavy import, only when models are loaded

    if not path.exists():
        raise FileNotFoundError(
            f"Model weights not found: {path}\n"
            f"Put the .pt file there, or set paths.models_dir in config/settings.local.yaml"
        )
    return YOLO(str(path))


CPU_FALLBACKS: list[dict] = []   # per-process: each new go.py run starts back on the GPU


def cpu_fallbacks() -> list[dict]:
    """Every model that dropped from GPU to CPU in this process (model name, error, time).
    go.py prints these in the run's end summary, so a degraded run is visible instead of
    silently slow (22 Nov: 300 s of boot blind-reads came from CUDA OOMs logged nowhere)."""
    return list(CPU_FALLBACKS)


def _model_name(model) -> str:
    ckpt = getattr(model, "ckpt_name", None)
    if ckpt:
        return Path(ckpt).name
    return type(model).__name__


def _predict(model, image, **kw):
    """YOLO predict that survives a transient GPU failure by falling back to CPU.
    The bot's YOLO models share the 3060's VRAM with llama-server (which holds most of
    it). Under contention `predict` raises (CUDA OOM); before this, the HUD reader
    swallowed that as 'no detection' and boot timed out after 300 s of reads all None
    (22 Nov, anomaly 20261122_110212_boot_timeout). A model that has fallen back stays
    on CPU for the rest of the run (each go.py run is a fresh process, so this costs at
    most one run's worth of slower inference, and frees the GPU for llama). Every
    fallback is recorded in CPU_FALLBACKS as a `hud_cpu_fallback` event (model + error),
    so the end summary and the journal see it."""
    try:
        return model.predict(image, **kw)
    except Exception as e:
        info = {"model": _model_name(model), "error": f"{type(e).__name__}: {str(e)[:160]}",
                "time": time.time()}
        CPU_FALLBACKS.append(info)
        print(f"[hud] hud_cpu_fallback: {info['model']} failed on GPU, moving to CPU "
              f"for the rest of this run ({type(e).__name__}: {str(e)[:100]})")
        try:
            model.to("cpu")
        except Exception:
            raise
        return model.predict(image, **kw)


def read_digits(model, crop, conf: float = 0.3) -> str | None:
    """Run a per-character YOLO digit model on a crop and return the string."""
    if crop is None or crop.size == 0:
        return None
    results = _predict(model, crop, conf=conf, verbose=False)
    if not results or not results[0].boxes:
        return None
    names = model.names
    detections = [(float(b.xyxy[0][0]), names[int(b.cls[0])]) for b in results[0].boxes]
    return assemble_digits(detections)


# =============================================================================
class CoordinateReader:
    """Reads the player's x/y/z from the minimap coordinate readout."""

    def __init__(self, minimap_model, coords_model, digit_model):
        self.m_minimap = minimap_model
        self.m_coords = coords_model
        self.m_digit = digit_model

    @classmethod
    def from_settings(cls, settings):
        return cls(
            _load_yolo(settings.model_path("minimap")),
            _load_yolo(settings.model_path("coords")),
            _load_yolo(settings.model_path("co_digit")),
        )

    def read(self, frame):
        """Returns (x, y, z); any of them can be None. Ground plane is X/Z."""
        res_mm = _predict(self.m_minimap, frame, conf=0.4, verbose=False)
        if not res_mm or not res_mm[0].boxes:
            return None, None, None
        mx1, my1, mx2, my2 = map(int, res_mm[0].boxes[0].xyxy[0])
        mm_crop = safe_crop(frame, mx1, my1, mx2, my2)
        if mm_crop is None:
            return None, None, None

        res_co = _predict(self.m_coords, mm_crop, conf=0.4, verbose=False)
        if not res_co or not res_co[0].boxes:
            return None, None, None

        # FIX (7 Nov): the same field box could come back under two labels, so
        # z was read from the x digits ((-5028, -5028)); four of those in a row
        # got accepted and the watchdog stopped a good run. Keep the most
        # confident box per field, and drop a field whose box is another's.
        best = {}
        names = self.m_coords.names
        for box in res_co[0].boxes:
            field = names[int(box.cls[0])]
            conf = float(box.conf[0]) if getattr(box, "conf", None) is not None else 0.0
            if field not in best or conf > best[field][0]:
                best[field] = (conf, tuple(map(int, box.xyxy[0])))

        def iou(a, b):
            ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
            iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
            inter = ix * iy
            union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
            return inter / union if union > 0 else 0.0
        fields = sorted(best, key=lambda f: -best[f][0])
        for i, f in enumerate(fields):
            if any(iou(best[f][1], best[g][1]) > 0.5 for g in fields[:i] if g in best):
                del best[f]                      # same box as a more confident field

        values = {}
        for field, (_conf, (bx1, by1, bx2, by2)) in best.items():
            raw = read_digits(self.m_digit, safe_crop(mm_crop, bx1, by1, bx2, by2))
            if raw is not None:
                try:
                    values[field] = float(raw)
                except ValueError:
                    pass
        return values.get("x_pos"), values.get("y_pos"), values.get("z_pos")


# =============================================================================
@dataclass
class Waypoint:
    name: str | None
    distance: int | None
    center: tuple[int, int]      # screen position of the panel
    arrow: str | None            # N, NE, E, SE, S, SW, W, NW (relative bearing)
    box: tuple[int, int, int, int] | None = None    # (x1, y1, x2, y2) of the row, frame coords


class WaypointReader:
    """Reads every waypoint row in the waypoint window."""

    def __init__(self, group_model, panel_model, comp_model, arrow_model, digit_model, ocr):
        self.m_group = group_model
        self.m_panel = panel_model
        self.m_comp = comp_model
        self.m_arrow = arrow_model
        self.m_digit = digit_model
        self.ocr = ocr

    @classmethod
    def from_settings(cls, settings):
        import easyocr

        try:
            ocr = easyocr.Reader(["en"], gpu=True, verbose=False)
        except Exception:
            ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
        return cls(
            _load_yolo(settings.model_path("group")),
            _load_yolo(settings.model_path("panel")),
            _load_yolo(settings.model_path("comp")),
            _load_yolo(settings.model_path("arrow")),
            _load_yolo(settings.model_path("wp_digit")),
            ocr,
        )

    def _ocr_name(self, crop):
        if crop is None or crop.size == 0:
            return None
        try:
            results = self.ocr.readtext(crop, detail=0)
            return " ".join(results).strip() if results else None
        except Exception:
            return None

    def arrow_direction(self, panel_crop):
        if panel_crop is None or panel_crop.size == 0:
            return None
        gray = cv2.cvtColor(panel_crop, cv2.COLOR_BGR2GRAY)
        upscaled = cv2.resize(cv2.merge([gray, gray, gray]), None, fx=3, fy=3,
                              interpolation=cv2.INTER_CUBIC)
        results = _predict(self.m_arrow, upscaled, conf=0.3, verbose=False)
        if not results or len(results[0].boxes) == 0:
            return None
        return self.m_arrow.names[int(results[0].boxes[0].cls[0])]

    def waypoints(self, frame, should_stop: Callable[[], bool] = lambda: False
                  ) -> Iterator[Waypoint]:
        res_g = _predict(self.m_group, frame, conf=0.4, verbose=False)
        if not res_g or not res_g[0].boxes:
            return
        for g_box in res_g[0].boxes:
            if should_stop():
                return
            gx1, gy1, gx2, gy2 = map(int, g_box.xyxy[0])
            group_crop = safe_crop(frame, gx1, gy1, gx2, gy2)
            if group_crop is None:
                continue
            res_p = _predict(self.m_panel, group_crop, conf=0.4, verbose=False)
            if not res_p or not res_p[0].boxes:
                continue
            for p_box in res_p[0].boxes:
                if should_stop():
                    return
                px1, py1, px2, py2 = map(int, p_box.xyxy[0])
                p_crop = safe_crop(group_crop, px1, py1, px2, py2)
                if p_crop is None:
                    continue
                center = (gx1 + (px1 + px2) // 2, gy1 + (py1 + py2) // 2)

                name, dist = "unknown", None
                res_c = _predict(self.m_comp, p_crop, conf=0.3, verbose=False)
                if res_c and res_c[0].boxes:
                    for c_box in res_c[0].boxes:
                        cx1, cy1, cx2, cy2 = map(int, c_box.xyxy[0])
                        c_crop = safe_crop(p_crop, cx1, cy1, cx2, cy2)
                        if c_crop is None:
                            continue
                        if int(c_box.cls[0]) == 0:      # 0 = description
                            name = self._ocr_name(c_crop)
                        else:                           # 1 = distance
                            dist = parse_distance(read_digits(self.m_digit, c_crop))
                yield Waypoint(name, dist, center, self.arrow_direction(p_crop),
                               box=(gx1 + px1, gy1 + py1, gx1 + px2, gy1 + py2))


# =============================================================================
class HudReader:
    """Everything the navigator reads from the screen."""

    def __init__(self, coords: CoordinateReader, waypoints: WaypointReader):
        self.coords = coords
        self.waypoint_reader = waypoints

    @classmethod
    def from_settings(cls, settings):
        return cls(CoordinateReader.from_settings(settings),
                   WaypointReader.from_settings(settings))

    def read_coords(self, frame):
        return self.coords.read(frame)

    def waypoints(self, frame, should_stop=lambda: False):
        return self.waypoint_reader.waypoints(frame, should_stop)

    _radar = None

    def facing(self, frame):
        """The bearing he faces, deg clockwise from north, off the radar's ring; None if there is none to read."""
        if self._radar is None:
            from .radar import RadarCompass
            self._radar = RadarCompass()
        return self._radar.read(frame)
