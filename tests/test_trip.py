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


def test_bad_leg_and_changed_legs_are_refused(tmp_path):
    with pytest.raises(SystemExit):
        T.main(["--name", "t", "--dir", str(tmp_path), "Keren"], go=None)
    T.main(["--name", "t", "--dir", str(tmp_path), "--status", *LEGS])
    with pytest.raises(SystemExit):
        T.main(["--name", "t", "--dir", str(tmp_path), LEGS[1]], go=None)
