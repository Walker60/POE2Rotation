"""Central theming: the app's one ttk theme, the style names the rest of the
GUI uses, and the shared fonts.

The look matches PoE MultiTool's overlays: charcoal backgrounds, thin grey
borders, light grey text and gold (#f2d27a) for headings, focus and selection.
There is a single dark theme (no light mode). It is built on ttk's "clam"
base, the stock theme that can be fully recoloured with plain
Style().configure() calls.

Custom styles layered on top:
  Accent.TButton  primary actions (gold text, like MultiTool's "Trade" button)
  Danger.TButton  destructive actions (red text)
  Hint.TLabel     muted grey hint/help text
  Title.TLabel    gold section headings
  Footer.TLabel   small muted text (the version label)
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

APP_TITLE = "POE2 Rotation Bot"
THEME_NAME = "multitool"

# PoE MultiTool's overlay palette (see MultiTool's tools/economy/ui.py).
PALETTE = {
    "bg": "#121418",          # window / frame background
    "card": "#1a1d22",        # raised rows, headings
    "menu": "#1c1f24",        # menus, buttons, popups
    "field": "#101215",       # inputs
    "grid": "#2c3139",        # hover, selection, light borders
    "border": "#3a3f47",      # frame borders, scrollbar thumb
    "field_border": "#343a43",
    "control_border": "#4a515c",
    "raised": "#2a2f37",      # accent button background
    "text": "#e6e9ee",
    "label": "#d9dde3",
    "button_text": "#c9ced6",
    "muted": "#8a8f98",
    "gold": "#f2d27a",
    "gold_dim": "#5a4f2a",
    "gold_bg": "#1f1d17",
    "green": "#6bd48a",
    "red": "#e08a8a",
    "amber": "#e0b04a",
    "blue": "#7fb4ff",
}

DANGER_COLOR = PALETTE["red"]    # error text and destructive buttons
SUCCESS_COLOR = PALETTE["green"]
MUTED_COLOR = PALETTE["muted"]
ACCENT_COLOR = PALETTE["gold"]

_FONT_FAMILY = "Segoe UI" if sys.platform == "win32" else None

_heading_font = None
_title_font = None
_footer_font = None
_built = False


def colors():
    """(bg, fg, select_bg, select_fg) for plain tk widgets (tk.Toplevel,
    tk.Text, tk.PanedWindow, tk.Canvas) that ttk styles never reach."""
    p = PALETTE
    return p["bg"], p["label"], p["grid"], p["gold"]


def _derived_font(root, size_delta=0, weight=None):
    base = tkfont.nametofont("TkDefaultFont", root=root)
    return tkfont.Font(
        root=root, family=base.cget("family"), size=base.cget("size") + size_delta,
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
        _footer_font = _derived_font(root, -1)
    return _footer_font


def _apply_default_font(root) -> None:
    """Segoe UI everywhere on Windows, MultiTool's font. Elsewhere the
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
    button_map = {
        "background": [("disabled", p["bg"]), ("pressed", p["border"]), ("active", p["grid"])],
        "foreground": [("disabled", p["muted"])],
        "bordercolor": [("focus", p["gold_dim"])],
    }
    style.theme_create(THEME_NAME, parent="clam", settings={
        ".": {"configure": {
            "background": p["bg"], "foreground": p["label"],
            "fieldbackground": p["field"], "troughcolor": p["bg"],
            "bordercolor": p["border"], "lightcolor": p["bg"], "darkcolor": p["bg"],
            "selectbackground": p["grid"], "selectforeground": p["gold"],
            "insertcolor": p["text"], "focuscolor": p["gold"],
        }},
        "TFrame": {"configure": {"background": p["bg"]}},
        "TLabel": {"configure": {"background": p["bg"], "foreground": p["label"]}},
        "TLabelframe": {"configure": {"background": p["bg"], "bordercolor": p["border"],
                                      "lightcolor": p["bg"], "darkcolor": p["bg"]}},
        "TLabelframe.Label": {"configure": {"background": p["bg"], "foreground": p["gold"]}},
        "TButton": {
            "configure": {"background": p["menu"], "foreground": p["button_text"],
                          "bordercolor": p["control_border"], "lightcolor": p["menu"],
                          "darkcolor": p["menu"], "borderwidth": 1, "padding": (10, 4),
                          "relief": "solid", "focuscolor": ""},
            "map": button_map,
        },
        "Accent.TButton": {
            "configure": {"background": p["raised"], "foreground": p["gold"],
                          "bordercolor": p["control_border"], "lightcolor": p["raised"],
                          "darkcolor": p["raised"], "borderwidth": 1, "padding": (10, 4),
                          "relief": "solid", "focuscolor": ""},
            "map": {**button_map, "bordercolor": [("active", p["gold_dim"]), ("focus", p["gold_dim"])]},
        },
        "TEntry": {
            "configure": {"fieldbackground": p["field"], "foreground": p["text"],
                          "insertcolor": p["text"], "bordercolor": p["field_border"],
                          "lightcolor": p["field"], "darkcolor": p["field"], "padding": 4},
            "map": {"bordercolor": [("invalid", p["red"]), ("focus", p["gold"])],
                    "lightcolor": [("focus", p["field"])],
                    "fieldbackground": [("invalid", "#2a1a1a"), ("disabled", p["bg"])],
                    "foreground": [("disabled", p["muted"])]},
        },
        "TCombobox": {
            "configure": {"fieldbackground": p["field"], "background": p["menu"],
                          "foreground": p["text"], "arrowcolor": p["button_text"],
                          "bordercolor": p["field_border"], "lightcolor": p["field"],
                          "darkcolor": p["field"], "padding": 4,
                          "selectbackground": p["field"], "selectforeground": p["text"]},
            "map": {"fieldbackground": [("readonly", p["field"]), ("disabled", p["bg"])],
                    "background": [("active", p["grid"])],
                    "foreground": [("disabled", p["muted"])],
                    "arrowcolor": [("active", p["gold"])],
                    "bordercolor": [("focus", p["gold"])]},
        },
        "TCheckbutton": {
            "configure": {"background": p["bg"], "foreground": p["label"], "focuscolor": "",
                          "indicatorbackground": p["field"], "indicatorforeground": p["bg"],
                          "indicatorcolor": p["field"], "upperbordercolor": p["control_border"],
                          "lowerbordercolor": p["control_border"], "indicatormargin": (0, 2, 8, 2)},
            "map": {"indicatorcolor": [("selected", p["gold"])],
                    "indicatorbackground": [("selected", p["gold"])],
                    "foreground": [("disabled", p["muted"])],
                    "background": [("active", p["bg"])]},
        },
        "TRadiobutton": {
            "configure": {"background": p["bg"], "foreground": p["label"], "focuscolor": "",
                          "indicatorbackground": p["field"], "indicatorforeground": p["bg"],
                          "indicatorcolor": p["field"], "upperbordercolor": p["control_border"],
                          "lowerbordercolor": p["control_border"], "indicatormargin": (0, 2, 8, 2)},
            "map": {"indicatorcolor": [("selected", p["gold"])],
                    "indicatorbackground": [("selected", p["gold"])],
                    "foreground": [("disabled", p["muted"])],
                    "background": [("active", p["bg"])]},
        },
        "TScrollbar": {
            "configure": {"background": p["border"], "troughcolor": p["bg"],
                          "bordercolor": p["bg"], "lightcolor": p["border"], "darkcolor": p["border"],
                          "arrowcolor": p["muted"], "relief": "flat", "arrowsize": 12},
            "map": {"background": [("active", p["control_border"])]},
        },
        "TSeparator": {"configure": {"background": p["grid"]}},
        "TProgressbar": {"configure": {"background": p["gold"], "troughcolor": p["field"],
                                       "bordercolor": p["field_border"], "lightcolor": p["gold"],
                                       "darkcolor": p["gold"], "thickness": 8}},
        "Treeview": {
            "configure": {"background": p["bg"], "fieldbackground": p["bg"], "foreground": p["label"],
                          "bordercolor": p["grid"], "lightcolor": p["bg"], "darkcolor": p["bg"],
                          "rowheight": 24},
            "map": {"background": [("selected", p["grid"])],
                    "foreground": [("selected", p["gold"])]},
        },
        "Treeview.Heading": {
            "configure": {"background": p["card"], "foreground": p["muted"],
                          "bordercolor": p["grid"], "lightcolor": p["card"], "darkcolor": p["card"],
                          "relief": "flat", "padding": (6, 4)},
            "map": {"background": [("active", p["grid"])], "foreground": [("active", p["gold"])]},
        },
    })
    _built = True


def _configure_option_db(root) -> None:
    """Colours for plain-Tk pieces ttk.Style can't reach: the Combobox
    dropdown (an internal tk.Listbox) and every tk.Menu (right-click menus,
    and the menubar where the platform lets Tk colour it)."""
    p = PALETTE
    root.option_add("*TCombobox*Listbox.background", p["menu"])
    root.option_add("*TCombobox*Listbox.foreground", p["label"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["grid"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["gold"])
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    root.option_add("*Menu.background", p["menu"])
    root.option_add("*Menu.foreground", p["label"])
    root.option_add("*Menu.activeBackground", p["grid"])
    root.option_add("*Menu.activeForeground", p["gold"])
    root.option_add("*Menu.disabledForeground", p["muted"])
    root.option_add("*Menu.borderWidth", 1)
    root.option_add("*Menu.activeBorderWidth", 0)
    root.option_add("*Menu.relief", "flat")


def menu_colors() -> dict:
    """Keyword arguments for a tk.Menu, for callers that colour one
    explicitly rather than relying on the option database."""
    p = PALETTE
    return {"bg": p["menu"], "fg": p["label"], "activebackground": p["grid"],
            "activeforeground": p["gold"], "disabledforeground": p["muted"],
            "bd": 1, "activeborderwidth": 0, "relief": "flat"}


def configure_custom_styles(root) -> None:
    style = ttk.Style(root)
    p = PALETTE
    style.configure(DANGER_BUTTON_STYLE, foreground=DANGER_COLOR)
    style.map(DANGER_BUTTON_STYLE, foreground=[("disabled", p["muted"])])
    style.configure(ACCENT_BUTTON_STYLE, font=heading_font(root))
    style.configure("TLabelframe.Label", font=heading_font(root))
    style.configure(HINT_LABEL_STYLE, foreground=p["muted"])
    style.configure(TITLE_LABEL_STYLE, foreground=p["gold"], font=title_font(root))
    style.configure(FOOTER_LABEL_STYLE, foreground=p["muted"], font=footer_font(root))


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
