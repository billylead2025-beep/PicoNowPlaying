"""
PicoNowPlaying - PC bridge (Windows 11)

Reads whatever is playing via Windows SMTC (the same system media
sessions Windows itself uses for the taskbar / lock-screen widget),
which is where Microsoft Edge publishes YouTube Music playback.

Transports to the Pico:
  * USB serial  - JSON lines over the Pico's COM port (auto-detected)
  * WiFi HTTP   - tiny HTTP server:  GET /now   POST /cmd

State JSON (identical on both transports):
  {
    "title": "...", "artist": "...", "album": "...",
    "playing": true, "status": "playing" | "paused" | "idle",
    "position": 42.3, "duration": 213.0,        # seconds
    "source": "MSEdge",                          # SMTC source app id
    "can_prev": true, "can_next": true, "can_toggle": true,
    "accent": [r, g, b] | null,                  # dominant album-art colour
    "ts": 1730000000.0
  }

Commands (Pico buttons -> here):
  {"cmd": "toggle"}   {"cmd": "next"}   {"cmd": "prev"}

Run with --demo to serve fake tracks (handy for Pico bring-up
before Edge is playing anything).
"""
import argparse
import asyncio
import base64
import hashlib
import io
import json
import math
import os
import socket
import sys
import threading
import time
import unicodedata

# Optional dependencies - degrade gracefully if missing.
try:
    import winsdk.windows.media.control as wmc
    import winsdk.windows.storage.streams as wss
    HAS_WINSDK = True
except Exception as exc:  # pragma: no cover - import guard
    wmc = None
    wss = None
    HAS_WINSDK = False
    _WINSDK_ERR = exc

try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except Exception:
    serial = None
    HAS_SERIAL = False

try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    Image = None
    HAS_PIL = False

try:
    import numpy as np
except Exception:
    np = None

try:
    import soundcard as _sc
    HAS_AUDIO = np is not None
except Exception:
    _sc = None
    HAS_AUDIO = False

PLACEHOLDER_TITLES = {"", "youtube music", "amazon music", "spotify"}
VALID_COMMANDS = ("toggle", "next", "prev")


_LOG_LOCK = threading.Lock()


def log(*args):
    with _LOG_LOCK:
        print(f"[{time.strftime('%H:%M:%S')}]", *args, flush=True)


def sanitize_ascii(text):
    """Fold unicode to ASCII for the Pico bitmap fonts ('Beyonce' etc.).

    Falls back to the original text if folding would empty it (e.g.
    CJK titles), in which case the Pico replaces glyphs it cannot draw.
    """
    if not text:
        return ""
    folded = (
        unicodedata.normalize("NFKD", str(text))
        .encode("ascii", "ignore")
        .decode("ascii")
        .strip()
    )
    return folded if folded else str(text).strip()


def td_seconds(value):
    """Best-effort timedelta/TimeSpan -> float seconds."""
    if value is None:
        return 0.0
    for attr in ("total_seconds",):
        fn = getattr(value, attr, None)
        if callable(fn):
            try:
                return float(fn())
            except Exception:
                pass
    # winsdk TimeSpan exposes .seconds too in some builds.
    secs = getattr(value, "seconds", None)
    if isinstance(secs, (int, float)):
        return float(secs)
    try:
        return float(value)  # already a number
    except Exception:
        return 0.0


def is_edge_source(source_app_id):
    """True for Edge tabs AND the installed YouTube Music PWA/app.

    Live SMTC on Win11 reports the YTM PWA as e.g.
    'music.youtube.com-5929F88E_vezhnr0wkvrcy!App', not 'MSEdge',
    while a plain Edge tab reports 'MSEdge'. Both must be preferred.
    """
    s = (source_app_id or "").lower()
    return ("msedge" in s) or ("edge" in s) or ("youtube" in s)


def is_placeholder_title(title):
    return (title or "").strip().lower() in PLACEHOLDER_TITLES


def score_session(source, title, playing, prefer="edge"):
    """Higher wins. Pure function so it can be unit-tested."""
    if is_placeholder_title(title):
        return -100
    score = 0
    if playing:
        score += 50
    if prefer == "edge" and is_edge_source(source):
        score += 100
    if title:
        score += 10
    return score


def accent_from_image_bytes(data):
    """Dominant saturated-ish colour of album art, or None."""
    if not data or not HAS_PIL:
        return None
    try:
        _salvage_truncated()
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.load()
        img.thumbnail((32, 32))
        if img.size == (0, 0):
            return None
        counts = {}
        pixels = img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()
        for px in pixels:
            # Bucket to reduce noise, skip near-black/near-white.
            if sum(px) < 60 or sum(px) > 700:
                continue
            key = (px[0] // 32, px[1] // 32, px[2] // 32)
            counts[key] = counts.get(key, 0) + 1
        if counts:
            best = max(counts, key=counts.get)
            # Average the pixels that fell in the winning bucket-ish range.
            return [best[0] * 32 + 16, best[1] * 32 + 16, best[2] * 32 + 16]
        avg = img.resize((1, 1)).getpixel((0, 0))
        return [int(avg[0]), int(avg[1]), int(avg[2])]
    except Exception:
        return None


ART_SIZE = 96  # album-art thumbnail sent to the Pico (square JPEG px)
NBANDS = 16    # visualiser bands


def idle_state(source=""):
    return {
        "title": "", "artist": "", "album": "",
        "playing": False, "status": "idle",
        "position": 0.0, "duration": 0.0,
        "source": source or "",
        "can_prev": False, "can_next": False, "can_toggle": False,
        "accent": None, "art_id": None,
        "levels": [0.0] * NBANDS, "level": 0.0, "audio": False,
        "ts": time.time(),
    }


def _salvage_truncated():
    try:
        from PIL import ImageFile
        ImageFile.LOAD_TRUNCATED_IMAGES = True
    except Exception:
        pass


async def _load_reader_fully(reader, size):
    """Read exactly `size` bytes from a WinRT DataReader.

    A single load_async(size) may legally return fewer bytes than
    requested; looping until complete (or EOF) is required for larger
    thumbnails. Returns whatever could be read (may be partial, which
    the truncated-image salvage in make_art_jpeg_bytes can still use),
    or None if nothing could be read.
    """
    chunks = []
    remaining = int(size)
    while remaining > 0:
        n = int(await reader.load_async(min(remaining, 262144)))
        if n <= 0:
            break
        buf = bytearray(n)
        reader.read_bytes(buf)
        chunks.append(bytes(buf))
        remaining -= n
    data = b"".join(chunks)
    return data if data else None


def make_art_jpeg_bytes(data, size=ART_SIZE, label=""):
    """Centre-crop square + resize SMTC thumbnail to a small JPEG."""
    if not data or not HAS_PIL:
        return None
    try:
        _salvage_truncated()
        img = Image.open(io.BytesIO(data)).convert("RGB")
        img.load()
        w, h = img.size
        side = min(w, h)
        if side <= 0:
            return None
        img = img.crop(((w - side) // 2, (h - side) // 2,
                        (w + side) // 2, (h + side) // 2))
        img = img.resize((size, size), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=72)
        return out.getvalue()
    except Exception as exc:
        log(f"album art: undecodable thumbnail ({len(data)} bytes,"
            f" {type(exc).__name__}: {exc}) {label}".rstrip())
        return None


def demo_levels(playing):
    """Synthetic spectrum for --demo mode (no audio device needed)."""
    if not playing:
        return [0.0] * NBANDS, 0.0
    t = time.monotonic()
    levels = []
    for i in range(NBANDS):
        v = 0.30 + 0.70 * abs(math.sin(t * (1.1 + i * 0.31) + i * 1.7))
        v *= 0.65 + 0.35 * math.sin(t * 0.6 + i * 0.4)
        levels.append(round(max(0.0, min(1.0, v)), 4))
    return levels, round(sum(levels) / len(levels) * 0.85, 4) if levels else 0.0


# ----------------------------------------------------------------------
# Audio-reactive visualiser: WASAPI loopback capture -> band levels
# ----------------------------------------------------------------------
class SpectrumAnalyzer:
    """Log-spaced band levels with per-band peak normalisation."""

    def __init__(self, nbands=NBANDS):
        self.nbands = nbands
        self._peaks = np.zeros(nbands) if np is not None else [0.0] * nbands

    def analyze(self, mono, sr):
        """mono: 1-D float samples. Returns (levels[16] 0..1, rms 0..1)."""
        if np is None or mono is None:
            return [0.0] * self.nbands, 0.0
        x = np.asarray(mono, dtype=np.float64).ravel()
        if x.size == 0:
            return [0.0] * self.nbands, 0.0
        rms = float(np.sqrt(np.mean(x * x)))
        level = max(0.0, min(1.0, rms * 1.8))
        if x.size < 512:
            self._peaks *= 0.90
            return [0.0] * self.nbands, level
        mag = np.abs(np.fft.rfft(x * np.hanning(x.size)))
        freqs = np.fft.rfftfreq(x.size, 1.0 / sr)
        hi = min(12000.0, sr / 2.0)
        edges = np.logspace(math.log10(40.0), math.log10(hi), self.nbands + 1)
        levels = []
        self._peaks *= 0.985  # slow decay (~1s of 21ms frames)
        for i in range(self.nbands):
            mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
            v = float(mag[mask].mean()) if mask.any() else 0.0
            if v > self._peaks[i]:
                self._peaks[i] = v
            peak = float(self._peaks[i])
            norm = (v / peak) if peak > 1e-9 else 0.0
            levels.append(round(max(0.0, min(1.0, math.sqrt(norm))), 4))
        return levels, round(level, 4)


class AudioLevels:
    """Thread-safe latest visualiser snapshot."""

    def __init__(self):
        self._lock = threading.Lock()
        self._levels = [0.0] * NBANDS
        self._level = 0.0
        self._active = False
        self.device_name = ""

    def update(self, levels, level):
        with self._lock:
            self._levels = list(levels[:NBANDS]) + [0.0] * max(0, NBANDS - len(levels))
            self._level = float(level)
            self._active = True

    def set_active(self, active, device_name=""):
        with self._lock:
            self._active = bool(active)
            if device_name:
                self.device_name = device_name
            if not active:
                self._levels = [0.0] * NBANDS
                self._level = 0.0

    def snapshot(self):
        with self._lock:
            return {"levels": list(self._levels), "level": self._level,
                    "audio": self._active}


def audio_capture_thread(audio, stop_evt):
    if not HAS_AUDIO:
        log("audio: soundcard/numpy not available - visualiser idle"
            " (pip install -r requirements.txt)")
        return
    analyzer = SpectrumAnalyzer()
    sr = 48000
    while not stop_evt.is_set():
        try:
            speaker = _sc.default_speaker()
            mic = _sc.get_microphone(id=str(speaker.id), include_loopback=True)
            log(f"audio: capturing loopback from '{speaker.name}' @ {sr} Hz")
            audio.set_active(True, speaker.name)
            with mic.recorder(samplerate=sr) as rec:
                last_check = time.monotonic()
                while not stop_evt.is_set():
                    data = rec.record(numframes=1024)
                    if data is None or len(data) == 0:
                        continue
                    mono = data.mean(axis=1) if getattr(data, "ndim", 1) > 1 else data
                    levels, lvl = analyzer.analyze(mono, sr)
                    audio.update(levels, lvl)
                    now = time.monotonic()
                    if now - last_check > 8.0:
                        last_check = now
                        try:
                            cur = _sc.default_speaker()
                            if str(cur.id) != str(speaker.id):
                                log(f"audio: output device changed to '{cur.name}', reopening capture")
                                break
                        except Exception:
                            pass
        except Exception as exc:
            audio.set_active(False)
            log(f"audio: capture failed ({type(exc).__name__}: {exc});"
                " retrying in 5s - visualiser idles meanwhile")
            stop_evt.wait(5.0)


# ----------------------------------------------------------------------
# Shared state (asyncio loop writes, serial thread reads)
# ----------------------------------------------------------------------
class SharedState:
    def __init__(self):
        self._lock = threading.Lock()
        self._state = idle_state()
        self._json_cache = ""
        self._art_id = None
        self._art_jpeg = None

    def set(self, state):
        with self._lock:
            state = {k: v for k, v in state.items() if not k.startswith("_")}
            self._state = state
            self._json_cache = json.dumps(self._state, ensure_ascii=False)

    def set_art(self, art_id, jpeg_bytes):
        with self._lock:
            self._art_id = art_id
            self._art_jpeg = jpeg_bytes

    def get_art(self):
        with self._lock:
            return self._art_id, self._art_jpeg

    def get(self):
        with self._lock:
            return dict(self._state)

    def get_json(self):
        with self._lock:
            if not self._json_cache:
                self._json_cache = json.dumps(self._state, ensure_ascii=False)
            return self._json_cache


# ----------------------------------------------------------------------
# SMTC poller (lives entirely on the asyncio loop)
# ----------------------------------------------------------------------
class SmtcPoller:
    def __init__(self, prefer="edge", demo=False, audio=None):
        self.prefer = prefer
        self.demo = demo
        self.audio = audio            # AudioLevels or None
        self._manager = None
        self._session = None          # chosen session object (loop-local)
        self._thumb_key = None
        self._accent = None
        self._art_id = None
        self._art_jpeg = None
        self._thumb_last_try = 0.0
        self._thumb_fetched_at = 0.0
        self._demo_idx = 0
        self._demo_playing = True
        self._demo_started = time.monotonic()

    def _audio_fields(self):
        if self.audio is not None:
            snap = self.audio.snapshot()
            return {"levels": snap["levels"], "level": snap["level"],
                    "audio": snap["audio"]}
        return {"levels": [0.0] * NBANDS, "level": 0.0, "audio": False}

    # ---------- demo mode ----------
    _DEMO_TRACKS = [
        ("Midnight City", "M83", "Hurry Up, We're Dreaming", 243.0),
        ("Blinding Lights", "The Weeknd", "After Hours", 202.0),
        ("A Very Long Song Title That Keeps Scrolling Across The Tiny Pico Screen", "Some Artist With A Long Name", "Demo Album", 187.0),
    ]

    def _demo_state(self):
        title, artist, album, dur = self._DEMO_TRACKS[self._demo_idx % len(self._DEMO_TRACKS)]
        pos = (time.monotonic() - self._demo_started) % dur if self._demo_playing else 12.0
        levels, lvl = demo_levels(self._demo_playing)
        return {
            "title": title, "artist": artist, "album": album,
            "playing": self._demo_playing,
            "status": "playing" if self._demo_playing else "paused",
            "position": float(pos), "duration": float(dur),
            "source": "DEMO",
            "can_prev": True, "can_next": True, "can_toggle": True,
            "accent": [255, 64, 64], "art_id": None,
            "levels": levels, "level": lvl, "audio": True,
            "ts": time.time(),
        }

    # ---------- real SMTC ----------
    async def _get_manager(self):
        if self._manager is None:
            self._manager = await wmc.GlobalSystemMediaTransportControlsSessionManager.request_async()
        return self._manager

    async def _fetch_thumbnail_bytes(self, props):
        """Raw thumbnail bytes from one session's props, or None."""
        thumb = getattr(props, "thumbnail", None)
        if thumb is None:
            return None
        stream = await thumb.open_read_async()
        size = int(stream.size)
        if size <= 0 or size > 16 * 1024 * 1024:
            raise ValueError(f"thumbnail stream size {size}")
        reader = wss.DataReader(stream.get_input_stream_at(0))
        return await _load_reader_fully(reader, size)

    async def _read_thumbnail(self, props_list, key, label=""):
        """Returns (accent, art_id, art_jpeg_bytes) for a track.

        Robustness vs the old cache-forever version:
        * failures are NOT cached forever - retried (throttled 5s), so a
          thumbnail that isn't ready on the first poll after a track
          change still arrives a few seconds later;
        * successful art is refreshed after 45s, so a stale previous
          cover cached under the new track's key self-corrects;
        * every candidate session (best first) is tried until one
          yields decodable art - duplicate Edge/YTM sessions exist.
        """
        if isinstance(props_list, (str, bytes)) or not isinstance(props_list, (list, tuple)):
            props_list = [props_list]
        now = time.monotonic()
        if key != self._thumb_key:
            self._thumb_key = key
            self._accent = None
            self._art_id = None
            self._art_jpeg = None
            self._thumb_fetched_at = 0.0
        elif self._art_jpeg is not None and now - self._thumb_fetched_at < 45.0:
            return self._accent, self._art_id, self._art_jpeg
        elif self._art_jpeg is None and now - self._thumb_last_try < 5.0:
            return self._accent, self._art_id, self._art_jpeg

        self._thumb_last_try = now
        for props in props_list:
            if props is None:
                continue
            try:
                raw = await self._fetch_thumbnail_bytes(props)
            except Exception as exc:
                log(f"album art: thumbnail fetch failed ({type(exc).__name__}: {exc}) {label}".rstrip())
                continue
            if not raw:
                continue
            jpeg = make_art_jpeg_bytes(raw, label=label)
            if jpeg:
                self._accent = accent_from_image_bytes(raw)
                self._art_jpeg = jpeg
                self._art_id = hashlib.sha1(raw).hexdigest()[:12]
                self._thumb_fetched_at = now
                return self._accent, self._art_id, self._art_jpeg
            # undecodable from this session - try the next candidate
        if self._art_jpeg is None:
            log(f"album art: no cover yet, will retry {label}".rstrip())
        return self._accent, self._art_id, self._art_jpeg

    async def get_state(self):
        if self.demo:
            return self._demo_state()
        if not HAS_WINSDK:
            return idle_state("no-winsdk")
        try:
            return await self._get_state_real()
        except Exception as exc:
            # Stale COM/RPC session objects are common when Edge
            # closes/reopens; drop the manager and retry next tick.
            self._manager = None
            self._session = None
            log("SMTC poll failed (will retry):", exc)
            return idle_state("")

    async def _get_state_real(self):
        mgr = await self._get_manager()
        sessions = []
        try:
            cur = mgr.get_current_session()
            if cur is not None:
                sessions.append(cur)
        except Exception:
            pass
        try:
            for s in mgr.get_sessions():
                if s is not None and all(s is not x for x in sessions):
                    sessions.append(s)
        except Exception:
            pass

        PS = wmc.GlobalSystemMediaTransportControlsSessionPlaybackStatus
        scored = []  # (score, session, props, playback, source)
        for session in sessions:
            try:
                props = await session.try_get_media_properties_async()
                if props is None:
                    continue
                title = (props.title or "").strip()
                playback = session.get_playback_info()
                playing = bool(
                    playback is not None
                    and playback.playback_status == PS.PLAYING
                )
                try:
                    source = session.source_app_user_model_id or ""
                except Exception:
                    source = ""
                score = score_session(source, title, playing, self.prefer)
                scored.append((score, session, props, playback, source))
            except Exception:
                continue

        scored.sort(key=lambda c: c[0], reverse=True)
        if not scored or scored[0][0] < 0:
            self._session = None
            return idle_state("")

        _score, session, props, playback, source = scored[0]
        self._session = session

        title = sanitize_ascii(props.title)
        artist = sanitize_ascii(getattr(props, "artist", ""))
        album = sanitize_ascii(getattr(props, "album_title", ""))
        playing = bool(
            playback is not None
            and playback.playback_status == PS.PLAYING
        )
        status = str(getattr(playback.playback_status, "name", "")).lower() if playback else "idle"
        if status not in ("playing", "paused", "stopped", "changing"):
            status = "playing" if playing else "paused"

        position = 0.0
        duration = 0.0
        try:
            timeline = session.get_timeline_properties()
            if timeline is not None:
                duration = td_seconds(timeline.end_time)
                position = td_seconds(timeline.position)
                if playing and duration > 0:
                    try:
                        elapsed = time.time() - timeline.last_updated_time.timestamp()
                        if 0 <= elapsed < 3600:
                            position += elapsed
                    except Exception:
                        pass
                if duration > 0:
                    position = max(0.0, min(position, duration))
        except Exception:
            pass

        controls = getattr(playback, "controls", None) if playback else None

        def cap(name, fallback=True):
            v = getattr(controls, name, fallback) if controls is not None else fallback
            return bool(v)

        accent, art_id, art_jpeg = await self._read_thumbnail(
            [c[2] for c in scored],
            key=(title, artist, album),
            label=f"for '{title}' by '{artist}'",
        )

        state = {
            "title": title, "artist": artist, "album": album,
            "playing": playing, "status": status,
            "position": float(position), "duration": float(duration),
            "source": source,
            "can_prev": cap("is_previous_enabled"),
            "can_next": cap("is_next_enabled"),
            "can_toggle": cap("is_play_pause_toggle_enabled"),
            "accent": accent, "art_id": art_id,
            "ts": time.time(),
        }
        state.update(self._audio_fields())
        state["_art_jpeg"] = art_jpeg  # internal: stripped by SharedState/poll_loop
        return state

    async def execute(self, cmd):
        if cmd not in VALID_COMMANDS:
            return False
        if self.demo:
            if cmd == "next":
                self._demo_idx += 1
                self._demo_started = time.monotonic()
            elif cmd == "prev":
                self._demo_idx -= 1
                self._demo_started = time.monotonic()
            elif cmd == "toggle":
                self._demo_playing = not self._demo_playing
                if self._demo_playing:
                    self._demo_started = time.monotonic()
            return True
        if not HAS_WINSDK or self._session is None:
            # Refresh once so a command right after startup works.
            await self.get_state()
            if self._session is None:
                return False
        try:
            if cmd == "toggle":
                return bool(await self._session.try_toggle_play_pause_async())
            if cmd == "next":
                return bool(await self._session.try_skip_next_async())
            if cmd == "prev":
                return bool(await self._session.try_skip_previous_async())
        except Exception as exc:
            log("media command failed:", exc)
            self._session = None
            return False
        return False


async def poll_loop(poller, shared, interval, stop_evt):
    # NOTE: stop_evt is a threading.Event (for the serial thread).
    # Never call its .wait() here - that would block the event loop
    # thread forever. Sleep async; shutdown cancels this task.
    while not stop_evt.is_set():
        state = await poller.get_state()
        art_jpeg = state.pop("_art_jpeg", None) if isinstance(state, dict) else None
        if art_jpeg:
            shared.set_art(state.get("art_id"), art_jpeg)
        shared.set(state)
        await asyncio.sleep(interval)


# ----------------------------------------------------------------------
# HTTP server (asyncio streams, no extra deps)
# ----------------------------------------------------------------------
STATUS_PAGE = """<!doctype html><title>PicoNowPlaying</title>
<body style="font-family:sans-serif;background:#111;color:#eee;padding:2rem">
<h2>PicoNowPlaying bridge</h2>
<p>Now playing is served at <a href="/now" style="color:#f66">/now</a></p>
<pre id="s">loading...</pre>
<script>setInterval(async()=>{let r=await fetch('/now');document.getElementById('s').textContent=JSON.stringify(await r.json(),null,2)},1000)</script>
</body>"""


class HttpApi:
    def __init__(self, poller, shared, demo=False):
        self.poller = poller
        self.shared = shared
        self.demo = demo

    async def handle(self, reader, writer):
        try:
            header_bytes = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=5
            )
        except Exception:
            writer.close()
            return
        try:
            lines = header_bytes.decode("iso-8859-1").split("\r\n")
            method, path = lines[0].split()[0], lines[0].split()[1]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length") or 0)
            body = await reader.readexactly(length) if length > 0 else b""

            code, payload, ctype = await self.route(method, path, body)
            data = payload.encode("utf-8") if isinstance(payload, str) else payload
            resp = (
                f"HTTP/1.1 {code} X\r\n"
                f"Content-Type: {ctype}\r\n"
                f"Content-Length: {len(data)}\r\n"
                "Connection: close\r\n"
                "Access-Control-Allow-Origin: *\r\n\r\n"
            ).encode("ascii") + data
            writer.write(resp)
            await writer.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            log("HTTP error:", exc)
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def route(self, method, path, body):
        path = path.split("?")[0]
        if method == "GET" and path in ("/", "/index.html"):
            return 200, STATUS_PAGE, "text/html; charset=utf-8"
        if method == "GET" and path in ("/now", "/state"):
            return 200, self.shared.get_json(), "application/json"
        if method == "GET" and path == "/art":
            art_id, jpeg = self.shared.get_art()
            if jpeg:
                body = json.dumps({
                    "art_id": art_id,
                    "art_b64": base64.b64encode(jpeg).decode("ascii"),
                })
                return 200, body, "application/json"
            return 404, json.dumps({"ok": False, "error": "no art"}), "application/json"
        if method == "GET" and path == "/ping":
            return 200, json.dumps({
                "ok": True, "demo": self.demo,
                "winsdk": HAS_WINSDK, "ts": time.time(),
            }), "application/json"
        if method == "POST" and path == "/cmd":
            try:
                cmd = (json.loads(body.decode("utf-8") or "{}") or {}).get("cmd", "")
            except Exception:
                return 400, json.dumps({"ok": False, "error": "bad json"}), "application/json"
            ok = await self.poller.execute(str(cmd).lower())
            # Give SMTC a beat to update, then return fresh state.
            await asyncio.sleep(0.15)
            state = await self.poller.get_state()
            self.shared.set(state)
            return 200, self.shared.get_json(), "application/json"
        return 404, json.dumps({"ok": False, "error": "not found"}), "application/json"


# ----------------------------------------------------------------------
# USB serial transport (thread)
# ----------------------------------------------------------------------
PICO_VIDS = {0x2E8A}  # Raspberry Pi
# Raspberry Pi USB PIDs: 0x0005 = MicroPython CDC, 0x0009/0x000A = Pico
# SDK CDC (a C/C++ app that may never service USB input), 0x000B =
# CircuitPython. Prefer a real MicroPython port when several exist.
PICO_PIDS = {0x0005: 6, 0x0009: 3, 0x000A: 3, 0x000B: 4}


def score_port(vid, pid, desc, device):
    """Pure scoring helper (unit-tested). Higher = better Pico match."""
    d = (desc or "").lower()
    score = 0
    if (vid or 0) in PICO_VIDS:
        score += 10 + PICO_PIDS.get(pid or 0, 0)
    if "micropython" in d or "pico" in d:
        score += 5
    if "usb serial" in d or "usbmodem" in (device or "").lower():
        score += 2
    return score


def find_pico_port(quiet=False):
    if not HAS_SERIAL:
        return None
    candidates = []
    for p in serial.tools.list_ports.comports():
        desc = f"{p.description} {p.manufacturer or ''} {p.product or ''}"
        score = score_port(p.vid, p.pid, desc, p.device)
        candidates.append((score, p.device, p.description, p.pid))
    candidates.sort(reverse=True)
    for score, device, desc, pid in candidates:
        if score > 0:
            if not quiet:
                log(f"serial candidate: {device} ({desc}) pid={pid:#06x} score={score}")
                if pid in (0x0009, 0x000A):
                    log("serial: note PID 0009/000A is a Pico SDK app, not MicroPython;"
                        " USB writes will time out until Pimoroni MicroPython is flashed (README step 1)")
            return device
    return None


def _scan_for_port(port_spec, stop_evt, finder=None):
    """Block until a Pico appears (plug-and-play hot-plug support).

    Explicit port specs return immediately. 'auto' rescans every 3s and
    logs the waiting state only once per call. Returns None only when
    stop_evt is set. `finder` is injectable for tests.
    """
    if port_spec != "auto":
        return port_spec
    finder = finder or find_pico_port
    logged = False
    while not stop_evt.is_set():
        found = finder(quiet=True)
        if found:
            if logged:
                log(f"serial: Pico appeared on {found}")
            return found
        if not logged:
            log("serial: waiting for Pico on USB - plug it in any time...")
            logged = True
        stop_evt.wait(3.0)
    return None


def serial_thread_main(port_spec, shared, poller, loop, stop_evt):
    if not HAS_SERIAL:
        log("serial: pyserial not installed - USB transport disabled (pip install pyserial)")
        return
    # Plug-and-play: never give up looking for the Pico. The scan runs
    # before first connect and again after every disconnect/replug
    # (the COM number may change on a different USB socket).
    port = None
    ser = None
    last_sent = ""
    last_sent_at = 0.0
    last_art_sent = None
    rx_buf = b""
    while not stop_evt.is_set():
        try:
            if ser is None:
                port = _scan_for_port(port_spec, stop_evt)
                if port is None:
                    break  # stopping
                log(f"serial: opening {port} @ 115200")
                # write_timeout is essential: a board running non-USB
                # firmware (e.g. a Pico SDK app that never services CDC)
                # NAKs writes forever - without a timeout this thread
                # would block silently instead of logging + reopening.
                ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2.0)
                try:
                    ser.dtr = True
                except Exception:
                    pass
                last_sent = ""
                last_art_sent = None
                rx_buf = b""
            chunk = ser.readline()
            lines = []
            if chunk:
                rx_buf += chunk
                if len(rx_buf) > 8192:
                    rx_buf = rx_buf[-1024:]
                while b"\n" in rx_buf:
                    raw, rx_buf = rx_buf.split(b"\n", 1)
                    lines.append(raw)
            for line in lines:
                text = line.decode("utf-8", "ignore").strip()
                if not text.startswith("{"):
                    if text:
                        log("pico:", text[:200])
                    continue
                if text.startswith("{"):
                    try:
                        cmd = str(json.loads(text).get("cmd", "")).lower()
                    except Exception:
                        cmd = ""
                    if cmd == "hello":
                        log("serial: Pico hello - resending state + album art")
                        last_sent = ""
                        last_art_sent = None
                    elif cmd in VALID_COMMANDS:
                        log("serial cmd:", cmd)
                        fut = asyncio.run_coroutine_threadsafe(
                            poller.execute(cmd), loop
                        )
                        try:
                            fut.result(timeout=5)
                        except Exception as exc:
                            log("serial cmd failed:", exc)
                        state = asyncio.run_coroutine_threadsafe(
                            poller.get_state(), loop
                        ).result(timeout=5)
                        shared.set(state)
                        last_sent = ""
            now = time.monotonic()
            payload = shared.get_json()
            if payload != last_sent or now - last_sent_at > 2.0:
                ser.write((payload + "\n").encode("utf-8"))
                ser.flush()
                last_sent = payload
                last_sent_at = now
            art_id, jpeg = shared.get_art()
            if jpeg and art_id != last_art_sent:
                art_line = json.dumps({
                    "art_id": art_id,
                    "art_b64": base64.b64encode(jpeg).decode("ascii"),
                })
                ser.write((art_line + "\n").encode("utf-8"))
                ser.flush()
                last_art_sent = art_id
                log(f"serial: sent album art {art_id} ({len(jpeg)} bytes)")
        except (serial.SerialException, OSError) as exc:
            log("serial: I/O error, will reopen:", type(exc).__name__, exc)
            if type(exc).__name__ == "SerialTimeoutException":
                log("serial: device accepted the port but never completes USB writes;"
                    " is PicoNowPlaying (MicroPython) flashed? See README step 1."
                    " WiFi HTTP transport is unaffected.")
                stop_evt.wait(3.0)
            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            ser = None
            stop_evt.wait(2.0)
        except Exception as exc:
            log("serial thread error:", exc)
            stop_evt.wait(0.5)
    try:
        if ser:
            ser.close()
    except Exception:
        pass


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except Exception:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


def load_config(path):
    cfg = {}
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception as exc:
            log("config.json unreadable, ignoring:", exc)
    return cfg


async def amain(args):
    cfg = load_config(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))
    http_port = args.http_port or int(cfg.get("http_port", 8765))
    host = args.host or cfg.get("host", "0.0.0.0")
    prefer = args.prefer or cfg.get("prefer", "edge")
    interval = args.interval or float(cfg.get("interval", 0.5))
    serial_spec = "none" if args.no_serial else (args.serial or cfg.get("serial", "auto"))

    if not HAS_WINSDK and not args.demo:
        log("WARNING: 'winsdk' not installed - SMTC unavailable. Run:")
        log("  pip install -r requirements.txt      (or restart with --demo)")
    if not HAS_PIL:
        log("note: Pillow not installed - album-art accent colour disabled")

    shared = SharedState()
    audio = None
    # Visualiser/album-art removed at user request: capture is OFF by
    # default (audio code kept dormant; enable with "audio": true in
    # config.json or by removing --no-audio handling below).
    if not args.demo and not args.no_audio and cfg.get("audio", False):
        if HAS_AUDIO:
            audio = AudioLevels()
        else:
            log("audio: soundcard/numpy not installed - visualiser will idle"
                " (pip install -r requirements.txt)")
    poller = SmtcPoller(prefer=prefer, demo=args.demo, audio=audio)
    stop_evt = threading.Event()
    loop = asyncio.get_running_loop()

    if audio is not None:
        threading.Thread(
            target=audio_capture_thread, args=(audio, stop_evt),
            daemon=True, name="audio",
        ).start()

    poll_task = asyncio.create_task(poll_loop(poller, shared, interval, stop_evt))

    server = None
    if not args.no_http:
        api = HttpApi(poller, shared, demo=args.demo)
        server = await asyncio.start_server(api.handle, host, http_port)
        ips = ", ".join(lan_ips()) or "127.0.0.1"
        log(f"HTTP listening on http://{host}:{http_port}")
        log(f"  Pico should use PC_HOST=<your LAN IP>  ( candidates: {ips} )")
        log(f"  Browser test: http://127.0.0.1:{http_port}/now")

    serial_t = None
    if serial_spec != "none":
        serial_t = threading.Thread(
            target=serial_thread_main,
            args=(serial_spec, shared, poller, loop, stop_evt),
            daemon=True, name="serial",
        )
        serial_t.start()

    log("bridge running. Ctrl+C to stop. Mode:", "DEMO" if args.demo else "SMTC",
        "| prefer:", prefer, "| serial:", serial_spec)
    try:
        # Sleep until cancelled (KeyboardInterrupt surfaces here).
        while True:
            await asyncio.sleep(3600)
    finally:
        stop_evt.set()
        poll_task.cancel()
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser(description="PicoNowPlaying PC bridge (Win11 SMTC -> Pico)")
    ap.add_argument("--demo", action="store_true", help="serve fake demo tracks")
    ap.add_argument("--serial", default=None, help="'auto', COMx, or 'none' (default: auto)")
    ap.add_argument("--no-serial", action="store_true")
    ap.add_argument("--no-http", action="store_true")
    ap.add_argument("--no-audio", action="store_true",
                    help="disable WASAPI loopback visualiser capture")
    ap.add_argument("--log-file", default=None,
                    help="append stdout/stderr to this file (for the hidden autostart launcher)")
    ap.add_argument("--host", default=None)
    ap.add_argument("--http-port", type=int, default=None)
    ap.add_argument("--prefer", choices=["edge", "any"], default=None,
                    help="'edge' (default) prefers the Edge/YTM session")
    ap.add_argument("--interval", type=float, default=None, help="SMTC poll seconds")
    args = ap.parse_args()
    if args.log_file:
        try:
            mode = "a"
            if os.path.exists(args.log_file) and os.path.getsize(args.log_file) > 2_000_000:
                mode = "w"  # simple rotation: fresh 2MB window
            _logf = open(args.log_file, mode, encoding="utf-8", buffering=1)
            sys.stdout = _logf
            sys.stderr = _logf
        except Exception:
            pass
    if sys.platform != "win32" and not args.demo:
        log("WARNING: SMTC is Windows-only; continuing in idle/demo-ish mode")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        print("\nbridge stopped.")


if __name__ == "__main__":
    main()
