import ctypes
import sys


def _enable_dpi_awareness():
    """Must run before poe2bot.gui is imported and before any Tk window exists.
    DPI awareness changes how Win32 reports coordinates process-wide, so setting
    it first (per-monitor) keeps Tk's coordinates consistent with raw screen-pixel
    math above 100% scaling, regardless of what other imports might do."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except AttributeError:
            pass  # very old Windows -- nothing to do


_enable_dpi_awareness()

from tkinter import messagebox

from poe2bot import log_setup, updater
from poe2bot.gui import App
from poe2bot.log_setup import get_logger


def main():
    # Backstop for a poe2bot.old a previous update didn't finish removing;
    # a no-op otherwise.
    updater.cleanup_stale_update()
    log = get_logger()
    e = log_setup.file_logging_error
    if e is not None:
        messagebox.showerror(
            "Failed to start",
            "Could not set up logging (the logs folder or log file may be unwritable, "
            "locked by another running copy of this app, or the disk may be full).\n\n"
            f"Details: {e}")
        return
    log.info("Starting POE2 Rotation Bot")
    try:
        app = App()
    except OSError as e:
        messagebox.showerror(
            "Failed to start",
            "Could not register global hotkeys.\n\n"
            "If Path of Exile 2 (or its launcher) runs elevated, this app needs to "
            "run as Administrator too -- Windows blocks a lower-privilege process "
            "from sending input to an elevated window.\n\n"
            f"Details: {e}")
        log.error(f"Failed to start: {e}")
        return
    app.mainloop()


if __name__ == "__main__":
    main()
