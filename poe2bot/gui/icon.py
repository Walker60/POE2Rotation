"""The app's window/taskbar icon, drawn in code in PoE MultiTool's style: a
dark rounded square with a gold outline and a bold gold letter. Drawn with
Pillow at 4x size and scaled down, so edges are anti-aliased."""
from PIL import Image, ImageDraw, ImageFont, ImageTk

from poe2bot.log_setup import get_logger

log = get_logger()

_LETTER = "R"
# PoE MultiTool's own icon colors (its app.py): dark tile, gold outline and letter.
_TILE = "#1c1f24"
_GOLD = "#f2d27a"
_SCALE = 4
_BOLD_FONTS = ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf")


def _load_font(size: int):
    for name in _BOLD_FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 has no sized default font
        return ImageFont.load_default()


def render(size: int = 64) -> Image.Image:
    big = size * _SCALE
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    inset = 2 * _SCALE
    radius = round(big * 12 / 64)
    draw.rounded_rectangle(
        (inset, inset, big - 1 - inset, big - 1 - inset), radius=radius,
        fill=_TILE, outline=_GOLD, width=2 * _SCALE)
    font = _load_font(round(big * 35 / 64))
    draw.text((big / 2, big / 2), _LETTER, font=font, fill=_GOLD, anchor="mm")
    return img.resize((size, size), Image.LANCZOS)


def set_app_icon(root):
    """Sets the icon on `root` and, as the default, on every Toplevel.
    Returns the PhotoImages so the caller can keep them alive (Tk drops an
    image once Python garbage-collects it). Never raises: a missing icon
    isn't worth failing startup over."""
    try:
        images = [ImageTk.PhotoImage(render(s), master=root) for s in (16, 32, 64)]
        root.iconphoto(True, *reversed(images))
        return images
    except Exception:
        log.exception("Could not set the window icon")
        return None
