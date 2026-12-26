"""
mission_npc: talk to the NPC at a delivery mission's waypoint (Marc's recording, 16 Nov,
data/captures/2026-11-16_131000_mission_terminal):

  accept -> a waypoint named after the mission ("Important Policy Speech 206m")
  pickup NPC: talk -> chat "<NPC> says to <you>", the same waypoint jumps to the
              destination (0 m -> 10152 m)
  destination NPC: talk -> chat "Mission complete! Your reward of 1096 has been placed
              in your bank account." and the waypoint goes

Talking: the NPC's name isn't known in advance (16 Nov: "/ui action cycleTargetOutward"
targeted nothing). So: turn to face the waypoint (its panel arrow), OCR the name tags
floating over the people in view, "/tar <name>" each one and keep the one the target bar
puts at the waypoint's distance; then "/ui action defaultAction" (= double-click = converse).
If no tag reads, click just under each tag (on the body) and check the target bar the same
way. Whether the talk worked is read from chat and the waypoint panel, not assumed.
"""

from __future__ import annotations

import difflib
import math
import re
import time

from ...navigation.turning import turn_by
from ...perception.pixel_font import PixelHud
from ..skill import Result
from .datapad import norm, title_match
from .find import FindNearest
from .interact import ui_action


class MissionNpc(FindNearest):
    name = "mission_npc"

    def panel_dist(self, title: str, reads: int = 3):
        """Distance on the mission's waypoint row: int, None (row there, distance not read)
        or "gone" (no row with that title)."""
        seen, wps, vals, self.panel_exact = [], [], [], False
        for i in range(reads):
            sure = self._exact_dist(title)
            if sure is not None:                             # read off the pixels (25 Dec): nothing to vote on
                self.panel_exact = True
                return sure
            if self._only_blue:                                  # only waypoints of his own: the mission's is gone
                seen.append(False)
                self.sleep(0.5)
                continue
            wps = self._hud_waypoints()
            seen.append(False)
            for n, d in wps:
                if title_match(n, title) or (not self._ours(n) and sum(not self._ours(x) for x, _ in wps) == 1):   # the only row that isn't ours is the mission's (see _row)
                    seen[-1] = True
                    if d is not None:
                        vals.append(d)
            if len(vals) >= 2 and vals[-1] == vals[-2]:
                break                                    # the same twice: that's it
            self.sleep(0.5)
        if vals:
            # 17 Nov: "destination waypoint 1 m" right after the pickup: the panel showed 92 m;
            # one read came out "1". The digit model drops digits, it doesn't add a 9 in front:
            # when there are two-digit reads, single digits among them are the misreads.
            big = [v for v in vals if v >= 10]
            vals = big if big else vals
            return sorted(vals)[len(vals) // 2]
        self._evidence("mission_panel", [], wps, title)          # screenshot + what was read, for review
        # 25 Dec (deliver_27): read while the game was just taking the row away: there once, then twice not. That is gone.
        return None if any(seen[-2:]) else "gone"

    _only_blue = False              # the last _row() saw rows, and none was a mission's
    panel_exact = False             # the last panel_dist() was read digit by digit off the pixels

    def _exact_dist(self, title):
        w = self._row(title)
        return w.distance if w is not None and getattr(w, "exact", False) else None

    _ARROW_DEG = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}

    def _row(self, title):
        """The mission's waypoint row from the panel (a hud Waypoint), or None."""
        try:
            rows = list(self.runner.hud.waypoints(self.runner.screen.grab(), self.runner.should_stop))
        except Exception as e:
            print(f"[mission] waypoint panel not read: {e}")
            return None
        self._last_rows = [(getattr(w, "name", None), getattr(w, "distance", None), getattr(w, "arrow", None)) for w in rows]
        # 25 Dec (deliver_26): the colour of the name tells, whatever the OCR makes of it: a mission's is orange
        orange = [w for w in rows if getattr(w, "mission", None)]
        self._only_blue = bool(rows) and not orange and all(getattr(w, "mission", None) is False for w in rows)
        if len(orange) == 1:
            return orange[0]
        if self._only_blue:
            return None                                          # none of them is a mission's
        rows = orange or rows
        for w in rows:
            if title_match(w.name, title):
                return w
        # Every run starts by deleting all waypoints, so a single row on the panel IS the
        # mission's, however its name reads this time (16 Nov: the close-in gave up 10 m out
        # because one read of the name didn't match).
        rows = [w for w in rows if not self._ours(w.name)]
        if len(rows) == 1:
            return rows[0]
        return None

    @staticmethod
    def _ours(name):
        """A waypoint the bot made itself (route_mission, bot_compass), however it reads ("Foute")."""
        n = norm(name or "")[:5]
        return n.startswith("bot") or difflib.SequenceMatcher(None, n, "route").ratio() >= 0.6

    def _face(self, title):
        """Turn until the waypoint is ahead (its arrow says N), at most twice."""
        for _ in range(2):
            w = self._row(title)
            deg = self._ARROW_DEG.get((getattr(w, "arrow", None) or "").upper())
            if deg is None or deg == 0:
                return
            self._turn(deg)

    _NOT_NAMES = {"target", "spatial", "combat", "planet", "quest", "auction", "system", "message",
                  "business", "access", "fees", "show", "help", "sign"}
    _BROWSER = ("combat", "social", "mood", "macro", "other", "command", "browser")      # the Command Browser's tabs

    @classmethod
    def _browser_words(cls, tags):
        return {n for n, _ in tags if difflib.get_close_matches(n, cls._BROWSER, 1, 0.75)}

    def _name_tags(self):
        """The people's names in view. 25 Dec (deliver_21): the Command Browser stood open over the lower half of the
        picture; its tabs were tried as people ("/tar macro") and he clicked about in it. Three of its words = it is
        open: ESC shuts it. Its words are nobody's name."""
        tags = self._read_tags()
        words = self._browser_words(tags)
        if len(words) < 3:
            return tags
        if hasattr(self.runner.keys, "press"):
            print("[mission] the Command Browser is open over the game: closing it (ESC)")
            self.runner.keys.press("ESC")
            self.sleep(0.5)
            tags = self._read_tags()
            words = self._browser_words(tags)
            if len(words) >= 3:
                print("[mission] the Command Browser doesn't close")
        return [t for t in tags if t[0] not in words] if len(words) >= 3 else tags

    def _read_tags(self):
        """Text over the people in view: [(name, (x, y) of the tag's middle-bottom)], nearest the middle first."""
        frame = self.runner.screen.grab()
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = int(0.12 * w), int(0.08 * h), int(0.86 * w), int(0.72 * h)   # no HUD, no chat
        boxes = []
        try:
            from .datapad import ocr_boxes
            boxes = ocr_boxes(self._ocr(), frame[y0:y1, x0:x1], x0, y0)
        except Exception as e:
            print(f"[mission] name tags not read: {e}")
        tags, done = [], []                                 # done: the boxes that are dealt with
        for t, b in boxes:
            # 17 Nov: it /tar'd "you", "are", "bothering"... from the NPC's speech bubble. A name
            # tag is one to three words; a sentence (four or more, or ? ! . in it) is speech.
            if len(t.split()) >= 4 or any(ch in t for ch in "?!.,\""):
                done.append((t, b))
                continue
            found = self._words(t, 3)
            words = [wd for wd in found if wd not in self._NOT_NAMES]
            if found:                                        # (26 Dec: "Ke-Ea" was read, thrown away as too short, and
                done.append((t, b))                          # then left out below because it had been read)
            if words and (b[3] - b[1]) < 40 * h / 1440:
                tags.append((words[0], ((b[0] + b[2]) // 2, b[3])))
        cx = w // 2
        tags += self._overlooked(frame, done)
        tags.sort(key=lambda nb: abs(nb[1][0] - cx))
        self._evidence("name_tags", [], [t for t, _ in tags], None)
        return tags

    @staticmethod
    def _words(text, letters):
        """The words of a name, a double one in one piece: /tar wants the start of the name, "ko-stafe", not "stafe"."""
        return [wd for wd in re.findall(r"[a-z'](?:[a-z'-]*[a-z'])?", text.lower()) if sum(c.isalpha() for c in wd) >= letters]

    _TROOPER = re.compile(r"^\W*[a-z]{1,3}\s?-?\s?\d{3}", re.I)          # "RK-404": soldiers have numbers, a mission's people have names

    def _overlooked(self, frame, boxes):
        """Names the text finder didn't see (26 Dec: "Iki", 2 m in front of him): found by their pixels, then read on
        their own, four times as big. One that still can't be read gets the name "": he is clicked, not called."""
        from ...perception.name_tags import find
        from .datapad import ocr_boxes
        out = []
        for x0, y0, x1, y1 in find(frame):
            if any(b[0] - 6 <= (x0 + x1) / 2 <= b[2] + 6 and b[1] - 6 <= (y0 + y1) / 2 <= b[3] + 6 for _t, b in boxes):
                continue
            text = ""
            try:
                import cv2
                crop = frame[max(0, y0 - 8):y1 + 8, max(0, x0 - 16):x1 + 16]
                text = " ".join(t for t, _b in ocr_boxes(self._ocr(), cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)))
            except Exception as e:
                print(f"[mission] a name wasn't read: {e}")
            if self._TROOPER.search(text):
                continue
            if len(text.split()) >= 4 or any(ch in text for ch in "?!"):              # somebody's speech
                continue
            read = self._words(text, 2)
            words = [wd for wd in read if wd not in self._NOT_NAMES]
            if read and not words:                                                     # "Show Help": a window's
                continue
            print(f"[mission] a name the text finder didn't see, at ({(x0 + x1) // 2}, {y1}): {text!r}")
            out.append((words[0] if words else "", ((x0 + x1) // 2, y1)))
        return out

    def _pick(self, label, want, reach_m):
        """Read the target bar; the target if it's about where the waypoint is."""
        got = self._target(label)
        if not got or self._TROOPER.search(got[0]):
            return None
        if got[1] <= reach_m or (isinstance(want, int) and abs(got[1] - want) <= 5):
            return got
        return None

    def run(self, state, title: str = "", reach_m: float = 20.0, tries: int = 6, leg: str | None = None,
            first: bool = False, **_) -> Result:
        # reach_m 8 -> 20 (17 Nov): /follow walks us up to whoever we target, so they only have
        # to be targetable, not already in talking range
        if self._ocr() is None:
            return Result("failed", "no_ocr")
        self._step, self.anomalies = 0, []
        keys = self.runner.keys
        keys.release_all()
        d0 = self.panel_dist(title)
        p0 = self._where()                                   # where he stood when he read that
        mark = self.runner.chat_mark() if hasattr(self.runner, "chat_mark") else None
        data = {"title": title, "waypoint_before": d0, "targets": []}
        self._face(title)
        # Marc, 16 Nov: "walked around the NPC but never targeted him": it only looked the way it
        # happened to face, and he wasn't in view. Look all the way round, 60 degrees at a time,
        # reading the name tags in each view, until one of them is the mission's NPC.
        # 25 Dec (deliver_19): 2 m from his waypoint it talked to a junk dealer. The mission's NPC stands on
        # the waypoint, so with the distance read off the pixels only people who stand that near are tried
        # first; the others get their turn when none of those was him.
        near = d0 + 6 if self.panel_exact and isinstance(d0, int) and d0 + 6 < reach_m else None
        data["tags"], tried, talked, others = [], set(), {}, False

        def known(name):
            """One person, however the bar's name reads this time ("igouby smisu", "igpuby smisu")."""
            return next(iter(difflib.get_close_matches(name, talked, 1, 0.75)), name)

        def behind_something(got):
            """25 Dec (deliver_21): she stood on the waypoint, 3 m off, behind a planter; the talk did nothing, without a
            word from the game, and he went on for two minutes. D* round to her spot did it at once. So on the first
            go, two talks for nothing with who stands on the waypoint are enough: the chain walks him round."""
            return first and isinstance(d0, int) and self.panel_exact and got[1] <= self.TALK_M and abs(got[1] - d0) <= 1 \
                and talked.get(known(got[0]), 0) >= 2

        def give_up(got):
            print(f"[mission] {got[0]} stands on the waypoint and doesn't answer: something is between us")
            return Result("failed", "npc_not_talked", {**data, "behind_something": True, "anomalies": self.anomalies})

        def talk(got, label):
            """Walk up to who is targeted and talk; a Result when he was our man."""
            # Marc, 16 Nov: it had the right NPC targeted at 6 m and the talk did nothing: too far.
            # "/follow" walks us up to the target as close as the game allows; then talk. Give
            # it a few seconds, and a second go at the talk if the first came too early.
            # 25 Dec (deliver_21): he stood 5 m from her, "/follow" ran him round a corner, 6, 8, 35 m away, and the
            # game said "too far away to 'Converse'". Within talking range: talk first, follow only if that did nothing.
            # And when following takes him away from her, stop: the chain walks him back with D*.
            out, away, follow = {"result": None}, False, got[1] > self.TALK_M
            for _go in range(2):
                if follow or _go == 1 and "followed_to" not in data:
                    keys.chat("/follow")
                    data["followed_to"] = now = self._follow_in(f"{label}_follow", got[1])
                    follow = False
                    if now > max(self.TALK_M, got[1] + 1):
                        away = True
                        break
                ui_action(keys, "defaultAction")
                self.sleep(2.5)
                who = known(got[0])
                talked[who] = talked.get(who, 0) + 1
                out = self._outcome(title, d0, mark, leg, p0)
                if out["result"]:
                    break
                self.sleep(2.0)
            keys.chat("/stopFollow")
            data.update(out, talked_to=got[0])
            if away:
                # 26 Dec (deliver_30): "Please deliver them promptly" stood in the chat, the panel was a moment behind, and
                # the second go followed her away. So look once more before calling it nothing.
                late = self._outcome(title, d0, mark, leg, p0)
                if late["result"]:
                    data.update(late)
                    print(f"[mission] {got[0]}: {late['result']} (seen late)")
                    return Result("ok", late["result"], data)
                print(f"[mission] following {got[0]} led him away ({got[1]} -> {data['followed_to']} m): stopped")
                return Result("failed", "npc_not_talked", {**data, "led_away": True, "anomalies": self.anomalies})
            if not out["result"]:
                print(f"[mission] {got[0]}: not our man" + (f" (left out: {out['old_line']!r})" if out.get("old_line") else ""))
                return None
            print(f"[mission] {got[0]}: {out['result']}"
                  + (f", reward {out['reward']} cr" if out.get("reward") else "")
                  + (f", waypoint now {out['waypoint_after']} m" if isinstance(out.get('waypoint_after'), int) else ""))
            return Result("ok", out["result"], data)

        got = self._by_tab(d0, data) if self.panel_exact and isinstance(d0, int) else None
        if got is not None:
            done = talk(got, "tab")
            if done is not None:
                return done
            if behind_something(got):
                return give_up(got)
        for look in range(12 if near is not None else 6):
            wide = near is None or look >= 6
            if look == 6:
                if not others:
                    break                                    # nobody further off either: a second round finds the same
                tried = set()
            if look:
                self._turn(60.0)
                self.sleep(0.4)
            tags = self._name_tags()
            data["tags"] += [t for t, _ in tags]
            # by name first ("/tar <name>"), then by clicking the body under each tag
            attempts = [("tar", t, xy) for t, xy in tags[:tries] if t] + [("click", t, xy) for t, xy in tags[:tries]]
            k = self.runner.screen.grab().shape[0] / 1440
            for j, (how, name, (x, y)) in enumerate(attempts):
                i = f"{look}{j}"
                if how == "tar":
                    if name in tried:
                        continue
                    tried.add(name)
                    keys.chat(f"/tar {name}")
                else:
                    keys.click(x, y + int(70 * k))
                self.sleep(0.7)
                got = self._pick(f"npc{i}_{how}", d0, reach_m)
                data["targets"].append((how, name, got))
                if not got:
                    continue
                if not wide and got[1] > near:
                    others = True
                    continue
                if talked.get(known(got[0]), 0) >= 2:               # said nothing about our mission, twice: not him
                    continue
                done = talk(got, f"npc{i}")
                if done is not None:
                    return done
                if behind_something(got):
                    return give_up(got)
        self._look("npc_not_talked")
        self._anomaly("npc_not_talked", **data)
        return Result("failed", "npc_not_talked", {**data, "anomalies": self.anomalies})

    TALK_M = 5                      # as near as this he can be talked to without walking up (4 m worked)

    def _where(self):
        try:
            return self.runner.read_position()
        except Exception:                                    # (not read: then nothing is known of how far he moved)
            return None

    TABS = 12                       # how many people TAB goes through at most

    def _by_tab(self, d0, data):
        """TAB steps through the people around, whichever way they stand and however their names read. The mission's
        NPC is the one as far off as his waypoint: (name, metres), or None. 25 Dec (deliver_19): "Hebo" stood 2 m
        off, right in front of a bush; his name tag wasn't read and he talked to a junk dealer 9 m away instead.
        26 Dec: off. In 70 tries over four runs it never once came to him: it doesn't step to people like these.
        TAB does nothing in this client? Then two presses show it, and it goes on by the name tags."""
        if not self.settings.raw.get("harness", {}).get("npc_by_tab", False) or not hasattr(self.runner.keys, "press"):
            return None
        seen, silent = [], 0
        for n in range(self.TABS):
            self.runner.keys.press("TAB")
            self.sleep(0.35)
            d = PixelHud.target_of(self.runner, self.runner.screen.grab())
            seen.append(d)
            if d is None:
                silent += 1
                if silent >= 2:
                    break
                continue
            if abs(d - d0) <= 1:
                got = self._target(f"tab{n}")            # his name, for the log
                data["tabs"] = seen
                print(f"[mission] TAB {n + 1}: {got[0] if got else 'somebody'} at {d} m, the waypoint at {d0} m")
                return (got[0] if got else "?"), d
        data["tabs"] = seen
        print(f"[mission] TAB: nobody at the waypoint's {d0} m, only {seen}")
        return None

    def _follow_in(self, label, start_m, wait_s=6.0):
        """After "/follow": wait until the target bar says we're beside it, or it stops closing."""
        last, t = start_m, 0.0
        while t < wait_s:
            self.sleep(1.5)
            t += 1.5
            got = self._target(f"{label}_{int(t)}")
            if not got:
                continue
            if got[1] <= 2 or (t >= 3.0 and got[1] >= last):
                return got[1]
            if got[1] > max(self.TALK_M, start_m + 1):       # away from him, not towards him
                return got[1]
            last = got[1]
        return last

    def _outcome(self, title, d0, mark, leg=None, p0=None):
        lines = [ln.lower() for ln in (self.runner.chat_since(mark) if mark is not None else [])]
        done = next((ln for ln in lines if "mission complete" in ln or re.search(r"complete.{0,3}your.?reward", ln)), None)
        # 25 Dec, the first delivery: "comp... yout ... eda 0f 84 has weem placer vour bank account"
        paid = next((m for m in (re.search(r"(?:reward of|\bof|0f)\s*([\d,]+)\s*[hn]as\b", ln) for ln in lines) if m), None)
        done = done or (paid.string if paid else None)
        # 17 Nov: picked up on the first talk ("This speech needs to be delivered...", Bine Enane
        # says to Sumane Larif) but not recognised: the chat OCR read "says sumane larif", without
        # the "to", and the waypoint distance before the talk wasn't read. Any "says" line after
        # our talk is the NPC answering; "still here? / deliver that item" means it was done before.
        said = next((ln for ln in lines if re.search(r"\bsays\b", ln)), None)
        again = next((ln for ln in lines if "still here" in ln or "deliver that" in ln), None)
        d1 = self.panel_dist(title, reads=3)
        # 25 Dec (deliver_21): "picked up, waypoint now 32 m": the waypoint stood still, HE had moved 35 m. Walking
        # changes the distance by what he walked at most; only more than that is the waypoint jumping.
        p1 = self._where() if p0 is not None else None
        slack = math.hypot(p1[0] - p0[0], p1[1] - p0[1]) + 10.0 if p1 is not None else 0.0
        out = {"chat": lines[-4:], "waypoint_after": d1, "result": None}
        # 25 Dec (deliver_19): "completed, 57 cr" at the PICKUP, for a mission that pays 56: the line of the
        # delivery before was still in the chat window, read a little differently, so it counted as new.
        # The panel can't be old: a finished mission's waypoint goes, a picked-up one's jumps. While it
        # stands where it stood, read off the pixels, no line in the chat makes it done or picked up.
        if (done or said) and self._stands(d0, d1, slack):
            self.sleep(2.0)                                  # (the panel may be a moment behind the chat)
            d1 = out["waypoint_after"] = self.panel_dist(title, reads=3)
            if self._stands(d0, d1, slack):
                out["old_line"], done, said = done or said, None, None
        if said and not done and leg == "destination" and d1 is None:      # he answered, the panel is unclear: look again
            self.sleep(1.5)
            d1 = out["waypoint_after"] = self.panel_dist(title, reads=3)
        if done and leg == "pickup":                         # nothing is ever finished at the pickup
            out["old_line"], done = done, None
        if done:
            m = re.search(r"reward of\s*([\d,]+)", done) or paid
            out.update(result="completed", reward=int(m.group(1).replace(",", "")) if m else None)
        elif again:
            out["result"] = "picked_up"            # "why are you still here? go deliver that item"
        elif isinstance(d0, int) and isinstance(d1, int) and abs(d1 - d0) > max(50, slack):
            out["result"] = "picked_up"            # the waypoint moved to the destination
        elif isinstance(d1, int) and d1 >= 30 and not (isinstance(d0, int) and d0 >= 30) \
                and d1 > (d0 if isinstance(d0, int) else 20) + slack:
            out["result"] = "picked_up"            # we're beside him and his waypoint is 30+ m off: it moved
        elif leg == "pickup" and self.panel_exact and p1 is not None and isinstance(d0, int) and isinstance(d1, int) \
                and d1 > d0 + slack:
            out["result"] = "picked_up"            # 26 Dec: the destination was only 26 m off. Read off the pixels, and further
            #                                        than he has walked: it moved
        elif said and d1 == "gone":
            out["result"] = "completed"
        elif said:
            out["result"] = "picked_up"
        return out


    def _stands(self, d0, d1, slack=0.0) -> bool:
        """The mission's waypoint is still where it was before the talk (read digit by digit, not guessed)."""
        return bool(self.panel_exact and isinstance(d1, int)
                    and (d1 < 30 or (isinstance(d0, int) and abs(d1 - d0) <= slack) or (isinstance(d0, int) and d0 >= 30 and abs(d1 - d0) <= 50)))


class CloseIn(MissionNpc):
    """
    The last 10 metres or so to a waypoint, as its own skill (Marc, 16 Nov: the navigator's
    ending "was so broken it was painful to watch": it ran at the spot, overshot, bumped walls,
    marked cells and circled, on distances the panel misread - "11m" came out as "1m").

    No map, no planner, no running, and nothing that depends on the panel's digits:
      1. the waypoint's arrow on the panel says where the target is relative to the way we
         face (N = ahead): turn on the spot until it's ahead (turn, look, turn again);
      2. walk a short step (3 m; half the distance left when that's known for sure);
      3. look again. Arrow still ahead: carry on. Arrow now beside or behind us: we've just
         walked up to or past it, so it's within a step: there.
      4. a step that doesn't move us = something in the way. Go round it: back off, turn 90
         degrees, walk 4 m along it, face the target again and try; still blocked, the same
         way along again, until it's clear. Only a dead end turns it round to go the other way.
    The panel's distance only helps: it's believed when it has two digits or fits what we've
    walked, and then "within stop_m" also counts as there.
    """
    name = "close_in"
    _deg, _sure = None, False           # of the last _read(): the arrow in degrees, and whether the distance is certain
    _TURN = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": -135, "W": -90, "NW": -45}
    _AHEAD = ("N", "NE", "NW")

    def _turn_by(self, deg):
        """deg > 0 = to the right. Standing turn, timed; the caller looks again afterwards."""
        turn_by(self.runner.keys, deg * self._side, rate=float(self.settings.nav.get("standing_turn_deg_s", 42.0)),
                facing=getattr(self.runner, "facing", None), sleep=self.sleep, settle_s=0.3)

    def _read(self, title):
        """(arrow, distance or None) for the waypoint's row, or None if the row isn't read."""
        self._deg, self._sure = None, False
        for _ in range(3):
            w = self._row(title)
            if w is not None and (w.arrow or w.distance is not None):
                self._deg, self._sure = getattr(w, "deg", None), bool(getattr(w, "exact", False))
                return (w.arrow or "").upper() or None, w.distance
            self.sleep(0.3)
        return None

    def _face_target(self, title):
        """Turn until the arrow is ahead. Returns the last (arrow, distance) read, or None."""
        got = None
        for n in range(6):
            got = self._read(title)
            if got is None or got[0] is None:
                return got
            if self._deg is not None:                                  # the arrow to the degree: one turn is enough
                off = (self._deg + 180.0) % 360.0 - 180.0
                if abs(off) <= 8.0 or n >= 3:
                    return got
                before = abs(off)
                self._turn_by(off)
                after = self._read(title)
                if before < 90 and self._deg is not None and abs((self._deg + 180.0) % 360.0 - 180.0) > before + 20:
                    self._side = -self._side
                continue
            deg = self._TURN.get(got[0], 0)
            if deg == 0:
                return got
            before = abs(deg)
            self._turn_by(deg * (0.8 if abs(deg) <= 45 else 1.0))      # a little short: 45-degree arrows
            after = self._read(title)
            if after and after[0] and abs(self._TURN.get(after[0], 0)) > before + 40:
                self._side = -self._side                               # LEFT/RIGHT are the other way round
        return got

    def _step_fwd(self, metres, pos):
        speed = float(self.settings.nav.get("walk_step_speed_m_s", 5.0))
        self.runner.keys.tap("FORWARD", metres / speed)
        self.sleep(0.4)
        new = self.runner.read_position()
        moved = math.hypot(new[0] - pos[0], new[1] - pos[1]) if pos and new else metres
        if moved < 0.8 and pos:
            # 17 Nov (Marc): "the way was clear". A short tap barely gets going (inertia) and the
            # coordinates lag and are whole metres, so a real step can read as no step. Look
            # again after a moment before believing it.
            self.sleep(0.8)
            later = self.runner.read_position()
            if later:
                new = later
                moved = math.hypot(new[0] - pos[0], new[1] - pos[1])
        return (new or pos), moved

    def _really_blocked(self, pos):
        """A step read as no movement: try once more, longer. Only no movement twice is a wall."""
        pos2, moved = self._step_fwd(3.0, pos)
        return pos2, moved < 0.8

    def run(self, state, **kw) -> Result:
        """
        Marc, 17 Nov: the panel's arrow is relative to the CAMERA, not the character. From
        behind, a waypoint we're standing on or have walked past is still "ahead" (40 steps of
        "N" round the NPC). In first person the camera is where we are, so the arrow is true.
        Zoom all the way in for the close-in, back out after, whatever happens.
        """
        h = self.settings.raw.get("harness", {})
        zin, zout = float(h.get("first_person_zoom_in_s", 3.0)), float(h.get("third_person_zoom_out_s", 1.5))
        km = self.settings.raw.get("keys", {})
        cam = bool(km.get("ZOOM_IN")) and bool(km.get("ZOOM_OUT")) and zin > 0
        if cam:
            self.runner.keys.tap("ZOOM_IN", zin)          # held past "close": clamps at 1st person
            self.sleep(0.4)
        try:
            return self._close_in(state, **kw)
        finally:
            if cam:
                self.runner.keys.tap("ZOOM_OUT", zout)
                self.sleep(0.3)

    def _close_in(self, state, title: str = "", stop_m: float = 5.0, max_steps: int = 40, start_m: float | None = None,
                  near_m: float = 8.0, **_) -> Result:
        keys = self.runner.keys
        keys.release_all()
        self._step, self.anomalies, self._side = 0, [], 1
        believed, since = (float(start_m) if start_m else None), 0.0      # a distance we trust, metres walked since
        blocked, was_ahead, log = 0, False, []
        way = 1                                       # which way we go along an obstacle: +1 right, -1 left
        pos = self.runner.read_position()
        for step in range(max_steps):
            if self.runner.should_stop():
                return Result("failed", "stopped", {"log": log})
            first = self._read(title)
            for _again in range(4):
                if first is not None:
                    break
                # not read: look again, from a different angle each time (the panel's text is
                # read over whatever is behind it), before calling it lost
                self.sleep(1.0)
                self._turn_by(45)
                first = self._read(title)
            if first is None:
                self._look("row_lost")
                self._anomaly("close_in_row_lost", title=title, log=log[-6:], panel=getattr(self, "_last_rows", None))
                return Result("failed", "waypoint_row_lost", {"log": log, "anomalies": self.anomalies})
            # 3. we stepped at it and it's no longer ahead: we're on it
            if was_ahead and first[0] and first[0] not in self._AHEAD:
                print(f"[close] there: '{title}' is beside us (arrow {first[0]}) after {step} steps")
                self._face_target(title)              # don't finish with our back to it (Marc, 16 Nov)
                return Result("ok", "beside_it", {"steps": step, "pos": pos, "log": log})
            got = self._face_target(title) or first
            arrow, raw = got
            # the panel's figure: two digits, or fitting what we've walked, is believed
            if raw is not None and self._sure:
                believed, since = float(raw), 0.0
            elif raw is not None:
                if believed is not None and abs(raw - (believed - since)) <= max(3.0, 0.3 * believed):
                    believed, since = float(raw), 0.0
                elif raw >= 10 and (believed is None or raw > believed - since):
                    believed, since = float(raw), 0.0
            est = None if believed is None else max(0.0, believed - since)
            log.append({"step": step, "arrow": arrow, "raw": raw, "est": est, "pos": pos, "blocked": blocked})
            if est is not None and est > 25:
                # 17 Nov: handed over 40 m out (the navigator took a misread "1 m" as arrival).
                # This skill is for the last few metres: give it back to the navigator.
                print(f"[close] '{title}' is {est:.0f} m away: too far for close_in, back to the navigator")
                return Result("failed", "too_far", {"dist": est, "log": log, "pos": pos})
            if est is not None and est <= stop_m:
                print(f"[close] there: {est:.0f} m from '{title}' after {step} steps")
                return Result("ok", "", {"dist": est, "steps": step, "pos": pos, "log": log})
            # 17 Nov: it read 2 m on its first step and then walked about for 39 more, because
            # single digits on their own aren't believed. Two short readings in a row are: from
            # there the talk step (/tar, /follow) does the rest, and the game says if it's too far.
            short = [e["raw"] for e in log[-2:] if e["raw"] is not None and e["raw"] <= near_m]
            if len(short) == 2:
                print(f"[close] there: read {short[0]} then {short[1]} m from '{title}' after {step} steps")
                return Result("ok", "near", {"dist": short[-1], "steps": step, "pos": pos, "log": log})
            want = 3.0 if est is None else min(6.0, max(1.5, 0.5 * est))
            pos, moved = self._step_fwd(want, pos)
            if moved < 0.8:
                pos, shut = self._really_blocked(pos)
                if not shut:
                    moved = 1.0
            since += moved
            was_ahead = arrow in self._AHEAD and moved >= 0.8
            if moved >= 0.8:
                continue
            # 4. something in the way: go along it, the same way each time, until the way to the
            # target is clear (16 Nov: trying left, then right, then left again just shuffles on
            # the spot). Only if that way is shut too does it turn round and go along the other way.
            blocked += 1
            # 17 Nov: 11 "blocked" in a row, 1 m each, until Marc stopped it. Three is a pattern:
            # hand back to the chain (D* has another go, then the talk) and keep the evidence.
            self._look(f"blocked{blocked}")
            if blocked >= 3:
                self._anomaly("close_in_blocked", title=title, log=log[-8:])
                return Result("failed", "blocked", {"log": log, "dist": est, "pos": pos, "anomalies": self.anomalies})
            keys.tap("BACK", 0.25)
            self._turn_by(90 * way)
            pos, m1 = self._step_fwd(4.0, pos)
            if m1 < 0.8:
                way = -way                            # shut that way: along the other
                self._turn_by(180)
                pos, m1 = self._step_fwd(4.0, pos)
            print(f"[close] blocked ({blocked}): went {m1:.0f} m along it to the {'right' if way > 0 else 'left'}")
        self._anomaly("close_in_too_many_steps", title=title, log=log[-8:])
        return Result("failed", "too_many_steps", {"log": log, "pos": pos, "anomalies": self.anomalies})


class LevelRoute(FindNearest):
    """
    Marc, 17 Nov: the delivery NPC stood on a terrace, the bot at the foot of its wall 2 m
    below, 5 m away on the flat. Every check said "arrived", /follow pressed us into the wall,
    the talk did nothing. The bot's own map is flat; the navmesh isn't: its polygons keep their
    heights and how they link. Plan over them from the surface we stand on (our height from the
    HUD) to the other level at the goal, and walk that, round to the steps.
    """
    name = "level_route"
    _meshes = {}

    def _index(self):
        from ...navigation.navmesh import MeshIndex
        folder = self.settings.raw.get("paths", {}).get("navmesh_dir", "")
        key = (folder, self.settings.planet)
        if key not in LevelRoute._meshes:
            LevelRoute._meshes[key] = MeshIndex(folder, self.settings.planet)
        return LevelRoute._meshes[key]

    def run(self, state, goal=None, other_level: bool = True, dry_run: bool = False, **_) -> Result:
        from ...navigation import navmesh as N
        from ...navigation.route import simplify
        self._step, self.anomalies = 0, []
        if goal is None:
            return Result("failed", "no_goal")
        pos = self.runner.read_position()
        height = (getattr(self.runner, "player", (None, None, None)) or (None, None, None))[1]
        if pos is None:
            return Result("failed", "no_position")
        nm = self._index().at(pos[0], pos[1])
        if nm is None:
            return Result("failed", "no_navmesh", {"pos": pos})
        pts, info = N.route(nm, (pos[0], pos[1], height), tuple(goal), other_level=other_level)
        data = {"pos": pos, "height": height, "goal": tuple(goal), "mesh": nm.name, **info}
        print(f"[level] from ({pos[0]:.0f}, {pos[1]:.0f}) height {height} to ({goal[0]:.0f}, {goal[1]:.0f}): "
              + (f"{info['length']} m over {info['polys']} polys, up/down to height {info['goal_h']}" if pts else info.get("why", "?")))
        if pts is None:
            return Result("failed", "same_level" if "another level" in info.get("why", "") else "no_route", data)
        route = simplify(pts[1:], min_gap_m=4.0)
        data["route"] = [(round(x), round(z)) for x, z in route]
        if dry_run:
            return Result("ok", "dry_run", data)
        outcome, winfo = self._walk(route, f"round to the other level ({info['length']} m)")
        data.update(outcome=outcome, walk=winfo)
        if outcome == "arrived":
            return Result("ok", "", data)
        self._anomaly("level_route_" + outcome, **{k: v for k, v in data.items() if k != "walk"})
        return Result("stuck", outcome, data)
