"""22 Nov (note s13): the chat window is append-only - only the newest lines
can be new. v10's 109 false "dead" alarms came from an old
"...slain by a violent krahb requesting clone activation" line that the night
OCR re-fragmented differently on every pass, in the MIDDLE of the window."""

from jedai.perception.chat import classify, fresh_window, new_lines


def test_a_static_window_never_yields_new_lines():
    """The v10 layout: old death line re-fragmented every pass in the middle of the
    window; the newest lines are harmless waypoint echoes that fuzzy-match.
    The per-line diff saw the fragments as a fresh death; fresh_window sees none."""
    before = ["trori", "you are too far from the shuttle to unpack vehicles",
              "you were slain by a violent krahb", "requesting clone activation",
              "95-4710route", "upoint 95-4710route goto sumane larif says."]
    # the same old death line, re-fragmented differently by this pass's OCR
    after = ["trori", "you are too tartroro shuttle an", "you have beem incapacitated",
             "sain", "wene uinlent erakbu requesting cione jetatm", "95-4710route",
             "upoint 95-4710route doto sumane larif says."]
    assert classify(new_lines(before, after)) == "dead"     # what the old diff did
    assert fresh_window(before, after) == []                # the fix


def test_a_new_death_at_the_bottom_counts():
    before = ["trori", "95-4710route", "upoint 95-4710route goto sumane larif says."]
    after = before + ["you have been incapacitated by a violent krahb",
                      "you were slain by a violent krahb requesting clone activation"]
    fresh = fresh_window(before, after)
    assert len(fresh) == 2
    assert classify(fresh) == "dead"


def test_the_walk_stops_at_the_first_seen_line():
    # newest line seen -> nothing new, even if the line below it wobbled
    before = ["stang", "tano", "upoint 95-4710route goto sumane larif says."]
    after = ["stang", "tano", "upoint 95-4710route doto sumane larif says."]
    assert fresh_window(before, after) == []


def test_bottom_width_is_configurable():
    assert fresh_window([], ["a", "b", "c", "d"], bottom=2) == ["c", "d"]
    assert fresh_window([], ["a", "b", "c", "d"], bottom=0) == []
