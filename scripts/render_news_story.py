"""Photo-only 1080 × 1920 editorial cards for Telegram Stories."""
from argparse import ArgumentParser
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

W, H = 1080, 1920
CREAM, INK, RED, GRAY = "#f2eee5", "#141418", "#bd392f", "#60605b"


def font(size, bold=False):
    name = "DejaVuSans" + ("-Bold" if bold else "") + ".ttf"
    return ImageFont.truetype(name, size)


def wrap(draw, text, face, width):
    if "\n" in text:
        return [row for part in text.splitlines() for row in wrap(draw, part, face, width)]
    rows, current = [], ""
    for word in text.split():
        proposed = " ".join(filter(None, [current, word]))
        if current and draw.textlength(proposed, font=face) > width:
            rows.append(current)
            current = word
        else:
            current = proposed
    if current:
        rows.append(current)
    return rows


def render(photo, title, deck, category, date, credit, destination):
    # No stock-photo or blank fallback: no valid photo means no Story.
    with Image.open(photo) as src:
        if src.width * src.height > 50_000_000 or src.width < 480 or src.height < 320:
            raise ValueError("Photo unsuitable")
        photo = ImageOps.exif_transpose(src).convert("RGB")
        photo = ImageOps.fit(photo, (916, 610), Image.Resampling.LANCZOS)
    im = Image.new("RGB", (W, H), CREAM)
    d = ImageDraw.Draw(im)
    d.line((82, 240, 998, 240), fill=INK, width=3)
    d.text((82, 265), "ДУБАЙ", font=font(42, True), fill=INK, anchor="lt")
    d.text((998, 272), date.upper(), font=font(24, True), fill=INK, anchor="rt")
    d.text((84, 377), category.upper(), font=font(28, True), fill=RED, anchor="lt")
    for size in range(92, 46, -2):
        face = font(size, True)
        rows = wrap(d, title, face, 916)
        if len(rows) <= 3 and all(d.textlength(line,font=face)<=916 for line in rows):
            break
    if not rows or len(rows) > 3 or any(d.textlength(line,font=face)>916 for line in rows):
        raise ValueError("Headline too long")
    row_sep = min(int(size * 1.12), 98)
    for i, line in enumerate(rows):
        d.text((77, 435 + i * row_sep), line, font=face, fill=INK, anchor="lt")
    ypos = max(680, 435 + len(rows) * row_sep + 21)
    im.paste(photo,(82,ypos))
    d.text((86, ypos + 624), credit, font=font(22), fill=GRAY, anchor="lt")
    deck_y = ypos + 669
    face = font(35)
    deck_rows = wrap(d, deck, face, 915)
    if len(deck_rows) > 2:
        raise ValueError("Deck too long")
    for i, line in enumerate(deck_rows):
        d.text((82, deck_y+i*49), line, font=face, fill=INK, anchor="lt")
    d.rounded_rectangle((82, 1532, 998, 1620), radius=10, fill=INK)
    d.text((111, 1559), "Открыть пост", font=font(30, True), fill=CREAM, anchor="lt")
    d.text((971, 1551), "↗", font=font(36, True), fill=CREAM, anchor="rt")
    d.text((82, 1665), "@rudubainews", font=font(24), fill=GRAY, anchor="lt")
    Path(destination).parent.mkdir(parents=True, exist_ok=True)
    im.save(destination, "JPEG", quality=94, optimize=True)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    for name in ("photo","title","deck","category","date","credit","destination"):
        p.add_argument("--" + name, required=True)
    render(**vars(p.parse_args()))
