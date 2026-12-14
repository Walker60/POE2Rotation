"""Small, generic composite widgets shared across the GUI package."""
import tkinter as tk
from tkinter import ttk

from poe2bot.gui import theme

_COLLAPSED_MARK = "▸"  # >
_EXPANDED_MARK = "▾"   # v


def make_scrollable_area(parent, *, horizontal: bool = False, padding: int = 0):
    """Scrollable frame (ttk has none): returns (canvas, body), where body is
    the frame to pack content into.

    With `horizontal`, adds a horizontal scrollbar and never shrinks body
    below its natural width; otherwise body tracks the canvas width.
    `padding` applies to body. The mouse wheel (<MouseWheel>, and
    <Button-4>/<Button-5> on X11) is bound only while the pointer is over
    the canvas."""
    container = ttk.Frame(parent)
    container.pack(fill="both", expand=True)
    canvas = tk.Canvas(container, highlightthickness=0, bd=0, bg=theme.PALETTE["bg"])
    vscroll = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vscroll.set)
    if horizontal:
        # Packed before the canvas so it sits flush against the bottom edge.
        hscroll = ttk.Scrollbar(container, orient="horizontal", command=canvas.xview)
        canvas.configure(xscrollcommand=hscroll.set)
        hscroll.pack(side="bottom", fill="x")
    vscroll.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    body = ttk.Frame(canvas, padding=padding)
    window_id = canvas.create_window((0, 0), window=body, anchor="nw")

    def _on_body_configure(_event):
        canvas.configure(scrollregion=canvas.bbox("all"))
    body.bind("<Configure>", _on_body_configure)

    def _on_canvas_configure(event):
        width = max(event.width, body.winfo_reqwidth()) if horizontal else event.width
        canvas.itemconfigure(window_id, width=width)
    canvas.bind("<Configure>", _on_canvas_configure)

    # bind_all also fires over nested widgets; skip ones that scroll
    # themselves so both don't scroll at once.
    def _scrolls_itself(widget) -> bool:
        return isinstance(widget, (ttk.Treeview, tk.Listbox, tk.Text)) or (
            isinstance(widget, tk.Canvas) and widget is not canvas)

    def _on_mousewheel(event):
        if not _scrolls_itself(event.widget):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_mousewheel_linux(event):
        if not _scrolls_itself(event.widget):
            canvas.yview_scroll(-1 if event.num == 4 else 1, "units")

    def _on_shift_mousewheel(event):
        if not _scrolls_itself(event.widget):
            canvas.xview_scroll(int(-1 * (event.delta / 120)), "units")

    def _bind_wheel(_event):
        canvas.bind_all("<MouseWheel>", _on_mousewheel)
        canvas.bind_all("<Button-4>", _on_mousewheel_linux)
        canvas.bind_all("<Button-5>", _on_mousewheel_linux)
        if horizontal:
            canvas.bind_all("<Shift-MouseWheel>", _on_shift_mousewheel)

    def _unbind_wheel(_event):
        canvas.unbind_all("<MouseWheel>")
        canvas.unbind_all("<Button-4>")
        canvas.unbind_all("<Button-5>")
        if horizontal:
            canvas.unbind_all("<Shift-MouseWheel>")
    canvas.bind("<Enter>", _bind_wheel)
    canvas.bind("<Leave>", _unbind_wheel)
    return canvas, body


class CollapsibleSection(ttk.Frame):
    """LabelFrame-like group whose body is shown/hidden by clicking its
    header. Put children in `.body`.

    `subtitle_var` shows a muted summary beside the title, visible while
    collapsed. `on_toggle(collapsed)` fires only on user clicks, not on
    set_collapsed().
    """

    def __init__(self, parent, title: str, *, padding=6, start_collapsed=False,
                 subtitle_var=None, on_toggle=None):
        super().__init__(parent)
        self._on_toggle = on_toggle
        self._collapsed = start_collapsed

        header = ttk.Frame(self, cursor="hand2")
        header.pack(fill="x")
        self._indicator_var = tk.StringVar()
        indicator = ttk.Label(header, textvariable=self._indicator_var, width=2, cursor="hand2",
                              foreground=theme.MUTED_COLOR)
        indicator.pack(side="left")
        title_label = ttk.Label(header, text=title, font=theme.heading_font(parent), cursor="hand2")
        title_label.pack(side="left")
        clickable = [header, indicator, title_label]
        if subtitle_var is not None:
            subtitle_label = ttk.Label(header, textvariable=subtitle_var, style=theme.HINT_LABEL_STYLE, cursor="hand2")
            subtitle_label.pack(side="left", padx=(8, 0))
            clickable.append(subtitle_label)
        for widget in clickable:
            widget.bind("<Button-1>", lambda _e: self._on_click())

        ttk.Separator(self, orient="horizontal").pack(fill="x", pady=(2, 0))

        self.body = ttk.Frame(self, padding=padding)
        self._apply_state()

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        self._apply_state()

    def _on_click(self) -> None:
        self.set_collapsed(not self._collapsed)
        if self._on_toggle is not None:
            self._on_toggle(self._collapsed)

    def _apply_state(self) -> None:
        if self._collapsed:
            self._indicator_var.set(_COLLAPSED_MARK)
            self.body.pack_forget()
        else:
            self._indicator_var.set(_EXPANDED_MARK)
            self.body.pack(fill="x")


class Tooltip:
    """Hover popup showing `text` after a short delay over `widget`."""

    _DELAY_MS = 450
    _WRAP = 360

    def __init__(self, widget, text: str):
        self._widget = widget
        self.text = text
        self._after_id = None
        self._popup = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self._widget.after(self._DELAY_MS, self._show)

    def _cancel(self):
        if self._after_id is not None:
            self._widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self):
        self._after_id = None
        if self._popup is not None or not self.text or not self._widget.winfo_viewable():
            return
        popup = tk.Toplevel(self._widget)
        popup._title_bar_styled = True  # borderless -- nothing for the theme hook to style
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        label = tk.Label(popup, text=self.text, justify="left", wraplength=self._WRAP,
                         bg=theme.PALETTE["menu"], fg=theme.PALETTE["text"],
                         bd=1, relief="solid", padx=8, pady=5)
        label.pack()
        x = self._widget.winfo_rootx()
        y = self._widget.winfo_rooty() + self._widget.winfo_height() + 4
        popup.geometry(f"+{x}+{y}")
        self._popup = popup

    def _hide(self, _event=None):
        self._cancel()
        if self._popup is not None:
            self._popup.destroy()
            self._popup = None
