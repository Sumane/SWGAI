"""
converse: talk to somebody who answers with choices (trainers, junk dealers, quest givers; CAPABILITIES P9, N2).

25 Dec: nobody has a picture of that window yet, so this doesn't pretend to know where it is. What it reads is what is
new on the screen since the talk began: every text that wasn't there before, outside the chat and the waypoint panel.
Each look is kept as a picture with its texts (data/live/converse/), and those pictures are what the reader gets
built on. Until then an answer is only given when it is asked for by its words and found among the new texts.

It never picks an answer that could cost something (learn, buy, pay, sell, accept ...) unless `may_spend` is set, and
nothing sets that: spending is Marc's (rule 10).
"""

from __future__ import annotations

import difflib
import json
import re
import time

from ..skill import Result
from .datapad import norm, ocr_boxes
from .deliver import MissionNpc
from .interact import ui_action

COSTS = re.compile(r"\b(learn|train me|teach me|buy|purchase|pay|sell|give|hand over|accept|credits?|donate|bet|join|enlist)\b", re.I)


def new_texts(before, after, frame_shape, chat_region=None, near=14) -> list[tuple[str, tuple]]:
    """The texts of `after` that weren't there `before` (same place, about the same words), top to bottom.
    The chat (bottom left) and the strip along the top belong to the HUD and always change."""
    h, w = frame_shape[:2]
    out = []
    for t, b in after:
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        if len(norm(t)) < 2 or b[3] <= 0.035 * h:
            continue
        if chat_region is not None and chat_region[0] <= cx <= chat_region[2] and chat_region[1] <= cy <= chat_region[3]:
            continue
        old = any(abs(b[0] - o[0]) <= near and abs(b[1] - o[1]) <= near
                  and difflib.SequenceMatcher(None, norm(t), norm(u)).ratio() >= 0.7 for u, o in before)
        if not old:
            out.append((t, tuple(int(v) for v in b)))
    return sorted(out, key=lambda tb: (tb[1][1], tb[1][0]))


def lines_of(texts) -> list[dict]:
    """Texts on one line, joined: [{"text", "box"}], top to bottom."""
    out = []
    for t, b in sorted(texts, key=lambda tb: (tb[1][1], tb[1][0])):
        cy, size = (b[1] + b[3]) / 2, b[3] - b[1]
        ln = next((x for x in out if x["box"][1] <= cy <= x["box"][3] and b[0] - x["box"][2] < 2.5 * size), None)
        if ln is None:
            out.append({"text": t, "box": list(b)})
        else:
            left = b[0] < ln["box"][0]
            ln["text"] = f"{t} {ln['text']}" if left else f"{ln['text']} {t}"
            o = ln["box"]
            ln["box"] = [min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])]
    return out


def the_answer(lines, wanted: str, may_spend: bool = False):
    """The line that says what we want to say, or None. Never one that could cost something."""
    best, score = None, 0.0
    for ln in lines:
        a, b = norm(ln["text"]), norm(wanted)
        s = 1.0 if b and b in a else difflib.SequenceMatcher(None, a, b).ratio()
        if s > score:
            best, score = ln, s
    if best is None or score < 0.7 or (COSTS.search(best["text"]) and not may_spend):
        return None
    return best


class Converse(MissionNpc):
    name = "converse"

    def _folder(self):
        return (getattr(self.settings, "live_dir", None) or self.settings.path("data_dir") / "live") / "converse"

    def _keep(self, stamp, step, frame, lines) -> str:
        """Picture and texts of one look. The picture is the whole screen: that's the point of it."""
        import cv2
        d = self._folder()
        d.mkdir(parents=True, exist_ok=True)
        name = f"{stamp}_{step}"
        cv2.imwrite(str(d / f"{name}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        (d / f"{name}.json").write_text(json.dumps(lines, indent=0))
        return str(d / f"{name}.jpg")

    def _read(self, before, stamp, step):
        frame = self.runner.screen.grab()
        region = self.settings.raw.get("harness", {}).get("screen_regions", {}).get("chat")
        h, w = frame.shape[:2]
        if region and max(region) <= 1.0:
            region = [region[0] * w, region[1] * h, region[2] * w, region[3] * h]
        lines = lines_of(new_texts(before, ocr_boxes(self._ocr(), frame), frame.shape, region))
        return lines, self._keep(stamp, step, frame, lines)

    def run(self, state, who: str = "", say=(), may_spend: bool = False, **_) -> Result:
        """who: what his name starts with. say: the answers to give, in order; none = look, and leave."""
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        self._step, self.anomalies = 0, []
        keys, word = self.runner.keys, norm(who)[:5]
        keys.release_all()
        keys.chat(f"/tar {who}")
        self.sleep(0.8)
        got = self._target("converse") or self._target("converse")
        if not got or word not in norm(got[0]):
            return Result("failed", "nobody_there", {"who": who, "target": got})
        keys.chat("/follow")
        near = self._follow_in("converse_follow", got[1])
        frame = self.runner.screen.grab()
        before = ocr_boxes(self._ocr(), frame)
        stamp, data = time.strftime("%Y%m%d_%H%M%S"), {"who": got[0], "metres": near, "turns": []}
        ui_action(keys, "conversationStart")
        self.sleep(2.0)
        result = Result("ok", "looked", data)
        try:
            for step, wanted in enumerate(list(say) + [None]):
                lines, pic = self._read(before, stamp, step)
                data["turns"].append({"lines": [ln["text"] for ln in lines], "picture": pic})
                if not lines and step == 0:
                    result = Result("failed", "he_didnt_answer", data)
                    break
                if wanted is None:
                    result = Result("ok", "said_it_all" if say else "looked", data)
                    break
                ln = the_answer(lines, wanted, may_spend)
                if ln is None:
                    result = Result("failed", "no_such_answer", {**data, "wanted": wanted})
                    break
                x0, y0, x1, y1 = ln["box"]
                keys.click((x0 + x1) // 2, (y0 + y1) // 2)
                data["turns"][-1]["said"] = ln["text"]
                self.sleep(1.5)
        finally:
            ui_action(keys, "conversationStop")
            keys.chat("/stopFollow")
        for t in data["turns"]:
            print(f"[converse] {got[0]}: " + " | ".join(t["lines"][:12]) + (f"   -> {t['said']!r}" if t.get("said") else ""))
        return result
