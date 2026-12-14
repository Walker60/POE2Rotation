"""Log a warning once, then stay quiet until clear() is called."""


class WarnOnce:
    def __init__(self):
        self.already_warned = False

    def warn_once(self, log_fn) -> None:
        """Call log_fn() only on the first call since the last clear()."""
        if not self.already_warned:
            log_fn()
            self.already_warned = True

    def clear(self) -> None:
        self.already_warned = False
