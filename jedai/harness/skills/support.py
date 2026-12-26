"""
What only a support character does (Marc, 25 Dec; SUPPORT_CHARACTERS.md): first aid for the bot, and the blue frog.

Both refuse to run unless `harness.support_character: true` stands in THAT character's settings.local.yaml. The bot
himself never uses a blue frog; this is where that rule is kept.

tend: /tendWound (Novice Medic: 25 of one wound a time, 400 mind plus 5 focus and willpower wounds on the medic, 6 m) or
/tendDamage. It stops at the cap, when the medic's mind stays low, or when a cast costs no mind: then nothing was healed.
"""
from __future__ import annotations

import difflib
import time

from ...perception.health import bars
from ..skill import Result
from .converse import Converse
from .datapad import norm, ocr_boxes
from .interact import ui_action

KINDS = {"wound": "/tendWound", "damage": "/tendDamage"}


def is_support(settings) -> bool:
    return (settings.raw.get("harness", {}) or {}).get("support_character") is True


class _Support(Converse):
    def preconditions(self, state, **args):
        return None if is_support(self.settings) else "not_a_support_character"

    def _aim(self, who):
        """(name, metres) of the target if it is `who`, else None."""
        self.runner.keys.chat(f"/tar {who}")
        self.sleep(0.8)
        got = self._target(self.name) or self._target(self.name)
        return got if got and norm(who)[:5] in norm(got[0]) else None


class Tend(_Support):
    name = "tend"
    REACH_M = 5

    def _mind(self):
        b = bars(self.runner.screen.grab())
        return b[2] if b else None

    def run(self, state, who: str = "", kind: str = "wound", casts: int = 8, mind_floor: float = 0.5,
            rest_s: float = 1200.0, **_) -> Result:
        """who: the friend's name. casts: at most this many. mind_floor: share of her mind she never starts a cast below."""
        if not is_support(self.settings):
            return Result("failed", "not_a_support_character")
        if kind not in KINDS or not who:
            return Result("failed", "nobody_there", {"who": who, "kind": kind})
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        self._step, self.anomalies = 0, []
        keys = self.runner.keys
        keys.release_all()
        got = self._aim(who)
        if got is None:
            return Result("failed", "nobody_there", {"who": who})
        metres = got[1]
        if metres is None or metres > self.REACH_M:
            keys.chat("/follow")
            metres = self._follow_in("tend_follow", metres)
            keys.chat("/stopFollow")
        data = {"who": got[0], "metres": metres, "kind": kind, "casts": 0, "mind": [], "pictures": []}
        if metres is None or metres > self.REACH_M + 1:
            return Result("failed", "too_far", data)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        data["pictures"].append(self._keep(stamp, "before", self.runner.screen.grab(), []))
        full = self._mind()
        if not full:
            return Result("failed", "bars_not_read", data)
        reason, waited = "cap", 0.0
        while data["casts"] < min(int(casts), 12):
            mind = self._mind()
            while mind is not None and mind < mind_floor * full and waited < rest_s:
                self.sleep(5.0)
                waited += 5.0
                mind = self._mind()
            if mind is None or mind < mind_floor * full:
                reason = "mind_low"
                break
            if self._aim(who) is None:                    # (he walked off, or something else is targeted)
                reason = "target_lost"
                break
            keys.chat(KINDS[kind])
            self.sleep(3.0)
            after = self._mind()
            data["mind"].append([mind, after])
            if after is None or after >= mind - 3:
                reason = "no_effect"                      # no wounds left, not learned, or the game said no: see the chat
                break
            data["casts"] += 1
            self.sleep(4.0)
        frame = self.runner.screen.grab()
        texts = [{"text": t, "box": [int(v) for v in b]} for t, b in ocr_boxes(self._ocr(), frame)]
        data["pictures"].append(self._keep(stamp, "after", frame, texts))
        data["ended"] = reason
        print(f"[tend] {got[0]}: {data['casts']} x {KINDS[kind]}, ended: {reason}")
        return Result("ok", reason, data) if data["casts"] else Result("failed", reason, data)


def ok_button(lines):
    return next((x for x in lines if norm(x["text"]) in ("ok", "0k")), None)


def pick_line(lines, wanted):
    """The line that IS `wanted`, not one that only holds it: "Medic", never "Combat Medic"."""
    w = norm(wanted)
    exact = [x for x in lines if norm(x["text"]) == w]
    if exact:
        return exact[0]
    near = [(difflib.SequenceMatcher(None, norm(x["text"]), w).ratio(), i) for i, x in enumerate(lines)
            if abs(len(norm(x["text"])) - len(w)) <= 1]
    best = max(near, default=(0, 0))
    return lines[best[1]] if best[0] >= 0.8 else None


class Frog(_Support):
    """The blue frog's list windows: opened with its default action; a line is picked by its words, then OK."""
    name = "frog"
    PAGES = 10                      # so many times it goes further down a list
    STEP = 6                        # lines at a time

    def _big_lines(self, frame, lines):
        """The builder window's own text is small blue-on-blue: at 2560 EasyOCR garbles "Character Options"
        into "character dpbdons" and misses the OK button entirely, while the same pixels read clean
        enlarged (26 Dec, Coronet builder: rows and Cancel/Back/OK at 4x read word for word). When the
        native read misses the wanted line or OK, re-read where the window's own rows stand, at twice the
        size; ocr_boxes' offsets put the boxes back in full-frame pixels."""
        h, w = frame.shape[:2]
        win = [ln for ln in lines if ln["box"][2] <= 0.45 * w and 0.08 * h <= ln["box"][1] <= 0.95 * h]
        if not win:
            return []
        x0 = max(0, min(ln["box"][0] for ln in win) - 12)
        y0 = max(0, min(ln["box"][1] for ln in win) - 12)
        x1 = min(w, max(ln["box"][2] for ln in win) + 12)
        y1 = min(h, max(ln["box"][3] for ln in win) + 30)
        import cv2
        crop = frame[y0:y1, x0:x1]
        big = cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        print(f"[frog] re-reading the window at 2x: ({x0}, {y0})-({x1}, {y1})")
        # ocr_boxes does not know about the 2x: its boxes are crop-local at double scale + the offsets we
        # would pass; take no offsets and map back ourselves (26 Dec try 4: the ok click landed at y 2430).
        return [{"text": t, "box": [int(v) for v in (b[0] / 2.0 + x0, b[1] / 2.0 + y0,
                                                     b[2] / 2.0 + x0, b[3] / 2.0 + y0)]}
                for t, b in ocr_boxes(self._ocr(), big, 0, 0)]

    def _further_down(self, wanted, lines, before, stamp, step):
        """The list is longer than its window ("Learn Skill" has 37 lines): select the lowest line, go down with the
        arrow key and read again, until the line shows or nothing changes. (line, lines)"""
        keys, last, same = self.runner.keys, None, 0
        ok = ok_button(lines)
        rows = [x for x in lines if ok is not None and x["box"][3] < ok["box"][1] - 8]
        if not rows:
            return None, lines
        x0, y0, x1, y1 = max(rows, key=lambda x: x["box"][3])["box"]
        keys.click((x0 + x1) // 2, (y0 + y1) // 2)
        self.sleep(0.4)
        for page in range(self.PAGES):
            for _ in range(self.STEP):
                keys.press("DOWN")
                self.sleep(0.12)
            self.sleep(0.4)
            lines, _pic = self._read(before, stamp, f"{step}_down{page}")
            ln = pick_line(lines, wanted)
            if ln is not None:
                return ln, lines
            now = [x["text"] for x in lines]
            same = same + 1 if now == last else 0
            if same >= 2:
                break
            last = now
        return None, lines

    def run(self, state, who: str = "", say=(), **_) -> Result:
        """who: what the terminal's name starts with. say: the lines to pick, in order; none: only look."""
        if not is_support(self.settings):
            return Result("failed", "not_a_support_character")
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        self._step, self.anomalies = 0, []
        keys = self.runner.keys
        keys.release_all()
        got = self._aim(who) if who else None
        if got is None:
            return Result("failed", "nobody_there", {"who": who})
        before = ocr_boxes(self._ocr(), self.runner.screen.grab())
        stamp, data = time.strftime("%Y%m%d_%H%M%S"), {"who": got[0], "metres": got[1], "turns": []}
        ui_action(keys, "defaultAction")
        self.sleep(2.0)
        for step, wanted in enumerate(list(say) + [None]):
            lines, pic = self._read(before, f"frog_{stamp}", step)
            if wanted is not None and step == 0 and len(lines) < 5 and ok_button(lines) is None:
                self.sleep(1.5)          # the window renders in: a sparse first read would anchor a tiny
                lines, pic = self._read(before, f"frog_{stamp}", f"{step}b")   # 2x region (26 Dec try 5)
            data["turns"].append({"lines": [ln["text"] for ln in lines], "picture": pic})
            print(f"[frog] {step}: " + " | ".join(ln["text"] for ln in lines[:30]))
            if not lines and step == 0:
                return Result("failed", "no_window", data)
            if wanted is None:
                if ok_button(lines) is not None:                                 # still open: shut it, or he can't walk
                    keys.press("ESC")
                return Result("ok", "said_it_all" if say else "looked", data)
            if pick_line(lines, wanted) is None or ok_button(lines) is None:
                big = self._big_lines(self.runner.screen.grab(), lines)
                if big and (pick_line(big, wanted) is not None or ok_button(big) is not None):
                    lines = big
            ln = pick_line(lines, wanted)
            if ln is None:
                ln, lines = self._further_down(wanted, lines, before, f"frog_{stamp}", step)
            ok = ok_button(lines)
            if ln is None or ok is None:
                return Result("failed", "no_such_line", {**data, "wanted": wanted, "ok_button": ok is not None})
            for x0, y0, x1, y1 in (ln["box"], ok["box"]):
                keys.click((x0 + x1) // 2, (y0 + y1) // 2)
                self.sleep(0.8)
            data["turns"][-1]["said"] = ln["text"]
            self.sleep(1.5)
        return Result("ok", "said_it_all", data)
