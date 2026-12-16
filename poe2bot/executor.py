import random
import threading
import time
from typing import List, Optional, Tuple, Union

import keyboard
import mouse

from poe2bot import config, controller, hotkeys
from poe2bot.focus import is_game_focused
from poe2bot.log_setup import get_logger
from poe2bot.matching import (
    _close_screen_capture, _condition_override, _fire_gate_passes, _group_gate_passes,
    _hold_override, _invalidate_game_window_size_cache, _max_fire_timeout_ms,
)
from poe2bot.models import GROUP_KIND_NAMES, Condition, ConditionGroup, Rotation, SkillConditionGroup, Step, iter_steps

log = get_logger()

STATUS_IDLE = "idle"
STATUS_RUNNING = "running"
STATUS_WAITING_FOCUS = "waiting_focus"
STATUS_PAUSED = "paused"
STATUS_RESETTING = "resetting"

_INTERRUPT_POLL_S = 0.1   # how often pause/reset/focus waits recheck for a stop/reset/pause request
_FIRE_GATE_POLL_S = 0.05  # how often _wait_for_fire_gate rechecks a "fire" condition with timeout_ms set
_IDLE_PASS_FLOOR_S = 0.05  # minimum wait before repeating a pass that pressed/slept nothing


class RotationRunner:
    """Runs one rotation on its own daemon thread.

    Every wait is an Event.wait() on _stop_event rather than time.sleep(), so
    stop()/reset()/pause() (called from other threads) wake it immediately.
    """

    def __init__(self, rotation: Rotation, on_status_change=None, on_activity=None):
        self.rotation = rotation
        self.on_status_change = on_status_change
        self.on_activity = on_activity
        self._stop_event = threading.Event()
        # Set by stop()/reset()/pause() on other threads; read and cleared by the
        # runner thread (pause() may also clear _paused). All three share
        # _stop_event to wake waits, so these flags record which was requested;
        # stop always wins over a simultaneous reset/pause.
        self._stop_requested = False
        self._reset_requested = False
        self._pause_requested = False
        self._paused = threading.Event()
        self._current_path: Tuple[int, ...] = ()   # index path to the executing entry, through nested
                                                     # groups; () = not started. Runner thread only.
        # id(step) -> perf_counter() of its last fire, for timer conditions. Kept
        # across loops and pauses; cleared on reset and when the run ends.
        # Runner thread only.
        self._step_last_fired = {}
        # id(step) -> {id(timer condition): jitter offset in seconds}, redrawn on
        # each fire. Same lifetime as _step_last_fired. Runner thread only.
        self._step_timer_offsets = {}
        # entry path -> whether that "if" block's condition passed this pass, for an
        # Else right after it. Runner thread only; cleared at the start of each pass.
        self._if_results = {}
        self._thread = None
        self._start_stop_lock = threading.Lock()  # guards start()/stop() only; never held while joining
        # Lap stats logged to Activity after each repeated pass.
        self._lap_count = 0
        self._lap_started_at = None
        # True from start() until end_hold(): a "once" rotation keeps repeating
        # while its trigger is held. Ignored in "loop" mode.
        self._hold_active = False
        # Whether this pass pressed a key or waited; if not, _run waits
        # _IDLE_PASS_FLOOR_S before repeating so it doesn't spin.
        self._pass_did_work = False

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        with self._start_stop_lock:  # check-then-act: two threads must not both start one
            if self.is_running:
                return
            self._stop_event.clear()
            self._stop_requested = False
            self._reset_requested = False
            self._pause_requested = False
            self._paused.clear()
            self._current_path = ()
            self._hold_active = True
            self._thread = threading.Thread(
                target=self._run, name=f"rotation-{self.rotation.name}", daemon=True)
            self._thread.start()

    def stop(self):
        with self._start_stop_lock:  # so a racing start() can't clear this stop right after it's set
            self._stop_requested = True
            self._stop_event.set()

    def end_hold(self):
        """Mark the trigger as released. A held "once" rotation finishes its
        current pass, then stops."""
        self._hold_active = False

    def reset(self):
        """Abandon the current step and restart from step 1, after
        rotation.reset_delay_ms. No-op if not running. Wakes the runner via
        _stop_event; a simultaneous stop() wins."""
        if self.is_running:
            self._reset_requested = True
            self._stop_event.set()

    def pause(self):
        """Freeze in place, then retry the same step on resume. No-op if not running.
        "duration" mode resumes after pause_duration_ms; in "toggle" mode a second
        call resumes. A simultaneous stop() wins.

        The _pause_requested check stops a second pause() arriving before
        _do_pause sets _paused from re-setting _stop_event, which would make
        _do_pause's waits spin."""
        if not self.is_running:
            return
        if self._paused.is_set():
            if self.rotation.pause_mode == "toggle":
                self._paused.clear()
            return
        if self._pause_requested:
            return  # a pause is already pending -- let it resolve, don't queue a second one
        self._pause_requested = True
        self._stop_event.set()

    def _notify(self, status: str):
        if self.on_status_change:
            self.on_status_change(self.rotation.name, status)

    def _notify_activity(self, message: str):
        if self.on_activity:
            self.on_activity(self.rotation.name, message)

    def _is_fireless(self) -> bool:
        """True if every step is unassigned or disabled, so repeating passes
        would spin with no delay."""
        return (not self.rotation.steps
                or all(step.key is None or not step.enabled for step in iter_steps(self.rotation.steps)))

    def _run(self):
        if self.rotation.mode == "loop" and self._is_fireless():
            # validate_rotation rejects this too, but unvalidated files can reach here.
            log.error(f"[{self.rotation.name}] refusing to start: a Loop rotation needs at least "
                      f"one step with a key assigned (or a Sleep step), or it would spin with no delay")
            self._notify_activity(
                "Refused to start: no step has a key assigned -- a Loop rotation would spin with no delay")
            self._notify(STATUS_IDLE)
            return
        log.info(f"[{self.rotation.name}] starting ({self.rotation.mode})")
        self._notify(STATUS_RUNNING)
        self._notify_activity(f"Rotation started ({self.rotation.mode} mode)")
        self._lap_count = 0
        self._lap_started_at = time.perf_counter()
        resume_index: Tuple[int, ...] = ()
        try:
            while True:
                if self._stop_requested:
                    break
                self._pass_did_work = False
                completed = self._run_once(resume_index)
                # Check stop first so a simultaneous reset/pause can't swallow it.
                if self._stop_requested:
                    break
                if self._reset_requested:
                    log.info(f"[{self.rotation.name}] reset to start")
                    self._notify_activity("Reset to step 1")
                    self._reset_requested = False
                    self._stop_event.clear()
                    resume_index = ()
                    self._current_path = ()  # so a pause during the reset delay resumes from step 1
                    self._step_last_fired.clear()
                    self._step_timer_offsets.clear()
                    self._lap_count = 0
                    self._lap_started_at = time.perf_counter()
                    if self.rotation.reset_delay_ms > 0 and not self._wait_reset_delay():
                        break  # a genuine stop() arrived during the reset delay
                    if self._pause_requested and not self._reset_requested:
                        # A pause during the reset takes effect now, from step 1.
                        self._stop_event.clear()
                        if not self._do_pause():
                            break  # a genuine stop() arrived while paused
                    continue
                if self._pause_requested:
                    # _do_pause clears _pause_requested only after setting _paused, so
                    # there is no window where a second pause() slips in (see pause()).
                    resume_index = self._current_path
                    self._stop_event.clear()
                    if self._do_pause():
                        continue
                    break  # a genuine stop() arrived while paused
                # "loop" always repeats; "once" repeats while its trigger is held,
                # unless fireless (it would spin).
                should_repeat = self.rotation.mode == "loop" or (self._hold_active and not self._is_fireless())
                if not completed or not should_repeat:
                    break
                if not self._pass_did_work:
                    # Nothing fired or slept: wait a floor so we don't spin and flood
                    # Activity. Interrupts are handled by the next iteration's checks.
                    self._stop_event.wait(timeout=_IDLE_PASS_FLOOR_S)
                self._lap_count += 1
                lap_seconds = time.perf_counter() - self._lap_started_at
                self._lap_started_at = time.perf_counter()
                self._notify_activity(f"Lap {self._lap_count} complete ({lap_seconds:.1f}s)")
                resume_index = ()
        except Exception as e:
            # Log and report crashes (e.g. a bad key name in an unvalidated file);
            # otherwise the thread dies silently and looks like a normal stop.
            log.exception(f"[{self.rotation.name}] crashed: {e}")
            self._notify_activity(f"Rotation crashed: {type(e).__name__}: {e}")
        finally:
            _close_screen_capture()
            log.info(f"[{self.rotation.name}] stopped")
            self._notify_activity("Rotation stopped")
            self._notify(STATUS_IDLE)
            self._step_last_fired.clear()
            self._step_timer_offsets.clear()

    def _do_pause(self) -> bool:
        """Block until the pause ends or reset()/stop() interrupts it. Returns
        False only if stop() was requested."""
        log.info(f"[{self.rotation.name}] paused ({self.rotation.pause_mode})")
        self._notify_activity(f"Paused ({self.rotation.pause_mode})")
        self._paused.set()
        self._pause_requested = False  # only now -- see _run's pause branch
        self._notify(STATUS_PAUSED)
        try:
            if self.rotation.pause_mode == "toggle":
                while self._paused.is_set() and not self._reset_requested and not self._stop_requested:
                    self._stop_event.wait(timeout=_INTERRUPT_POLL_S)
            else:
                deadline = time.perf_counter() + self.rotation.pause_duration_ms / 1000
                while (time.perf_counter() < deadline
                       and not self._reset_requested and not self._stop_requested):
                    remaining = max(0.0, deadline - time.perf_counter())
                    self._stop_event.wait(timeout=min(_INTERRUPT_POLL_S, remaining))
            return not self._stop_requested
        finally:
            self._paused.clear()
            self._notify(STATUS_RUNNING)
            self._notify_activity("Resumed")

    def _wait_reset_delay(self) -> bool:
        """Wait rotation.reset_delay_ms, waking early on stop/reset/pause.
        Returns False only if stop() was requested."""
        self._notify(STATUS_RESETTING)
        try:
            deadline = time.perf_counter() + self.rotation.reset_delay_ms / 1000
            while (time.perf_counter() < deadline
                   and not self._reset_requested and not self._pause_requested
                   and not self._stop_requested):
                remaining = max(0.0, deadline - time.perf_counter())
                self._stop_event.wait(timeout=min(_INTERRUPT_POLL_S, remaining))
            return not self._stop_requested
        finally:
            self._notify(STATUS_RUNNING)

    def _run_once(self, resume_path: Tuple[int, ...] = ()) -> bool:
        """One pass over rotation.steps. `resume_path` is () for a fresh pass, or
        the _current_path left by a pause."""
        if not resume_path:
            self._if_results.clear()
        return self._run_entries(self.rotation.steps, "", resume_path, ())

    def _run_entries(self, entries: List[Union[Step, ConditionGroup]], group_path_label: str,
                      resume_path: Tuple[int, ...], path_prefix: Tuple[int, ...]) -> bool:
        """One pass over a Step | ConditionGroup list, starting where `resume_path`
        (relative to this level) points. `path_prefix` is this level's position
        in _current_path; `group_path_label` labels it as _validate_entries does.

        Only the resumed-into entry passes resume info to its children. A Section
        Gate is rechecked unless resuming past its first child. Returns False as
        soon as _stop_event is set."""
        start_index = resume_path[0] if resume_path else 0
        for i in range(start_index, len(entries)):
            if self._stop_event.is_set():
                return False
            entry = entries[i]
            my_path = path_prefix + (i,)
            child_resume = resume_path[1:] if i == start_index else ()
            if isinstance(entry, ConditionGroup):
                kind_name = GROUP_KIND_NAMES.get(entry.kind, "Section Gate")
                this_group_label = (f"{group_path_label} > {kind_name} {i + 1}"
                                     if group_path_label else f"{kind_name} {i + 1}")
                if entry.kind == "while":
                    if not self._run_while(entry, this_group_label, child_resume, my_path):
                        return False
                    continue
                resuming_inside = bool(child_resume) and child_resume[0] != 0
                if not resuming_inside:
                    self._current_path = my_path
                    if not self._wait_for_focus_or_stop():
                        return False
                    if entry.kind == "else":
                        passed = not self._previous_if_passed(entries, i, path_prefix)
                    else:
                        passed = _group_gate_passes(entry)
                        self._if_results[my_path] = passed
                    if not passed:
                        if not self._stop_event.is_set():
                            log.info(f"[{self.rotation.name}] {this_group_label.lower()}'s condition not met; skipping")
                            self._notify_activity(f"{this_group_label}: condition not met, skipping")
                        continue  # next sibling at this level
                if not self._run_entries(entry.entries, this_group_label, child_resume, my_path):
                    return False
            else:
                self._current_path = my_path
                label = f"{group_path_label}, Step {i + 1}" if group_path_label else f"Step {i + 1}"
                if not self._run_step(entry, label):
                    return False
        return True

    def _previous_if_passed(self, entries, index: int, path_prefix: Tuple[int, ...]) -> bool:
        """Whether the "if" block just before entries[index] passed, for an Else.
        Re-evaluated if it has no recorded result (e.g. after a pause resumed
        straight into the Else). A missing "if" counts as passed, so a
        malformed Else does nothing rather than running unconditionally."""
        previous = entries[index - 1] if index > 0 else None
        if not (isinstance(previous, ConditionGroup) and previous.kind == "if"):
            return True
        prev_path = path_prefix + (index - 1,)
        if prev_path not in self._if_results:
            self._if_results[prev_path] = _group_gate_passes(previous)
        return self._if_results[prev_path]

    def _run_while(self, group: ConditionGroup, label: str, resume_path: Tuple[int, ...],
                    my_path: Tuple[int, ...]) -> bool:
        """Run a While Loop: recheck the condition, run the body, repeat until the
        condition fails. `resume_path` (a pause inside the body) re-enters the
        body without rechecking, once. Returns False if stopped."""
        iteration = 0
        while True:
            resuming = bool(resume_path) and resume_path[0] != 0
            if not resuming:
                self._current_path = my_path
                if not self._wait_for_focus_or_stop():
                    return False
                if not _group_gate_passes(group):
                    if not self._stop_event.is_set():
                        if iteration == 0:
                            self._notify_activity(f"{label}: condition not met, skipping")
                        else:
                            self._notify_activity(f"{label}: finished after {iteration} iteration(s)")
                    return not self._stop_event.is_set()
            did_work_before = self._pass_did_work
            self._pass_did_work = False
            if not self._run_entries(group.entries, label, resume_path, my_path):
                return False
            resume_path = ()
            iteration += 1
            if not self._pass_did_work:
                # An empty/fireless body would otherwise spin on the screen check.
                if self._stop_event.wait(timeout=_IDLE_PASS_FLOOR_S):
                    return False
            self._pass_did_work = self._pass_did_work or did_work_before

    def _run_step(self, step: Step, label: str) -> bool:
        """Run one Step (enclosing gates already passed). Returns False if stopped."""
        if not self._wait_for_focus_or_stop():
            return False
        if self._skip_if_disabled_or_unbound(step, label):
            return True
        if not step.key:
            return self._run_sleep_step(step, label)
        return self._run_keyed_step(step, label)

    def _skip_if_disabled_or_unbound(self, step: Step, label: str) -> bool:
        """True (after logging) if the step is disabled or unassigned and must be
        skipped with no delay. A "" sleep step is not skipped."""
        if not step.enabled:
            log.info(f"[{self.rotation.name}] {label} is disabled; skipping")
            self._notify_activity(f"{label}: disabled, skipping")
            return True
        if step.key is None:
            log.info(f"[{self.rotation.name}] {label} has no keybind assigned; skipping")
            self._notify_activity(f"{label}: no key assigned, skipping")
            return True
        return False

    def _run_sleep_step(self, step: Step, label: str) -> bool:
        """Run a "" sleep step: wait delay_ms (+/- jitter) repeat_count times.
        Its conditions gate it with an instant check; timeout_ms is not polled."""
        if not _fire_gate_passes(step, self._seconds_since_fired(step), self._timer_offsets(step)):
            if not self._stop_event.is_set():
                log.info(f"[{self.rotation.name}] sleep step's conditions not met; skipping")
                self._notify_activity(f"{label}: sleep conditions not met, skipping")
            return True
        hold_condition = _hold_override(step, self._seconds_since_fired(step), self._timer_offsets(step))
        log.debug(f"[{self.rotation.name}] sleep {step.delay_ms}ms"
                  + (f" x{step.repeat_count}" if step.repeat_count > 1 else ""))
        self._notify_activity(
            f"{label}: sleeping {step.delay_ms}ms"
            + (f" x{step.repeat_count}" if step.repeat_count > 1 else ""))
        return self._fire_repeats(step, hold_condition)

    def _run_keyed_step(self, step: Step, label: str) -> bool:
        """Wait for the fire gate, then fire repeat_count times or log the skip."""
        gate_passed = self._wait_for_fire_gate(step)
        if gate_passed:
            hold_condition = _hold_override(step, self._seconds_since_fired(step), self._timer_offsets(step))
            self._notify_activity(
                f"{label} ('{step.key}'): casting" + (" (hold override)" if hold_condition else ""))
            # The delay is only paid after an actual fire; a skipped cast moves on.
            return self._fire_repeats(step, hold_condition)
        elif not self._stop_event.is_set():
            timeout_ms = _max_fire_timeout_ms(step)
            if timeout_ms > 0:
                log.warning(f"[{self.rotation.name}] '{step.key}' conditions not met after "
                            f"{timeout_ms}ms; skipping this cast")
                self._notify_activity(
                    f"{label} ('{step.key}'): conditions not met after {timeout_ms}ms, skipping")
            else:
                log.info(f"[{self.rotation.name}] '{step.key}' conditions not met; skipping this cast")
                self._notify_activity(f"{label} ('{step.key}'): conditions not met, skipping")
        return True

    def _wait_for_focus_or_stop(self) -> bool:
        if not config.REQUIRE_GAME_FOCUS:
            return True
        notified_waiting = False
        while not is_game_focused():
            if not notified_waiting:
                self._notify(STATUS_WAITING_FOCUS)
                self._notify_activity("Waiting for game focus...")
                notified_waiting = True
            if self._stop_event.wait(timeout=_INTERRUPT_POLL_S):
                return False
        if notified_waiting:
            # The window may have moved/resized while unfocused.
            _invalidate_game_window_size_cache()
            self._notify(STATUS_RUNNING)
            self._notify_activity("Game focus regained, resuming")
        return True

    def _seconds_since_fired(self, step: Step) -> Optional[float]:
        last_fired = self._step_last_fired.get(id(step))
        return (time.perf_counter() - last_fired) if last_fired is not None else None

    def _timer_offsets(self, step: Step) -> dict:
        return self._step_timer_offsets.get(id(step), {})

    def _draw_timer_offsets(self, step: Step):
        """Pick fresh +/- jitter for each of the step's timer conditions, so the
        wait before its next fire varies."""
        offsets = {}
        for entry in step.conditions:
            children = entry.conditions if isinstance(entry, SkillConditionGroup) else (entry,)
            for condition in children:
                if condition.match_type == "timer" and condition.timer_jitter_seconds > 0:
                    jitter = condition.timer_jitter_seconds
                    offsets[id(condition)] = random.uniform(-jitter, jitter)
        self._step_timer_offsets[id(step)] = offsets

    def _wait_for_fire_gate(self, step: Step) -> bool:
        """True once the step's conditions allow firing. One instant check unless
        a "fire" entry has timeout_ms, in which case it polls up to the longest
        timeout (returning False at once on stop)."""
        deadline_ms = _max_fire_timeout_ms(step)
        if deadline_ms <= 0:
            return _fire_gate_passes(step, self._seconds_since_fired(step), self._timer_offsets(step))
        deadline = time.perf_counter() + deadline_ms / 1000
        while not _fire_gate_passes(step, self._seconds_since_fired(step), self._timer_offsets(step)):
            if time.perf_counter() >= deadline:
                return False
            if self._stop_event.wait(timeout=_FIRE_GATE_POLL_S):
                return False
        return True

    def _fire_step(self, step: Step, hold_condition: Optional[Union[Condition, SkillConditionGroup]] = None,
                    hold_override: Optional[int] = None):
        condition_hold = _condition_override(hold_condition, "hold_ms")
        base_hold = hold_override if hold_override is not None else (
            condition_hold if condition_hold is not None else step.hold_ms)
        # Read once: the GUI can swap step.key in place (device switch) mid-hold, and
        # the release must match what was actually pressed.
        key = step.key
        key_kind = hotkeys.classify(key)
        is_controller = key_kind == "controller"
        is_mouse = key_kind == "mouse"
        button = controller.controller_button_of(key) if is_controller else None
        mouse_button = hotkeys.mouse_button_of(key) if is_mouse else None
        # Controller taps get a minimum hold (see config.CONTROLLER_MIN_TAP_MS);
        # keyboard and mouse taps are queued OS messages and need none.
        if is_controller and base_hold <= 0:
            base_hold = config.CONTROLLER_MIN_TAP_MS
        if base_hold > 0:
            hold = base_hold
            if step.hold_jitter_ms:
                hold += random.uniform(-step.hold_jitter_ms, step.hold_jitter_ms)
            hold = max(0, hold)
            log.debug(f"[{self.rotation.name}] key={key} hold_ms={hold:.0f}"
                      + (" (hold override)" if condition_hold is not None else ""))
            try:
                if is_controller:
                    controller.press(button)
                elif is_mouse:
                    mouse.press(button=mouse_button)
                else:
                    keyboard.press(key)
                self._stop_event.wait(timeout=hold / 1000)
            finally:
                if is_controller:
                    controller.release(button)
                elif is_mouse:
                    mouse.release(button=mouse_button)
                else:
                    keyboard.release(key)
            self._notify_activity(
                f"Held '{key}' {hold:.0f}ms"
                + (" (hold override)" if condition_hold is not None else ""))
        else:
            # Never a controller here (see the floor above).
            log.debug(f"[{self.rotation.name}] key={key} (tap)")
            if is_mouse:
                mouse.click(button=mouse_button)
            else:
                keyboard.send(key)
            self._notify_activity(f"Tapped '{key}'")

    def _sleep_delay(self, step: Step, hold_condition: Optional[Union[Condition, SkillConditionGroup]] = None) -> bool:
        condition_delay = _condition_override(hold_condition, "delay_ms")
        delay = condition_delay if condition_delay is not None else step.delay_ms
        if step.jitter_ms:
            delay += random.uniform(-step.jitter_ms, step.jitter_ms)
        if delay > 0:
            self._pass_did_work = True
        return not self._stop_event.wait(timeout=max(0, delay) / 1000)

    def _fire_repeats(self, step: Step, hold_condition: Optional[Union[Condition, SkillConditionGroup]]) -> bool:
        """Fire the step repeat_count times, each followed by its delay, or as one
        combined hold plus one delay when repeat_combine_hold applies. Conditions
        were checked once by the caller; reps don't recheck. Returns False if stopped."""
        if self._stop_event.is_set():
            return False
        # Recorded after the stop check above, so an interrupt that lands after the
        # gate passed doesn't mark the step as fired.
        self._step_last_fired[id(step)] = time.perf_counter()
        self._draw_timer_offsets(step)
        if step.key:
            self._pass_did_work = True
        repeat = max(1, step.repeat_count)
        condition_hold = _condition_override(hold_condition, "hold_ms")
        base_hold = condition_hold if condition_hold is not None else step.hold_ms
        if step.key and step.repeat_combine_hold and base_hold > 0 and repeat > 1:
            self._notify_activity(
                f"Combining {repeat} reps into one {base_hold * repeat}ms hold on '{step.key}'")
            self._fire_step(step, hold_condition, hold_override=base_hold * repeat)
            return self._sleep_delay(step, hold_condition)
        for _ in range(repeat):
            if self._stop_event.is_set():
                return False
            if step.key:
                self._fire_step(step, hold_condition)
            if not self._sleep_delay(step, hold_condition):
                return False
        return True


class RotationManager:
    """Owns one RotationRunner per loaded rotation; used by the GUI and hotkeys."""

    def __init__(self, on_status_change=None, on_activity=None):
        self._external_callback = on_status_change
        self._activity_callback = on_activity
        self._runners = {}
        self._status = {}
        self._retired = []  # unloaded runners whose thread may still be alive -- see join_all

    def _handle_status(self, runner: RotationRunner, name: str, status: str):
        current = self._runners.get(name)
        if current is not None and current is not runner:
            # A replaced runner's late update must not overwrite its successor's
            # status, except its final idle while the successor hasn't started:
            # otherwise the GUI keeps showing it running.
            if status == STATUS_IDLE and not current.is_running and self._external_callback:
                self._external_callback(name, status)
            return
        if current is runner:
            self._status[name] = status
        if self._external_callback:
            self._external_callback(name, status)

    def _handle_activity(self, name: str, message: str):
        if self._activity_callback:
            self._activity_callback(name, message)

    def load(self, rotation: Rotation):
        self.unload(rotation.name)
        runner = RotationRunner(rotation, on_activity=self._handle_activity)
        runner.on_status_change = lambda name, status: self._handle_status(runner, name, status)
        self._runners[rotation.name] = runner
        self._status[rotation.name] = STATUS_IDLE

    def unload(self, name: str, join_timeout_s: float = 0.0):
        runner = self._runners.pop(name, None)
        self._status.pop(name, None)
        if runner:
            runner.stop()
            thread = runner._thread
            # Not joined by default: this runs on the Tk thread on every autosave.
            # A runner still winding down is kept in _retired for join_all.
            # Never join from the runner's own thread (would always time out).
            if join_timeout_s > 0 and thread is not None and thread is not threading.current_thread():
                thread.join(join_timeout_s)
            self._retired = [r for r in self._retired if r.is_running]
            if runner.is_running:
                self._retired.append(runner)

    def trigger(self, name: str):
        runner = self._runners.get(name)
        if runner is None:
            log.warning(f"trigger() called for unknown rotation '{name}'")
            return
        if not runner.is_running:
            runner.start()
        elif runner.rotation.mode == "loop":
            runner.stop()
        # running + "once": ignore. (HotkeyManager filters OS key-repeat.)

    def start(self, name: str):
        """Start `name` if idle; never stops it (for zone triggers). There is
        no key to hold, so a "once" rotation runs a single pass."""
        runner = self._runners.get(name)
        if runner is not None and not runner.is_running:
            runner.start()
            runner.end_hold()

    def trigger_released(self, name: str):
        """Trigger key released: a held "once" rotation stops after its current
        pass. See RotationRunner.end_hold."""
        runner = self._runners.get(name)
        if runner is not None:
            runner.end_hold()

    def cancel(self, name: str):
        """Stop `name` if running; never starts it (e.g. for a dodge key)."""
        runner = self._runners.get(name)
        if runner is not None:
            runner.stop()

    def reset(self, name: str):
        """Restart `name` from its first step if running."""
        runner = self._runners.get(name)
        if runner is not None:
            runner.reset()

    def pause(self, name: str):
        """Pause `name` per its pause_mode if running."""
        runner = self._runners.get(name)
        if runner is not None:
            runner.pause()

    def stop_all(self):
        for runner in list(self._runners.values()):
            runner.stop()

    def join_all(self, timeout_s: float = 1.0):
        """Wait up to timeout_s total for runner threads to finish. stop() only
        signals, and a held key is released on the runner thread, so this keeps
        the process from exiting with a key still held."""
        deadline = time.perf_counter() + timeout_s
        for runner in list(self._runners.values()) + list(self._retired):
            thread = runner._thread
            if thread is not None and thread.is_alive():
                thread.join(max(0.0, deadline - time.perf_counter()))

    def status(self, name: str) -> str:
        return self._status.get(name, STATUS_IDLE)
