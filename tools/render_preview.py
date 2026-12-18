r"""Render Pico screen layouts to PNG previews using the sim stubs.

Run:  python tools\render_preview.py   ->  tools\preview_*.png
Lets you eyeball the 320x240 layout without the hardware.
"""
import base64
import importlib.util
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "picosim", os.path.join(ROOT, "tools", "test_pico_sim.py"))
sim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sim)
pico = sim.pico

from PIL import Image, ImageDraw, ImageFont  # noqa: E402


def make_jpeg_bytes():
    img = Image.new("RGB", (96, 96))
    px = img.load()
    for y in range(96):
        for x in range(96):
            px[x, y] = (70 + x * 180 // 95, 60 + y * 120 // 95, 200 - y * 100 // 95)
    d = ImageDraw.Draw(img)
    d.ellipse([12, 12, 62, 62], fill=(255, 180, 0))
    d.rectangle([52, 54, 90, 90], fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def instrument(display):
    orig_set_pen = display.set_pen
    orig_set_clip = display.set_clip
    orig_remove_clip = display.remove_clip

    def set_pen(pen):
        display.calls.append(("set_pen", pen))
        return orig_set_pen(pen)

    def set_clip(*a):
        display.calls.append(("clip", a))
        return orig_set_clip(*a)

    def remove_clip():
        display.calls.append(("clipoff",))
        return orig_remove_clip()

    display.set_pen = set_pen
    display.set_clip = set_clip
    display.remove_clip = remove_clip


def pen_rgb(pen, default=(255, 255, 255)):
    if isinstance(pen, tuple) and len(pen) == 3:
        return pen
    return default


def render(calls, art_jpeg, out_path):
    img = Image.new("RGB", (320, 240), (14, 14, 22))
    dr = ImageDraw.Draw(img)
    pen = (255, 255, 255)
    clip = None
    fonts = {}
    for call in calls:
        kind = call[0]
        if kind == "set_pen":
            pen = pen_rgb(call[1], pen)
        elif kind == "clear":
            dr.rectangle([0, 0, 319, 239], fill=pen)
        elif kind == "rect":
            _, x, y, w, h = call
            if w > 0 and h > 0:
                dr.rectangle([x, y, x + w - 1, y + h - 1], fill=pen)
        elif kind == "circle":
            _, x, y, r = call
            dr.ellipse([x - r, y - r, x + r, y + r], fill=pen)
        elif kind == "polygon":
            dr.polygon(list(call[1]), fill=pen)
        elif kind == "clip":
            clip = call[1]
        elif kind == "clipoff":
            clip = None
        elif kind == "text":
            _, text, x, y, scale = call
            size = max(8, int(8 * scale))
            if size not in fonts:
                try:
                    fonts[size] = ImageFont.load_default(size=size)
                except Exception:
                    fonts[size] = ImageFont.load_default()
            if clip:
                cx, cy, cw, ch = clip
                layer = Image.new("RGB", (320, 240))
                ld = ImageDraw.Draw(layer)
                ld.text((x, y), str(text), fill=pen, font=fonts[size])
                region = layer.crop((cx, cy, cx + cw, cy + ch))
                img.paste(region, (cx, cy))
                dr = ImageDraw.Draw(img)
            else:
                dr.text((x, y), str(text), fill=pen, font=fonts[size])
        elif kind == "jpegdecode":
            _, _n, x, y = call
            if art_jpeg:
                art = Image.open(io.BytesIO(art_jpeg)).convert("RGB")
                img.paste(art, (x, y))
                dr = ImageDraw.Draw(img)
    img = img.resize((960, 720), Image.NEAREST)
    img.save(out_path)
    print("wrote", out_path)


def scenario(name, state_over, with_art=False):
    pico.LEVELS_DISP = [0.0] * 16
    pico.LEVELS_PEAK = [0.0] * 16
    pico.LEVEL_DISP[0] = 0.0
    pico._jpeg = None
    sim.JPEGStub.instances.clear()
    st = sim.sample_state(**state_over)
    pico.update_state(st)
    art = make_jpeg_bytes() if with_art else None
    if with_art:
        ok = pico.apply_art({"art_id": "prev1",
                             "art_b64": base64.b64encode(art).decode()})
        assert ok, "apply_art failed"
    instrument(pico.display)
    pico.display.calls.clear()
    now = 100000
    pico.draw_screen(now)
    pico.draw_screen(now + 200)  # second frame: smoothing closer to targets
    render(list(pico.display.calls), art, os.path.join(ROOT, "tools", name))


def main():
    scenario("preview_playing_art.png", dict(
        levels=[0.9, 0.75, 0.6, 0.85, 0.5, 0.95, 0.4, 0.65, 0.8, 0.45,
                0.7, 0.55, 0.9, 0.35, 0.6, 0.5],
        level=0.8, audio=True, art_id="prev1",
        accent=[255, 120, 40]), with_art=True)
    scenario("preview_playing_ambient.png", dict(
        title="Midnight City", artist="M83", album="Hurry Up, We're Dreaming",
        levels=[0.5, 0.9, 0.4, 0.7, 0.95, 0.3, 0.8, 0.6, 0.45, 0.85,
                0.55, 0.75, 0.35, 0.65, 0.9, 0.5],
        level=0.65, audio=True, art_id=None,
        accent=[150, 80, 255]), with_art=False)
    scenario("preview_paused.png", dict(
        playing=False, status="paused",
        levels=[0.0] * 16, level=0.0, audio=True, art_id=None,
        accent=[255, 64, 64]), with_art=False)


if __name__ == "__main__":
    main()
