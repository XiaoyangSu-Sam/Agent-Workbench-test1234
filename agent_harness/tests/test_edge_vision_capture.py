"""Offline pixel and geometry checks. No live browser or model needed."""
import base64
import struct
import zlib

import pytest

from agent_harness import edge_vision_capture as capture
from agent_harness.edge_vision_capture import CaptureBlocked, Frame, capture_article


DOC = (50, 150, 450, 350)
ARTICLE = (100, 180, 400, 320)


def sample(rect, shade=80):
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    return (bytes([12, 70, shade, 255]) * (width - 1) + bytes([42, 32, 20, 255])) * height


def test_verified_region_contains_rgb_pixels_only():
    frame = Frame(DOC, ARTICLE, ())
    calls = []
    result = capture_article(lambda: frame, pytest.fail, lambda rect: calls.append(rect) or sample(rect))
    assert calls == [(102, 182, 398, 318)]
    assert not result["vision_gaps"]
    tile, = result["vision_tiles"]
    png = base64.b64decode(tile, validate=True)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">IIBBBBB", png[16:29]) == (296, 136, 8, 2, 0, 0, 0)
    assert zlib.decompress(png[41:-16]) == (b"\0" + bytes([80, 70, 12]) * 295 + bytes([20, 32, 42])) * 136


def test_scroll_overlaps_and_avoids_fixed_navigation():
    positions = [0]
    calls = []
    nav = (50, 150, 450, 177)

    def snapshot():
        offset = int(positions[-1] * 4)
        return Frame(DOC, (100, 185 - offset, 400, 705 - offset), (nav,), DOC,
                     positions[-1], 100 / 3, bars=(nav,))

    def render(rect):
        assert rect[1] > nav[3] and rect[3] < DOC[3]
        calls.append((rect[1] + positions[-1] * 4, rect[3] + positions[-1] * 4))
        return sample(rect, len(calls))

    result = capture_article(snapshot, positions.append, render)
    assert len(result["vision_tiles"]) == 4
    assert not result["vision_gaps"]
    assert all(current[0] < previous[1] for previous, current in zip(calls, calls[1:]))
    assert calls[0][0] == 187 and calls[-1][1] == pytest.approx(703, abs=1)


def test_long_inner_scroll_starts_at_top_and_reports_six_view_limit():
    positions = [42]
    snapshot = lambda: Frame(DOC, ARTICLE, (), ARTICLE, positions[-1], 5, True)
    result = capture_article(snapshot, positions.append, lambda r: sample(r, len(positions)))
    assert positions[1] == 0
    assert len(result["vision_tiles"]) == 6
    assert "six-view" in str(result["vision_gaps"])


def test_sensitive_controls_are_never_rendered_and_only_an_isolated_image_can_remain():
    sensitive = (160, 195, 380, 205)
    image = (130, 240, 360, 310)
    frame = Frame(DOC, ARTICLE, (sensitive,))
    result = capture_article(lambda: frame, pytest.fail, pytest.fail)
    assert result["vision_tiles"] == [] and result["vision_gaps"]
    frame = Frame(DOC, ARTICLE, (sensitive,), images=((110, 185, 390, 220), image))
    crops = []
    result = capture_article(lambda: frame, pytest.fail, lambda area: crops.append(area) or sample(area))
    assert crops == [image] and len(result["vision_tiles"]) == 1 and result["vision_gaps"]


def test_changed_bounds_or_lost_identity_invalidates_the_series():
    original = Frame(DOC, ARTICLE, ())
    changed = Frame(DOC, (100, 178, 400, 318), ())
    stream = iter([original, changed])
    with pytest.raises(CaptureBlocked, match="layout changed"):
        capture_article(lambda: next(stream), pytest.fail, sample)

    def lost():
        raise CaptureBlocked("Window changed")

    stream = iter([lambda: original, lost])
    with pytest.raises(CaptureBlocked, match="Window changed"):
        capture_article(lambda: next(stream)(), pytest.fail, sample)


def test_incomplete_or_blank_pixels_are_never_delivered():
    frame = Frame(DOC, ARTICLE, ())
    with pytest.raises(CaptureBlocked):
        capture_article(lambda: frame, pytest.fail, lambda _: b"")
    result = capture_article(lambda: frame, pytest.fail, lambda _: bytes(296 * 136 * 4))
    assert not result["vision_tiles"] and "blank" in str(result["vision_gaps"])


def test_no_scroll_progress_or_duplicate_views_stop_with_a_gap():
    position = [0]
    snapshot = lambda: Frame(DOC, ARTICLE, (), ARTICLE, position[-1], 10, True)
    stalled = capture_article(snapshot, lambda _: None, sample)
    assert len(stalled["vision_tiles"]) == 1 and "scroll forward" in str(stalled["vision_gaps"])
    repeated = capture_article(snapshot, position.append, sample)
    assert len(repeated["vision_tiles"]) == 1 and "repeated" in str(repeated["vision_gaps"])


def test_time_and_png_byte_limits_are_enforced(monkeypatch):
    position = [0]
    snapshot = lambda: Frame(DOC, ARTICLE, (), ARTICLE, position[-1], 10, True)
    render = lambda rect: sample(rect, len(position))
    monkeypatch.setattr(capture, "MAX_TOTAL_BYTES", 1)
    result = capture_article(snapshot, position.append, render)
    assert result["vision_tiles"] == [] and "combined" in str(result["vision_gaps"])
    monkeypatch.setattr(capture, "MAX_TILE_BYTES", 1)
    result = capture_article(snapshot, position.append, render)
    assert result["vision_tiles"] == [] and "per-image" in str(result["vision_gaps"])
    clock = iter((1, 32))
    monkeypatch.setattr(capture.time, "monotonic", lambda: next(clock))
    result = capture_article(snapshot, position.append, pytest.fail)
    assert result["vision_tiles"] == [] and "time limit" in str(result["vision_gaps"])
