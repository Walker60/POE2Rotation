"""Deciding whether a Condition/SkillConditionGroup/ConditionGroup matches:
template loading/caching, screen capture, rescaling calibrated positions to
the current game window, and the image/pixel/timer comparisons. Stateless
apart from caches; execution state lives in executor.py."""
import math
import threading
import time
from dataclasses import dataclass
from typing import Optional, Tuple, Union

import cv2
import mss
import numpy as np
from PIL import Image, ImageChops, ImageStat

from poe2bot import templates
from poe2bot.focus import game_window_client_rect
from poe2bot.log_setup import get_logger
from poe2bot.models import Condition, ConditionGroup, SkillConditionGroup, Step
from poe2bot.scaling import scale_point, scale_region

log = get_logger()

_MAX_COLOR_DISTANCE = math.sqrt(3 * 255 ** 2)  # largest possible Euclidean distance between two RGB colors

_template_image_cache = {}   # filename -> grayscale PIL.Image.Image, decoded once and reused
_template_array_cache = {}   # filename -> grayscale np.ndarray, decoded once -- area search only
_resized_template_image_cache = {}  # (filename, target_size) -> grayscale PIL.Image.Image, resized once
_resized_template_array_cache = {}  # (filename, target_size) -> grayscale np.ndarray, resized once
_thread_local = threading.local()

_cached_game_window_rect = None
_cached_game_window_rect_at = 0.0
_GAME_WINDOW_SIZE_CACHE_S = 1.0  # avoid a window lookup on every poll


def _load_template_image(filename: str) -> Image.Image:
    """Load a template as grayscale, cached."""
    image = _template_image_cache.get(filename)
    if image is None:
        image = Image.open(templates.template_path(filename)).convert("L")
        image.load()  # read pixels now so the file isn't touched again
        _template_image_cache[filename] = image
    return image


def _load_template_array(filename: str) -> np.ndarray:
    """Cached numpy copy for cv2.matchTemplate (area mode only)."""
    array = _template_array_cache.get(filename)
    if array is None:
        array = np.array(_load_template_image(filename))
        _template_array_cache[filename] = array
    return array


def _load_template_image_resized(filename: str, target_size: tuple) -> Image.Image:
    """The template resized to target_size (for a rescaled region), cached per size."""
    base = _load_template_image(filename)
    if base.size == target_size:
        return base
    key = (filename, target_size)
    resized = _resized_template_image_cache.get(key)
    if resized is None:
        resized = base.resize(target_size, Image.LANCZOS)
        _resized_template_image_cache[key] = resized
    return resized


def _load_template_array_resized(filename: str, target_size: tuple) -> np.ndarray:
    """Numpy version of _load_template_image_resized (area mode only)."""
    base_image = _load_template_image(filename)
    if base_image.size == target_size:
        return _load_template_array(filename)
    key = (filename, target_size)
    array = _resized_template_array_cache.get(key)
    if array is None:
        array = np.array(base_image.resize(target_size, Image.LANCZOS))
        _resized_template_array_cache[key] = array
    return array


def _current_game_window_rect():
    """The game window's client rect, cached for _GAME_WINDOW_SIZE_CACHE_S."""
    global _cached_game_window_rect, _cached_game_window_rect_at
    now = time.perf_counter()
    if now - _cached_game_window_rect_at >= _GAME_WINDOW_SIZE_CACHE_S:
        _cached_game_window_rect = game_window_client_rect()
        _cached_game_window_rect_at = now
    return _cached_game_window_rect


def _invalidate_game_window_size_cache():
    """Force a fresh window lookup. Called when the game regains focus, since
    it may have been moved or resized while unfocused."""
    global _cached_game_window_rect_at
    _cached_game_window_rect_at = 0.0


def _calib_origin(calib_left: Optional[int], calib_top: Optional[int], current_left: int, current_top: int):
    """The calibration-time client origin, falling back to the current one
    for a coordinate that was never recorded (no translation)."""
    return (current_left if calib_left is None else calib_left,
            current_top if calib_top is None else calib_top)


def _rescaled_point(pixel_pos, calib_width: Optional[int], calib_height: Optional[int],
                     calib_left: Optional[int] = None, calib_top: Optional[int] = None):
    """pixel_pos moved to the game window's current client rect, or unchanged
    if there is no calibration size or no window.

    pixel_pos is absolute, but anchoring works relative to the client area, so
    this subtracts the calibration-time origin, rescales, then adds the current
    origin. With no recorded origin the point is rescaled but not translated."""
    if pixel_pos is None or calib_width is None or calib_height is None:
        return pixel_pos
    current = _current_game_window_rect()
    if current is None:
        return pixel_pos
    current_left, current_top, current_width, current_height = current
    old_left, old_top = _calib_origin(calib_left, calib_top, current_left, current_top)
    rel_x = pixel_pos[0] - old_left
    rel_y = pixel_pos[1] - old_top
    new_x, new_y = scale_point(rel_x, rel_y, calib_width, calib_height, current_width, current_height)
    return new_x + current_left, new_y + current_top


def _rescaled_region(region, calib_width: Optional[int], calib_height: Optional[int],
                      calib_left: Optional[int] = None, calib_top: Optional[int] = None):
    """_rescaled_point for a (left, top, width, height) region."""
    if region is None or calib_width is None or calib_height is None:
        return region
    current = _current_game_window_rect()
    if current is None:
        return region
    current_left, current_top, current_width, current_height = current
    left, top, width, height = region
    old_left, old_top = _calib_origin(calib_left, calib_top, current_left, current_top)
    rel_region = (left - old_left, top - old_top, width, height)
    new_left, new_top, new_width, new_height = scale_region(
        rel_region, calib_width, calib_height, current_width, current_height)
    return new_left + current_left, new_top + current_top, new_width, new_height


def _screen_capture():
    """Thread-local mss instance: mss isn't thread-safe, and each RotationRunner
    polls from its own thread."""
    sct = getattr(_thread_local, "sct", None)
    if sct is None:
        sct = mss.mss()
        _thread_local.sct = sct
    return sct


def _close_screen_capture():
    """Close this thread's mss instance. Called when a runner thread ends so
    GDI handles don't accumulate."""
    sct = getattr(_thread_local, "sct", None)
    if sct is not None:
        sct.close()
        _thread_local.sct = None


def capture_region(region) -> Image.Image:
    """Screenshot `region` (left, top, width, height) in absolute desktop pixels.
    mss grabs just that rectangle (multi-monitor aware), unlike Pillow's full-screen
    grab, which matters in a polling loop. Also used by calibration."""
    left, top, width, height = region
    monitor = {"left": left, "top": top, "width": width, "height": height}
    shot = _screen_capture().grab(monitor)
    return Image.frombytes("RGB", shot.size, shot.rgb)


def _check_condition(condition: Condition, label: str, seconds_since_fired: Optional[float] = None,
                     timer_offsets: Optional[dict] = None) -> bool:
    """True if `condition` matches now. A timer matches once timer_seconds have
    passed since the step last fired (`seconds_since_fired`, from the caller),
    plus this condition's jitter offset from `timer_offsets` (id(condition) ->
    seconds, drawn by the runner each time the step fires).

    `negate` is applied last, whatever the match type, so an unconfigured
    negated condition always matches. What a match does depends on
    condition.action and is decided by the caller."""
    if condition.match_type == "timer":
        if condition.timer_seconds is None or condition.timer_seconds <= 0:
            matched = False  # unconfigured = doesn't match
        elif seconds_since_fired is None:
            matched = True  # not fired yet this run
        else:
            offset = timer_offsets.get(id(condition), 0.0) if timer_offsets else 0.0
            matched = seconds_since_fired >= max(0.0, condition.timer_seconds + offset)
    elif condition.match_type == "pixel":
        matched = _pixel_matches(condition.pixel_pos, condition.pixel_color, condition.confidence, label,
                                  condition.calib_width, condition.calib_height,
                                  condition.calib_left, condition.calib_top)
    else:
        matched = _image_matches(condition.template, condition.region, condition.confidence, label,
                                  condition.search_mode, condition.search_region,
                                  condition.calib_width, condition.calib_height,
                                  condition.calib_left, condition.calib_top)
    return (not matched) if condition.negate else matched


def check_condition_now(condition: Condition) -> bool:
    """Live match check for one Condition outside a running rotation (Test Match).
    Don't call for timers: with no last-fire time they always report True."""
    return _check_condition(condition, "test match", seconds_since_fired=None)


def check_group_now(group: SkillConditionGroup) -> bool:
    """check_condition_now for a whole Condition Group (same timer caveat)."""
    return _group_matches(group, "test match", seconds_since_fired=None)


def rescaled_pixel_pos(condition: Condition):
    """The condition's pixel_pos as rescaled for the current window, so Test
    Match samples the same point the check uses."""
    return _rescaled_point(condition.pixel_pos, condition.calib_width, condition.calib_height,
                            condition.calib_left, condition.calib_top)


def calibration_scale_note(condition: Condition) -> Optional[str]:
    """A note for Test Match if the condition is being rescaled or repositioned
    for the current window, else None (no calibration size, no window, or
    unchanged). A move without a resize is reported too."""
    if condition.calib_width is None or condition.calib_height is None:
        return None
    current = _current_game_window_rect()
    if current is None:
        return None
    current_left, current_top, current_width, current_height = current
    calib_left, calib_top = _calib_origin(condition.calib_left, condition.calib_top, current_left, current_top)
    size_changed = (current_width, current_height) != (condition.calib_width, condition.calib_height)
    moved = (current_left, current_top) != (calib_left, calib_top)
    if not size_changed and not moved:
        return None
    if size_changed:
        note = f"Rescaled from {condition.calib_width}x{condition.calib_height} to {current_width}x{current_height}"
        return note + " (window also moved)" if moved else note
    return f"Repositioned: game window moved from ({calib_left}, {calib_top}) to ({current_left}, {current_top})"


def _group_matches(group: SkillConditionGroup, label: str, seconds_since_fired: Optional[float],
                   timer_offsets: Optional[dict] = None) -> bool:
    """True if all ("all") or any ("any") child conditions match, each with its
    own negate. Children's action/timing fields are ignored.

    Empty groups are deliberately not special-cased: an empty "all" always
    matches and an empty "any" never does."""
    results = (_check_condition(c, label, seconds_since_fired, timer_offsets) for c in group.conditions)
    return all(results) if group.match_logic == "all" else any(results)


def _fire_gate_passes(step: Step, seconds_since_fired: Optional[float],
                      timer_offsets: Optional[dict] = None) -> bool:
    """True if every "fire" entry matches and no "block" entry does. Entries are
    Conditions or Condition Groups (a group's own action applies). "hold"
    entries are ignored here. Stops at the first deciding entry."""
    for entry in step.conditions:
        if isinstance(entry, SkillConditionGroup):
            if entry.action not in ("fire", "block"):
                continue  # "hold" (or bad data) has no effect here
            matched = _group_matches(entry, step.key or "step", seconds_since_fired, timer_offsets)
            if entry.action == "block" and matched:
                return False
            if entry.action == "fire" and not matched:
                return False
        elif entry.action == "block":
            if _check_condition(entry, step.key or "step", seconds_since_fired, timer_offsets):
                return False
        elif entry.action == "fire":
            if not _check_condition(entry, step.key or "step", seconds_since_fired, timer_offsets):
                return False
    return True


def _group_gate_passes(group: ConditionGroup) -> bool:
    """Section Gate check: "fire" runs the section's steps only while the
    condition matches, "block" skips them while it matches. Instant, never
    polls; validation forbids "hold" and timer gates."""
    checks = [group.condition] + list(group.extra_conditions)
    results = (_check_condition(c, "condition group") for c in checks)   # lazy: short-circuits
    matched = any(results) if group.match_logic == "any" else all(results)
    return (not matched) if group.condition.action == "block" else matched


def _max_fire_timeout_ms(step: Step) -> int:
    """Longest timeout_ms among the step's "fire" entries (0 = check once).
    How long _wait_for_fire_gate polls before skipping the pass."""
    return max((entry.timeout_ms for entry in step.conditions
                if entry.action == "fire" and entry.timeout_ms > 0), default=0)


def _hold_override(step: Step, seconds_since_fired: Optional[float],
                   timer_offsets: Optional[dict] = None) -> Optional[Union[Condition, SkillConditionGroup]]:
    """The first matching "hold" entry (Condition or group), or None. Its
    hold_ms/delay_ms replace the step's for this fire; for a group, the
    group's own values apply, never a child's."""
    for entry in step.conditions:
        if entry.action != "hold":
            continue
        matched = (_group_matches(entry, step.key or "step", seconds_since_fired, timer_offsets)
                   if isinstance(entry, SkillConditionGroup)
                   else _check_condition(entry, step.key or "step", seconds_since_fired, timer_offsets))
        if matched:
            return entry
    return None


def _condition_override(hold_condition: Optional[Union[Condition, SkillConditionGroup]], attr: str) -> Optional[int]:
    """hold_condition's `attr` ("hold_ms"/"delay_ms"), or None if there is no
    hold entry. None means use the step's own value."""
    return getattr(hold_condition, attr) if hold_condition is not None else None


def _image_matches(template_filename, region, confidence: float, label: str,
                    search_mode: str = "exact", search_region=None,
                    calib_width: Optional[int] = None, calib_height: Optional[int] = None,
                    calib_left: Optional[int] = None, calib_top: Optional[int] = None) -> bool:
    """Exact-region compare, or a sliding-window search of search_region when
    search_mode == "area". Both regions are first rescaled to the current window."""
    if not template_filename:
        return False
    if not (isinstance(region, (tuple, list)) and len(region) == 4):
        log.error(f"match check for '{label}': no valid region is calibrated -- recalibrate this step")
        return False
    region = _rescaled_region(region, calib_width, calib_height, calib_left, calib_top)
    if search_mode == "area":
        if not (isinstance(search_region, tuple) and len(search_region) == 4):
            log.error(f"match check for '{label}': search mode is 'area' but no valid "
                      f"search region is calibrated -- recalibrate this step")
            return False
        search_region = _rescaled_region(search_region, calib_width, calib_height, calib_left, calib_top)
        return _image_matches_area(template_filename, search_region, confidence, label, region[2:])
    return _image_matches_exact(template_filename, region, confidence, label)


def _image_matches_exact(template_filename, region, confidence: float, label: str) -> bool:
    """True if a screenshot of exactly `region` currently matches the cached
    template (see _image_score_exact)."""
    score = _image_score_exact(template_filename, region, label)[0]
    return score is not None and score >= confidence


def _image_score_exact(template_filename, region, label: str):
    """(score, screenshot) comparing `region` to the template, or (None, None)
    on failure (logged). score = 1 - mean pixel difference / 255, on
    Confidence's 0-1 scale (0.9 allows ~10% mean difference).

    Catches everything: an unvalidated rotation file can reach here, and errors
    must not escape the runner thread."""
    try:
        template = _load_template_image_resized(template_filename, (region[2], region[3]))
        screenshot = capture_region(region).convert("L")
        if screenshot.size != template.size:
            log.error(
                f"match check for '{label}': captured region {screenshot.size} doesn't "
                f"match calibrated template {template.size} -- recalibrate this step")
            return None, None
        mean_diff = ImageStat.Stat(ImageChops.difference(screenshot, template)).mean[0]
        return 1 - mean_diff / 255, screenshot
    except Exception as e:
        log.error(f"match check for '{label}' failed ({type(e).__name__}: {e}); treating as not matching")
        return None, None


def _image_matches_area(template_filename, search_region, confidence: float, label: str,
                         template_size: Optional[tuple] = None) -> bool:
    """True if the template is found anywhere within `search_region` (see
    _image_score_area)."""
    score = _image_score_area(template_filename, search_region, label, template_size)[0]
    return score is not None and score >= confidence


def _image_score_area(template_filename, search_region, label: str, template_size: Optional[tuple] = None):
    """(score, best_offset, screenshot) from searching `search_region` for the
    template, or (None, None, None) on failure (logged). best_offset is relative
    to the area's top-left; template_size, if given, resizes the template first.

    TM_CCOEFF_NORMED tolerates small brightness shifts and tops out at 1, so it
    maps onto Confidence directly, but a value tuned for exact mode won't
    transfer exactly."""
    try:
        template_array = (_load_template_array_resized(template_filename, tuple(template_size))
                           if template_size else _load_template_array(template_filename))
        screenshot = capture_region(search_region).convert("L")
        template_h, template_w = template_array.shape
        if screenshot.width < template_w or screenshot.height < template_h:
            log.error(
                f"match check for '{label}': search area {screenshot.size} is smaller than "
                f"calibrated template {(template_w, template_h)} -- recalibrate this step")
            return None, None, None
        result = cv2.matchTemplate(np.array(screenshot), template_array, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        return float(max_val), max_loc, screenshot
    except Exception as e:
        log.error(f"area match check for '{label}' failed ({type(e).__name__}: {e}); treating as not matching")
        return None, None, None


def _pixel_matches(pixel_pos, pixel_color, confidence: float, label: str,
                    calib_width: Optional[int] = None, calib_height: Optional[int] = None,
                    calib_left: Optional[int] = None, calib_top: Optional[int] = None) -> bool:
    """True if the color at `pixel_pos` is within tolerance of `pixel_color`
    (see _pixel_score)."""
    score = _pixel_score(pixel_pos, pixel_color, label, calib_width, calib_height, calib_left, calib_top)[0]
    return score is not None and score >= confidence


def _pixel_score(pixel_pos, pixel_color, label: str,
                 calib_width: Optional[int] = None, calib_height: Optional[int] = None,
                 calib_left: Optional[int] = None, calib_top: Optional[int] = None):
    """(score, live_color) for the rescaled pixel vs `pixel_color`, or (None, None)
    if unconfigured or on failure (logged). score = 1 - RGB distance / max
    distance, on Confidence's 0-1 scale."""
    if not pixel_pos or not pixel_color:
        return None, None
    try:
        x, y = _rescaled_point(pixel_pos, calib_width, calib_height, calib_left, calib_top)
        monitor = {"left": x, "top": y, "width": 1, "height": 1}
        current = tuple(_screen_capture().grab(monitor).rgb)
        distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(current, pixel_color)))
        return 1 - distance / _MAX_COLOR_DISTANCE, current
    except Exception as e:
        log.error(f"pixel match check for '{label}' failed ({type(e).__name__}: {e}); treating as not matching")
        return None, None


@dataclass
class MatchReport:
    """What Test Match shows for one image/pixel condition. `score` is 0-1 (None
    = not measured, see `problem`); `matched` includes Negate. `screenshot` is
    the compared grayscale capture, `found_box` the best (x, y, w, h) in area
    mode, `live_color` the pixel read."""
    matched: bool
    score: Optional[float]
    threshold: float
    raw_matched: bool = False
    screenshot: Optional[Image.Image] = None
    found_box: Optional[Tuple[int, int, int, int]] = None
    live_color: Optional[tuple] = None
    problem: Optional[str] = None


def measure_condition_now(condition: Condition) -> MatchReport:
    """Measure an image/pixel condition now for Test Match, with score and
    capture. Not for timers."""
    label = "test match"
    score = screenshot = found_box = live_color = None
    problem = None
    if condition.match_type == "pixel":
        score, live_color = _pixel_score(condition.pixel_pos, condition.pixel_color, label,
                                         condition.calib_width, condition.calib_height,
                                         condition.calib_left, condition.calib_top)
    elif not condition.template or not (isinstance(condition.region, (tuple, list)) and len(condition.region) == 4):
        problem = "This condition hasn't been captured yet."
    else:
        region = _rescaled_region(condition.region, condition.calib_width, condition.calib_height,
                                  condition.calib_left, condition.calib_top)
        if condition.search_mode == "area":
            if not (isinstance(condition.search_region, tuple) and len(condition.search_region) == 4):
                problem = "Search area mode is on, but no search area is set."
            else:
                search_region = _rescaled_region(condition.search_region, condition.calib_width,
                                                 condition.calib_height, condition.calib_left, condition.calib_top)
                score, offset, screenshot = _image_score_area(condition.template, search_region, label, region[2:])
                if offset is not None:
                    found_box = (offset[0], offset[1], region[2], region[3])
        else:
            score, screenshot = _image_score_exact(condition.template, region, label)
    if score is None and problem is None:
        problem = "Couldn't measure this condition -- see the log for details."
    raw = score is not None and score >= condition.confidence
    return MatchReport(matched=(not raw) if condition.negate else raw, score=score,
                       threshold=condition.confidence, raw_matched=raw, screenshot=screenshot,
                       found_box=found_box, live_color=live_color, problem=problem)
