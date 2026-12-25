"""The route as planned against the one he walked (navigation/planned.py)."""
import json
import math

from jedai.navigation import planned
from jedai.navigation.dstar_lite import DStarLite
from jedai.navigation.grid_db import NavDatabase
from jedai.navigation.move_evidence import MoveEvidence
from jedai.navigation.recorder import write_report
from jedai.navigation.step_price import StepPrice


def _run(detour=True):
    plan = {"t": 1.0, "kind": "plan", "path": [[0.5, 0.5], [0.5, 40.5]], "metres": 40, "known": 0.25, "fails": 0.8, "secs": 38, "left": 0}
    way = [(0.5, z + 0.5) for z in range(10)]
    if detour:
        way += [(x + 0.5, 9.5) for x in range(1, 15)] + [(14.5, z + 0.5) for z in range(10, 41)] + [(14.5 - x, 40.5) for x in range(1, 15)]
    else:
        way += [(0.5, z + 0.5) for z in range(10, 41)]
    ticks, t = [], 1.0
    for p in way:
        ticks.append({"t": t, "pos": list(p)})
        t += 6.0 if p == (0.5, 9.5) else 0.7
    ev = [plan, {"t": 8.0, "kind": "move_fail", "frm": [0, 9], "to": [0, 10]}, {"t": 12.0, "kind": "move_fail", "frm": [0, 9], "to": [1, 10]},
          {"t": t, "kind": "end", "result": "arrived"}]
    return ticks, ev


def test_the_two_side_by_side():
    c = planned.compare(*_run())
    assert c["planned_m"] == 40 and 65 <= c["walked_m"] <= 70 and c["fails"] == 2 and c["off_m"] == 14 and c["result"] == "arrived"
    assert "planned 40 m in 38 s, walked" in planned.say(c)
    straight = planned.compare(*_run(detour=False))
    assert straight["walked_m"] == 40 and straight["off_m"] == 0


def test_a_walk_without_a_plan_is_no_trouble():
    ticks, ev = _run()
    assert planned.compare(ticks, ev[1:]) is None and planned.draw(ticks, ev[1:]) is None
    assert planned.compare([], ev) is None


def test_it_is_in_the_run_folder(tmp_path):
    ticks, ev = _run()
    (tmp_path / "ticks.jsonl").write_text("\n".join(map(json.dumps, ticks)))
    (tmp_path / "events.jsonl").write_text("\n".join(map(json.dumps, ev)))
    write_report(tmp_path)
    assert (tmp_path / "plan.png").stat().st_size > 5000 and "plan.png" in (tmp_path / "report.html").read_text()


def test_what_the_planner_says_about_its_route(tmp_path):
    ev = MoveEvidence(NavDatabase(str(tmp_path / "n.db"), resolution=1), "naboo", 1.0)
    p = DStarLite(ev.db, "naboo", resolution=1, cost_clear=1.0, cost_unexplored=3.0)
    p.evidence, p.steps = ev, StepPrice()
    for z in range(10):
        ev.add_pass((0, z), (0, z + 1))
    p.set_goal(0.5, 20.5)
    p.set_start(0.5, 0.5)
    p.initialise()
    d = planned.describe(p, target=(0.5, 50.5))
    assert 18 <= d["metres"] <= 21 and 0.4 < d["known"] < 0.65 and 27 <= d["left"] <= 31 and 0 < d["fails"] < 2
    assert d["secs"] > 0.6 * d["metres"] and len(d["path"]) < 6 and math.dist(d["path"][0], (0.5, 0.5)) < 1
