import threading

import keyboard

from poe2bot import controller, updater
from poe2bot.gui import dialogs as messagebox


class UpdaterMixin:
    """Check for, install and restart into updates (packaged Windows and
    Linux builds; see updater.IS_SUPPORTED). Work runs on worker threads
    and reports back via status_queue. Mixed into App."""

    # True from "Check for Updates" until the check and any download finish.
    # Not just the button state: reopening Settings rebuilds the button enabled,
    # and two concurrent downloads would both rename the install directory.
    _update_busy = False

    def _on_check_for_updates_clicked(self):
        if self._update_busy:
            messagebox.showinfo("Update in progress", "An update check or download is already running.",
                                parent=self._update_dialog_parent())
            return
        self._update_busy = True
        self._set_update_button_state("disabled", "Checking...")
        threading.Thread(target=self._check_for_updates_worker, daemon=True).start()

    def _check_for_updates_worker(self):
        try:
            info = updater.check_for_update()
        except updater.UpdateCheckFailed as e:
            self.status_queue.put(("__update_check_failed__", str(e)))
            return
        except Exception as e:  # anything unexpected must still re-enable the button
            self.status_queue.put(("__update_check_failed__", f"{type(e).__name__}: {e}"))
            return
        self.status_queue.put(("__update_check_done__", info))

    def _on_update_check_failed(self, message: str):
        self._update_busy = False
        self._set_update_button_state("normal", "Check for Updates...")
        messagebox.showerror("Update check failed", message, parent=self._update_dialog_parent())

    def _on_update_check_done(self, info):
        self._set_update_button_state("normal", "Check for Updates...")
        if info is None:
            self._update_busy = False
            messagebox.showinfo(
                "Up to date", f"You're running the latest version ({updater.current_version()}).",
                parent=self._update_dialog_parent())
            return
        if not messagebox.askyesno(
                "Update available",
                f"Version {info.version} is available (you have {updater.current_version()}).\n\n"
                f"Download and install it now? The app will need to restart afterward.",
                parent=self._update_dialog_parent()):
            self._update_busy = False
            return
        self._set_update_button_state("disabled", "Downloading...")
        threading.Thread(target=self._install_update_worker, args=(info,), daemon=True).start()

    def _install_update_worker(self, info):
        def progress(message, fraction=None):
            self.status_queue.put(("__update_install_progress__", (message, fraction)))
        try:
            updater.download_and_install(info, progress_callback=progress)
        except Exception as e:
            self.status_queue.put(("__update_install_failed__", str(e)))
            return
        self.status_queue.put(("__update_install_done__", info.version))

    def _on_update_install_progress(self, payload):
        message, fraction = payload
        self._set_update_button_state("disabled", message)
        self._set_update_progress(fraction)

    def _on_update_install_failed(self, message: str):
        self._update_busy = False
        self._set_update_button_state("normal", "Check for Updates...")
        self._set_update_progress(None)
        messagebox.showerror("Update failed", f"Could not install the update:\n{message}",
                              parent=self._update_dialog_parent())

    def _on_update_install_done(self, version: str):
        self._update_busy = False
        self._set_update_button_state("normal", "Check for Updates...")
        self._set_update_progress(None)
        if not messagebox.askyesno(
                "Update installed",
                f"Version {version} has been downloaded. Restart now to use it?\n\n"
                f"(If you restart later instead, it's applied the next time you close the app.)",
                parent=self._update_dialog_parent()):
            return
        # _on_close's cleanup, minus destroy(), so a failed exec can still show
        # an error. Flush first: the restart copies user data into the new build.
        self._flush_pending_autosave()
        self.rotation_manager.stop_all()
        self.rotation_manager.join_all()
        keyboard.unhook_all()
        controller.release_all()
        try:
            updater.restart_into_new_version()
        except OSError as e:
            messagebox.showerror(
                "Restart failed",
                f"The update installed, but couldn't restart automatically:\n{e}\n\n"
                f"Please close and reopen the app yourself.",
                parent=self._update_dialog_parent())

    def _set_update_button_state(self, state: str, text: str):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.set_update_button_state(state, text)

    def _set_update_progress(self, fraction: "float | None"):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.set_update_progress(fraction)

    def _update_dialog_parent(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            return self.settings_window
        return None
