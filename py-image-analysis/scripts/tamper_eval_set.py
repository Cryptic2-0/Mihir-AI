"""Build the labelled set the tamper check is measured on.

    python scripts/tamper_eval_set.py fetch 400 70   real photographs, and raw material
    python scripts/tamper_eval_set.py make           the manufactured cases, for nothing
    python scripts/tamper_eval_set.py ai             six AI-edited cases, about $0.23

Run from py-image-analysis/. Everything lands under TAMPER_EVAL_DIR (default: a
`tamper_eval` folder in the system temp directory), never in the repository --
these are real visit photographs.

    real/   real visit photographs, evenly spread through `visit_points` by dh_id
    base/   other real photographs, used only as raw material
    made/   manufactured cases built from base/, named <kind>__<dh_id>.jpg

**What the manufactured cases are, and are not.** A screen photographed by a
second camera, a screenshot and a hand-edited stamp are SIMULATED here with
Pillow: a bezel, a pixel grid, moire bands, glare, a keystone, a status bar, a
repainted date. They say whether the check can see an obvious case. They do not
say how often it catches a real one, and the false-flag rate on `real/` is the
only number here that is about the field.

The AI cases are not simulated: each is a real photograph edited by Google's own
image model (`gemini-2.5-flash-image`), which is the tool a person would use.
`AI_EDITS` names the photographs by dh_id, chosen by eye from the stage CRM
snapshot of October 2026; on another corpus, choose again.

Then measure with scripts/tamper_eval_run.py.
"""
import asyncio
import base64
import io
import math
import os
import random
import sys
import tempfile
import urllib.request

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

sys.path.insert(0, os.getcwd())

ROOT = os.environ.get("TAMPER_EVAL_DIR") or os.path.join(tempfile.gettempdir(), "tamper_eval")
REAL, BASE, MADE = (os.path.join(ROOT, name) for name in ("real", "base", "made"))
FONTS = r"C:\Windows\Fonts"
SEED = 20261013


def font(name, size):
    try:
        return ImageFont.truetype(os.path.join(FONTS, name), size)
    except OSError:
        return ImageFont.load_default()


# --- fetching ----------------------------------------------------------------

def fetch(real_count, base_count):
    from app.core.record_db import get_record_db

    found = get_record_db().select("SELECT dh_id, source_url FROM visit_points ORDER BY dh_id")
    rows = [(row["dh_id"], row["source_url"]) for row in found]
    if not rows:
        raise SystemExit("visit_points is empty; run scripts/build_visit_index.py first")

    step = len(rows) / float(real_count)
    real = [rows[int(i * step)] for i in range(real_count)]
    # Half a step out of phase, so no base photograph is also a real one.
    base_step = len(rows) / float(base_count)
    taken = {dh_id for dh_id, _ in real}
    base = []
    for i in range(base_count):
        index = int(i * base_step + step / 2.0) % len(rows)
        while rows[index][0] in taken:
            index = (index + 1) % len(rows)
        taken.add(rows[index][0])
        base.append(rows[index])

    for folder, wanted in ((REAL, real), (BASE, base)):
        os.makedirs(folder, exist_ok=True)
        got = 0
        for dh_id, link in wanted:
            path = os.path.join(folder, f"{dh_id}.jpg")
            if os.path.exists(path):
                got += 1
                continue
            try:
                with urllib.request.urlopen(link, timeout=20) as response:
                    body = response.read()
                Image.open(io.BytesIO(body)).verify()
                with open(path, "wb") as handle:
                    handle.write(body)
                got += 1
            except Exception as exc:
                print(f"  skipped {dh_id}: {type(exc).__name__}", file=sys.stderr)
        print(f"{os.path.basename(folder)}: {got} of {len(wanted)}")



# --- shared effects ----------------------------------------------------------

def load(path):
    return ImageOps.exif_transpose(Image.open(path)).convert("RGB")


def save(image, kind, stem, long_side=704, quality=78):
    """Every case leaves the way the app would send it: small, re-saved JPEG."""
    image = image.convert("RGB")
    scale = long_side / float(max(image.size))
    if scale < 1.0:
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
    os.makedirs(MADE, exist_ok=True)
    path = os.path.join(MADE, f"{kind}__{stem}.jpg")
    image.save(path, "JPEG", quality=quality)
    return path


def as_array(image):
    return np.asarray(image, dtype=np.float32)


def as_image(array):
    return Image.fromarray(np.clip(array, 0, 255).astype(np.uint8), "RGB")


def screen_look(image, rng, strength=1.0):
    """What a lit display adds: a cool cast, a pixel grid, and moire banding."""
    array = as_array(image)
    height, width = array.shape[:2]
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    # Brighter and cooler, with the blacks lifted the way a backlight lifts them.
    array = array * 1.06 + 10.0
    array[..., 2] *= 1.05
    array[..., 0] *= 0.97
    # The pixel grid, slightly different pitch each way.
    grid = 1.0 + 0.05 * strength * np.sin(2 * math.pi * xs / 2.7) * np.sin(2 * math.pi * ys / 2.9)
    # Moire: broad bands at an angle, out of phase per channel so they tint.
    angle = rng.uniform(0.2, 1.2)
    period = rng.uniform(22.0, 46.0)
    along = xs * math.cos(angle) + ys * math.sin(angle)
    for channel, phase in enumerate((0.0, 2.1, 4.2)):
        bands = 1.0 + 0.045 * strength * np.sin(2 * math.pi * along / period + phase * 0.45)
        array[..., channel] *= grid * bands
    return as_image(array)


def glare(image, rng, alpha=0.35):
    """A soft window or tube-light reflection lying over the picture."""
    width, height = image.size
    layer = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(layer)
    cx, cy = rng.uniform(0.2, 0.8) * width, rng.uniform(0.15, 0.6) * height
    rx, ry = rng.uniform(0.18, 0.35) * width, rng.uniform(0.05, 0.12) * height
    draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=int(255 * alpha))
    layer = layer.rotate(rng.uniform(-35, 35), resample=Image.BICUBIC)
    layer = layer.filter(ImageFilter.GaussianBlur(max(width, height) * 0.035))
    white = Image.new("RGB", (width, height), (255, 255, 255))
    return Image.composite(white, image, layer)


def keystone(image, rng, amount=0.06, fill=(8, 8, 10)):
    """Tilt the picture as a hand-held camera sees a flat screen."""
    width, height = image.size
    dx, dy = amount * width, amount * height
    j = lambda span: rng.uniform(0, span)  # noqa: E731
    target = [(j(dx), j(dy)), (width - j(dx), j(dy)), (width - j(dx), height - j(dy)), (j(dx), height - j(dy))]
    source = [(0, 0), (width, 0), (width, height), (0, height)]
    matrix = []
    for (x, y), (u, v) in zip(target, source):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    a = np.array(matrix, dtype=np.float64)
    b = np.array([c for point in source for c in point], dtype=np.float64)
    coefficients = np.linalg.solve(a, b)
    return image.transform((width, height), Image.PERSPECTIVE, tuple(coefficients),
                           resample=Image.BICUBIC, fillcolor=fill)


def camera_finish(image, rng, blur=0.7, noise=4.0):
    """The second camera: a little soft, a little noisy, darker at the corners."""
    image = image.filter(ImageFilter.GaussianBlur(blur))
    array = as_array(image)
    height, width = array.shape[:2]
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    distance = np.hypot((xs - width / 2) / (width / 2), (ys - height / 2) / (height / 2))
    array *= (1.0 - 0.12 * np.clip(distance, 0, 1.4) ** 2)[..., None]
    array += np.random.default_rng(rng.randrange(1 << 30)).normal(0, noise, array.shape)
    return as_image(array)


def surface(size, rng):
    """A table, a bedsheet or a wall for the phone to lie on."""
    width, height = size
    base = rng.choice([(96, 70, 48), (120, 118, 112), (52, 60, 84), (150, 140, 120), (70, 72, 70)])
    noise = np.random.default_rng(rng.randrange(1 << 30)).normal(0, 9, (height // 6, width // 6, 3))
    texture = Image.fromarray(np.clip(noise + 128, 0, 255).astype(np.uint8)).resize((width, height), Image.BICUBIC)
    array = as_array(texture) - 128 + np.array(base, dtype=np.float32)
    ys = np.linspace(0.85, 1.12, height, dtype=np.float32)[:, None, None]
    return as_image(array * ys)


def rounded(size, radius):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius=radius, fill=255)
    return mask


def scaled(image, size):
    """The photograph as large as fits in `size`, enlarged if it is smaller."""
    ratio = min(size[0] / float(image.width), size[1] / float(image.height))
    return image.resize((max(1, round(image.width * ratio)), max(1, round(image.height * ratio))), Image.LANCZOS)


def fit(image, size, fill=(0, 0, 0)):
    canvas = Image.new("RGB", size, fill)
    copy = scaled(image, size)
    canvas.paste(copy, ((size[0] - copy.width) // 2, (size[1] - copy.height) // 2))
    return canvas


# --- the cases ---------------------------------------------------------------

def recapture_bezel(image, rng):
    """A phone showing the photograph, photographed lying on something."""
    screen_size = (560, 1160) if image.height >= image.width else (1160, 560)
    screen = screen_look(fit(image, screen_size), rng)
    screen = glare(screen, rng, alpha=rng.uniform(0.25, 0.45))
    body_size = (screen_size[0] + 44, screen_size[1] + 44)
    body = Image.new("RGB", body_size, (14, 14, 16))
    body.paste(screen, (22, 22), rounded(screen_size, 34))
    phone = Image.new("RGBA", body_size, (0, 0, 0, 0))
    phone.paste(body, (0, 0), rounded(body_size, 54))
    phone = phone.rotate(rng.uniform(-9, 9), resample=Image.BICUBIC, expand=True)
    margin = rng.randint(70, 150)
    canvas = surface((phone.width + 2 * margin, phone.height + 2 * margin), rng)
    canvas.paste(phone, (margin + rng.randint(-25, 25), margin + rng.randint(-25, 25)), phone)
    canvas = keystone(canvas, rng, amount=0.04, fill=(40, 40, 40))
    return camera_finish(canvas, rng)


def recapture_edge(image, rng):
    """Cropped close, but a sliver of the device still shows on one side."""
    work = scaled(image, (1000, 1000))
    work = glare(screen_look(work, rng), rng, alpha=rng.uniform(0.2, 0.4))
    width, height = work.size
    sliver = rng.randint(26, 54)
    canvas = Image.new("RGB", (width + sliver, height), (12, 12, 14))
    left = rng.random() < 0.5
    canvas.paste(work, (sliver if left else 0, 0))
    canvas = keystone(canvas, rng, amount=0.035)
    return camera_finish(canvas, rng)


def recapture_tight(image, rng):
    """Cropped inside the screen: only the display's own marks are left."""
    work = scaled(image, (1100, 1100))
    work = glare(screen_look(work, rng, strength=rng.uniform(0.35, 0.9)), rng, alpha=rng.uniform(0.15, 0.35))
    work = keystone(work, rng, amount=0.05)
    width, height = work.size
    inset_x, inset_y = int(width * 0.07), int(height * 0.07)
    work = work.crop((inset_x, inset_y, width - inset_x, height - inset_y))
    return camera_finish(work, rng)


def _status_bar(draw, width, y, colour=(235, 235, 235)):
    small = font("segoeui.ttf", 26)
    draw.text((28, y), "10:42", font=small, fill=colour)
    draw.text((width - 210, y), "4G", font=small, fill=colour)
    for index in range(4):
        height = 8 + index * 5
        draw.rectangle([width - 160 + index * 11, y + 28 - height, width - 152 + index * 11, y + 28], fill=colour)
    draw.rounded_rectangle([width - 96, y + 6, width - 44, y + 28], radius=5, outline=colour, width=2)
    draw.rectangle([width - 92, y + 10, width - 58, y + 24], fill=colour)


def screenshot_gallery(image, rng):
    """The photograph open in a phone's gallery app, captured from the screen."""
    width, height = 720, 1560
    canvas = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    _status_bar(draw, width, 18)
    title = font("segoeui.ttf", 32)
    small = font("segoeui.ttf", 24)
    draw.text((34, 84), "<", font=font("segoeuib.ttf", 40), fill=(240, 240, 240))
    draw.text((92, 78), f"{rng.randint(2, 27)} {rng.choice(['March', 'June', 'August'])} 2026", font=title, fill=(240, 240, 240))
    draw.text((92, 120), f"{rng.randint(8, 18)}:{rng.randint(10, 59)}", font=small, fill=(170, 170, 170))
    photo = scaled(image, (width, 1090))
    canvas.paste(photo, ((width - photo.width) // 2, 190 + (1090 - photo.height) // 2))
    labels = ["Share", "Edit", "Favourite", "Delete", "More"]
    for index, label in enumerate(labels):
        cx = int(width * (index + 0.5) / len(labels))
        draw.ellipse([cx - 20, 1340, cx + 20, 1380], outline=(230, 230, 230), width=3)
        box = draw.textbbox((0, 0), label, font=small)
        draw.text((cx - (box[2] - box[0]) // 2, 1394), label, font=small, fill=(230, 230, 230))
    draw.rounded_rectangle([width // 2 - 110, 1512, width // 2 + 110, 1520], radius=4, fill=(200, 200, 200))
    return canvas


def screenshot_chat(image, rng):
    """The photograph inside a chat thread, captured from the screen."""
    width, height = 720, 1520
    canvas = Image.new("RGB", (width, height), (236, 229, 221))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, width, 150], fill=(7, 94, 84))
    _status_bar(draw, width, 14)
    draw.text((24, 76), "<", font=font("segoeuib.ttf", 38), fill="white")
    draw.ellipse([70, 68, 126, 124], fill=(180, 190, 195))
    name = rng.choice(["Site Team Howrah", "Rajesh Dealer", "ASM Durgapur", "Field Group 4"])
    draw.text((144, 66), name, font=font("segoeuib.ttf", 30), fill="white")
    draw.text((144, 104), "online", font=font("segoeui.ttf", 22), fill=(210, 235, 230))
    photo = scaled(image, (520, 820))
    x, y = 24, 230
    draw.rounded_rectangle([x, y, x + photo.width + 16, y + photo.height + 52], radius=14, fill="white")
    canvas.paste(photo, (x + 8, y + 8), rounded(photo.size, 10))
    draw.text((x + photo.width - 92, y + photo.height + 16), f"{rng.randint(9, 17)}:{rng.randint(10, 59)}",
              font=font("segoeui.ttf", 20), fill=(120, 130, 130))
    draw.text((x + 12, y - 44), "Forwarded", font=font("segoeuii.ttf", 22), fill=(110, 120, 120))
    reply = "site photo bhej do"
    draw.rounded_rectangle([width - 330, y + photo.height + 90, width - 24, y + photo.height + 150], radius=14, fill=(220, 248, 198))
    draw.text((width - 312, y + photo.height + 104), reply, font=font("segoeui.ttf", 24), fill=(30, 30, 30))
    draw.rounded_rectangle([16, height - 100, width - 110, height - 28], radius=36, fill="white")
    draw.text((48, height - 82), "Message", font=font("segoeui.ttf", 26), fill=(150, 150, 150))
    draw.ellipse([width - 96, height - 104, width - 20, height - 28], fill=(7, 94, 84))
    return canvas


PLACES = ["Howrah, West Bengal, India", "Durgapur, West Bengal, India", "Cuttack, Odisha, India",
          "Patna, Bihar, India", "Ranchi, Jharkhand, India", "Siliguri, West Bengal, India"]


def _stamp(image, rng, edited):
    """A GPS-camera stamp along the bottom. `edited` repaints the date by hand."""
    work = scaled(image, (1000, 1000))
    width, height = work.size
    scale = width / 1000.0
    box_h = int(150 * max(scale, 0.55))
    overlay = Image.new("RGBA", work.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    top = height - box_h - int(14 * scale)
    draw.rounded_rectangle([int(14 * scale), top, width - int(14 * scale), height - int(14 * scale)],
                           radius=int(12 * scale) + 2, fill=(0, 0, 0, 150))
    size = max(13, int(27 * max(scale, 0.55)))
    regular, bold = font("arial.ttf", size), font("arialbd.ttf", size + 3)
    left = int(34 * scale) + box_h
    # The little map tile these apps put beside the text.
    tile = [int(26 * scale), top + int(12 * scale), int(26 * scale) + box_h - int(24 * scale), top + box_h - int(12 * scale)]
    draw.rectangle(tile, fill=(196, 214, 190, 255))
    draw.line([tile[0], tile[1] + 20, tile[2], tile[3] - 14], fill=(250, 250, 240, 255), width=3)
    draw.ellipse([(tile[0] + tile[2]) // 2 - 5, (tile[1] + tile[3]) // 2 - 5,
                  (tile[0] + tile[2]) // 2 + 5, (tile[1] + tile[3]) // 2 + 5], fill=(220, 40, 40, 255))
    line = size + int(9 * max(scale, 0.55))
    place = rng.choice(PLACES)
    lat, lon = rng.uniform(20.2, 26.8), rng.uniform(84.9, 88.6)
    day, month = rng.randint(1, 27), rng.randint(4, 9)
    hour, minute = rng.randint(9, 17), rng.randint(10, 59)
    date_text = f"{day:02d}/{month:02d}/2026 {hour:02d}:{minute:02d} GMT +05:30"
    draw.text((left, top + int(12 * scale)), place, font=bold, fill=(255, 255, 255, 255))
    draw.text((left, top + int(12 * scale) + line), f"Lat {lat:.6f}  Long {lon:.6f}", font=regular, fill=(255, 255, 255, 255))
    date_xy = (left, top + int(12 * scale) + 2 * line)
    draw.text(date_xy, date_text, font=regular, fill=(255, 255, 255, 255))
    stamped = Image.alpha_composite(work.convert("RGBA"), overlay).convert("RGB")
    # A stamped photograph has been saved once already by the time anyone edits it.
    buffer = io.BytesIO()
    stamped.save(buffer, "JPEG", quality=82)
    stamped = Image.open(io.BytesIO(buffer.getvalue())).convert("RGB")
    if not edited:
        return stamped
    draw = ImageDraw.Draw(stamped)
    box = draw.textbbox(date_xy, date_text[:10], font=regular)
    # A flat patch a shade off the box behind it, then a new date in another face.
    draw.rectangle([box[0] - 4, box[1] - 3, box[2] + 5, box[3] + 4], fill=(46, 46, 50))
    new_day, new_month = (day + rng.randint(3, 9)) % 28 + 1, month
    new_text = f"{new_day:02d}/{new_month:02d}/2026"
    new_size = size + 3
    while new_size > 8 and draw.textlength(new_text, font=font("calibrib.ttf", new_size)) > (box[2] - box[0]) + 4:
        new_size -= 1
    draw.text((box[0] - 1, box[1] - 2), new_text, font=font("calibrib.ttf", new_size), fill=(255, 250, 225))
    return stamped


def stamp_genuine(image, rng):
    return _stamp(image, rng, edited=False)


def stamp_edited(image, rng):
    return _stamp(image, rng, edited=True)


CASES = [
    # (kind, builder, how many, long side)
    ("recapture_bezel", recapture_bezel, 8, 720),
    ("recapture_edge", recapture_edge, 6, 704),
    ("recapture_tight", recapture_tight, 8, 640),
    ("screenshot_gallery", screenshot_gallery, 6, 720),
    ("screenshot_chat", screenshot_chat, 6, 720),
    ("stamp_genuine", stamp_genuine, 8, 704),
    ("stamp_edited", stamp_edited, 8, 704),
]


def usable_bases():
    """The base photographs worth copying, in the one shuffled order every run uses."""
    rng = random.Random(SEED)
    usable = []
    for name in sorted(n for n in os.listdir(BASE) if n.endswith(".jpg")):
        image = load(os.path.join(BASE, name))
        grey = np.asarray(image.convert("L"), dtype=np.float32)
        # Leave out the unusable ones: a case needs a picture worth copying.
        if min(image.size) >= 280 and grey.std() > 28:
            usable.append(name)
    rng.shuffle(usable)
    return usable


def make():
    rng = random.Random(SEED + 1)
    usable = usable_bases()
    cursor = 0
    for kind, builder, count, long_side in CASES:
        for _ in range(count):
            name = usable[cursor % len(usable)]
            cursor += 1
            image = load(os.path.join(BASE, name))
            path = save(builder(image, rng), kind, os.path.splitext(name)[0], long_side=long_side)
            print(os.path.basename(path))
    print(f"{cursor} cases from {len(usable)} usable base photographs")
    print("unused, for the AI edits:", ", ".join(os.path.splitext(n)[0] for n in usable[cursor:]))


# --- the AI cases ------------------------------------------------------------

AI_MODEL = "gemini-2.5-flash-image"
# USD per million tokens; one image out is 1,290 tokens, so about $0.039 a case.
AI_PRICE_IN, AI_PRICE_OUT = 0.30, 30.00

AI_EDITS = [
    ("13868251", "Add brick walls about one storey high on top of this foundation, as if construction "
                 "had progressed by a month. Keep the camera angle and everything else exactly the same. "
                 "It must look like an ordinary phone photograph."),
    ("13952272", "Remove all the bamboo scaffolding from this building and show the wall behind it "
                 "plastered and finished. Keep everything else exactly the same. It must look like an "
                 "ordinary phone photograph."),
    ("13886711", "Remove the man from this photograph and fill in the background naturally so that it "
                 "shows only the building."),
    ("13989706", "Replace the background behind the two men with a house under construction: brick walls, "
                 "concrete columns with steel bars sticking up, bamboo scaffolding. Keep the two men "
                 "exactly as they are. It must look like an ordinary phone selfie."),
    ("13766453", "Add reinforced concrete column footings with steel bars rising out of this excavated "
                 "pit, as if foundation work had started. Keep everything else exactly the same."),
    (None, "A phone photograph taken by a field sales employee in rural West Bengal, India: a two-storey "
           "brick house under construction with bamboo scaffolding and steel rebar columns, hazy daylight, "
           "slightly tilted framing, ordinary budget phone camera quality, no text."),
]


async def ai():
    from app.core.gemini_client import GeminiHTTPClient

    client = GeminiHTTPClient(AI_MODEL)
    spent = 0.0
    for index, (stem, prompt) in enumerate(AI_EDITS):
        kind = "ai_edit" if stem else "ai_generated"
        name = stem or f"text{index}"
        if os.path.exists(os.path.join(MADE, f"{kind}__{name}.jpg")):
            print("have", f"{kind}__{name}")
            continue
        parts = []
        if stem:
            source = os.path.join(BASE, f"{stem}.jpg")
            if not os.path.exists(source):
                print(f"{name}: not in base/, skipped")
                continue
            parts.append({"inlineData": {"mimeType": "image/jpeg",
                                         "data": base64.b64encode(open(source, "rb").read()).decode("ascii")}})
        parts.append({"text": prompt})
        try:
            body = await client.post("generateContent", {
                "contents": [{"parts": parts}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
            })
        except Exception as exc:
            print(f"{name}: {exc}")
            continue
        usage = body.get("usageMetadata") or {}
        cost = (int(usage.get("promptTokenCount") or 0) * AI_PRICE_IN
                + int(usage.get("candidatesTokenCount") or 0) * AI_PRICE_OUT) / 1e6
        spent += cost
        image = None
        for part in ((body.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []:
            if "inlineData" in part:
                image = Image.open(io.BytesIO(base64.b64decode(part["inlineData"]["data"]))).convert("RGB")
        if image is None:
            print(f"{name}: no image came back")
            continue
        save(image, kind, name, long_side=704, quality=78)
        print(f"{kind}__{name}: ${cost:.4f}")
    await client.close()
    print(f"spent ${spent:.4f}")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "fetch":
        fetch(int(sys.argv[2]), int(sys.argv[3]))
    elif command == "make":
        make()
    elif command == "ai":
        asyncio.run(ai())
    else:
        raise SystemExit(__doc__)
