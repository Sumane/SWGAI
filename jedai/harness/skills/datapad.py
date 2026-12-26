"""
clean_waypoints: delete the bot's own waypoints through the datapad, the way a
player does (Marc's walkthrough, 7 Nov):

  Ctrl+D -> datapad opens on the Waypoints tab: a grid of planet icons with
  the waypoint's name underneath -> right-click an icon -> radial menu
  "1) Activate  2) Set Name  3) Examine  4) Destroy" -> click Destroy ->
  screen darkens, box "Really destroy <name>?" [No] [Yes] -> click Yes.

Everything is found by OCR on the current screen (the window can be moved),
and the confirm box's name is checked before clicking Yes. dry_run only
reports what it would delete and saves an annotated screenshot.
"""

from __future__ import annotations

import difflib
import re
import time
from pathlib import Path

from ..skill import Result, Skill

ROOT = Path(__file__).resolve().parents[3]        # (the tests point it at a folder of their own)


OCR_MAX_SIDE = 1800   # cap for *enlarged crops* only: 2460^2 at 3x OOM'd the 3060 (16 Nov).
                      # Full frames stay 2560 wide: shrinking them made 16 px UI text unreadable.


def ocr_boxes(ocr, img, x0=0, y0=0):
    """[(text_lower, (x1, y1, x2, y2))] in full-frame pixels. On CUDA OOM retries once at half size."""
    import cv2
    k = 1.0
    for attempt in range(2):
        src = img if k == 1.0 else cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        try:
            res = ocr.readtext(src, detail=1, paragraph=False)
            break
        except Exception as e:  # torch.OutOfMemoryError
            if "out of memory" not in str(e).lower() or attempt:
                raise
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
            print(f"[ocr] CUDA OOM at {src.shape[1]}x{src.shape[0]}, retrying at half size")
            k *= 0.5
    out = []
    for box, text, _conf in res:
        xs = [p[0] / k for p in box]
        ys = [p[1] / k for p in box]
        out.append((text.strip().lower(), (int(min(xs)) + x0, int(min(ys)) + y0,
                                           int(max(xs)) + x0, int(max(ys)) + y0)))
    return out


def step_files(folder: Path, max_age_s: float = 1800.0) -> list[Path]:
    """The numbered step pictures of this run, for an anomaly folder. 25 Dec: the travel, find and mission
    folders are never emptied, so every anomaly took along 150 pictures since 7 November, 60 MB a time, on
    a disk with 2 GB left. And the folder is shared: an anomaly of 14:20 held a picture of 13:50 from another
    street, and its foliage was taken for what had stopped him. A run numbers its pictures from 01, so what is
    older than the newest 01 belongs to somebody else."""
    if not folder.exists():
        return []
    files = [(f, f.stat().st_mtime) for f in sorted(folder.glob("[0-9][0-9]_*"))]
    oldest = max([time.time() - max_age_s] + [t - 5.0 for f, t in files if f.name.startswith("01_")])
    return [f for f, t in files if t >= oldest]


def norm(s: str) -> str:
    """Compare names despite OCR: lower-case, '_' and '-' and spaces alike."""
    return re.sub(r"[\s_\-.]+", "_", (s or "").lower()).strip("_")      # a panel row can have no name read


def find_text(boxes, *words):
    """First box whose text contains any of the words."""
    for text, b in boxes:
        if any(w in text for w in words):
            return b
    return None


def find_phrase(boxes, *words):
    """find_text for phrases the OCR splits across boxes: chat lines come back as fragments
    ('farfrom the' + 'shuttle_' + 'board'), so no single box ever contains the phrase and
    find_text sees nothing (21 Nov: 'too far from the shuttle' went unnoticed for 18 board
    tries). Joins the boxes of each line (close y, x order) and searches those too, ignoring
    non-alphanumerics so OCR spacing errors don't matter. Returns the matched text, or None."""
    def squash(s):
        return "".join(ch for ch in s.lower() if ch.isalnum())
    needles = [squash(w) for w in words]
    for text, _b in boxes:
        t = squash(text)
        if any(w in t for w in needles):
            return text
    line = []
    for text, b in sorted(boxes, key=lambda tb: tb[1][1]):
        if line and b[1] - line[-1][1][1] > 8:
            joined = squash(" ".join(t for t, _x in line))
            if any(w in joined for w in needles):
                return " ".join(t for t, _x in line)
            line = []
        line.append((text, b))
    if line:
        joined = squash(" ".join(t for t, _x in line))
        if any(w in joined for w in needles):
            return " ".join(t for t, _x in line)
    return None


def title_match(a: str | None, b: str | None) -> bool:
    """Waypoint names against the mission title, despite OCR."""
    a, b = norm(a or ""), norm(b or "")
    if not a or not b:
        return False
    return a == b or a[:10] == b[:10] or difflib.SequenceMatcher(None, a, b).ratio() >= 0.7


def datapad_region(boxes, frame_shape):
    """The datapad window from its 'datapad' title: (x0, y0, x1, y1)."""
    t = find_text(boxes, "datapad")
    if t is None:
        return None
    h, w = frame_shape[:2]
    # the window is ~520x390 at 1280x720 -> scale with the frame
    sx, sy = w / 1280, h / 720
    return t[0] - int(5 * sx), t[1], min(w, t[0] + int(530 * sx)), min(h, t[1] + int(390 * sy))


def _letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", (s or "").lower())


def reads_like(label: str, name: str, thr: float = 0.8) -> bool:
    """A grid label (small text, often one line of two, badly read: "deeta", "shuttlepott")
    against a waypoint's name ("Dee'ja Peak Shuttleport"): like its first word, or its start."""
    import difflib
    a = _letters(label)
    if len(a) < 5:              # "deen" is too little to tell "Dee'ja" from another waypoint
        return False
    words = [_letters(w) for w in re.split(r"[\s_]+", name or "")]
    # the name's first word or its start only: a later word ("Shuttleport") is shared by other waypoints
    cands = [w for w in words[:1] if len(w) >= 4] + [_letters(name)[:len(a)], _letters(name)[:len(a) + 1]]
    return any(difflib.SequenceMatcher(None, a, c).ratio() >= thr for c in cands if c)


def confirm_ok_xy(boxes, frame_shape, *words):
    """Where to click OK on an "Are you sure ...?" [Cancel] [OK] box, or None if the box isn't up.
    16 Nov: the question was read as two boxes ("are you sure" | "want to accept this mission?");
    measuring from the first half put the click on Cancel. So: the whole line of the question,
    and Cancel as a second landmark (OK's middle is 156 px right of Cancel's at 2560 wide)."""
    ask = find_text(boxes, *words)
    if ask is None:
        return None
    sx, sy = frame_shape[1] / 2560, frame_shape[0] / 1440
    line = [b for t, b in boxes if abs(b[1] - ask[1]) <= 8 * sy and abs(b[0] - ask[0]) <= 420 * sx and len(t) >= 3]
    qx0, qx1 = min(b[0] for b in line), max(b[2] for b in line)
    qcx = (qx0 + qx1) // 2
    below = lambda b: 0 < b[1] - ask[1] < 60 * sy
    ok = next((b for t, b in boxes if t.strip(" .[]|") in ("ok", "0k") and below(b) and b[0] > qcx - 20 * sx), None)
    if ok is not None:
        return (ok[0] + ok[2]) // 2, (ok[1] + ok[3]) // 2
    cancel = next((b for t, b in boxes if t.strip(" .[]|").startswith("cancel") and below(b)), None)
    if cancel is not None:
        return (cancel[0] + cancel[2]) // 2 + int(156 * sx), (cancel[1] + cancel[3]) // 2
    return qcx + int(71 * sx), ask[1] + int(24 * sy)


def asked_name(boxes) -> str:
    """The whole name in "Really destroy <name> ?", joined from the boxes of that line. The OCR cuts it
    up at every underscore: "really destroy badge_" | "theed" | "falls" | "bottom" (25 Dec)."""
    ask = next(((t, b) for t, b in boxes if "really destroy" in t), None)
    if ask is None:
        return ""
    t0, a = ask
    hh = max(a[3] - a[1], 1)
    rest = sorted((b[0], t) for t, b in boxes if b is not a and b[0] >= a[2] - 2
                  and abs((b[1] + b[3]) - (a[1] + a[3])) / 2 <= 0.5 * hh and b[0] - a[2] <= 40 * hh)
    return " ".join([t0.split("really destroy", 1)[1].strip()] + [t for _x, t in rest]).strip(" ?")


def is_own_name(name, prefixes, keep=()) -> bool:
    """Is this one of the bot's own waypoints (its prefix, underscore and all), and not one to keep?"""
    n = norm(name)
    if any(n.startswith(k) or k.startswith(n) for k in map(norm, keep) if k):
        return False
    return any(n.startswith(norm(p) + "_") for p in prefixes)


def waypoint_labels(boxes, region, prefixes, keep=(), names=()):
    """
    Labels under waypoint icons that start with one of `prefixes` (the bot's
    own waypoints) and aren't in `keep`. Returns [(label, icon_xy)].
    The icon sits right above its label.
    """
    x0, y0, x1, y1 = region
    # 7 Nov: the details pane on the left repeats the selected waypoint's
    # name, and the hover tooltip does too; both were picked as "icons".
    # Only the grid (right of the pane, ~22% of the window) has icons, and a
    # name with "Waypoint" right under it is a tooltip or the pane.
    gx0 = x0 + int(0.225 * (x1 - x0))
    out = []
    pre = [norm(p) for p in prefixes]
    keep_n = {norm(k) for k in keep}
    for text, (bx1, by1, bx2, by2) in boxes:
        if not (gx0 <= bx1 and bx2 <= x1 and y0 <= by1 and by2 <= y1):
            continue
        # 21 Nov: the "Waypoints" tab row at the top of the window was right-clicked
        # as an icon label ("waypoints" ~-matches a panel name) - a tab opens no
        # radial, and the fallback click hit an unrelated icon. Tabs sit in the top
        # 8% of the region (measured 4%); the first icon-label row starts at ~11%.
        if (by1 - y0) < 0.08 * (y1 - y0):
            continue
        hh = by2 - by1
        if any(t.strip(" .") == "waypoint" and 0 <= b[1] - by2 <= 1.5 * hh + 2 and abs(b[0] - bx1) < 6 * hh
               for t, b in boxes):
            continue
        n = norm(text)
        if not any(n.startswith(p) for p in pre) and not any(reads_like(text, nm) for nm in names):
            continue
        if any(n.startswith(k) or k.startswith(n) for k in keep_n):
            continue
        h = by2 - by1
        out.append((text, ((bx1 + bx2) // 2, by1 - int(1.6 * h))))
    return out


class CleanWaypoints(Skill):
    name = "clean_waypoints"

    def __init__(self, runner, settings, sleep=time.sleep):
        self.runner, self.settings, self.sleep = runner, settings, sleep

    def _ocr(self):
        return getattr(getattr(self.runner.hud, "waypoint_reader", None), "ocr", None)

    _step = 0
    esc_presses = 3

    @staticmethod
    def _dir():
        return ROOT / "data" / "live" / "datapad"

    def _escape(self):
        """Out of whatever is open: ESC a few times (Marc, 7 Nov), checking
        between presses so we don't go past the datapad into the game menu."""
        for _ in range(self.esc_presses):
            _, boxes = self._look("escape")
            if find_text(boxes, "really destroy", "datapad", "activate", "destroy") is None:
                return True
            self.runner.keys.press("ESC")
            self.sleep(0.5)
        _, boxes = self._look("escape")
        return find_text(boxes, "really destroy", "datapad") is None

    def _anomaly(self, reason: str, **info):
        """
        Something didn't go as the walkthrough says. Keep the evidence for a
        reviewer (Qwen or us): this run's step screenshots + OCR and a note,
        in data/live/anomalies/<time>_clean_waypoints_<reason>/, and one line
        in data/live/anomalies/index.jsonl.
        """
        import json
        import shutil
        stamp = time.strftime("%Y%m%d_%H%M%S")
        root = self._dir().parent / "anomalies"
        d = root / f"{stamp}_{self.name}_{reason}"
        d.mkdir(parents=True, exist_ok=True)
        for f in step_files(self._dir()):
            shutil.copy2(f, d / f.name)
        rec = {"time": stamp, "skill": self.name, "reason": reason, "dir": str(d), **info}
        (d / "anomaly.json").write_text(json.dumps(rec, indent=1, default=str))
        with open(root / "index.jsonl", "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
        print(f"[datapad] anomaly '{reason}' logged: {d}")
        self.anomalies.append(reason)

    def _look(self, label="look"):
        """Screenshot + OCR; both saved to data/live/datapad/ for review."""
        import json
        import cv2
        frame = self.runner.screen.grab()
        boxes = ocr_boxes(self._ocr(), frame)
        d = self._dir()
        d.mkdir(parents=True, exist_ok=True)
        self._step += 1
        name = f"{self._step:02d}_{label}"
        cv2.imwrite(str(d / f"{name}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        (d / f"{name}.json").write_text(json.dumps([[t, b] for t, b in boxes], indent=0))
        return frame, boxes

    def _waypoints_tab(self, frame, boxes, region):
        """16 Nov: the datapad can open on its Data tab (vehicles). Click Waypoints, look again."""
        x0, y0, x1, y1 = region
        gx0 = x0 + int(0.225 * (x1 - x0))
        k = frame.shape[0] / 1440
        tab = next((b for t, b in boxes if t.startswith("waypoint") and b[1] < y0 + 70 * k and b[0] >= gx0 - 20 * k), None)
        self.runner.keys.click(*(((tab[0] + tab[2]) // 2, (tab[1] + tab[3]) // 2) if tab
                                 else (x0 + int(271 * k), y0 + int(38 * k))))
        self.sleep(0.8)
        return self._look("waypoints_tab")

    def _zoom_ocr(self, frame, cx, cy, half=260, scale=2.0, rect=None):
        """OCR a crop round (cx, cy) (or rect=(x0, y0, x1, y1)), enlarged; boxes in full-frame pixels."""
        import cv2
        h, w = frame.shape[:2]
        if rect is not None:
            x0, y0 = max(0, rect[0]), max(0, rect[1])
            x1, y1 = min(w, rect[2]), min(h, rect[3])
        else:
            x0, y0 = max(0, cx - half), max(0, cy - half)
            x1, y1 = min(w, cx + half), min(h, cy + half)
        scale = min(scale, OCR_MAX_SIDE / max(1, x1 - x0, y1 - y0))
        crop = cv2.resize(frame[y0:y1, x0:x1], None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        out = []
        for text, (a, b, c, d) in ocr_boxes(self._ocr(), crop):
            out.append((text, (x0 + int(a / scale), y0 + int(b / scale), x0 + int(c / scale), y0 + int(d / scale))))
        return out

    def _dialog_buttons(self, frame, boxes, ask):
        """
        (yes_xy, no_xy) of the confirm box whose question is `ask`.
        Only buttons just under the question count: 7 Nov the first 'yes' on
        screen was the datapad's 'Active: Yes' detail, top-left, so the click
        missed the box and the loop retried forever. Falls back to the
        buttons' place relative to the question (Yes right, No left, ~22 px
        below at 2560x1440).
        """
        h, w = frame.shape[:2]
        sx, sy = w / 2560, h / 1440
        qcx, qbot = (ask[0] + ask[2]) // 2, ask[3]

        def near(b):
            cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
            return 0 < cy - qbot < 60 * sy and abs(cx - qcx) < 200 * sx

        cands = boxes + self._zoom_ocr(frame, qcx, qbot + int(20 * sy), half=int(220 * sx))
        def pick(word, default):
            for t, b in cands:
                if t.strip(" .") == word and near(b):
                    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
            return default
        y = qbot + int(15 * sy)
        return (pick("yes", (qcx + int(60 * sx), y)), pick("no", (qcx - int(41 * sx), y)))

    def run(self, state, keep=(), dry_run: bool = False, max_delete: int = 30, extra=(), **_) -> Result:
        h = self.settings.raw.get("harness", {})
        prefixes = list(h.get("bot_waypoint_prefixes", ["badge_", "route_", "bot_"]))
        # 16 Nov (Marc): the HUD panel must be empty at the start of a run. `extra` = names showing
        # on the panel (active waypoints, whoever made them): those go too. Waypoints that are only
        # in the datapad, switched off, are left alone.
        names = [nm for nm in (extra or ()) if len(_letters(nm)) >= 4]
        keys = self.runner.keys
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        zoom_ok = callable(getattr(self._ocr(), "readtext", None))   # the enlarged re-read needs a real reader
        # this run's step files only (an anomaly copies them)
        out_dir = self._dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in out_dir.glob("[0-9][0-9]_*"):
            f.unlink()
        self._step = 0
        self.anomalies = []
        keys.combo(*h.get("datapad_keys", ["CTRL", "d"]))
        self.sleep(1.5)
        deleted, skipped, tried = [], [], []
        try:
            for i in range(max_delete):
                frame, boxes = self._look("grid")
                region = datapad_region(boxes, frame.shape)
                if region is None:
                    self._anomaly("datapad_not_found", deleted=deleted)
                    return Result("failed", "datapad_not_found", {"deleted": deleted})
                if i == 0:
                    frame, boxes = self._waypoints_tab(frame, boxes, region)
                labels = [lb for lb in waypoint_labels(boxes, region, prefixes, keep, names)
                          if norm(lb[0]) not in skipped]
                if not labels and zoom_ok:
                    # 26 Dec (Dee'ja Peak, after the dialog deadlock): a waypoint label wrapped over two
                    # lines ("route_walk_" / "door") is small blue-on-blue text: the native read came back
                    # "ute wa" + "door", so neither the prefix nor reads_like ever matched and clean saw an
                    # empty panel - five waypoints_not_cleaned escalations. Same cure as the frog window
                    # (n73): read the grid again enlarged; _zoom_ocr maps the boxes back to full-frame px.
                    x0, y0, x1, y1 = region
                    zoom = self._zoom_ocr(frame, 0, 0,
                                          rect=(x0 + int(0.225 * (x1 - x0)), y0, x1, y1))
                    labels = [lb for lb in waypoint_labels(zoom, region, prefixes, keep, names)
                              if norm(lb[0]) not in skipped]
                if dry_run:
                    self._annotate(frame, region, labels, out_dir / "dry_run.jpg")
                    return Result("ok", "dry_run", {"would_delete": [lb[0] for lb in labels],
                                                    "picture": str(out_dir / "dry_run.jpg")})
                if not labels:
                    break
                label, (ix, iy) = labels[0]
                # how many icons carry this name now (16 Nov: two "route_theed_shuttle_b",
                # both read as "route": deleting one was reported as a failure)
                n_before = sum(1 for t, _ in labels if norm(t) == norm(label))
                if norm(label) in tried:
                    # it said deleted but here it is again: don't go round
                    self._anomaly("label_came_back", label=label)
                    self._escape()
                    skipped.append(norm(label))
                    break
                tried.append(norm(label))
                keys.click(ix, iy, "right")
                self.sleep(0.8)
                frame, boxes = self._look("radial")
                # The radial labels are small and sit next to icons: read a
                # 2x-enlarged crop round the click. 7 Nov: the full-frame OCR
                # read 1-3 but missed '4) Destroy' next to its tick icon.
                # 16 Nov: the box it found for "Destroy" was up by the icon's own
                # label, so the click missed and no confirm box came. Only accept
                # a "destroy" that sits where option 4 does (below-right of the
                # icon); otherwise click option 4's usual spot, which has matched
                # the screenshots every time (+77..88, +56..61 px at 2560x1440).
                sx, sy = frame.shape[1] / 2560, frame.shape[0] / 1440
                zoom = self._zoom_ocr(frame, ix, iy)
                import json as _json
                (self._dir() / f"{self._step:02d}_radial_zoom.json").write_text(_json.dumps([[t, b] for t, b in zoom]))
                destroy = None
                for t, b in zoom:
                    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                    if ("destr" in t or "estroy" in t) and 25 * sx < cx - ix < 170 * sx and 20 * sy < cy - iy < 120 * sy:
                        destroy = b
                        break
                if destroy is not None:
                    keys.click((destroy[0] + destroy[2]) // 2, (destroy[1] + destroy[3]) // 2)
                else:
                    print(f"[datapad] 'Destroy' not read for {label}: clicking option 4's spot")
                    keys.click(ix + int(82 * sx), iy + int(58 * sy))
                # the box can take a moment (7 Nov: not there after 0.8 s)
                for _wait in range(4):
                    self.sleep(0.8)
                    frame, boxes = self._look("confirm")
                    if find_text(boxes, "really destroy") is not None:
                        break
                ask = find_text(boxes, "really destroy")
                asked = next((t for t, b in boxes if "really destroy" in t), "")
                # 16 Nov: "Really destroy bot_compass?" was read as two boxes, "really destroy bot_" and
                # the rest, so the check failed and the waypoint stayed. Either starting like the other will do.
                said, want = norm(asked.replace("really destroy", "")), norm(label)
                import difflib
                named = any(difflib.SequenceMatcher(None, _letters(said), _letters(nm)).ratio() >= 0.7 and reads_like(label, nm)
                            for nm in names)       # the box names a waypoint from the panel, and that's the one we clicked
                # 25 Dec: a long name is written on two lines under its icon, and "badge_theed_" / "falls_bott..."
                # was found by its second line ("bott" ~ "bot_"). The box asked for badge_theed_falls_bottom, the
                # check wanted "bott", and a delivery stopped before it began. What counts is what the box says it
                # will destroy: one of the bot's own waypoints may go, whichever line of its label was clicked.
                own = is_own_name(asked_name(boxes), prefixes, keep)
                if ask is None or len(said) < 3 or not (own or named or said.startswith(want[:8]) or want.startswith(said[:8])):
                    print(f"[datapad] confirm box didn't check out for {label}: asked={asked!r}")
                    # not the box we expected, or it names another waypoint: back out
                    self._anomaly("confirm_mismatch", label=label, asked=asked)
                    self._escape()
                    skipped.append(norm(label))
                    break
                yes, no = self._dialog_buttons(frame, boxes, ask)
                keys.click(*yes)
                self.sleep(1.0)
                # did it work? the box must be gone and the label with it
                frame, boxes = self._look("after_yes")
                if find_text(boxes, "really destroy") is not None:
                    print(f"[datapad] confirm box still open after Yes for {label}: backing out")
                    self._anomaly("confirm_still_open", label=label, yes=yes)
                    keys.click(*no)
                    self.sleep(0.5)
                    self._escape()
                    skipped.append(norm(label))
                    break
                region = datapad_region(boxes, frame.shape)
                n_after = 0 if region is None else sum(
                    1 for t, _ in waypoint_labels(boxes, region, prefixes, keep, names) if norm(t) == norm(label))
                if n_after >= n_before:
                    print(f"[datapad] {label} still listed after Yes: skipping it")
                    self._anomaly("still_listed", label=label)
                    skipped.append(norm(label))
                    continue
                print(f"[datapad] deleted {label}" + (f" ({n_after} more with that name)" if n_after else ""))
                deleted.append(label)
                if n_after:
                    tried.remove(norm(label))        # same name, another icon: go again
            # 21 Nov (01:47-01:50): the datapad grid micro-labels of some active
            # waypoints don't OCR (the "New Waypoint" icon label was read as 'ym z' or
            # not at all), so the loop above never targets them and they stay on the HUD
            # panel, which blocks the chain. The panel reader (a different model) finds
            # those rows reliably, and each row's right edge carries a ✕ delete button
            # (shown while the datapad is open). Wipe the remaining rows from the top.
            # 24 Dec 23:29: that ✕ is the close button of the monitor window itself. It "removed" a row by
            # switching the whole monitor off, and he did Coronet -> Talus and a badge without a compass.
            if h.get("panel_cross_deletes", False) and names and not dry_run and not self.anomalies:
                self._destroy_panel_rows(names)
        except Exception as e:
            self._anomaly("exception", error=f"{type(e).__name__}: {e}")
            self._escape()
            raise
        finally:
            self._close(h)
        data = {"deleted": deleted, "skipped": skipped, "anomalies": list(self.anomalies)}
        if skipped or self.anomalies:
            return Result("failed", "anomaly", data)
        self.runner.waypoints_out = ()              # its rows are gone from the panel
        return Result("ok", "", data)

    def _close(self, h):
        """Close the datapad if it's still up; ESC if the toggle didn't do it."""
        try:
            _, boxes = self._look("close")
            if find_text(boxes, "datapad", "really destroy") is not None:
                self.runner.keys.combo(*h.get("datapad_keys", ["CTRL", "d"]))
                self.sleep(0.8)
                if not self._escape():
                    self._anomaly("could_not_close")
        except Exception as e:      # never let closing hide the real result
            print(f"[datapad] close check failed: {e}")

    def _destroy_panel_rows(self, names):
        """Remove the rows of `names` still on the HUD waypoint panel by the ✕ at each
        row's right edge (21 Nov: the grid loop can't target a row whose icon label
        doesn't OCR, but the panel reader always finds it). The ✕ is drawn on the
        topmost row, so delete from the top down; after each click the row must be
        gone, else the click missed and it's logged, not retried here (the chain
        turns and retries the whole clean)."""
        for _ in range(len(names) + 3):
            try:
                frame = self.runner.screen.grab()
                rows = sorted((w for w in self.runner.hud.waypoints(frame, self.runner.should_stop)
                               if w.name and w.box), key=lambda w: w.box[1])
            except Exception as e:
                print(f"[datapad] panel row pass: {e}")
                return
            if not rows:
                return
            top = rows[0]
            if not any(title_match(top.name, nm) for nm in names):
                print(f"[datapad] top panel row {top.name!r} is not one of {names}: leaving it")
                return
            x1, y1, x2, y2 = top.box
            self.runner.keys.click(x2 - max(6, int(0.5 * (y2 - y1))), (y1 + y2) // 2)
            self.sleep(1.2)
            try:
                frame = self.runner.screen.grab()
                left = [w.name for w in self.runner.hud.waypoints(frame, self.runner.should_stop) if w.name]
            except Exception:
                left = None
            if left is None:
                return
            if not any(title_match(nm, top.name) for nm in left):
                print(f"[datapad] removed {top.name!r} via the panel's ✕")
                continue
            print(f"[datapad] the panel's ✕ did not remove {top.name!r}")
            self._anomaly("panel_cross_no_effect", name=top.name)
            return

    @staticmethod
    def _annotate(frame, region, labels, path):
        import cv2
        img = frame.copy()
        cv2.rectangle(img, region[:2], region[2:], (0, 255, 255), 2)
        for text, (x, y) in labels:
            cv2.circle(img, (x, y), 18, (0, 0, 255), 3)
            cv2.putText(img, text[:20], (x - 40, y - 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        cv2.imwrite(str(path), img)


class AbortMissions(CleanWaypoints):
    """
    Drop every mission we hold, the way Marc did it (recording 16 Nov,
    data/captures/2026-11-16_164723_cancel_mission):

      Ctrl+D -> Data tab: missions sit beside the vehicles, named after the mission
      ("Grand Work of Mineral...") -> right-click the icon -> radial "1) Details
      2) Deactivate 3) Abort Mission" -> Abort Mission -> box "Are you sure you want
      to remove this mission?" [Cancel] [OK] -> OK.

    Which icons are missions isn't known from the label alone, so each icon is
    right-clicked and only one whose radial offers "Abort Mission" is touched.
    """
    name = "abort_missions"
    _SKIP = ("speeder", "swoop", "landspeeder", "unit", "droid", "x31", "x34", "helper", "bike")

    def _icons(self, boxes, region, k):
        x0, y0, x1, y1 = region
        gx0 = x0 + int(0.225 * (x1 - x0))
        rows = [(t, b) for t, b in boxes if gx0 <= b[0] and b[2] <= x1 and y0 + 60 * k <= b[1] <= y1 - 90 * k and len(t.strip()) >= 3]
        out = []
        for t, b in sorted(rows, key=lambda tb: (tb[1][1], tb[1][0])):
            cx = (b[0] + b[2]) // 2
            # a label has two lines: keep the top one of each column
            if any(abs(cx - ox) < 45 * k and 0 < b[1] - oy < 45 * k for _, (ox, oy), _ in out):
                continue
            if any(w in t for w in self._SKIP):
                continue
            out.append((t, (cx, b[1]), (cx, b[1] - int(1.6 * (b[3] - b[1])))))
        return out

    def _selected(self, frame, region, k):
        """The pane on the left after an icon is selected: (says "Mission Object", the name above it)."""
        x0, y0, x1, y1 = region
        rect = (x0, y0 + int(20 * k), x0 + int(0.24 * (x1 - x0)), y0 + int(95 * k))
        lines = [t.strip() for t, b in sorted(self._zoom_ocr(frame, 0, 0, scale=2.5, rect=rect), key=lambda tb: tb[1][1])
                 if t.strip() and "datapad" not in t]
        text = _letters(" ".join(lines))
        is_mission = "missionobject" in text or ("mission" in text and "object" in text) \
            or any(reads_like(ln, "mission object") for ln in lines)
        name = " ".join(ln for ln in lines if "object" not in ln and not reads_like(ln, "mission object")).strip()
        return is_mission, name

    def run(self, state, dry_run: bool = False, max_abort: int = 6, titles=(), probe: bool = False,
            keep=(), **_) -> Result:
        """titles / probe only say there's something to look for (neither: the datapad isn't opened).
        Every icon that isn't plainly a vehicle or droid is selected (left click, harmless); one
        whose pane says "Mission Object" is a mission and is aborted. Nothing else is right-clicked
        (16 Nov: it was right-clicking the R2 unit). keep: mission names to leave alone (a resume
        run must not abort the mission it is about to continue, 20 Nov)."""
        h = self.settings.raw.get("harness", {})
        keys = self.runner.keys
        want = [norm(t) for t in titles if t]
        if not want and not probe:
            return Result("ok", "nothing_held", {"aborted": []})
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        out_dir = self._dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in out_dir.glob("[0-9][0-9]_*"):
            f.unlink()
        self._step, self.anomalies = 0, []
        keys.combo(*h.get("datapad_keys", ["CTRL", "d"]))
        self.sleep(1.5)
        aborted, checked, seen = [], [], []
        try:
            frame, boxes = self._look("pad")
            region = datapad_region(boxes, frame.shape)
            if region is None:
                self._anomaly("datapad_not_found")
                return Result("failed", "datapad_not_found", {"aborted": aborted})
            x0, y0, x1, y1 = region
            k = frame.shape[0] / 1440
            sx, sy = frame.shape[1] / 2560, frame.shape[0] / 1440
            tab = next((b for t, b in boxes if t.strip(" .|/") == "data" and b[1] < y0 + 70 * k), None)
            keys.click(*(((tab[0] + tab[2]) // 2, (tab[1] + tab[3]) // 2) if tab else (x0 + int(328 * k), y0 + int(34 * k))))
            self.sleep(0.8)
            for _ in range(max_abort + 6):
                frame, boxes = self._look("data_tab")
                # Marc, 16 Nov: the label under an icon is cut short and reads badly ("Solo Kloo- /
                # Horn Reco..."), so matching it to the mission's name failed four times running.
                # Select the icon instead: the pane on the left then shows the full name and,
                # under it, "Mission Object". That line is what makes it a mission.
                todo = [ic for ic in self._icons(boxes, region, k) if norm(ic[0]) not in checked]
                if not todo or len(aborted) >= max_abort:
                    break
                label, _, (ix, iy) = todo[0]
                checked.append(norm(label))
                keys.click(ix, iy)
                self.sleep(0.7)
                frame, _ = self._look("selected")
                is_mission, name = self._selected(frame, region, k)
                seen.append((label, name, is_mission))
                if not is_mission:
                    continue
                if any(title_match(name or label, k) for k in keep):
                    continue                            # the mission a resume run is about to continue
                label = name or label
                keys.click(ix, iy, "right")
                self.sleep(0.8)
                frame, _ = self._look("radial")
                zoom = self._zoom_ocr(frame, ix, iy)
                abort = next((b for t, b in zoom if "abort" in t), None)
                if abort is None:
                    self._anomaly("abort_not_on_radial", label=label)
                    keys.press("ESC")                      # not a mission: close the radial, next icon
                    self.sleep(0.4)
                    continue
                if dry_run:
                    aborted.append(label)
                    keys.press("ESC")
                    self.sleep(0.4)
                    continue
                keys.click((abort[0] + abort[2]) // 2, (abort[1] + abort[3]) // 2)
                ask = None
                for _w in range(4):
                    self.sleep(0.8)
                    frame, boxes = self._look("confirm")
                    ask = find_text(boxes, "remove this mission", "want to remove", "are you sure")
                    if ask is not None:
                        break
                if ask is None:
                    self._anomaly("abort_no_confirm", label=label)
                    self._escape()
                    break
                keys.click(*confirm_ok_xy(boxes, frame.shape, "remove this mission", "want to remove", "are you sure"))
                self.sleep(1.2)
                aborted.append(label)
                checked.pop()                              # the grid shifts left: look at this spot again
            if aborted and not dry_run:
                state.set("missions", [])
                print(f"[datapad] aborted {len(aborted)} mission(s): {aborted}")
            if not aborted:
                print(f"[datapad] no mission found on the Data tab; selected: {seen}")
            return Result("ok", "dry_run" if dry_run else "", {"aborted": aborted, "checked": checked, "seen": seen})
        finally:
            self._close(h)


class HeldMissions(AbortMissions):
    """
    Read-only: which missions do we hold? The Data tab, the same "Mission Object" pane
    the abort uses, but nothing is right-clicked (20 Nov: a failed run left a delivery
    mid-way and Marc wanted the next run to continue it, not drop it).
    """
    name = "held_missions"

    def run(self, state, max_check: int = 12, **_) -> Result:
        h = self.settings.raw.get("harness", {})
        keys = self.runner.keys
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        out_dir = self._dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in out_dir.glob("[0-9][0-9]_*"):
            f.unlink()
        self._step, self.anomalies = 0, []
        keys.combo(*h.get("datapad_keys", ["CTRL", "d"]))
        self.sleep(1.5)
        try:
            frame, boxes = self._look("pad")
            region = datapad_region(boxes, frame.shape)
            if region is None:
                self._anomaly("datapad_not_found")
                return Result("failed", "datapad_not_found", {"missions": []})
            x0, y0, x1, y1 = region
            k = frame.shape[0] / 1440
            tab = next((b for t, b in boxes if t.strip(" .|/") == "data" and b[1] < y0 + 70 * k), None)
            at = ((tab[0] + tab[2]) // 2, (tab[1] + tab[3]) // 2) if tab else (x0 + int(328 * k), y0 + int(34 * k))
            missions, checked, clicks = [], [], 0
            for n in range(max_check):
                if n == 0:
                    # 25 Dec 07:09: his clicks went nowhere (no key controller of his own), the Waypoints tab stayed up,
                    # no mission on it: "no longer held". A mission worth 1076 was nearly dropped over that. As long as
                    # the Waypoints tab's own words are there, the Data tab isn't, and nothing is known.
                    while clicks < 3:
                        keys.click(*at)
                        clicks += 1
                        self.sleep(0.8)
                        frame, boxes = self._look("data_tab")
                        if not any("only show waypoints" in t or "activate a single" in t for t, _b in boxes):
                            break
                    else:
                        self._anomaly("data_tab_wont_open")
                        return Result("failed", "data_tab_wont_open", {"missions": []})
                else:
                    frame, boxes = self._look("data_tab")
                todo = [ic for ic in self._icons(boxes, region, k) if norm(ic[0]) not in checked]
                if not todo:
                    break
                label, _, (ix, iy) = todo[0]
                checked.append(norm(label))
                keys.click(ix, iy)                    # left click only: selects, shows the pane
                self.sleep(0.7)
                frame, _ = self._look("selected")
                is_mission, name = self._selected(frame, region, k)
                if is_mission and name:
                    missions.append(name)
            if missions:
                print(f"[datapad] holding {len(missions)} mission(s): {missions}")
            return Result("ok", "", {"missions": missions, "checked": checked})
        finally:
            self._close(h)


# ---------------------------------------------------------------------------
# 22 Nov (note s9): a disabled vehicle is gone for good. Destroy its control
# device the way a player would: datapad -> Vehicles/Intangibles -> the device
# -> right-click radial -> Destroy -> confirm. Reuses CleanWaypoints' eyes
# (_look/_anomaly/_escape/_dialog_buttons/_zoom_ocr) and the exact same
# radial/confirm geometry as the waypoint deletion.
# ---------------------------------------------------------------------------

def vehicle_tab(boxes, region, frame_h):
    """A datapad tab that could hold the vehicle (Vehicles / Intangibles / Data),
    or None. Only the tab row counts (the first ~70 px below the region top)."""
    x0, y0, x1, y1 = region
    k = frame_h / 1440
    for t, b in boxes:
        tl = t.lower()
        if (("vehicle" in tl or "intangib" in tl or tl.strip(" .|/") == "data")
                and y0 - 10 * k <= b[1] < y0 + 70 * k and b[0] >= x0 - 20 * k):
            return b
    return None


def vehicle_item(boxes, region, matches):
    """Boxes that read like the vehicle's control device: below the tab row,
    inside the grid, containing or nearly matching one of `matches`.
    Returns [(label, box)] (OCR reads the label under the icon)."""
    import difflib
    x0, y0, x1, y1 = region
    out = []
    for t, b in boxes:
        if not (x0 <= b[0] <= x1 and y0 + 60 <= b[1] <= y1):
            continue
        n = _letters(t)
        if not n:
            continue
        if any(_letters(m) in n or difflib.SequenceMatcher(None, _letters(m), n).ratio() >= 0.8
               for m in matches):
            out.append((t, b))
    return out


def confirm_says_vehicle(asked: str, matches) -> bool:
    """The confirm box asks 'Really destroy <name>?': does <name> read like the vehicle?"""
    import difflib
    n = _letters(asked.replace("really destroy", ""))
    return bool(n) and any(_letters(m) in n or difflib.SequenceMatcher(None, _letters(m), n).ratio() >= 0.6
                           for m in matches)


def _destroy_text(t: str) -> bool:
    """Does this OCR read look like the radial's 'Destroy' option?
    22 Nov 18:02 (anomaly 20261122_175118): EasyOCR read it as '2) destoy' - no 'r'."""
    t = t.lower()
    return "destr" in t or "destoy" in t or "destory" in t


def chat_says_destroyed(boxes, matches, label):
    """The server's chat line confirming the dispose: 'You have destroyed <name>
    (Vehicle Control Device)'. 22 Nov 20:1x (anomaly 20261122_195520): after Yes,
    this line sat in the full-frame OCR while the skill failed - a disposed row
    STAYS listed, so 'still listed' is not a failure and this line is the
    authority. Returns the line, or '' when it doesn't name the vehicle."""
    import difflib
    chat = next((t for t, _b in boxes if "destroyed" in t.lower()), "")
    if not chat:
        return ""
    n = _letters(chat)
    if any(_letters(m) in n for m in matches) or (_letters(label) and _letters(label) in n):
        return chat
    return chat if any(difflib.SequenceMatcher(None, _letters(m), n).ratio() >= 0.6
                       for m in matches) else ""


class DestroyVehicle(CleanWaypoints):
    """Destroy the disabled vehicle's control device (note s9). Only runs when
    the state says vehicle_disabled (or force=True): a working vehicle is kept."""
    name = "destroy_vehicle"

    @staticmethod
    def _dir():
        return ROOT / "data" / "live" / "datapad_vehicle"

    def preconditions(self, state, **args):
        if state.get("mounted"):
            return "mounted"
        if state.get("vehicle_disabled") is None and not args.get("force"):
            return "vehicle_not_disabled"
        return None

    def _disposed_marker(self, frame, region, ix, iy):
        """The 'Disposed!' button that appears once the device is disposed. 22 Nov
        20:1x (anomaly 20261122_195520): it sits somewhere INSIDE the item grid,
        not next to the clicked row (17:51: upper-mid; 19:55: bottom-right
        corner), and full-frame OCR never reads it. The row zoom catches it near
        the row/click; a whole-grid zoom catches it anywhere in the grid.
        Returns the read text, or '' when the marker is not there."""
        for t, _b in self._zoom_ocr(frame, ix, iy):
            if "dispos" in t.lower():
                return t
        x0, y0, x1, y1 = region
        zoom = self._zoom_ocr(frame, 0, 0, rect=(x0, y0 + 60, x1, y1))
        return next((t for t, _b in zoom if "dispos" in t.lower()), "")

    def run(self, state, matches=None, force: bool = False, **_) -> Result:
        import json
        matches = list(matches or ["swoop", "speeder"])
        h = self.settings.raw.get("harness", {})
        keys = self.runner.keys
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        out_dir = self._dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in out_dir.glob("[0-9][0-9]_*"):
            f.unlink()
        self._step, self.anomalies = 0, []
        keys.combo(*h.get("datapad_keys", ["CTRL", "d"]))
        self.sleep(1.5)
        try:
            frame, boxes = self._look("pad")
            region = datapad_region(boxes, frame.shape)
            if region is None:
                self._anomaly("datapad_not_found")
                return Result("failed", "datapad_not_found")
            # the vehicle sits on whatever tab it is on: try the current view, then each
            # candidate tab (Vehicles / Intangibles / Data) once - the tab name varies
            items, tabs_seen = [], []
            for _ in range(4):
                items = vehicle_item(boxes, region, matches)
                if items:
                    break
                tab = vehicle_tab(boxes, region, frame.shape[0])
                if tab is None or (tab[0], tab[1]) in tabs_seen:
                    break
                tabs_seen.append((tab[0], tab[1]))
                keys.click((tab[0] + tab[2]) // 2, (tab[1] + tab[3]) // 2)
                self.sleep(0.8)
                frame, boxes = self._look("tab")
                region = datapad_region(boxes, frame.shape) or region
            if not items:
                self._anomaly("vehicle_not_found", matches=matches, tabs_seen=len(tabs_seen))
                return Result("failed", "vehicle_not_found", {"matches": matches})
            label, (ix, iy) = items[0][0], ((items[0][1][0] + items[0][1][2]) // 2, (items[0][1][1] + items[0][1][3]) // 2)
            keys.click(ix, iy, "right")
            self.sleep(0.8)
            frame, boxes = self._look("radial")
            # same radial as the waypoint grid: 'Destroy' sits option-4 below-right of the
            # icon; click the OCR'd box when it's in place, otherwise its known spot
            sx, sy = frame.shape[1] / 2560, frame.shape[0] / 1440
            zoom = self._zoom_ocr(frame, ix, iy)
            (out_dir / f"{self._step:02d}_radial_zoom.json").write_text(json.dumps([[t, b] for t, b in zoom]))
            destroy = None
            for t, b in zoom:
                cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                # 22 Nov 18:02 (anomaly 20261122_175118): this radial opened with the option
                # ABOVE the row (dy negative), so the dy test must allow both sides.
                if _destroy_text(t) and 25 * sx < cx - ix < 170 * sx and abs(cy - iy) < 120 * sy:
                    destroy = b
                    break
            if destroy is not None:
                keys.click((destroy[0] + destroy[2]) // 2, (destroy[1] + destroy[3]) // 2)
            else:
                print(f"[destroy_vehicle] 'Destroy' not read for {label}: clicking option 4's spot")
                keys.click(ix + int(82 * sx), iy + int(58 * sy))
            for _wait in range(4):
                self.sleep(0.8)
                frame, boxes = self._look("confirm")
                if find_text(boxes, "really destroy") is not None:
                    break
            ask = find_text(boxes, "really destroy")
            asked = next((t for t, b in boxes if "really destroy" in t), "")
            # 22 Nov 18:02 (anomaly 20261122_175118): the dispose can apply with no confirm
            # dialog at all - the row just grows a 'Disposed' button (visible only in the
            # zoom crop; full-frame OCR never reads it). That IS success, not a mismatch.
            # 22 Nov 20:1x (anomaly 20261122_195520): the button can sit far from the row
            # (bottom-right corner of the grid), so also scan the whole grid.
            disposed = ""
            if ask is None:
                disposed = self._disposed_marker(frame, region, ix, iy)
                if disposed:
                    print(f"[destroy_vehicle] no confirm dialog; {label!r} shows {disposed!r}: disposed at once")
                    return Result("ok", "", {"destroyed": label, "immediate": True,
                                             "picture": str(out_dir / f"{self._step:02d}_confirm.jpg")})
            if ask is None or not confirm_says_vehicle(asked, matches):
                print(f"[destroy_vehicle] confirm box didn't check out: asked={asked!r} disposed={disposed!r}")
                self._anomaly("confirm_mismatch", label=label, asked=asked)
                self._escape()
                return Result("failed", "confirm_mismatch", {"asked": asked})
            yes, no = self._dialog_buttons(frame, boxes, ask)
            keys.click(*yes)
            self.sleep(1.0)
            frame, boxes = self._look("after_yes")
            if find_text(boxes, "really destroy") is not None:
                print(f"[destroy_vehicle] confirm box still open after Yes for {label}: backing out")
                self._anomaly("confirm_still_open", label=label, yes=yes)
                keys.click(*no)
                self.sleep(0.5)
                self._escape()
                return Result("failed", "confirm_still_open")
            region = datapad_region(boxes, frame.shape) or region
            # 22 Nov 20:1x (anomaly 20261122_195520): a disposed row STAYS listed, so
            # "still listed" is not a failure - the server's chat line 'You have
            # destroyed <name> (Vehicle Control Device)' is the authority.
            chat = chat_says_destroyed(boxes, matches, label)
            if chat:
                print(f"[destroy_vehicle] chat confirms the destroy: {chat!r}")
                pic = out_dir / f"{self._step:02d}_after_yes.jpg"
                return Result("ok", "", {"destroyed": label, "confirmed_by": "chat", "picture": str(pic)})
            if vehicle_item(boxes, region, matches):
                # a disposed row can stay listed with a 'Disposed' button (22 Nov 18:02)
                still = self._disposed_marker(frame, region, ix, iy)
                if still:
                    print(f"[destroy_vehicle] {label!r} still listed but shows {still!r}: it is disposed")
                    pic = out_dir / f"{self._step:02d}_after_yes.jpg"
                    return Result("ok", "", {"destroyed": label, "picture": str(pic)})
                print(f"[destroy_vehicle] {label} still listed after Yes: backing out")
                self._anomaly("still_listed", label=label)
                self._escape()
                return Result("failed", "still_listed")
            print(f"[destroy_vehicle] destroyed {label} (the vehicle is gone for good)")
            pic = out_dir / f"{self._step:02d}_after_yes.jpg"
            return Result("ok", "", {"destroyed": label, "picture": str(pic)})
        finally:
            self._close(h)
