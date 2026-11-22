import json

from jedai.config import REPO_ROOT, Settings, load_settings


def test_defaults_match_original_navigator_constants():
    s = load_settings(local_file="does-not-exist.yaml")
    n = s.nav
    # Values copied from navigation_v0_12.py (header v0.20)
    assert (n["stop_dist"], n["verify_readings"], n["final_creep_dist"]) == (50, 5, 20)
    assert (n["ocr_stale_limit"], n["clear_hz"]) == (15.0, 2.0)
    assert (n["recal_attempt_secs"], n["explore_leg_m"], n["stop_debounce"]) == (3.0, 20.0, 3)
    assert s.planet == "naboo" and s.monitor_index == 2 and s.kill_key == "f8"
    assert s.keys["AUTORUN"] == "numlock" and s.keys["FORWARD"] == "up"
    assert s.planner["cost_unexplored"] == 3.0


def test_local_override_merges(tmp_path):
    local = tmp_path / "local.yaml"
    local.write_text("game:\n  planet: tatooine\npaths:\n  data_dir: /tmp/jedai_data\n")
    s = load_settings(local_file=local)
    assert s.planet == "tatooine"
    assert str(s.path("data_dir")) == "/tmp/jedai_data"
    assert s.monitor_index == 2          # untouched values survive


def test_save_planet_writes_and_preserves_other_overrides(tmp_path):
    from jedai.config import save_planet
    local = tmp_path / "settings.local.yaml"
    local.write_text("game:\n  planet: naboo\n  character: jedai\npaths:\n  data_dir: /tmp/jedai_data\n")
    out = save_planet("corellia", local_file=local)
    assert out == local
    s = load_settings(local_file=local)
    assert s.planet == "corellia"                     # the override is what a later run reads
    assert s.raw["game"]["character"] == "jedai"      # other overrides survive
    assert s.path("data_dir").name == "jedai_data"
    save_planet("talus", local_file=local)            # and it is idempotent per field
    assert load_settings(local_file=local).planet == "talus"
    assert load_settings(local_file=local).raw["game"]["character"] == "jedai"


def test_resolve_planet_detects_a_hand_moved_character():
    """21 Nov: the character was moved to Corellia by hand; settings still said naboo and the
    chain drove 7.7 km to Keren's doorway on the wrong planet's coordinates."""
    from jedai.data import load_world_points, resolve_planet
    wp = load_world_points()
    # 79 m from Coronet Starport (corellia), 2680 m from the nearest naboo point,
    # 570 m from a tatooine point (outside the 500 m signal)
    assert resolve_planet((-92, -4786), "naboo", wp) == "corellia"
    # standing at a naboo point: no correction
    theed = next(p for p in wp["naboo"]["travel"])
    assert resolve_planet((theed["x"], theed["z"]), "naboo", wp) is None
    # middle of nowhere: never guess
    assert resolve_planet((99999, 99999), "naboo", wp) is None
    assert resolve_planet(None, "naboo", wp) is None


def test_planet_for_city_matches_the_chat_city():
    """22 Nov: a crash mid-flight leaves settings.planet stale; the login chat re-sends
    'You have entered <city>' and the city's planet is where we woke up."""
    from jedai.data import load_world_points, planet_for_city
    wp = load_world_points()
    assert planet_for_city("Coronet", wp) == "corellia"
    assert planet_for_city("Bela Vistal", wp) == "corellia"
    assert planet_for_city("Theed", wp) == "naboo"
    assert planet_for_city("  Coronet. ", wp) == "corellia"
    # unknown city: never guess
    assert planet_for_city("Atlantis", wp) is None
    assert planet_for_city("", wp) is None
    assert planet_for_city(None, wp) is None


def test_nearest_known_point_tells_when_the_position_is_inconclusive():
    """'No known point within 1.5 km' is what lets the chat line decide the planet."""
    from jedai.data import load_world_points, nearest_known_point
    wp = load_world_points()
    # right at Coronet Starport (corellia)
    assert nearest_known_point((-66.76, -4711.33), wp) == 0.0
    assert nearest_known_point((-92, -4786), wp) < 100.0
    # middle of nowhere: beyond the 1.5 km threshold
    assert nearest_known_point((99999, 99999), wp) > 1500.0
    assert nearest_known_point(None, wp) == float("inf")


def test_save_planet_creates_the_file(tmp_path):
    from jedai.config import save_planet
    local = tmp_path / "nested" / "local.yaml"
    save_planet("lok", local_file=local)
    assert load_settings(local_file=local).planet == "lok"


def test_model_path_resolution(tmp_path):
    s = load_settings(local_file="none.yaml")
    assert s.model_path("minimap") == REPO_ROOT / "models/mini_map_v01.00/weights/best.pt"
    assert s.model_path("wp_distance").parts[-3] == "wp_distance"
    assert s.model_path(str(tmp_path / "x.pt")) == tmp_path / "x.pt"


def test_vehicles_file_is_valid_and_has_navigator_keys():
    s = load_settings(local_file="none.yaml")
    data = json.loads(s.path("vehicles").read_text())   # original file had a trailing comment
    assert {"walking", "running", "speederbike", "swoop"} <= set(data)
    assert s.load_vehicles()["swoop"]["max"] == 16.0


def test_invalid_vehicles_json_warns_and_falls_back(tmp_path, capsys):
    bad = tmp_path / "v.json"
    bad.write_text('{"swoop": {"max": 99}}\n# trailing comment')
    s = load_settings(local_file="none.yaml")
    s.raw["paths"]["vehicles"] = str(bad)
    v = s.load_vehicles()
    assert v["swoop"]["max"] == 16.0
    assert "not valid JSON" in capsys.readouterr().out
