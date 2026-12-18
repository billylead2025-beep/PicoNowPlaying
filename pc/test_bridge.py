"""Host tests for the PC bridge. Run:  python test_bridge.py"""
import asyncio
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import now_playing_bridge as b  # noqa: E402


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        raise AssertionError(name)


def test_sanitize():
    check("ascii passthrough", b.sanitize_ascii("Plain Title") == "Plain Title")
    check("accents fold", b.sanitize_ascii("Beyonc\u00e9 - D\u00e9j\u00e0 Vu") == "Beyonce - Deja Vu")
    check("empty stays empty", b.sanitize_ascii("") == "")
    check("none stays empty", b.sanitize_ascii(None) == "")


def test_td_seconds():
    check("timedelta", b.td_seconds(datetime.timedelta(seconds=95)) == 95.0)
    check("none", b.td_seconds(None) == 0.0)
    check("number", b.td_seconds(12.5) == 12.5)


def test_score():
    check("edge playing beats spotify playing",
          b.score_session("MSEdge", "Song", True, "edge") > b.score_session("Spotify", "Song", True, "edge"))
    check("playing beats paused (same source)",
          b.score_session("MSEdge", "Song", True, "edge") > b.score_session("MSEdge", "Song", False, "edge"))
    check("placeholder rejected", b.score_session("MSEdge", "YouTube Music", True, "edge") < 0)
    check("prefer=any ignores edge bonus",
          b.score_session("MSEdge", "Song", False, "any") == b.score_session("Other", "Song", False, "any"))
    check("YTM PWA source recognised (live Win11 id)",
          b.is_edge_source("music.youtube.com-5929F88E_vezhnr0wkvrcy!App") is True)
    check("YTM PWA beats spotify when prefer=edge",
          b.score_session("music.youtube.com-x!App", "Song", True, "edge") > b.score_session("Spotify", "Song", True, "edge"))


def test_score_port():
    check("micropython pid beats sdk pid",
          b.score_port(0x2E8A, 0x0005, "USB Serial Device", "COM3") >
          b.score_port(0x2E8A, 0x0009, "USB Serial Device", "COM4"))
    check("bluetooth serial scores 0",
          b.score_port(None, None, "Standard Serial over Bluetooth", "COM5") == 0)


def test_accent():
    if not b.HAS_PIL:
        print("SKIP accent (Pillow missing)")
        return
    import io
    from PIL import Image
    img = Image.new("RGB", (32, 32), (200, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    acc = b.accent_from_image_bytes(buf.getvalue())
    check("accent detected", acc is not None and acc[0] > 150 and acc[1] < 100)
    check("accent garbage -> None", b.accent_from_image_bytes(b"not an image") is None)


def test_demo_and_http():
    async def run():
        shared = b.SharedState()
        poller = b.SmtcPoller(prefer="edge", demo=True)
        state = await poller.get_state()
        check("demo has title", bool(state["title"]))
        check("demo playing", state["playing"] is True)
        shared.set(state)
        api = b.HttpApi(poller, shared, demo=True)
        code, payload, ctype = await api.route("GET", "/now", b"")
        check("/now 200 json", code == 200 and json.loads(payload)["title"] == state["title"])
        code, payload, _ = await api.route("GET", "/ping", b"")
        check("/ping ok", code == 200 and json.loads(payload)["ok"] is True)
        code, payload, _ = await api.route("POST", "/cmd", json.dumps({"cmd": "toggle"}).encode())
        after = json.loads(payload)
        check("/cmd toggle flips", code == 200 and after["playing"] is False)
        code, _, _ = await api.route("POST", "/cmd", b"not json")
        check("/cmd bad json 400", code == 400)
        code, _, _ = await api.route("GET", "/nope", b"")
        check("404", code == 404)
        ok = await poller.execute("bogus")
        check("execute bogus -> False", ok is False)
    asyncio.run(run())


def test_analyzer_and_art():
    if b.np is None:
        print("SKIP analyzer (numpy missing)")
    else:
        import numpy as np
        sr = 48000
        t = np.arange(sr) / sr
        a = b.SpectrumAnalyzer()
        lev, lvl = a.analyze(0.5 * np.sin(2 * np.pi * 100 * t), sr)
        check("100Hz lights low bands", lev[0] > 0.8 and lev[15] < 0.2 and lvl > 0.3)
        lev, lvl = a.analyze(0.5 * np.sin(2 * np.pi * 8000 * t), sr)
        check("8kHz lights top bands", lev[15] > 0.8 and lev[0] < 0.2)
        lev, lvl = a.analyze(np.zeros(sr), sr)
        check("silence -> zeros", max(lev) == 0.0 and lvl == 0.0)
    if not b.HAS_PIL:
        print("SKIP art jpeg (Pillow missing)")
        return
    import io
    from PIL import Image
    img = Image.new("RGB", (200, 100), (180, 40, 40))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    jpg = b.make_art_jpeg_bytes(buf.getvalue())
    check("art jpeg made", jpg is not None and jpg[:2] == b"\xff\xd8")
    back = Image.open(io.BytesIO(jpg))
    check("art jpeg is 96x96 square", back.size == (96, 96))
    check("art garbage -> None", b.make_art_jpeg_bytes(b"nope") is None)


def test_art_route_and_demo_levels():
    async def run():
        shared = b.SharedState()
        poller = b.SmtcPoller(prefer="edge", demo=True)
        state = await poller.get_state()
        check("demo levels present", len(state["levels"]) == b.NBANDS and state["audio"] is True)
        check("demo level in range", 0.0 <= state["level"] <= 1.0)
        shared.set(state)
        shared.set_art("abc123", b"\xff\xd8fake")
        api = b.HttpApi(poller, shared, demo=True)
        code, payload, _ = await api.route("GET", "/art", b"")
        d = json.loads(payload)
        check("/art returns art", code == 200 and d["art_id"] == "abc123" and d["art_b64"])
        shared2 = b.SharedState()
        api2 = b.HttpApi(poller, shared2, demo=True)
        code, _, _ = await api2.route("GET", "/art", b"")
        check("/art 404 when no art", code == 404)
        # SharedState strips internal keys from JSON
        shared.set({"title": "x", "_art_jpeg": b"bytes", "art_id": "abc123"})
        check("internal keys stripped from state json", "_art_jpeg" not in shared.get_json())
    asyncio.run(run())


def _png_bytes(color=(200, 40, 40), size=(120, 90)):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_chunked_reader():
    class FakeReader:
        def __init__(self, data):
            self.data = data
            self.pos = 0

        async def load_async(self, count):
            n = min(count, 7, len(self.data) - self.pos)  # partial loads!
            return n

        def read_bytes(self, buf):
            n = len(buf)
            buf[:] = self.data[self.pos:self.pos + n]
            self.pos += n

    async def run():
        payload = bytes(range(256)) * 3
        out = await b._load_reader_fully(FakeReader(payload), len(payload))
        check("chunked reader assembles partial loads", out == payload)
        out2 = await b._load_reader_fully(FakeReader(payload), len(payload) + 50)
        check("chunked reader returns partial at EOF", out2 == payload)
    asyncio.run(run())


def test_thumbnail_retry_fallback_stale():
    if not b.HAS_PIL:
        print("SKIP thumbnail robustness (Pillow missing)")
        return
    import time as _time

    async def run():
        png1 = _png_bytes((200, 40, 40))
        png2 = _png_bytes((40, 200, 40))
        calls = []

        async def fake_fetch(props):
            calls.append(props)
            if props == "bad":
                raise RuntimeError("stream exploded")
            if props == "none":
                return None
            return png2 if props == "good2" else png1

        # 1) fallback across candidate sessions
        poller = b.SmtcPoller(demo=False)
        poller._fetch_thumbnail_bytes = fake_fetch
        calls.clear()
        accent, art_id, jpeg = await poller._read_thumbnail(
            ["bad", "good"], key=("T", "A", ""))
        check("fallback to second session yields art", jpeg is not None and art_id is not None)
        check("fallback tried bad then good", calls == ["bad", "good"])

        # 2) failures are retried, not cached forever (throttled 5s)
        poller2 = b.SmtcPoller(demo=False)
        seq = {"n": 0}

        async def flaky(props):
            seq["n"] += 1
            return None if seq["n"] == 1 else png1

        poller2._fetch_thumbnail_bytes = flaky
        _, _, jpeg = await poller2._read_thumbnail(["x"], key=("S", "B", ""))
        check("first attempt no art", jpeg is None)
        _, _, jpeg = await poller2._read_thumbnail(["x"], key=("S", "B", ""))
        check("throttled retry does not refetch immediately", seq["n"] == 1 and jpeg is None)
        poller2._thumb_last_try = _time.monotonic() - 10
        _, _, jpeg = await poller2._read_thumbnail(["x"], key=("S", "B", ""))
        check("retry after throttle gets art", jpeg is not None and seq["n"] == 2)

        # 3) stale success refreshes after 45s (thumb changed under same key)
        poller2._thumb_fetched_at = _time.monotonic() - 46
        poller2._fetch_thumbnail_bytes = lambda props: _ret(png2)
        _, art_id2, _ = await poller2._read_thumbnail(["x"], key=("S", "B", ""))
        check("stale art refreshed to new cover", art_id2 is not None)

    async def _ret(v):
        return v

    asyncio.run(run())


def test_art_formats():
    if not b.HAS_PIL:
        print("SKIP art formats (Pillow missing)")
        return
    import io
    import random
    from PIL import Image
    random.seed(7)
    base = Image.new("RGB", (160, 120))
    px = base.load()
    for y in range(120):
        for x in range(160):
            px[x, y] = (random.randint(0, 255), random.randint(0, 255), random.randint(0, 255))

    def encoded(fmt, **kw):
        buf = io.BytesIO()
        base.save(buf, format=fmt, **kw)
        return buf.getvalue()

    cases = {
        "png": encoded("PNG"),
        "webp": encoded("WEBP", quality=85),
        "progressive-jpeg": encoded("JPEG", progressive=True, quality=85),
        "cmyk-jpeg": encoded("JPEG", quality=85) if base.mode == "CMYK" else _cmyk(base),
        "palette-png": base.convert("P").tobytes() and _palette(base),
        "truncated-jpeg": encoded("JPEG", quality=90)[:int(len(encoded("JPEG", quality=90)) * 0.85)],
    }
    for name, data in cases.items():
        jpg = b.make_art_jpeg_bytes(data)
        ok = False
        if jpg:
            try:
                ok = Image.open(io.BytesIO(jpg)).size == (96, 96)
            except Exception:
                ok = False
        check(f"art format salvage: {name}", ok)


def _cmyk(img):
    import io
    buf = io.BytesIO()
    img.convert("CMYK").save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _palette(img):
    import io
    from PIL import Image
    buf = io.BytesIO()
    img.convert("P", palette=Image.ADAPTIVE).save(buf, format="PNG")
    return buf.getvalue()


def test_port_scan():
    import threading
    import types as _types

    ev = threading.Event()
    check("explicit port passthrough", b._scan_for_port("COM9", ev) == "COM9")

    calls = {"n": 0}

    def finder(quiet=False):
        calls["n"] += 1
        return "COM7" if calls["n"] >= 2 else None

    check("scan finds later-appearing port",
          b._scan_for_port("auto", threading.Event(), finder=finder) == "COM7")

    ev3 = threading.Event()
    ev3.set()
    check("scan returns None when stopping",
          b._scan_for_port("auto", ev3, finder=lambda quiet=False: None) is None)

    if b.HAS_SERIAL:
        orig = b.serial.tools.list_ports.comports
        fakes = [
            _types.SimpleNamespace(device="COM5", vid=0x2E8A, pid=0x0009,
                                   description="USB Serial Device",
                                   manufacturer="Raspberry Pi", product="Pico"),
            _types.SimpleNamespace(device="COM7", vid=0x2E8A, pid=0x0005,
                                   description="USB Serial Device",
                                   manufacturer="Raspberry Pi", product="Pico"),
            _types.SimpleNamespace(device="COM6", vid=None, pid=None,
                                   description="Standard Serial over Bluetooth link",
                                   manufacturer="Microsoft", product=""),
        ]
        try:
            b.serial.tools.list_ports.comports = lambda: fakes
            check("find prefers MicroPython PID over SDK/Bluetooth",
                  b.find_pico_port(quiet=True) == "COM7")
        finally:
            b.serial.tools.list_ports.comports = orig


def test_real_smtc_if_available():
    if not b.HAS_WINSDK:
        print("SKIP real SMTC (winsdk missing)")
        return
    async def run():
        poller = b.SmtcPoller(prefer="edge", demo=False)
        state = await poller.get_state()
        for k in ("title", "artist", "playing", "status", "position", "duration", "source"):
            check(f"smtc state has {k}", k in state)
        print("     live state:", {k: state[k] for k in ("title", "artist", "status", "source", "position", "duration")})
    asyncio.run(run())


if __name__ == "__main__":
    test_sanitize()
    test_td_seconds()
    test_score()
    test_score_port()
    test_accent()
    test_demo_and_http()
    test_analyzer_and_art()
    test_art_route_and_demo_levels()
    test_chunked_reader()
    test_thumbnail_retry_fallback_stale()
    test_art_formats()
    test_port_scan()
    test_real_smtc_if_available()
    print("\nALL PC BRIDGE TESTS PASSED")
