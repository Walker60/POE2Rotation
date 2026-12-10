"""Central theming: the app's one ttk theme, the style names the rest of the
GUI uses, and the shared fonts.

The colors match PoE MultiTool's main window, which is Qt's "windows11"
style in dark mode: a #1e1e1e window, #2d2d2d lists, #2b2b2b buttons and
inputs, white text, grey hints, and the user's Windows accent color for
checkboxes, focus and selection (read from the registry the way Qt does,
see _windows_accent). The title bar is drawn dark by Windows itself (see
style_title_bar), as Qt asks it to for MultiTool.

There is a single dark theme (no light mode). It is built on ttk's "clam"
base, the stock theme that can be fully recoloured with plain
Style().configure() calls.

Custom styles layered on top:
  Accent.TButton       primary actions (accent-colored button)
  Danger.TButton       destructive actions (red text)
  Hint.TLabel          grey hint/help text
  Title.TLabel         bold section headings
  Footer.TLabel        small grey text (the version label)
  MenuBar.TFrame /
  MenuBar.TMenubutton  the in-window File menu bar
"""
import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

ACCENT_BUTTON_STYLE = "Accent.TButton"
DANGER_BUTTON_STYLE = "Danger.TButton"
HINT_LABEL_STYLE = "Hint.TLabel"
TITLE_LABEL_STYLE = "Title.TLabel"
FOOTER_LABEL_STYLE = "Footer.TLabel"
MENU_BAR_STYLE = "MenuBar.TFrame"
MENU_BUTTON_STYLE = "MenuBar.TMenubutton"

APP_TITLE = "POE2 Rotation Bot"
THEME_NAME = "multitool"

# Windows' own default accent (blue), used when the user's can't be read:
# (accent for dark backgrounds, base accent).
_DEFAULT_ACCENT = ("#60cdff", "#0078d4")


def _windows_accent():
    """(light accent, base accent) from the user's Windows accent color.
    AccentPalette holds 8 RGBA shades, lightest first; on a dark background
    Qt uses shade 1 ("AccentLight2") for checkboxes and focus lines and
    shade 3 (the accent itself) for highlights."""
    if sys.platform != "win32":
        return _DEFAULT_ACCENT
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as key:
            data, _type = winreg.QueryValueEx(key, "AccentPalette")
        shades = ["#%02x%02x%02x" % tuple(data[i * 4:i * 4 + 3]) for i in range(8)]
        return shades[1], shades[3]
    except (OSError, ValueError, TypeError, IndexError):
        return _DEFAULT_ACCENT


def _mix(color_a: str, color_b: str, amount: float) -> str:
    """color_a blended `amount` (0..1) of the way towards color_b."""
    a = [int(color_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(color_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


_ACCENT, _ACCENT_BASE = _windows_accent()

# Sampled from MultiTool's main window (Qt windows11 style, dark mode).
PALETTE = {
    "bg": "#1e1e1e",              # window, frames, menu bar
    "list": "#2d2d2d",            # list/tree background (MultiTool's tool list)
    "list_border": "#353535",
    "selected": "#393939",        # selected list row
    "control": "#2b2b2b",         # buttons, inputs, combo boxes
    "control_hover": "#323232",
    "control_pressed": "#272727",
    "control_border": "#3a3a3a",
    "group_border": "#5a5a5a",    # group box (LabelFrame) outline
    "menu": "#2c2c2c",            # popup menus and dropdown lists
    "text": "#ffffff",
    "hint": "#808080",            # MultiTool's color:gray hint labels
    "disabled": "#9d9d9d",
    "version": "#888888",         # MultiTool's version label
    "accent": _ACCENT,            # checkboxes, focus, selection marker
    "accent_base": _ACCENT_BASE,
    "accent_text": "#000000",     # text drawn on the accent color
    "danger": "#d9534f",          # MultiTool's error text
    "green": "#6bd48a",
    "amber": "#e0b04a",
    "blue": "#7fb4ff",
}
PALETTE["accent_hover"] = _mix(_ACCENT, "#ffffff", 0.12)
PALETTE["accent_pressed"] = _mix(_ACCENT, "#000000", 0.12)
PALETTE["drop_target"] = _mix(PALETTE["list"], _ACCENT, 0.25)

DANGER_COLOR = PALETTE["danger"]   # error text and destructive buttons
SUCCESS_COLOR = PALETTE["green"]
MUTED_COLOR = PALETTE["hint"]
ACCENT_COLOR = PALETTE["accent"]

_FONT_FAMILY = "Segoe UI" if sys.platform == "win32" else None

_heading_font = None
_title_font = None
_footer_font = None
_built = False


def colors():
    """(bg, fg, select_bg, select_fg) for plain tk widgets (tk.Toplevel,
    tk.Text, tk.PanedWindow, tk.Canvas) that ttk styles never reach."""
    p = PALETTE
    return p["bg"], p["text"], p["accent_base"], p["text"]


def _derived_font(root, size_delta=0, weight=None):
    base = tkfont.nametofont("TkDefaultFont", root=root)
    base_size = base.cget("size")
    # Negative sizes are pixels (common on Linux): grow away from zero there too.
    size = base_size + size_delta if base_size > 0 else base_size - size_delta
    return tkfont.Font(
        root=root, family=base.cget("family"), size=size,
        weight=weight or base.cget("weight"))


def heading_font(root):
    """Bold, +1pt default font: LabelFrame labels and collapsible section
    titles. Created lazily (a Font needs a live Tk) and cached."""
    global _heading_font
    if _heading_font is None:
        _heading_font = _derived_font(root, 1, "bold")
    return _heading_font


def title_font(root):
    global _title_font
    if _title_font is None:
        _title_font = _derived_font(root, 3, "bold")
    return _title_font


def footer_font(root):
    global _footer_font
    if _footer_font is None:
        _footer_font = _derived_font(root, -2)
    return _footer_font


def _apply_default_font(root) -> None:
    """Segoe UI everywhere on Windows, as in MultiTool. Elsewhere the
    platform default is kept."""
    if _FONT_FAMILY is None:
        return
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
        try:
            tkfont.nametofont(name, root=root).configure(family=_FONT_FAMILY)
        except tk.TclError:
            pass


def _ensure_theme(style: ttk.Style) -> None:
    """Registers the theme once (theme_create raises on a second call).
    Covers every ttk widget class the app uses."""
    global _built
    if _built:
        return
    p = PALETTE
    flat = {"lightcolor": p["control"], "darkcolor": p["control"]}
    style.theme_create(THEME_NAME, parent="clam", settings={
        ".": {"configure": {
            "background": p["bg"], "foreground": p["text"],
            "fieldbackground": p["control"], "troughcolor": p["bg"],
            "bordercolor": p["control_border"], "lightcolor": p["bg"], "darkcolor": p["bg"],
            "selectbackground": p["accent_base"], "selectforeground": p["text"],
            "insertcolor": p["text"], "focuscolor": p["accent"],
        }},
        "TFrame": {"configure": {"background": p["bg"]}},
        "TLabel": {"configure": {"background": p["bg"], "foreground": p["text"]}},
        "TLabelframe": {"configure": {"background": p["bg"], "bordercolor": p["group_border"],
                                      "lightcolor": p["group_border"], "darkcolor": p["group_border"],
                                      "borderwidth": 1, "relief": "solid"}},
        "TLabelframe.Label": {"configure": {"background": p["bg"], "foreground": p["text"]}},
        "TButton": {
            "configure": {"background": p["control"], "foreground": p["text"],
                          "bordercolor": p["control_border"], **flat,
                          "borderwidth": 1, "padding": (10, 4), "relief": "solid", "focuscolor": ""},
            "map": {"background": [("disabled", p["bg"]), ("pressed", p["control_pressed"]),
                                   ("active", p["control_hover"])],
                    "lightcolor": [("pressed", p["control_pressed"]), ("active", p["control_hover"])],
                    "darkcolor": [("pressed", p["control_pressed"]), ("active", p["control_hover"])],
                    "foreground": [("disabled", p["disabled"])],
                    "bordercolor": [("focus", p["accent"])]},
        },
        "Accent.TButton": {
            "configure": {"background": p["accent"], "foreground": p["accent_text"],
                          "bordercolor": p["accent"], "lightcolor": p["accent"], "darkcolor": p["accent"],
                          "borderwidth": 1, "padding": (10, 4), "relief": "solid", "focuscolor": ""},
            "map": {"background": [("disabled", p["control"]), ("pressed", p["accent_pressed"]),
                                   ("active", p["accent_hover"])],
                    "lightcolor": [("pressed", p["accent_pressed"]), ("active", p["accent_hover"])],
                    "darkcolor": [("pressed", p["accent_pressed"]), ("active", p["accent_hover"])],
                    "bordercolor": [("disabled", p["control_border"])],
                    "foreground": [("disabled", p["disabled"])]},
        },
        "TEntry": {
            "configure": {"fieldbackground": p["control"], "foreground": p["text"],
                          "insertcolor": p["text"], "bordercolor": p["control_border"], **flat,
                          "padding": 4},
            "map": {"bordercolor": [("invalid", p["danger"]), ("focus", p["accent"])],
                    "fieldbackground": [("invalid", "#3a2424"), ("focus", p["bg"]), ("disabled", p["bg"])],
                    "lightcolor": [("focus", p["bg"])], "darkcolor": [("focus", p["bg"])],
                    "foreground": [("disabled", p["disabled"])]},
        },
        "TCombobox": {
            "configure": {"fieldbackground": p["control"], "background": p["control"],
                          "foreground": p["text"], "arrowcolor": p["text"],
                          "bordercolor": p["control_border"], **flat, "padding": 4,
                          "selectbackground": p["control"], "selectforeground": p["text"]},
            "map": {"fieldbackground": [("readonly", p["control"]), ("disabled", p["bg"])],
                    "background": [("active", p["control_hover"])],
                    "foreground": [("disabled", p["disabled"])],
                    "arrowcolor": [("disabled", p["disabled"])],
                    "bordercolor": [("focus", p["accent"])]},
        },
        "TCheckbutton": {
            "configure": {"background": p["bg"], "foreground": p["text"], "focuscolor": "",
                          "indicatorbackground": p["control_pressed"], "indicatorforeground": p["accent_text"],
                          "upperbordercolor": p["disabled"], "lowerbordercolor": p["disabled"],
                          "indicatormargin": (0, 2, 8, 2)},
            "map": {"indicatorbackground": [("selected", p["accent"]), ("active", p["control_hover"])],
                    "upperbordercolor": [("selected", p["accent"])],
                    "lowerbordercolor": [("selected", p["accent"])],
                    "foreground": [("disabled", p["disabled"])],
                    "background": [("active", p["bg"])]},
        },
        "TRadiobutton": {
            "configure": {"background": p["bg"], "foreground": p["text"], "focuscolor": "",
                          "indicatorbackground": p["control_pressed"], "indicatorforeground": p["accent_text"],
                          "upperbordercolor": p["disabled"], "lowerbordercolor": p["disabled"],
                          "indicatormargin": (0, 2, 8, 2)},
            "map": {"indicatorbackground": [("selected", p["accent"]), ("active", p["control_hover"])],
                    "upperbordercolor": [("selected", p["accent"])],
                    "lowerbordercolor": [("selected", p["accent"])],
                    "foreground": [("disabled", p["disabled"])],
                    "background": [("active", p["bg"])]},
        },
        "TScrollbar": {
            "configure": {"background": p["control_border"], "troughcolor": p["bg"],
                          "bordercolor": p["bg"], "lightcolor": p["control_border"],
                          "darkcolor": p["control_border"], "arrowcolor": p["disabled"],
                          "relief": "flat", "arrowsize": 12},
            "map": {"background": [("active", p["group_border"])]},
        },
        "TSeparator": {"configure": {"background": p["list_border"]}},
        "TProgressbar": {"configure": {"background": p["accent"], "troughcolor": p["control"],
                                       "bordercolor": p["control_border"], "lightcolor": p["accent"],
                                       "darkcolor": p["accent"], "thickness": 6}},
        "Treeview": {
            "configure": {"background": p["list"], "fieldbackground": p["list"], "foreground": p["text"],
                          "bordercolor": p["list_border"], "lightcolor": p["list"], "darkcolor": p["list"],
                          "rowheight": 26},
            "map": {"background": [("selected", p["selected"])],
                    "foreground": [("selected", p["text"])]},
        },
        "Treeview.Heading": {
            "configure": {"background": p["list"], "foreground": p["hint"],
                          "bordercolor": p["list_border"], "lightcolor": p["list"], "darkcolor": p["list"],
                          "relief": "flat", "padding": (6, 4)},
            "map": {"background": [("active", p["selected"])], "foreground": [("active", p["text"])]},
        },
    })
    _built = True


def _configure_option_db(root) -> None:
    """Colours for plain-Tk pieces ttk.Style can't reach: the Combobox
    dropdown (an internal tk.Listbox) and every tk.Menu."""
    p = PALETTE
    root.option_add("*TCombobox*Listbox.background", p["menu"])
    root.option_add("*TCombobox*Listbox.foreground", p["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["selected"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["text"])
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    for option, value in _menu_options().items():
        root.option_add(f"*Menu.{option}", value)


def _menu_options() -> dict:
    p = PALETTE
    return {"background": p["menu"], "foreground": p["text"], "activeBackground": p["selected"],
            "activeForeground": p["text"], "disabledForeground": p["disabled"],
            "borderWidth": 1, "activeBorderWidth": 0, "relief": "flat"}


def menu_colors() -> dict:
    """Keyword arguments for a tk.Menu, for callers that colour one
    explicitly rather than relying on the option database."""
    return {k.lower(): v for k, v in _menu_options().items()}


def configure_custom_styles(root) -> None:
    style = ttk.Style(root)
    p = PALETTE
    style.configure(DANGER_BUTTON_STYLE, foreground=DANGER_COLOR)
    style.map(DANGER_BUTTON_STYLE, foreground=[("disabled", p["disabled"])])
    style.configure("TLabelframe.Label", font=heading_font(root))
    style.configure(HINT_LABEL_STYLE, foreground=p["hint"])
    style.configure(TITLE_LABEL_STYLE, foreground=p["text"], font=title_font(root))
    style.configure(FOOTER_LABEL_STYLE, foreground=p["version"], font=footer_font(root))
    style.configure(MENU_BAR_STYLE, background=p["bg"])
    style.configure(MENU_BUTTON_STYLE, background=p["bg"], foreground=p["text"],
                    borderwidth=0, relief="flat", padding=(8, 3), focuscolor="")
    style.map(MENU_BUTTON_STYLE, background=[("pressed", p["list"]), ("active", p["list"])])
    # No dropdown arrow: a menu-bar entry is just its label.
    style.layout(MENU_BUTTON_STYLE, [("Menubutton.border", {"sticky": "nswe", "children": [
        ("Menubutton.padding", {"sticky": "nswe", "children": [
            ("Menubutton.label", {"sticky": "nswe"})]})]})])


# DwmSetWindowAttribute attribute ids (dwmapi.h).
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19   # Windows 10 before 20H1


def style_title_bar(window) -> None:
    """Windows only: asks Windows to draw `window`'s title bar in its dark
    style, as Qt does for MultiTool. The title bar isn't part of Tk, so ttk
    styles never reach it. Does nothing where unsupported."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        if window.overrideredirect():
            return  # no title bar (the screen-region picker overlays)
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            return
        set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        set_attr.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        on = ctypes.c_int(1)
        if set_attr(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(on), ctypes.sizeof(on)) != 0:
            set_attr(hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, ctypes.byref(on), ctypes.sizeof(on))
    except Exception:
        pass


def _style_title_bar_on_map(event) -> None:
    widget = event.widget
    if isinstance(widget, (tk.Tk, tk.Toplevel)) and not getattr(widget, "_title_bar_styled", False):
        widget._title_bar_styled = True
        style_title_bar(widget)


def apply_theme(root) -> None:
    """Applies the app's theme. Call once, right after the root window is
    created and before any widget is built."""
    _apply_default_font(root)
    style = ttk.Style(root)
    _ensure_theme(style)
    style.theme_use(THEME_NAME)
    _configure_option_db(root)
    configure_custom_styles(root)
    root.configure(bg=PALETTE["bg"])
    # Every window (the root, Settings, dialogs, ...) gets a dark title bar
    # the first time it's shown.
    root.bind_all("<Map>", _style_title_bar_on_map, add="+")
    style_title_bar(root)
