from jedai.navigation.reading_filter import MotionGate


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_extra_digit_misread_is_dropped():
    c = Clock()
    g = MotionGate(10.0, 16.0, clock=c)
    g.reset(887)
    c.t = 2.0
    assert g.check(9887) is None           # would need 4,500 m/s
    assert g.check(8989) is None
    c.t = 4.0
    assert g.check(870) == 870


def test_position_does_not_freeze_after_a_long_gap():
    """In-game: 2 s ticks on a swoop moved >50 m between reads and the old filter froze for good."""
    c = Clock()
    g = MotionGate(10.0, 16.0, clock=c)
    assert g.check((0.0, 0.0)) == (0.0, 0.0)
    c.t = 4.0
    assert g.check((60.0, 0.0)) == (60.0, 0.0)  # 60 m in 4 s on a 16 m/s swoop is fine
    c.t = 8.0
    assert g.check((120.0, 0.0)) == (120.0, 0.0)


def test_recovers_when_the_old_reading_was_the_wrong_one():
    c = Clock()
    g = MotionGate(10.0, 5.0, clock=c)
    g.reset(5000)                               # bad starting value
    for i, v in enumerate((800, 798, 796)):
        c.t = 0.5 * (i + 1)
        out = g.check(v)
    assert out == 796 and g.last == 796


def test_systematic_misreads_need_to_hold_before_they_are_believed():
    """In-game: 887 read as 8987/8989/8985 several reads in a row, between good reads."""
    c = Clock()
    g = MotionGate(10.0, 10.5, recover_secs=8.0, clock=c)
    g.reset(880)
    for i, v in enumerate((8989, 8985, 8987, 878, 8986, 8984, 8983, 876)):
        c.t = 1.0 * (i + 1)
        out = g.check(v)
        assert (out is None) == (v > 5000), (v, out)


def test_extra_digit_from_the_arrow_is_repaired():
    """In-game: 298 m read as 2988 for 8 s; it got accepted and the watchdog stopped the run."""
    from jedai.perception.text import repair_extra_digit
    assert repair_extra_digit(2988, 299, 15) == 298
    assert repair_extra_digit(8987, 887, 15) == 887
    assert repair_extra_digit(8989, 898, 15) == 898
    assert repair_extra_digit(1105, 980, 15) == 1105     # a real change from 3 to 4 digits stays
    assert repair_extra_digit(305, 299, 15) == 305       # same length: untouched


def test_distance_cant_jump_more_than_the_bot_moved():
    """In-game: 898 m -> 78 m (another waypoint's row) accepted after a minute of misreads."""
    from jedai.navigation.reading_filter import DistanceGate
    c = Clock()
    g = DistanceGate(clock=c)
    assert g.check(898, (0, 0)) == 898
    for _ in range(5):
        g.check(900, (0, 0))
    c.t = 60.0
    assert g.check(78, (2, 0)) is None          # moved 2 m: can't be 820 m closer
    for i in range(40):                          # however long it persists
        c.t += 1
        assert g.check(8986, (2, 0)) is None
    assert g.check(880, (15, 0)) == 880          # moved 15 m, 20 m closer: fine


def test_distance_gate_settles_on_a_bad_starting_value():
    from jedai.navigation.reading_filter import DistanceGate
    c = Clock()
    g = DistanceGate(clock=c)
    g.check(8987, (0, 0))                       # the waypoint list itself was misread
    for i in range(10):
        c.t += 1
        out = g.check(887, (0, 0))
    assert out == 887


def test_gate_seeded_from_the_list_rejects_a_misread_one():
    """17 Nov: the list said 48 m; the first tick read "1" and was taken as arrival 40 m short."""
    from jedai.navigation.reading_filter import DistanceGate
    from jedai.perception.text import repair_extra_digit
    g = DistanceGate(clock=lambda: 0.0)
    g.reset(48)
    assert g.check(1, (-4870.0, 4186.0)) is None                 # moved ~2 m: 48 -> 1 is impossible
    g.last_pos = (-4868.0, 4185.0)
    raw = repair_extra_digit(40, g.last, g.allowed((-4876.0, 4191.0)))
    assert raw == 40 and g.check(raw, (-4876.0, 4191.0)) == 40     # the true 40 after 10 m walked


# --- 25 Dec 00:35: the climb out below Theed ended with "a shuttle has taken him" -----------------
def test_a_lost_minus_sign_is_not_a_journey():
    t = [100.0]
    g = MotionGate(10.0, 5.8, clock=lambda: t[0])
    assert g.check((-4670.0, 4260.0))
    for raw in ((4673.0, 4260.0), (673.0, 4260.0)):          # as it was read that night
        t[0] += 0.2
        assert g.check(raw) is None
    t[0] += 0.2
    assert g.check((-4670.0, 4260.0))
    for _ in range(25):                                     # 5 s of the same picture, the same misreading
        t[0] += 0.2
        assert g.check((4671.0, 4260.0)) is None
    t[0] += 0.2
    assert g.check((-4671.0, 4260.0)) == (-4671.0, 4260.0)


def test_a_real_journey_is_believed_at_once_and_a_wrong_start_in_the_end():
    t = [100.0]
    g = MotionGate(10.0, 5.8, clock=lambda: t[0])
    g.check((-181.0, -4704.0))
    got = []
    for _ in range(3):                                      # the shuttle: both numbers change
        t[0] += 0.2
        got.append(g.check((1371.0, 2747.0)))
    assert got[-1] == (1371.0, 2747.0)
    g.reset((4671.0, 4260.0))                               # the OLD reading was the wrong one
    for _ in range(60):
        t[0] += 0.2
        if g.check((-4671.0, 4260.0)):
            break
    assert g.last == (-4671.0, 4260.0)
