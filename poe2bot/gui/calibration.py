import threading
import tkinter as tk
from tkinter import ttk

from poe2bot import focus, scaling, templates
from PIL import Image, ImageDraw, ImageTk

from poe2bot.matching import calibration_scale_note, capture_region, measure_condition_now
from poe2bot.gui import dialogs as messagebox
from poe2bot.gui import geometry, theme
from poe2bot.gui.controller_map_window import ControllerMapWindow
from poe2bot.gui.overlays import RegionCaptureOverlay, PointCaptureOverlay
from poe2bot.hotkeys import display_name
from poe2bot.log_setup import get_logger

log = get_logger()

_MATCH_COLOR = theme.SUCCESS_COLOR
_NO_MATCH_COLOR = theme.DANGER_COLOR

_DEFAULT_CONFIDENCE = 0.90
_HIDE_WINDOW_DELAY_MS = 150   # lets withdraw() finish before the screenshot


def _contains(outer, inner) -> bool:
    """Whether the (left, top, width, height) rect `outer` fully contains `inner`."""
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and outer[0] + outer[2] >= inner[0] + inner[2]
            and outer[1] + outer[3] >= inner[1] + inner[3])


def _search_area_problem(search_region, region):
    """Why `search_region` can't be used as the search area for an icon
    calibrated at `region`, or None if it can."""
    if search_region[2] < region[2] or search_region[3] < region[3]:
        return (f"Search area ({search_region[2]}x{search_region[3]}) must be at least "
                f"as large as the icon ({region[2]}x{region[3]}) in both dimensions -- try again.")
    if not _contains(search_region, region):
        return (f"Search area ({search_region[2]}x{search_region[3]} at "
                f"({search_region[0]}, {search_region[1]})) must fully contain the icon "
                f"({region[2]}x{region[3]} at ({region[0]}, {region[1]})) -- try again.")
    return None


def _crop_from_captured(captured_image, bounds, region):
    """Crops screen-pixel `region` out of `captured_image`, which covers
    `bounds` (whose origin may be negative on multi-monitor setups)."""
    bounds_left, bounds_top, _bounds_width, _bounds_height = bounds
    left, top, width, height = region
    rel_left, rel_top = left - bounds_left, top - bounds_top
    return captured_image.crop((rel_left, rel_top, rel_left + width, rel_top + height))


class CalibrationMixin:
    """Image, pixel and search-area capture flows for calibrating Conditions,
    plus the Screen Grab Hotkey. Mixed into App."""

    def _hide_for_capture(self):
        """Hides the main window and the always-on-top Activity window so
        neither appears in the screenshot. Undone by _restore_after_capture."""
        self.withdraw()
        activity = getattr(self, "activity_window", None)
        self._activity_hidden_for_capture = False
        try:
            if activity is not None and activity.winfo_exists() and activity.winfo_viewable():
                activity.withdraw()
                self._activity_hidden_for_capture = True
        except tk.TclError:
            pass

    def _restore_after_capture(self):
        self.deiconify()
        if getattr(self, "_activity_hidden_for_capture", False):
            self._activity_hidden_for_capture = False
            try:
                if self.activity_window is not None and self.activity_window.winfo_exists():
                    self.activity_window.show()
            except tk.TclError:
                pass

    def _show_calibration_hint_once(self, title: str, message: str):
        """Shows the instructions popup once per session; the overlay's hint
        banner covers later captures."""
        if self._calibration_hint_shown:
            return
        self._calibration_hint_shown = True
        messagebox.showinfo(title, message)

    def _capture_full_screen_for_overlay(self):
        """Returns (bounds, image): the virtual desktop (or the primary monitor
        if that's unavailable) and a screenshot of it. The image is both the
        overlay's background and the source calibration crops/samples from."""
        bounds = geometry.virtual_screen_bounds()
        if bounds:
            left, top, width, height = bounds
        else:
            left, top = 0, 0
            width, height = self.winfo_screenwidth(), self.winfo_screenheight()
        bounds = (left, top, width, height)
        image = capture_region(bounds)
        # Diagnostic: extrema of (0, 0) on every channel means the screenshot
        # itself came back black (e.g. mss can't see an exclusive-fullscreen game).
        log.info(f"calibration capture: bounds={bounds} size={image.size} "
                  f"extrema(min,max)/channel={image.getextrema()}")
        return bounds, image

    def _capture_intro_line(self, again: bool = False) -> str:
        """First line of a calibration hint popup: press the Screen Grab
        Hotkey if one is set, otherwise the window hides after OK."""
        hotkey = self.hotkey_manager.screen_grab_hotkey
        if hotkey:
            return (f"When you're ready, press {display_name(hotkey)} -- from anywhere, even "
                     "with another window focused -- to grab the screen.")
        return f"After you click OK, the bot window will hide{' again' if again else ''}."

    def _start_image_capture(self, on_use, default_confidence=_DEFAULT_CONFIDENCE, current_search_region=None):
        """Captures an icon and shows the image-match preview. "Use This"
        calls on_use(filename, region, confidence, search_mode, search_region);
        the search choice is exact spot, a newly drawn area, or (when
        `current_search_region` is given) keeping the existing area."""
        self._show_calibration_hint_once(
            "Calibrate image match",
            f"{self._capture_intro_line()}\n\n"
            "Make sure the skill's icon is visible and OFF cooldown (ready to cast), "
            "then click-drag a small rectangle tightly around just that icon and "
            "release the mouse button.\n\nPress Escape at any time to cancel.")

        def capture_fn():
            self._hide_for_capture()
            self.after(_HIDE_WINDOW_DELAY_MS, lambda: self._open_overlay_or_restore(
                lambda: self._open_region_capture_overlay(on_use, default_confidence, current_search_region)))
        self._await_grab_hotkey_or_capture_now(capture_fn)

    def _open_overlay_or_restore(self, open_fn, on_failure=None):
        """Runs an _open_*_overlay method; if it raises, restores the hidden
        main window and shows the error (otherwise the app is left invisible).
        on_failure runs afterwards, e.g. to re-show a pending preview."""
        try:
            open_fn()
        except Exception as e:
            log.exception("calibration overlay failed to open")
            try:
                self._restore_after_capture()
                messagebox.showerror("Calibration failed", f"Could not capture the screen:\n{e}")
            except tk.TclError:
                log.exception("calibration overlay: could not restore the main window")
            if on_failure is not None:
                on_failure()

    def _open_region_capture_overlay(self, on_use, default_confidence=_DEFAULT_CONFIDENCE,
                                     current_search_region=None):
        bounds, captured_image = self._capture_full_screen_for_overlay()
        RegionCaptureOverlay(
            self, bounds=bounds, captured_image=captured_image,
            on_done=lambda region: self._on_image_region_captured(
                region, bounds, captured_image, on_use, default_confidence, current_search_region),
            hint_text="Click-drag tightly around the icon  ·  Esc to cancel")

    def _on_image_region_captured(self, region, bounds, captured_image, on_use, default_confidence=_DEFAULT_CONFIDENCE,
                                  current_search_region=None):
        self._restore_after_capture()
        if region is None:
            return
        self._take_image_match_screenshot(region, bounds, captured_image, on_use, default_confidence,
                                          current_search_region)

    def _take_image_match_screenshot(self, region, bounds, captured_image, on_use,
                                      default_confidence=_DEFAULT_CONFIDENCE, current_search_region=None):
        filename = templates.new_template_filename()
        path = templates.template_path(filename)
        try:
            templates.ensure_dir()
            _crop_from_captured(captured_image, bounds, region).save(path)
        except Exception as e:
            messagebox.showerror("Calibration failed", f"Could not capture the region:\n{e}")
            return
        self._last_calib_rect = focus.game_window_client_rect()
        self._show_image_match_preview(filename, region, on_use, default_confidence,
                                       current_search_region=current_search_region)

    def _calib_size_kwargs(self) -> dict:
        """calib_* kwargs for a new Condition from the game-window rect saved
        at the last capture; all None if the game window wasn't found."""
        left, top, width, height = self._last_calib_rect or (None, None, None, None)
        return {"calib_width": width, "calib_height": height, "calib_left": left, "calib_top": top}

    def _build_preview_dialog(self, title: str) -> tk.Toplevel:
        """Themed, modal, non-resizable Toplevel for the preview dialogs."""
        preview = tk.Toplevel(self)
        preview.title(title)
        preview.transient(self)
        preview.grab_set()
        preview.resizable(False, False)
        bg = ttk.Style().lookup("TFrame", "background")
        if bg:
            preview.configure(bg=bg)
        # Take focus so Escape (bound by each caller to its own Cancel) reaches
        # this dialog -- the main window has only just been re-shown.
        preview.after_idle(lambda: preview.winfo_exists() and preview.focus_force())
        return preview

    def _build_confidence_row(self, parent, default_confidence, pady=(4, 0)) -> tk.StringVar:
        """Adds a "Confidence" entry row; returns its StringVar."""
        conf_row = ttk.Frame(parent)
        conf_row.pack(pady=pady)
        ttk.Label(conf_row, text="Confidence").pack(side="left", padx=(0, 4))
        confidence_var = tk.StringVar(value=f"{default_confidence:.2f}")
        ttk.Entry(conf_row, textvariable=confidence_var, width=5).pack(side="left")
        return confidence_var

    def _build_use_retry_cancel_buttons(self, parent, use_this, retry, cancel, pady=(4, 0)):
        """Adds the Use This / Retry / Cancel button row."""
        btns = ttk.Frame(parent, padding=8)
        btns.pack(pady=pady)
        ttk.Button(btns, text="Use This", style=theme.ACCENT_BUTTON_STYLE, command=use_this).pack(
            side="left", padx=4)
        ttk.Button(btns, text="Retry", command=retry).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", style=theme.DANGER_BUTTON_STYLE, command=cancel).pack(
            side="left", padx=4)

    def _show_image_match_preview(self, filename, region, on_use, default_confidence=_DEFAULT_CONFIDENCE,
                                   inline_error=None, current_search_region=None):
        """inline_error shows a warning (after a failed search-area pass) and
        preselects "Draw a new search area". current_search_region adds a
        "Keep the current search area" choice, preselected if the icon fits."""
        preview = self._build_preview_dialog("Confirm image match")

        image = tk.PhotoImage(file=templates.template_path(filename))
        preview.image = image  # keep a reference -- Tk drops it otherwise
        ttk.Label(preview, image=image).pack(padx=8, pady=8)
        ttk.Label(preview, text=f"{region[2]} x {region[3]} px at ({region[0]}, {region[1]})").pack()

        if inline_error:
            ttk.Label(preview, text=inline_error, foreground=theme.DANGER_COLOR,
                      wraplength=280, justify="left").pack(padx=8, pady=(6, 0))

        confidence_var = self._build_confidence_row(preview, default_confidence)

        keep_ok = current_search_region is not None and _contains(current_search_region, region)
        default_mode = "new" if inline_error else ("keep" if keep_ok else "exact")
        mode_var = tk.StringVar(value=default_mode)
        choices = ttk.Frame(preview)
        choices.pack(padx=8, pady=(6, 0), anchor="w")
        ttk.Radiobutton(choices, variable=mode_var, value="exact",
                        text="Match this exact spot").pack(anchor="w")
        if current_search_region is not None:
            w, h = current_search_region[2], current_search_region[3]
            keep_text = (f"Keep the current search area ({w}x{h})" if keep_ok else
                         f"Keep the current search area ({w}x{h}) -- the new icon is outside it")
            ttk.Radiobutton(choices, variable=mode_var, value="keep", text=keep_text,
                            state="normal" if keep_ok else "disabled").pack(anchor="w")
        ttk.Radiobutton(choices, variable=mode_var, value="new",
                        text="Draw a new search area (icon may shift slightly)").pack(anchor="w")

        def use_this():
            try:
                confidence = float(confidence_var.get())
            except ValueError:
                messagebox.showerror("Invalid confidence", "Confidence must be a decimal (e.g. 0.9).",
                                     parent=preview)
                return
            mode = mode_var.get()
            preview.destroy()
            if mode == "new":
                # Keep the template: it's confirmed, it just still needs a search area.
                self._start_search_area_capture(filename, region, confidence, on_use, current_search_region)
            elif mode == "keep":
                on_use(filename, region, confidence, "area", current_search_region)
            else:
                on_use(filename, region, confidence, "exact", None)

        def retry():
            templates.delete_template(filename)  # safe: nothing has ever referenced it
            preview.destroy()
            self._start_image_capture(on_use, default_confidence, current_search_region)

        def cancel():
            templates.delete_template(filename)  # safe: same as above
            preview.destroy()

        self._build_use_retry_cancel_buttons(preview, use_this, retry, cancel)
        preview.protocol("WM_DELETE_WINDOW", cancel)  # window X must also delete the template
        preview.bind("<Escape>", lambda _e: cancel())

    def _start_search_area_capture(self, filename, region, confidence, on_use, current_search_region=None):
        """Second pass after "Draw a new search area": drag a larger rectangle
        to search within. The confirmed icon values are carried through so
        the preview can be re-shown if this pass is cancelled or invalid."""
        self._show_calibration_hint_once(
            "Calibrate search area",
            f"{self._capture_intro_line(again=True)}\n\n"
            "Click-drag a LARGER rectangle that comfortably contains the icon, "
            "giving it room to be found even if it shifts slightly. It must be "
            "at least as large as the icon you just captured.\n\n"
            "Press Escape to cancel and return to the previous confirmation.")

        def back_to_preview():
            # Same path as Escape in the overlay: the icon stays confirmed.
            self._on_search_area_captured(None, filename, region, confidence, on_use, current_search_region)

        def capture_fn():
            self._hide_for_capture()
            self.after(_HIDE_WINDOW_DELAY_MS, lambda: self._open_overlay_or_restore(
                lambda: self._open_search_area_overlay(filename, region, confidence, on_use, current_search_region),
                on_failure=back_to_preview))
        self._await_grab_hotkey_or_capture_now(capture_fn, on_cancel=back_to_preview)

    def _open_search_area_overlay(self, filename, region, confidence, on_use, current_search_region=None):
        bounds, captured_image = self._capture_full_screen_for_overlay()
        RegionCaptureOverlay(
            self, bounds=bounds, captured_image=captured_image,
            on_done=lambda search_region: self._on_search_area_captured(
                search_region, filename, region, confidence, on_use, current_search_region),
            hint_text="Drag a LARGER rectangle around the icon  ·  Esc to cancel")

    def _on_search_area_captured(self, search_region, filename, region, confidence, on_use,
                                 current_search_region=None):
        self._restore_after_capture()
        if search_region is None:
            self._show_image_match_preview(
                filename, region, on_use, confidence, current_search_region=current_search_region,
                inline_error="Search area capture cancelled -- the icon itself is still confirmed. "
                             "Click \"Use This\" again to retry, or pick another option.")
            return
        problem = _search_area_problem(search_region, region)
        if problem:
            self._show_image_match_preview(filename, region, on_use, confidence, inline_error=problem,
                                           current_search_region=current_search_region)
            return
        on_use(filename, region, confidence, "area", search_region)

    # ---- editing only the search area of an existing image condition ----------

    def _start_search_area_edit(self, condition, on_done):
        """Redraws only the search area of an image `condition`, calling
        on_done(search_region) in the condition's calibration frame (see
        _to_condition_frame). Does nothing if cancelled."""
        self._show_calibration_hint_once(
            "Calibrate search area",
            f"{self._capture_intro_line()}\n\n"
            "Click-drag a rectangle that comfortably contains the icon, giving it room to be "
            "found even if it shifts slightly.\n\nPress Escape at any time to cancel.")

        def capture_fn():
            self._hide_for_capture()
            self.after(_HIDE_WINDOW_DELAY_MS, lambda: self._open_overlay_or_restore(
                lambda: self._open_search_area_edit_overlay(condition, on_done)))
        self._await_grab_hotkey_or_capture_now(capture_fn)

    def _open_search_area_edit_overlay(self, condition, on_done):
        bounds, captured_image = self._capture_full_screen_for_overlay()
        RegionCaptureOverlay(
            self, bounds=bounds, captured_image=captured_image,
            on_done=lambda search_region: self._on_search_area_edit_captured(search_region, condition, on_done),
            hint_text="Drag a rectangle around where the icon can appear  ·  Esc to cancel")

    def _on_search_area_edit_captured(self, search_region, condition, on_done):
        self._restore_after_capture()
        if search_region is None:
            return
        search_region = self._to_condition_frame(search_region, condition)
        problem = _search_area_problem(search_region, condition.region) if condition.region else None
        if problem:
            if messagebox.askyesno("Search area not usable", f"{problem}\n\nDraw it again?"):
                self._start_search_area_edit(condition, on_done)
            return
        on_done(search_region)

    @staticmethod
    def _to_condition_frame(rect, condition):
        """Maps on-screen `rect` into the game-window frame `condition` was
        calibrated in (inverse of matching._rescaled_region). Unchanged if
        there's no calibration reference or no game window."""
        current = focus.game_window_client_rect()
        if current is None or condition.calib_width is None or condition.calib_height is None:
            return rect
        cur_left, cur_top, cur_w, cur_h = current
        calib_left = cur_left if condition.calib_left is None else condition.calib_left
        calib_top = cur_top if condition.calib_top is None else condition.calib_top
        rel = (rect[0] - cur_left, rect[1] - cur_top, rect[2], rect[3])
        left, top, width, height = scaling.scale_region(rel, cur_w, cur_h, condition.calib_width,
                                                        condition.calib_height)
        return int(left + calib_left), int(top + calib_top), int(width), int(height)

    def _start_pixel_capture(self, on_use, default_confidence=_DEFAULT_CONFIDENCE):
        """Same shape as _start_image_capture, for the pixel-match flow."""
        self._show_calibration_hint_once(
            "Calibrate pixel match",
            f"{self._capture_intro_line()}\n\n"
            "Make sure the skill's icon is visible and OFF cooldown (ready to cast), "
            "then click exactly on the pixel you want to check.\n\n"
            "Press Escape at any time to cancel.")

        def capture_fn():
            self._hide_for_capture()
            self.after(_HIDE_WINDOW_DELAY_MS, lambda: self._open_overlay_or_restore(
                lambda: self._open_point_capture_overlay(on_use, default_confidence)))
        self._await_grab_hotkey_or_capture_now(capture_fn)

    def _open_point_capture_overlay(self, on_use, default_confidence=_DEFAULT_CONFIDENCE):
        bounds, captured_image = self._capture_full_screen_for_overlay()
        PointCaptureOverlay(
            self, bounds=bounds, captured_image=captured_image,
            on_done=lambda point: self._on_point_captured(point, bounds, captured_image, on_use, default_confidence),
            hint_text="Click exactly on the pixel  ·  Esc to cancel")

    def _on_point_captured(self, point, bounds, captured_image, on_use, default_confidence=_DEFAULT_CONFIDENCE):
        self._restore_after_capture()
        if point is None:
            return
        self._sample_pixel_color(point, bounds, captured_image, on_use, default_confidence)

    def _sample_pixel_color(self, point, bounds, captured_image, on_use, default_confidence=_DEFAULT_CONFIDENCE):
        try:
            bounds_left, bounds_top, _bounds_width, _bounds_height = bounds
            color = captured_image.getpixel((point[0] - bounds_left, point[1] - bounds_top))
        except Exception as e:
            messagebox.showerror("Calibration failed", f"Could not sample the pixel:\n{e}")
            return
        self._last_calib_rect = focus.game_window_client_rect()
        self._show_pixel_match_preview(point, color, on_use, default_confidence)

    def _show_pixel_match_preview(self, point, color, on_use, default_confidence=_DEFAULT_CONFIDENCE):
        preview = self._build_preview_dialog("Confirm pixel match")

        swatch = tk.Canvas(preview, width=60, height=60, highlightthickness=1)
        swatch.pack(padx=8, pady=8)
        swatch.create_rectangle(1, 1, 59, 59, fill="#%02x%02x%02x" % color, outline="")
        ttk.Label(preview, text=f"RGB {color} at ({point[0]}, {point[1]})").pack(pady=(0, 8))

        confidence_var = self._build_confidence_row(preview, default_confidence, pady=(0, 4))

        def use_this():
            try:
                confidence = float(confidence_var.get())
            except ValueError:
                messagebox.showerror("Invalid confidence", "Confidence must be a decimal (e.g. 0.9).",
                                     parent=preview)
                return
            preview.destroy()
            on_use(point, color, confidence)

        def retry():
            preview.destroy()
            self._start_pixel_capture(on_use, default_confidence)

        self._build_use_retry_cancel_buttons(preview, use_this, retry, preview.destroy, pady=0)
        preview.protocol("WM_DELETE_WINDOW", preview.destroy)
        preview.bind("<Escape>", lambda _e: preview.destroy())

    def _show_test_match_result(self, condition, on_set_confidence=None, position=None):
        """Shows a live Test Match for an image/pixel `condition`: score vs.
        Confidence, saved vs. current image, and the verdict. Read-only.
        on_set_confidence(value) enables a "Set Confidence" button. Not for
        timer conditions."""
        report = measure_condition_now(condition)
        preview = self._build_preview_dialog("Test Match")
        if position:
            preview.geometry(f"+{position[0]}+{position[1]}")

        images = ttk.Frame(preview)
        images.pack(padx=8, pady=8)
        if condition.match_type == "pixel":
            for label, color in (("Saved", condition.pixel_color), ("Now", report.live_color)):
                self._add_color_swatch(images, label, color)
        else:
            try:
                saved = Image.open(templates.template_path(condition.template)).convert("RGB")
            except Exception as e:
                saved = None
                ttk.Label(images, text=f"Could not load saved icon: {e}", foreground=theme.DANGER_COLOR,
                          wraplength=280, justify="left").pack(side="left", padx=8)
            if saved is not None:
                self._add_preview_image(preview, images, "Saved icon", saved)
            if report.screenshot is not None:
                live = report.screenshot.convert("RGB")
                caption = "Now"
                if report.found_box is not None:
                    caption = "Search area now (best match outlined)"
                    draw = ImageDraw.Draw(live)
                    x, y, w, h = report.found_box
                    outline = _MATCH_COLOR if report.raw_matched else _NO_MATCH_COLOR
                    draw.rectangle((x - 1, y - 1, x + w, y + h), outline=outline, width=2)
                self._add_preview_image(preview, images, caption, live)

        if report.problem:
            ttk.Label(preview, text=report.problem, foreground=theme.DANGER_COLOR,
                      wraplength=320, justify="left").pack(padx=8)
        else:
            self._add_score_bar(preview, report.score, report.threshold)

        ttk.Label(preview, text="MATCH" if report.matched else "NO MATCH",
                  foreground=(_MATCH_COLOR if report.matched else _NO_MATCH_COLOR),
                  font=("Segoe UI", 14, "bold")).pack(pady=(4, 0))
        scale_note = calibration_scale_note(condition)
        if scale_note:
            ttk.Label(preview, text=scale_note, style=theme.HINT_LABEL_STYLE).pack()
        if condition.negate:
            ttk.Label(preview, text="(Negate is on -- the verdict is inverted; the score is not)",
                      style=theme.HINT_LABEL_STYLE).pack()

        btns = ttk.Frame(preview, padding=8)
        btns.pack()

        def test_again():
            pos = (preview.winfo_x(), preview.winfo_y())
            preview.destroy()
            self._show_test_match_result(condition, on_set_confidence, pos)

        ttk.Button(btns, text="Test Again", command=test_again).pack(side="left", padx=4)
        if on_set_confidence is not None and report.score is not None:
            suggested = max(0.01, min(0.99, round(report.score - 0.05, 2)))

            def set_confidence():
                on_set_confidence(suggested)
                preview.destroy()
            ttk.Button(btns, text=f"Set Confidence to {suggested:.2f}", command=set_confidence).pack(
                side="left", padx=4)
        ttk.Button(btns, text="OK", style=theme.ACCENT_BUTTON_STYLE, command=preview.destroy).pack(
            side="left", padx=4)
        if on_set_confidence is not None and report.score is not None:
            ttk.Label(preview, style=theme.HINT_LABEL_STYLE, wraplength=340, justify="center",
                      text="Use \"Set Confidence\" while the icon IS showing in the state you want to "
                           "match -- it sets Confidence just below this score.").pack(padx=8, pady=(0, 8))
        preview.bind("<Escape>", lambda _e: preview.destroy())

    _PREVIEW_MIN_SIDE = 64    # small icons are scaled up to at least this, so they're visible
    _PREVIEW_MAX_SIDE = 420   # large search areas are scaled down to fit

    def _add_preview_image(self, preview, parent, caption, image):
        w, h = image.size
        scale = 1.0
        if max(w, h) < self._PREVIEW_MIN_SIDE:
            scale = self._PREVIEW_MIN_SIDE / max(w, h, 1)
        elif max(w, h) > self._PREVIEW_MAX_SIDE:
            scale = self._PREVIEW_MAX_SIDE / max(w, h)
        if scale != 1.0:
            resample = Image.NEAREST if scale > 1 else Image.LANCZOS
            image = image.resize((max(1, round(w * scale)), max(1, round(h * scale))), resample)
        photo = ImageTk.PhotoImage(image)
        preview._images = getattr(preview, "_images", []) + [photo]  # keep references -- Tk drops them otherwise
        col = ttk.Frame(parent)
        col.pack(side="left", padx=8, anchor="n")
        ttk.Label(col, image=photo).pack()
        ttk.Label(col, text=caption, style=theme.HINT_LABEL_STYLE).pack(pady=(2, 0))

    @staticmethod
    def _add_color_swatch(parent, label, color):
        col = ttk.Frame(parent)
        col.pack(side="left", padx=8)
        swatch = tk.Canvas(col, width=50, height=50, highlightthickness=1)
        swatch.pack()
        if color is not None:
            swatch.create_rectangle(1, 1, 49, 49, fill="#%02x%02x%02x" % tuple(color), outline="")
        ttk.Label(col, text=f"{label}: {tuple(color) if color is not None else '?'}").pack(pady=(2, 0))

    @staticmethod
    def _add_score_bar(parent, score, threshold):
        """"Score 0.87 -- needs 0.90" plus a bar with the threshold marked."""
        ttk.Label(parent, text=f"Score {score:.2f}  --  needs {threshold:.2f} or higher").pack(pady=(0, 2))
        width, height = 260, 12
        bar = tk.Canvas(parent, width=width, height=height, highlightthickness=0,
                        bg=theme.PALETTE["list"])
        bar.pack(pady=(0, 4))
        fill = max(0.0, min(1.0, score))
        bar.create_rectangle(0, 0, width * fill, height, outline="",
                             fill=_MATCH_COLOR if score >= threshold else _NO_MATCH_COLOR)
        x = width * max(0.0, min(1.0, threshold))
        bar.create_line(x, 0, x, height, fill=theme.PALETTE["text"], width=2)

    # ---- Screen Grab Hotkey: arm-and-wait instead of capturing immediately -----
    # Lets the user switch to the game and take the screenshot with a global
    # hotkey once a transient icon is actually on screen.

    def _await_grab_hotkey_or_capture_now(self, capture_fn, on_cancel=None):
        """Runs `capture_fn` now, or, if a Screen Grab Hotkey is set, shows a
        waiting dialog and runs it when the hotkey fires. on_cancel runs if
        that dialog is cancelled."""
        hotkey = self.hotkey_manager.screen_grab_hotkey
        if not hotkey:
            capture_fn()
            return
        self._show_grab_waiting_dialog(hotkey, capture_fn, on_cancel)

    def _show_grab_waiting_dialog(self, hotkey: str, capture_fn, on_cancel=None):
        """Shows the "Waiting for Screen Grab" dialog and arms the hotkey.
        The main window stays up so the user can alt-tab to the game;
        grab_set() is local to this app, so alt-tabbing still works."""
        self._pending_grab_capture_fn = capture_fn
        self._pending_grab_cancel_fn = on_cancel
        dialog = tk.Toplevel(self)
        dialog.title(f"{theme.APP_TITLE} — Waiting for Screen Grab")
        dialog.transient(self)
        bg = ttk.Style().lookup("TFrame", "background")
        if bg:
            dialog.configure(bg=bg)
        frame = ttk.Frame(dialog, padding=16)
        frame.pack()
        ttk.Label(frame, justify="center",
                  text=f"Press {display_name(hotkey)} any time -- even with another\n"
                       "window focused -- to grab the screen.").pack(pady=(0, 8))
        ttk.Label(frame, text="Waiting...", style=theme.HINT_LABEL_STYLE).pack()
        ttk.Button(frame, text="Cancel", style=theme.DANGER_BUTTON_STYLE,
                   command=self._cancel_grab_wait).pack(pady=(12, 0))
        dialog.protocol("WM_DELETE_WINDOW", self._cancel_grab_wait)
        dialog.bind("<Escape>", lambda _e: self._cancel_grab_wait())
        self._grab_waiting_dialog = dialog
        dialog.grab_set()
        armed = self.hotkey_manager.arm_screen_grab(
            lambda: self.status_queue.put(("__screen_grab_fired__", None)))
        if not armed:
            # Shouldn't happen, but never leave a dialog that can't fire.
            self._pending_grab_capture_fn = None
            self._pending_grab_cancel_fn = None
            self._grab_waiting_dialog = None
            dialog.destroy()
            capture_fn()

    def _cancel_grab_wait(self):
        self.hotkey_manager.disarm_screen_grab()
        self._pending_grab_capture_fn = None
        on_cancel = getattr(self, "_pending_grab_cancel_fn", None)
        self._pending_grab_cancel_fn = None
        dialog = self._grab_waiting_dialog
        self._grab_waiting_dialog = None
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()
        if on_cancel is not None:
            on_cancel()

    def _on_screen_grab_hotkey_pressed(self, _payload):
        """Runs the deferred capture when the armed Screen Grab Hotkey fires
        (via the status queue). capture_fn hides the main window before the
        dialog is destroyed, which avoids a focus flash."""
        self.hotkey_manager.disarm_screen_grab()
        capture_fn = self._pending_grab_capture_fn
        self._pending_grab_capture_fn = None
        self._pending_grab_cancel_fn = None
        dialog = self._grab_waiting_dialog
        self._grab_waiting_dialog = None
        if capture_fn is not None:
            capture_fn()
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()

    # ---- Screen Grab Hotkey: configuring which key/button it is (Settings) -----

    def _set_screen_grab_settings_buttons_enabled(self, enabled: bool):
        """No-op if the (lazily created) Settings window doesn't exist."""
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.set_screen_grab_buttons_enabled(enabled)

    def _refresh_screen_grab_settings_label(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.refresh_screen_grab_label()

    def _on_bind_screen_grab_hotkey_clicked(self):
        if self._screen_grab_capture_busy:
            return
        self._maybe_show_no_gamepad_hint()
        self._screen_grab_capture_busy = True
        self._set_screen_grab_settings_buttons_enabled(False)
        threading.Thread(target=self._capture_screen_grab_hotkey_worker, daemon=True).start()

    def _capture_screen_grab_hotkey_worker(self):
        key = self.hotkey_manager.capture_next_key()
        self.status_queue.put(("__screen_grab_bind_captured__", key))

    def _on_screen_grab_hotkey_bind_captured(self, key: str):
        self._screen_grab_capture_busy = False
        self._set_screen_grab_settings_buttons_enabled(True)
        # See App._app_hotkey_conflict_refused -- panic key refused, others warned.
        if self._app_hotkey_conflict_refused(key, "Screen Grab Hotkey", {
                "the Start/Stop Hotkey": self.bot_toggle_hotkey}):
            return
        self.screen_grab_hotkey = key
        self.hotkey_manager.set_screen_grab_hotkey(key)
        self._persist_app_state()
        self._refresh_screen_grab_settings_label()

    def _on_map_screen_grab_hotkey_clicked(self):
        if self._screen_grab_capture_busy:
            return
        self._screen_grab_capture_busy = True
        self._set_screen_grab_settings_buttons_enabled(False)

        def on_close():
            self._screen_grab_capture_busy = False
            self._set_screen_grab_settings_buttons_enabled(True)
        ControllerMapWindow(
            self, self.controller_type, self._on_screen_grab_hotkey_bind_captured, on_close=on_close)

    def _on_unbind_screen_grab_hotkey_clicked(self):
        self.screen_grab_hotkey = None
        self.hotkey_manager.set_screen_grab_hotkey(None)
        self._persist_app_state()
        self._refresh_screen_grab_settings_label()
