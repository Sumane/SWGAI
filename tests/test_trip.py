"""scripts/trip.py: several flights, resumable, never buys the same ticket twice (24 Dec)."""
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("trip_script", Path(__file__).parents[1] / "scripts" / "trip.py")
T = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(T)
OK = "[go] Result(status='ok', reason='', data={'arrived': (1, 2)})\n"
NOT_BOARDED = "[go] Result(status='failed', reason='board_timeout', data={'ticket_bought': True})\n"
LEGS = ["Keren Starport@naboo", "Narmle Starport@rori"]


def fake(answers, seen):
    def go(leg, log, timeout_s):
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
