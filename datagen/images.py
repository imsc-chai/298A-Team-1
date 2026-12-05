"""Photo-like images (receipts, flyers) for the multimodal part of the sandbox.

Every image gets its own randomly chosen design (layout, colours, sizes, paper,
background, tilt), so no two users' photos look alike. Images are rendered with
Pillow's built-in font (no system fonts), so output is identical on any machine.
The exact text drawn is kept as hidden ground truth (eval/image_truth.json),
because the validator cannot "see" images.
"""

from PIL import Image, ImageDraw, ImageFilter, ImageFont

INK = (30, 30, 30)
TABLES = [(118, 112, 104), (92, 104, 120), (140, 122, 98), (70, 74, 78), (160, 150, 135), (104, 128, 108)]

# flyer colour schemes: (paper, title colour, text colour, accent)
SCHEMES = [((255, 244, 214), (150, 40, 30), INK, (230, 120, 40)),
           ((232, 244, 255), (20, 60, 130), INK, (60, 130, 200)),
           ((240, 255, 236), (30, 100, 50), INK, (90, 170, 90)),
           ((40, 44, 60), (255, 210, 90), (240, 240, 240), (255, 150, 60)),
           ((255, 236, 244), (140, 30, 90), INK, (220, 90, 150)),
           ((250, 250, 250), (20, 20, 20), (50, 50, 50), (200, 30, 30))]


def _font(size):
    return ImageFont.load_default(size=size)


def _as_photo(page, rng, max_tilt=6.0):
    """Place the paper on a 'table', tilt it, add a soft shadow and a little blur."""
    table = rng.choice(TABLES)
    angle = rng.uniform(-max_tilt, max_tilt)
    rotated = page.convert("RGBA").rotate(angle, expand=True, resample=Image.BICUBIC)
    m = rng.randint(30, 70)
    bg = Image.new("RGBA", (rotated.width + 2 * m, rotated.height + 2 * m), table + (255,))
    shadow = Image.new("RGBA", rotated.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 90), mask=rotated.split()[3])
    off = rng.randint(4, 10)
    bg.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(6)), (m + off, m + off))
    bg.alpha_composite(rotated, (m, m))
    return bg.convert("RGB").filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.8)))


# =========================================================================== receipts
def receipt(rng, store, address, when, items, card_last4):
    """items: list of (name, price). Returns (image, text, total). TOTAL is always printed clearly."""
    total = round(sum(p for _, p in items), 2)
    style = rng.choice(["thermal", "wide", "boxed"])
    width = {"thermal": rng.randint(400, 470), "wide": rng.randint(580, 660), "boxed": rng.randint(500, 560)}[style]
    paper = rng.choice([(252, 252, 248), (250, 246, 236), (244, 244, 240), (255, 253, 245)])
    body = rng.randint(19, 24)
    big = body + rng.randint(6, 12)
    rno = f"#{rng.randint(1000, 9999)}-{rng.randint(10, 99)}"
    saved = round(rng.uniform(1.0, 6.0), 2)

    lines = []  # (text, kind)  kind: title | center | item | rule | bold | blank
    lines.append((store, "title"))
    lines.append((address, "center"))
    if rng.random() < 0.6:
        lines.append((f"Tel 555-01{rng.randint(10, 99)}", "center"))
    lines.append((when, "center"))
    lines.append((f"Receipt {rno}   Cashier {rng.choice(['Ana', 'Ben', 'Kai', 'Lu', 'Sam', 'Teo'])}", "center"))
    lines.append(("", "rule"))
    for name, price in items:
        qty = "" if rng.random() < 0.7 else "1 x "
        lines.append((f"{qty}{name}\t{price:.2f}", "item"))
    lines.append(("", "rule"))
    if rng.random() < 0.6:
        lines.append((f"SUBTOTAL\t{total:.2f}", "item"))
    lines.append((f"TOTAL\t{total:.2f}", "bold"))
    lines.append((f"VISA ****{card_last4}\t{total:.2f}", "item"))
    if rng.random() < 0.5:
        lines.append((f"You saved today\t{saved:.2f}", "item"))
    lines.append(("", "blank"))
    lines.append((rng.choice(["Thank you for shopping!", "THANK YOU - COME AGAIN", "Have a great holiday!"]), "center"))

    pad, gap = 28 if style == "thermal" else 40, rng.randint(6, 11)
    f_body, f_big, f_title = _font(body), _font(big), _font(big + 4)
    hfont = {"title": f_title, "bold": f_big}
    heights = [(hfont.get(k, f_body).getbbox("Ag")[3] + gap) if k != "rule" else gap * 2 for _, k in lines]
    page = Image.new("RGB", (width, pad * 2 + sum(heights)), paper)
    d = ImageDraw.Draw(page)
    if style == "boxed":
        d.rectangle([8, 8, width - 9, page.height - 9], outline=(120, 120, 120), width=2)
    y = pad
    for (text, kind), h in zip(lines, heights):
        f = hfont.get(kind, f_body)
        if kind == "rule":
            dash = "- " * (width // (body // 2 + 2)) if style == "thermal" else None
            if dash:
                d.text((pad, y), dash[: width // 9], fill=(110, 110, 110), font=_font(14))
            else:
                d.line([pad, y + gap, width - pad, y + gap], fill=(140, 140, 140), width=1)
        elif "\t" in text:
            left, right = text.split("\t")
            d.text((pad, y), left, fill=INK, font=f)
            d.text((width - pad - d.textlength(right, font=f), y), right, fill=INK, font=f)
        elif kind in ("title", "center"):
            d.text(((width - d.textlength(text, font=f)) / 2, y), text, fill=INK, font=f)
        y += h
    text = "\n".join(t.replace("\t", "  ") for t, k in lines if k not in ("rule", "blank"))
    # receipts tilt less: two columns (item | price) must stay on the same visual row
    return _as_photo(page, rng, max_tilt=1.0), text, total


# =========================================================================== flyers
def flyer(rng, title, info_lines, extra_lines):
    """Event poster with a random layout and colour scheme. info_lines = date, time, venue (must stay readable)."""
    paper, tcol, col, acc = rng.choice(SCHEMES)
    layout = rng.choice(["centered", "banner", "left", "boxed"])
    width = rng.randint(640, 820)
    t_size, i_size, e_size = rng.randint(38, 50), rng.randint(28, 34), rng.randint(20, 25)
    f_t, f_i, f_e = _font(t_size), _font(i_size), _font(e_size)

    # wrap a long title onto two lines
    words, title_lines, cur = title.split(), [], ""
    for wd in words:
        if f_t.getlength((cur + " " + wd).strip()) > width - 100 and cur:
            title_lines.append(cur)
            cur = wd
        else:
            cur = (cur + " " + wd).strip()
    title_lines.append(cur)

    rows = [(t, f_t, tcol) for t in title_lines] + [("", None, None)] + \
           [(t, f_i, col) for t in info_lines] + [("", None, None)] + [(t, f_e, col) for t in extra_lines]
    gap = rng.randint(10, 18)
    heights = [(f.getbbox("Ag")[3] + gap) if f else gap * 2 for _, f, _ in rows]
    top = 50 if layout != "banner" else 40
    height = top + sum(heights) + 60
    page = Image.new("RGB", (width, height), paper)
    d = ImageDraw.Draw(page)

    if layout == "banner":  # coloured band behind the title
        band_h = sum(heights[:len(title_lines)]) + 30
        d.rectangle([0, 0, width, top + band_h - 10], fill=acc)
        rows = [(t, f, (255, 255, 255) if i < len(title_lines) else c) for i, (t, f, c) in enumerate(rows)]
    elif layout == "boxed":
        d.rectangle([14, 14, width - 15, height - 15], outline=acc, width=6)
    else:  # decorative accent shapes
        for _ in range(rng.randint(2, 4)):  # only in the corners, never over the text
            r = rng.randint(15, 35)
            cx = rng.choice([rng.randint(-10, 25), rng.randint(width - 25, width + 10)])
            cy = rng.choice([rng.randint(-10, 15), rng.randint(height - 15, height + 10)])
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=acc)
    if layout == "left":
        d.rectangle([0, 0, 14, height], fill=acc)

    y = top
    for (text, f, c), h in zip(rows, heights):
        if f:
            x = 50 if layout == "left" else (width - d.textlength(text, font=f)) / 2
            d.text((x, y), text, fill=c, font=f)
        y += h
    text = "\n".join([title] + list(info_lines) + list(extra_lines))
    return _as_photo(page, rng), text
