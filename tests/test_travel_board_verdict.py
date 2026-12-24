"""
29 Nov (anomaly 20261129_201518_travel_board_no_ticket): /boardShuttle answered "the next
shuttle will be ready in 3 minutes 5 seconds", but the old check squashed an older chat line
("trono" + "ticket") to "tronoticket", found "noticket" in it and stopped hard with "no ticket".
board_verdict keeps word boundaries and lets the newest chat line decide.
"""
from jedai.harness.skills.travel import board_verdict

# the bottom of the real chat window from that screenshot (OCR boxes as logged)
REAL = [["trono", [646, 1294, 668, 1302]], ["termntna", [690, 1296, 728, 1302]], ["purcmase", [748, 1296, 792, 1304]], ["ticket", [804, 1294, 836, 1302]], ["troo", [646, 1306, 668, 1314]], ["termatna", [690, 1308, 728, 1314]], ["purcmase", [748, 1308, 792, 1316]], ["ticket", [804, 1306, 836, 1314]], ["yout", [570, 1318, 592, 1326]], ["statms", [596, 1320, 628, 1326]], ["matically", [687, 1317, 733, 1329]], ["marker", [736, 1320, 772, 1328]], ["away from", [791, 1317, 841, 1329]], ["board", [862, 1318, 892, 1326]], ["aremot", [592, 1332, 630, 1338]], ["aa", [634, 1332, 656, 1338]], ["tone", [660, 1330, 682, 1338]], ["keydoard", [706, 1332, 752, 1340]], ["yout", [570, 1342, 592, 1350]], ["status", [596, 1344, 628, 1350]], ["longet", [658, 1344, 688, 1352]], ["wemmn", [698, 1344, 724, 1350]], ["ricau", [730, 1342, 760, 1350]], ["marked", [764, 1342, 800, 1350]], ["from keyboard", [845, 1341, 917, 1353]], ["longet", [626, 1356, 656, 1364]], ["troi", [688, 1354, 710, 1362]], ["keyboard", [731, 1353, 779, 1365]], ["successfully", [591, 1365, 655, 1377]], ["meme", [708, 1368, 742, 1374]], ["credits", [780, 1366, 814, 1374]], ["galactir", [850, 1366, 890, 1374]], ["traue", [894, 1366, 922, 1374]], ["commission,", [928, 1364, 995, 1377]], ["next shuttle will be ready", [591, 1377, 717, 1389]], ["boan", [732, 1378, 760, 1386]], ["nunutes", [786, 1380, 826, 1386]], ["seconds", [860, 1378, 902, 1386]], ["542", [71, 1385, 95, 1399]], ["kevl", [841, 1315, 865, 1331]]]


def _b(t, y, x=600):
    return (t, [x, y, x + 200, y + 10])


def test_the_real_screen_is_next_shuttle_not_no_ticket():
    assert board_verdict([(t, b) for t, b in REAL]) == "shuttle_not_ready"


def test_no_ticket_needs_its_own_words():
    assert board_verdict([_b("trono", 100), _b("ticket", 100, 820)]) is None
    assert board_verdict([_b("You have no ticket to board this shuttle.", 100)]) == "no_ticket"
    assert board_verdict([_b("You do not have a ticket", 100)]) == "no_ticket"
    assert board_verdict([_b("noticket", 100)]) == "no_ticket"          # a dropped space still counts


def test_newest_line_wins():
    old_far = _b("You are too far from the shuttle to board.", 100)
    new_wait = _b("The next shuttle will be ready in 2 minutes", 140)
    assert board_verdict([old_far, new_wait]) == "shuttle_not_ready"
    assert board_verdict([_b("The next shuttle will be ready in 2 minutes", 100),
                          _b("You are too far from the shuttle to board.", 140)]) == "far_from_the_shuttle"


def test_ocr_split_phrase_still_found():
    boxes = [_b("farfrom the", 200, 600), _b("shuttle_", 201, 700), _b("board", 202, 800)]
    assert board_verdict(boxes) == "far_from_the_shuttle"


# -- the SELECT DESTINATION dialog (several tickets held) ------------------------------------

from jedai.harness.skills.travel import ticket_row  # noqa: E402

TITLE = [500, 300, 700, 315]


def test_ticket_row_survives_a_dropped_letter():
    """29 Nov 21:25: two 'Tyrena Shuttle A' rows, OCR read 'tyrena shuttle' (lost ' a')."""
    boxes = [("SELECT DESTINATION", TITLE), ("tyrena shuttle", [510, 340, 650, 352]),
             ("tyrena shuttle", [510, 360, 650, 372])]
    assert ticket_row(boxes, TITLE, "Tyrena Shuttle A") == [510, 340, 650, 352]


def test_ticket_row_prefers_the_exact_ticket_and_never_another_city():
    boxes = [("SELECT DESTINATION", TITLE), ("Tyrena Shuttle B", [510, 340, 650, 352]),
             ("Tyrena Shuttle A", [510, 360, 650, 372]), ("Kor Vella Shuttleport", [510, 380, 650, 392])]
    assert ticket_row(boxes, TITLE, "Tyrena Shuttle A") == [510, 360, 650, 372]
    assert ticket_row([("SELECT DESTINATION", TITLE), ("Kor Vella Shuttleport", [510, 380, 650, 392])],
                      TITLE, "Tyrena Shuttle A") is None
    # rows above the title (chat, other windows) don't count
    assert ticket_row([("Tyrena Shuttle A", [510, 100, 650, 112]), ("SELECT DESTINATION", TITLE)],
                      TITLE, "Tyrena Shuttle A") is None

def test_ticket_row_as_the_ocr_really_read_it():
    """24 Dec 21:31, Coronet: an old ticket to Keren beside ours, and "Mos" not read. He looked for "mos"
    and stood by the open window for 7 minutes."""
    boxes = [(t, b) for t, b in [["select destinati_", [73, 213, 201, 227]], ["select destination", [87, 247, 181, 261]], ["keren", [88, 356, 116, 364]], ["starort", [120, 356, 164, 364]], ["eisley starport", [109, 374, 187, 389]], ["business", [6, 552, 50, 560]], ["access fees", [66, 552, 126, 560]], ["r2-qg (a helper r2 unit)", [1189, 895, 1345, 911]], ["boarding", [714, 1195, 759, 1209]], ["credits", [780, 1366, 814, 1374]], ["the galactic trave", [829, 1365, 923, 1377]], ["boarding", [760, 1375, 807, 1389]]]]
    title = next(b for t, b in boxes if t.startswith("select destination"))
    ours = next(b for t, b in boxes if t == "eisley starport")
    assert ticket_row(boxes, title, "Mos Eisley Starport") == ours
    assert ticket_row(boxes, title, "Keren Starport") == next(b for t, b in boxes if t == "keren")
    assert ticket_row(boxes, title, "Mos Espa Starport") is None and ticket_row(boxes, title, "Coronet Starport") is None
    chat = [*boxes, ("you have entered coronet", [570, 1240, 800, 1252])]
    assert ticket_row(chat, title, "Coronet Starport") is None
