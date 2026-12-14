"""Rescales calibrated points/regions from the capture-time screen size to the
current one, so a rotation works at another resolution or aspect ratio.

Each axis is anchored to the start, center, or end of the screen (whichever
third the point fell in at calibration) and keeps its scaled margin from that
anchor, like UI anchoring in game engines. With an unchanged aspect ratio this
reduces to a plain proportional scale; anchors only matter when it changes.
Edge/corner-anchored ARPG HUDs fit this well, but a HUD that reflows still needs
recalibrating -- use Test Match to verify.
"""
from typing import Tuple

_START, _CENTER, _END = "start", "center", "end"


def _anchor_for(value: int, calib_size: int) -> str:
    """Anchor for `value`: which third of the calibration-time axis it falls in."""
    if calib_size <= 0:
        return _CENTER
    third = calib_size / 3
    if value < third:
        return _START
    if value > 2 * third:
        return _END
    return _CENTER


def _scale_axis(value: float, calib_size: int, current_size: int, anchor: str) -> float:
    """Move a one-axis coordinate to the new size, keeping its margin from the
    anchor edge (or the midpoint, for "center") scaled by this axis's ratio."""
    scale = current_size / calib_size if calib_size > 0 else 1.0
    if anchor == _START:
        return value * scale
    if anchor == _END:
        margin = calib_size - value
        return current_size - margin * scale
    margin = value - calib_size / 2
    return current_size / 2 + margin * scale


def scale_point(x: int, y: int, calib_w: int, calib_h: int,
                current_w: int, current_h: int) -> Tuple[int, int]:
    """Rescale a calibrated point to the current screen size.
    Returns (x, y) unchanged if the size is the same."""
    if calib_w == current_w and calib_h == current_h:
        return x, y
    new_x = _scale_axis(x, calib_w, current_w, _anchor_for(x, calib_w))
    new_y = _scale_axis(y, calib_h, current_h, _anchor_for(y, calib_h))
    return round(new_x), round(new_y)


def scale_region(region: Tuple[int, int, int, int], calib_w: int, calib_h: int,
                  current_w: int, current_h: int) -> Tuple[int, int, int, int]:
    """Rescale a (left, top, width, height) region. Its center is anchored like
    scale_point; width/height scale by their axis's ratio regardless of anchor.
    A no-op if the size is unchanged."""
    if calib_w == current_w and calib_h == current_h:
        return region
    left, top, width, height = region
    cx, cy = left + width / 2, top + height / 2
    scale_x = current_w / calib_w if calib_w > 0 else 1.0
    scale_y = current_h / calib_h if calib_h > 0 else 1.0
    new_width, new_height = width * scale_x, height * scale_y
    new_cx = _scale_axis(cx, calib_w, current_w, _anchor_for(cx, calib_w))
    new_cy = _scale_axis(cy, calib_h, current_h, _anchor_for(cy, calib_h))
    new_left = round(new_cx - new_width / 2)
    new_top = round(new_cy - new_height / 2)
    return new_left, new_top, round(new_width), round(new_height)
