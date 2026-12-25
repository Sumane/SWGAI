"""25 Dec proposal (docs/proposals/tar_blip.md): the gate and the target-frame reader, no game needed.

The radar picture is synthesised the way test_danger does it (a red ring on a black screen): ringed()
correlates ring kernels over the red mask, so a drawn annulus is a dot with a red ring.
"""
import cv2
import numpy as np

from jedai.perception import blips, target


def radar_frame(offsets):
    """A black 2560x1440 frame with a red ring at each (right, up) offset from the radar centre."""
    frame = np.zeros((blips.SIZE[0], blips.SIZE[1], 3), np.uint8)
    cx, cy = blips.CENTRE
    for dx, up in offsets:
        cv2.circle(frame, (int(cx + dx), int(cy - up)), 6, (0, 0, 255), 3)
    return frame


def test_ringed_dot_within_60m_is_found():
    seen = blips.around(radar_frame([(6, 4)]), 0.0)      # 7.2 px out: 54 m at a 512 m range
    assert seen, "the drawn ring was not found"
    assert seen[0][1] <= 60, f"54 m should be within 60, got {seen[0][1]}"


def test_due_gate():
    seen = [(90.0, 54.0)]
    assert target.due(seen, 60.0, 0.5, 31.0, 30.0)                    # near, still, cooldown passed
    assert not target.due(seen, 60.0, 5.0, 31.0, 30.0)                # he is moving
    assert not target.due(seen, 60.0, 0.5, 10.0, 30.0)                # cooldown not passed
    assert not target.due([(90.0, 120.0)], 60.0, 0.5, 31.0, 30.0)     # too far
    assert not target.due([], 60.0, 0.5, 31.0, 30.0)                  # nobody ringed


class FakeOcr:
    """Stands in for the game's OCR: returns canned (box, (text, conf)) lines in crop pixels."""

    def __init__(self, lines):
        self.lines = lines

    def readtext(self, img, detail=1, paragraph=False):
        out = []
        for x1, y1, x2, y2, text in self.lines:
            out.append(([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], text, 0.9))
        return out


def test_read_target_finds_name_and_distance():
    frame = np.zeros((blips.SIZE[0], blips.SIZE[1], 3), np.uint8)
    ocr = FakeOcr([(10, 10, 300, 40, "avare di'keu"), (10, 50, 120, 70, "18 m")])
    read = target.read_target(frame, ocr)
    assert read["name"] and "avare" in read["name"]
    assert read["distance_m"] == 18.0
    assert read["color"] is None                      # black crop: no red, no white


def test_read_target_without_ocr_is_empty_not_an_error():
    read = target.read_target(np.zeros(blips.SIZE, np.uint8), None)
    assert read == {"name": None, "distance_m": None, "color": None}