"""scripts/trip.py: several flights, resumable, never buys the same ticket twice (24 Dec)."""
import importlib.util
import json
import math
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("trip_script", Path(__file__).parents[1] / "scripts" / "trip.py")
T = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(T)
OK = "[go] Result(status='ok', reason='', data={'arrived': (1, 2)})\n"
NOT_BOARDED = "[go] Result(status='failed', reason='board_timeout', data={'ticket_bought': True})\n"
LEGS = ["Keren Starport@naboo", "Narmle Starport@rori"]


def fake(answers, seen):
    def go(leg, log, timeout_s, quiet_s=0):
        seen.append((leg["to"], leg["ticket"]))
        return answers.pop(0)
    return go


def test_all_legs_in_order(tmp_path):
    seen = []
    assert T.main(["--name", "t", "--dir", str(tmp_path), *LEGS], go=fake([OK, OK], seen)) == 0
    assert seen == [("Keren Starport", False), ("Narmle Starport", False)]


def test_a_bought_ticket_is_used_on_the_next_try(tmp_path):
    seen = []
    assert T.main(["--name", "t", "--dir", str(tmp_path), *LEGS], go=fake([NOT_BOARDED, OK, OK], seen)) == 0
    assert seen == [("Keren Starport", False), ("Keren Starport", True), ("Narmle Starport", False)]


def test_it_stops_and_carries_on_later(tmp_path):
    seen, a = [], ["--name", "t", "--dir", str(tmp_path)]
    bad = "[go] Result(status='failed', reason='terminal_stuck', data={})\n"
    assert T.main(a + LEGS + ["--tries", "2"], go=fake([OK, bad, bad], seen)) == 1
    assert T.main(a, go=fake([OK], seen)) == 0
    assert [s[0] for s in seen] == ["Keren Starport", "Narmle Starport", "Narmle Starport", "Narmle Starport"]
    trip = json.loads((tmp_path / "t.json").read_text())
    assert all(x["done"] for x in trip["legs"]) and len(trip["legs"][1]["tries"]) == 3


def test_no_money_stops_at_once(tmp_path):
    seen = []
    broke = "[go] Result(status='failed', reason='purchase_failed', data={'why': 'not enough money: x'})\n"
    assert T.main(["--name", "t", "--dir", str(tmp_path), *LEGS], go=fake([broke], seen)) == 2
    assert len(seen) == 1


def test_a_crash_without_a_result_counts_as_a_failed_try(tmp_path):
    seen = []
    assert T.main(["--name", "t", "--dir", str(tmp_path), LEGS[0]], go=fake(["Traceback ...", OK], seen)) == 0
    assert seen[1] == ("Keren Starport", False)


def test_a_killed_try_that_had_bought_its_ticket(tmp_path):
    """24 Dec 16:54: no result line, but it was on its way to the pad."""
    seen = []
    killed = "[travel] drive 2 to the terminal: arrived, 5.0 m left\n[travel] pad: aiming at (-40.5,-4726.5)\n"
    assert T.main(["--name", "t", "--dir", str(tmp_path), LEGS[0]], go=fake([killed, OK], seen)) == 0
    assert seen == [("Keren Starport", False), ("Keren Starport", True)]


def test_bad_leg_and_changed_legs_are_refused(tmp_path):
    with pytest.raises(SystemExit):
        T.main(["--name", "t", "--dir", str(tmp_path), "Keren"], go=None)
    T.main(["--name", "t", "--dir", str(tmp_path), "--status", *LEGS])
    with pytest.raises(SystemExit):
        T.main(["--name", "t", "--dir", str(tmp_path), LEGS[1]], go=None)


def test_recorded_walks_become_walked_ground(tmp_path):
    """24 Dec: Keren's hall was new ground to the evidence map, with a human walk through it on file."""
    from types import SimpleNamespace as NS

    from jedai.data import load_travel_ports
    from jedai.harness.skills.travel import TravelTo
    from jedai.navigation.grid_db import CLEAR, NavDatabase
    from jedai.navigation.move_evidence import MoveEvidence
    db = NavDatabase(str(tmp_path / "nav.db"), resolution=1)
    ev = MoveEvidence(db, "naboo", 1)
    nav = NS(_node=lambda x, z: (int(x), int(z)), mark=lambda x, z, st: db.mark_clear("naboo", x, z))
    t = TravelTo.__new__(TravelTo)
    t.runner = NS(planner=NS(evidence=ev), navigator=nav)
    ports = load_travel_ports()
    n = t._seed_walks(ports["naboo"]["Keren Starport"])
    assert n > 100 and t._seed_walks(ports["naboo"]["Keren Starport"]) == 0         # once is enough
    for x, z in ports["naboo"]["Keren Starport"]["to_board"][1:]:
        assert ev.lived_in((x, z)) > 0 and db.get_state("naboo", x, z) == CLEAR
    a, b = (1386, 2719), (1391, 2722)                                       # walkable both ways
    assert ev.tally((a[0], a[1]), (a[0] + 1, a[1] + 1))[0] == 0
    assert t._seed_walks(ports["corellia"]["Coronet Starport"]) == 0        # stitched by the bot: no
    assert t._seed_walks({}) == 0


def test_a_slow_loading_screen_is_still_an_arrival(monkeypatch):
    """24 Dec 17:01, first flight to Naboo: 6 s after /boardShuttle the old position was still on
    screen, so it said "not boarded" and went looking for the shuttle in Keren."""
    from types import SimpleNamespace as NS

    from jedai.harness.skills import travel as tr
    keren = {"name": "Keren Starport", "x": 1371.6, "z": 2747.9}
    clock = {"t": 0.0}
    t = tr.TravelTo.__new__(tr.TravelTo)
    typed = []
    t.runner = NS(keys=NS(chat=lambda x: typed.append((x, clock["t"])), click=lambda *a: None))
    t.sleep, t.clock = (lambda s: clock.__setitem__("t", clock["t"] + s)), (lambda: clock["t"])

    def pos():
        clock["t"] += 0.1
        return (1376.0, 2745.0) if typed and clock["t"] - typed[0][1] > 9.0 else (-40.0, -4726.0)
    t._raw_pos = pos

    def look(tag):
        clock["t"] += 4.0                                   # the OCR takes its time
        return NS(shape=(1440, 2560, 3)), []
    t._look = look
    t._left_from = (-40.0, -4726.0)
    assert t._board_once(keren, (-40.0, -4726.0), "try1") == ((1376.0, 2745.0), None)
    # and if even that was too early, the next look notices without typing anything more
    n = len(typed)
    assert t._board_once(keren, (1376.0, 2745.0), "try2") == ((1376.0, 2745.0), None) and len(typed) == n
    assert t._landed((-40.0, -4726.0), keren) is False


def _reader(readings):
    from types import SimpleNamespace as NS

    from jedai.navigation.reading_filter import MotionGate
    from jedai.navigation.runner import NavigationRunner
    r = NavigationRunner.__new__(NavigationRunner)
    it = iter(readings)
    r.hud = NS(read_coords=lambda f: next(it))
    r.screen = NS(grab=lambda: None)
    r.rec = NS(event=lambda *a, **k: None)
    r.vel_tracker = NS(update=lambda *a: None)
    r._check_height = lambda *a: None
    r.player = (None, None, None)
    r.last_raw_coords = None
    r.coord_gate = MotionGate(4.0, lambda: 5.8)
    return r


def test_the_first_position_is_not_taken_from_one_misread(monkeypatch):
    """24 Dec 17:06: 1376 read as 11376 in Keren, so it thought it was on Corellia."""
    from jedai.data import load_world_points, resolve_planet
    from jedai.navigation import runner as rn
    monkeypatch.setattr(rn.time, "sleep", lambda s: None)
    good = (1376.0, 12.0, 2745.0)
    pos = _reader([(11376.0, 12.0, 2745.0)] + [good] * 8).read_position()
    assert pos == (1376.0, 2745.0)
    assert resolve_planet(pos, "corellia", load_world_points()) == "naboo"
    # a digit lost, still on the map: outvoted
    assert _reader([(376.0, 12.0, 2745.0)] + [good] * 8).read_position() == (1376.0, 2745.0)
    assert _reader([good, (376.0, 12.0, 2745.0)] + [good] * 8).read_position() == (1376.0, 2745.0)
    # off the map is never a position, later in a run either
    r = _reader([good] * 4 + [(11376.0, 12.0, 2745.0)] * 20)
    r.read_position()
    assert [r.read_position() for _ in range(6)] == [(1376.0, 2745.0)] * 6


# -- badges inside a city (24 Dec, Marc: "only do ones within city limits so as not to get the bot killed") --

def _badger(tmp_path, monkeypatch, pos=(6550.0, -5600.0), city=True, result=("ok", "badge_confirmed")):
    from types import SimpleNamespace as NS

    import jedai.harness.chain as C
    from jedai.harness.skill import Result
    from jedai.harness.state import WorldState
    monkeypatch.setattr(C, "load_world_points", lambda: {"corellia": {"travel": [], "badges": [
        {"key": "badge_fountain", "badge_id": 81, "x": 6767.0, "z": -5617.0, "radius": 30.0, "city": city}]}})
    ch = C.Chain.__new__(C.Chain)
    ch.settings, ch.state = NS(planet="corellia", raw={"harness": {}}), WorldState(tmp_path / "w.db")
    ch._pos = lambda: pos
    ch._died = lambda res: False
    ch.calls = []
    ch.step = lambda skill, why, **kw: ch.calls.append((skill, kw)) or Result(*result, {})
    return ch


def test_a_badge_in_the_city(tmp_path, monkeypatch):
    ch = _badger(tmp_path, monkeypatch)
    r = ch.badge("badge_fountain", planet="corellia", walk=True)
    assert r.ok and r.data["badge"] == "badge_fountain"
    assert ch.calls == [("navigate_to", {"x": 6767.0, "z": -5617.0, "label": "badge_fountain", "radius": 30.0})]
    assert ch.badge("badge_fountain").reason == "already_have_it" and len(ch.calls) == 1


def test_no_message_no_badge(tmp_path, monkeypatch):
    ch = _badger(tmp_path, monkeypatch, result=("failed", "no_badge_message"))
    assert not ch.badge("badge_fountain", walk=True).ok
    assert not ch.state.has_badge("badge_fountain")


@pytest.mark.parametrize("kw,args,why", [
    ({"city": False}, {}, "badge_outside_city"),
    ({"pos": (-66.0, -4711.0)}, {}, "badge_too_far"),
    ({}, {"planet": "naboo"}, "wrong_planet"),
])
def test_he_does_not_leave_the_city_for_a_badge(tmp_path, monkeypatch, kw, args, why):
    ch = _badger(tmp_path, monkeypatch, **kw)
    r = ch.badge("badge_fountain", **args)
    assert (r.ok, r.reason, ch.calls) == (False, why, [])
    assert why in T.STOP                                    # and a trip doesn't keep trying


def test_a_badge_leg_in_a_trip(tmp_path):
    leg = T.parse_leg("badge_bela_vistal_fountain@corellia")
    assert T.go_command(leg)[-5:] == ["badge", "badge_bela_vistal_fountain", "--planet", "corellia", "--walk"]
    leg = {**T.parse_leg("Keren Starport@naboo"), "ticket": True}
    assert T.go_command(leg)[-6:] == ["travel", "Keren Starport", "--to-planet", "naboo", "--walk", "--have-ticket"]


def test_the_city_badges_are_near_their_port():
    """Marked from Core3's <planet>_regions.lua: inside a region flagged CITY, where nothing spawns."""
    import math

    from jedai.data import load_world_points
    from jedai.harness.chain import Chain
    found = {}
    for planet, w in load_world_points().items():
        for b in w["badges"]:
            if b.get("port"):
                t = next(t for t in w["travel"] if t["name"] == b["port"])
                found[planet, b["key"]] = math.hypot(b["x"] - t["x"], b["z"] - t["z"])
                assert b["city"]
    assert len(found) == 6 and max(found.values()) < Chain.BADGE_MAX_M / 3


def test_the_old_characters_badges_do_not_count(tmp_path, monkeypatch):
    """Theed Falls and Dee'ja Falls were earned in November by another character."""
    ch = _badger(tmp_path, monkeypatch)
    ch.state.clock = lambda: 1000.0
    ch.state.add_badge("badge_fountain")
    ch.state.clock, ch.state.badges_since = (lambda: 3000.0), 2000.0
    assert ch.state.badges() == set()
    assert ch.badge("badge_fountain", walk=True).reason == "badge_confirmed"
    assert ch.state.badges() == {"badge_fountain"}
    assert ch.badge("badge_fountain").reason == "already_have_it"


def test_a_badge_that_will_not_come_does_not_end_the_trip(tmp_path):
    seen = []
    no = "[go] Result(status='failed', reason='no_badge_message', data={})\n"
    legs = ["badge_bela_vistal_fountain@corellia", "Coronet Starport@corellia"]
    args = ["--name", "b", "--dir", str(tmp_path), "--tries", "2", *legs]
    assert T.main(args, go=fake([no, no, OK], seen)) == 0
    assert [to for to, _ in seen] == ["badge_bela_vistal_fountain"] * 2 + ["Coronet Starport"]
    trip = json.loads((tmp_path / "b.json").read_text())
    assert [(x["done"], x.get("skipped", False)) for x in trip["legs"]] == [(False, True), (True, False)]
    dead = "[go] Result(status='failed', reason='dead', data={})\n"
    assert T.main(["--name", "c", "--dir", str(tmp_path), *legs], go=fake([dead], [])) == 2        # that does


def test_a_try_that_hangs_is_stopped_and_says_where(tmp_path):
    import sys
    import time
    leg = {"to": "Keren Starport", "planet": "naboo", "ticket": False}
    hang = "import time\nprint('[depth] loaded')\ndef load_the_map():\n    time.sleep(60)\nload_the_map()\n"
    t0 = time.time()
    out = T.run_go(leg, tmp_path / "a.log", 50, quiet_s=1.5, cmd=[sys.executable, "-c", hang], every_s=0.2)
    assert time.time() - t0 < 20
    assert "silent for 2 s" in out and "load_the_map" in out and "KeyboardInterrupt" in out
    # one that keeps talking is left alone, one that's done is done
    talk = "import time\nfor i in range(8):\n    print(i, flush=True); time.sleep(0.4)\nprint('bye')\n"
    out = T.run_go(leg, tmp_path / "b.log", 50, quiet_s=1.5, cmd=[sys.executable, "-c", talk], every_s=0.2)
    assert out.rstrip().endswith("bye")


def test_walks_inside_the_city_and_a_failed_one_doesnt_end_the_benchmark(tmp_path):
    """CAPABILITIES P4: 20 legs in Theed. One that fails is written down; the next starts from where he is."""
    leg = T.parse_leg("walk:Theed Shuttle B@naboo")
    cmd = T.go_command(leg)
    assert cmd[2] == "goto" and [float(v) for v in cmd[3:5]] == [-4991.0, 4072.0] and "--walk" in cmd
    assert T.go_command(T.parse_leg("walk:Theed Spaceport@naboo"))[3:5] == ["-4853", "4169"]         # indoor: its door
    assert T.go_command(T.parse_leg("find:bank@naboo"))[2:] == ["find", "bank"]
    with pytest.raises(SystemExit):
        T.go_command(T.parse_leg("walk:Nowhere@naboo"))
    bad, seen = "[go] Result(status='stuck', reason='no_progress', data={})\n", []
    legs = ["walk:Theed Shuttle B@naboo", "find:bank@naboo", "walk:Theed Shuttle C@naboo"]
    assert T.main(["--name", "b", "--dir", str(tmp_path), "--tries", "1", "--go-on", *legs], go=fake([OK, bad, OK], seen)) == 0
    assert [s[0] + "@naboo" for s in seen] == legs
    trip = json.loads((tmp_path / "b.json").read_text())
    assert [x["done"] for x in trip["legs"]] == [True, False, True] and trip["legs"][1]["skipped"]


@pytest.mark.parametrize("pos, args, ok", [((3400.0, -5617.0), {"wild": True}, True), ((3400.0, -5617.0), {}, False),
                                           ((2000.0, -5617.0), {"wild": True}, False)])
def test_out_into_the_wild_only_when_it_is_said(tmp_path, monkeypatch, pos, args, ok):
    """26 Dec, Marc: "Ok, bens hut." Up to 4 km, for a trip that says so."""
    ch = _badger(tmp_path, monkeypatch, pos=pos, city=False)
    r = ch.badge("badge_fountain", walk=True, **args)
    assert r.ok is ok and bool(ch.calls) is ok


def test_bens_hut_is_within_reach_of_bestine():
    from jedai.data import load_world_points
    from jedai.harness.chain import Chain
    t = load_world_points()["tatooine"]
    hut = next(b for b in t["badges"] if b["key"] == "badge_bens_hut")
    port = next(p for p in t["travel"] if p["name"] == "Bestine Starport")
    assert math.dist((hut["x"], hut["z"]), (port["x"], port["z"])) < Chain.WILD_MAX_M
