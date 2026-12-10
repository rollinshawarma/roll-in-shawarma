#!/usr/bin/env python3
"""
Roll-In Shawarma LED sign gateway (Raspberry Pi in the truck).

Every few seconds it asks Supabase (sign_feed) what the sign should show, then sends it to
the CoolLED sign over Bluetooth (CoolLEDX/M signs via coolledx, full-colour CoolLEDUX panels via
coolledux-tools): order-ready numbers, events, holiday greetings and the
usual messages, all set in Staff portal -> LED sign.

  python3 truck_sign.py          run (systemd does this)
  python3 truck_sign.py --scan   list CoolLED signs nearby (name + address); add --all for every
                                 named Bluetooth device (a sign renamed in the CoolLED app)
  python3 truck_sign.py --once   fetch once and print what would show (no Bluetooth)

Two signs: the Main Display (everything) and the Order Display (OPEN NOW / 001 READY / CLOSED).
One Pi drives both. Each sign has its own settings, MAIN_SIGN_* and ORDER_SIGN_* (ADDRESS, NAME,
PIN, TYPE); the older SIGN_* names mean the Main Display. Set only one of them for a single sign.

Settings come from /etc/truck-sign.env (written by install.sh):
  SUPABASE_URL, SUPABASE_ANON_KEY (public key), SIGN_KEY (from the staff portal),
  SIGN_ADDRESS (optional, e.g. AA:BB:CC:DD:EE:FF), SIGN_NAME (optional, e.g. CoolLEDX),
  SIGN_FONT (optional .ttf), POLL_SECONDS (default 3), SCROLL_PX_PER_SEC (optional calibration),
  SIGN_WIDTH / SIGN_HEIGHT (optional; only used when the sign doesn't advertise its size),
  SIGN_TYPE (optional: ux or x; normally worked out from the sign's name),
  SIGN_PIN (CoolLEDUX only: the 6-digit password set in the CoolLED app; default 000000)

Only order numbers (and first names if you turn that on) reach this device. Nothing is stored.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request

VERSION = "2.7.0"
LOG = logging.getLogger("truck-sign")
STALE_KINDS = {"ready", "cooking", "thanks", "test", "note", "last"}   # dropped when we lose the internet
OFFLINE_AFTER = 120                                             # seconds without an answer


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def find_font() -> str:
    for p in (env("SIGN_FONT"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if p and os.path.exists(p):
            return p
    return "DejaVuSans-Bold.ttf"


def clean(text: str) -> str:
    """The driver uses < > as color markers; keep text plain, printable and one line."""
    t = "".join(ch for ch in str(text or "") if ch.isprintable() or ch.isspace())
    return " ".join(t.replace("<", "(").replace(">", ")").split())[:160]


def scale255(v: int, lo: int = 0) -> int:
    return max(lo, min(255, round(int(v) * 255 / 100)))


class Feed:
    """Talks to Supabase. Blocking HTTP, run in a thread."""

    def __init__(self, url: str, anon: str, key: str) -> None:
        self.url = url.rstrip("/") + "/rest/v1/rpc/sign_feed"
        self.anon = anon
        self.key = key

    def fetch(self, status: dict) -> dict:
        body = json.dumps({"p_key": self.key, "p_status": status}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "apikey": self.anon, "Authorization": "Bearer " + self.anon, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())


class CoolLedSign:
    """The real sign (coolledx driver). Kept small so tests can swap in a fake."""

    def __init__(self, address: str | None, name: str | None, font: str) -> None:
        self.address, self.name, self.font = address or None, name or None, font
        self.client = None
        self.width, self.height = 96, 16
        self._pil = None
        self._no_ack_logged = False

    async def connect(self) -> None:
        from coolledx.client import Client  # imported here so --once works without Bluetooth
        name = self.name
        if not self.address and not name:
            found = await scan(6)
            if not found:
                raise RuntimeError("No CoolLED sign found nearby (is it switched on and the phone app closed?)")
            self.address, name = found[0]["address"], found[0]["name"]
        self.client = Client(address=self.address, device_name=name or "CoolLEDX", connection_timeout=12, connection_retries=4)
        # The driver only accepts signs whose advertisement carries their size (CoolLEDX/M).
        # Some models (CoolLEDUX) don't, so we find the sign ourselves and hand it over.
        addr, want = self.address, name

        async def discover():
            dev, adv = await find_sign(addr, want, 12)
            if dev is None:
                return None, 0, 0
            w, h = sign_size(adv)
            return dev, h, w
        self.client._discover_device = discover
        async with BT_LOCK:
            await self.client.connect()
        # coolledx (abf781b) reads the sign size from its Bluetooth advertisement
        self.width = int(getattr(self.client, "width", 0) or 96)
        self.height = int(getattr(self.client, "height", 0) or 16)
        self._pil = None
        LOG.info("Connected to sign %s (%dx%d)", self.address or name, self.width, self.height)

    async def send(self, command) -> None:
        """Send one driver command. The driver waits 1 s for the sign to confirm each chunk and
        fails with TimeoutError if it doesn't; some models (CoolLEDUX) confirm late or never.
        So we write the chunks ourselves, wait up to 2 s for a confirmation (0.3 s once it has missed one), and go on without one."""
        c = self.client
        await c.force_connected()
        command.set_dimensions(height=c.height or self.height, width=c.width or self.width)
        command.set_hardware(c.hardware)
        for chunk in command.get_command_chunks():
            loop = asyncio.get_running_loop()
            c.current_command = command
            command.set_future(loop.create_future())
            await c.write_raw(chunk, expect_response=False)
            if command.expect_notify() and command.future:
                try:
                    await asyncio.wait_for(asyncio.shield(command.future), timeout=0.3 if self._no_ack_logged else 2.0)
                except asyncio.TimeoutError:
                    if not self._no_ack_logged:
                        LOG.info("Sign didn't confirm a command; carrying on without confirmations")
                        self._no_ack_logged = True
                    await asyncio.sleep(0.05)
            else:
                await asyncio.sleep(0.02)
        c.current_command = None

    async def close(self) -> None:
        try:
            if self.client:
                await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        self.client = None

    def text_px(self, text: str) -> int:
        try:
            from PIL import ImageFont
            if not self._pil:
                self._pil = ImageFont.truetype(self.font, self.font_size())
            return int(self._pil.getlength(text))
        except Exception:  # noqa: BLE001
            return int(len(text) * self.font_size() * 0.62)

    def font_size(self) -> int:
        return max(8, self.height - (1 if self.height <= 16 else 2))

    async def power(self, on: bool) -> None:
        from coolledx.commands import TurnOnOffApp
        await self.send(TurnOnOffApp(on))

    async def brightness(self, v: int) -> None:
        from coolledx.commands import SetBrightness
        await self.send(SetBrightness(scale255(v, 8)))

    async def speed(self, v: int) -> None:
        from coolledx.commands import SetSpeed
        await self.send(SetSpeed(scale255(v)))

    async def show(self, text: str, color: str, scroll: bool) -> None:
        from coolledx import HorizontalAlignment, Mode, VerticalAlignment
        from coolledx.commands import SetMode, SetText
        await self.send(SetText(
            text, default_color=color or "#ffffff", background_color="black", font=self.font, font_height=self.font_size(),
            render_as_text=False, horizontal_alignment=HorizontalAlignment.NONE if scroll else HorizontalAlignment.CENTER,
            vertical_alignment=VerticalAlignment.CENTER))
        await self.send(SetMode(Mode.LEFT if scroll else Mode.STATIC))


class UxSign:
    """Full-colour CoolLEDUX panels. They ignore the coolledx commands and instead play a
    playlist of frames uploaded to them (coolledux-tools, hardware-tested protocol). We
    upload every message at once and only again when something changes; the panel loops
    it on its own. Long messages are shown as pages (one frame each), so an upload stays
    small (about 1-2 s) instead of a frame-by-frame scroll (15 s+)."""
    playlist = True

    def __init__(self, address: str | None, name: str | None, font: str, pin: str = "") -> None:
        self.address, self.name, self.font, self.pin = address or None, name or None, font, pin
        self.width, self.height = 96, 16
        self.panel = None
        self._fonts: dict = {}
        self._size = None
        self._bright_kind = None
        self._packed: dict = {}

    async def connect(self) -> None:
        async with BT_LOCK:                 # one Bluetooth search/connect at a time (two signs, one radio)
            await self._connect()

    async def _connect(self) -> None:
        from coolledux import Panel
        dev, adv = await find_sign(self.address, self.name, 12)
        if dev is None and self.address:
            # A sign that is still connected (to this Pi's Bluetooth from before a restart) doesn't
            # advertise, so a scan can't see it. Let go of any old link, look again, and if it's
            # still not seen, connect straight to its address.
            await release(self.address)
            dev, adv = await find_sign(self.address, self.name, 8)
            if dev is None:
                LOG.info("Sign not seen in the scan; connecting straight to %s", self.address)
                dev = self.address
        if dev is None:
            raise RuntimeError("Sign not seen nearby (is it switched on, and the phone app closed?)")
        self.width, self.height = sign_size(adv) if adv is not None else (int(env("SIGN_WIDTH") or 96), int(env("SIGN_HEIGHT") or 16))
        self._size = None
        self.panel = Panel(dev, log=LOG.debug)
        await self._login()
        LOG.info("Connected to CoolLEDUX sign %s (%dx%d)", getattr(dev, "address", dev), self.width, self.height)

    async def _login(self) -> None:
        """Connect and pass the sign's password check (replaces Panel.__aenter__'s fixed login)."""
        from coolledux import protocol as p
        pn = self.panel
        pn._acks = asyncio.Queue()
        from coolledux import ble
        pn._client = ble.BleakClient(pn.address, timeout=pn.timeout)
        await pn._client.connect()
        await pn._client.start_notify(p.CHAR_UUID, pn._on_notify)
        await asyncio.sleep(0.2)
        for attempt, payload in enumerate(pin_payloads(self.pin)):
            await pn._send(p.wrap(payload))
            reply = await pn._ack(0x0D, "password")
            if len(reply) < 2 or reply[1] == 0:
                if attempt:
                    LOG.info("Password accepted (format %d)", attempt + 1)
                return
        raise RuntimeError("The sign refused the password. Put the CoolLED app password in "
                           "/etc/truck-sign.env (ORDER_SIGN_PIN or MAIN_SIGN_PIN) and restart.")

    def alive(self) -> bool:
        c = getattr(self.panel, "_client", None)
        return bool(c and c.is_connected)

    async def close(self) -> None:
        try:
            if self.panel:
                await self.panel.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass
        self.panel = None

    # ---- drawing ----
    def font_size(self) -> int:
        """Largest size whose letters, tails included (g, y, p), fit the sign's height."""
        if getattr(self, "_size", None) is None:
            self._size = 8
            for size in range(self.height + 2, 7, -1):
                try:
                    a, d = self._font(size).getmetrics()
                except Exception:  # noqa: BLE001
                    break
                if a + d <= self.height + 1:
                    self._size = size
                    break
        return self._size

    def _font(self, size: int):
        from PIL import ImageFont
        if size not in self._fonts:
            try:
                self._fonts[size] = ImageFont.truetype(self.font, size)
            except Exception:  # noqa: BLE001
                self._fonts[size] = ImageFont.load_default()
        return self._fonts[size]

    def text_px(self, text: str) -> int:
        return int(self._font(self.font_size()).getlength(text))

    def pages(self, text: str) -> list[str]:
        """Split text into pieces that each fit the sign: whole words where possible."""
        f, w = self._font(self.font_size()), self.width
        out = []
        for part in re.split(r"\s+[-|\u2013\u2014\u00b7]\s+", text):   # " - " starts a new page
            out += [x for x in self._wrap(part, f, w) if x]
        return out or [""]

    @staticmethod
    def _wrap(text: str, f, w: int) -> list[str]:
        out, cur = [], ""
        for word in text.split():
            while f.getlength(word) > w:                  # a word longer than the sign: cut it
                cut = len(word)
                while cut > 1 and f.getlength(word[:cut]) > w:
                    cut -= 1
                if cur:
                    out.append(cur)
                    cur = ""
                out.append(word[:cut])
                word = word[cut:]
            trial = f"{cur} {word}".strip()
            if f.getlength(trial) <= w:
                cur = trial
            else:
                out.append(cur)
                cur = word
        if cur:
            out.append(cur)
        return out or [""]

    def frame(self, text: str, color: str):
        from PIL import Image, ImageDraw, ImageColor
        img = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 255))
        if text:
            d = ImageDraw.Draw(img)
            d.fontmode = "1"                              # crisp pixels, no grey edges
            try:
                fill = ImageColor.getrgb(color or "#ffffff")
            except ValueError:
                fill = (255, 255, 255)
            d.text((self.width / 2, self.height / 2), text, font=self._font(self.font_size()), fill=fill, anchor="mm")
        return img

    def strip_frames(self, text: str, color: str, step: int, ms: int, hold_ms: int = 2500) -> list:
        """A message too long for the sign: starts left-aligned (readable at once), holds 2.5 s, slides
        `step` dots per frame until its end is on the sign, holds, then the playlist moves on.
        Only the hidden part travels, so it needs far fewer frames than sliding the whole text
        in and out (each frame costs ~650 B on a 96-dot sign, ~1.3 KB on a 192-dot one)."""
        from coolledux import Frame
        from PIL import Image, ImageDraw, ImageColor
        f = self._font(self.font_size())
        tw = int(f.getlength(text)) + 2
        strip = Image.new("RGBA", (max(tw, self.width), self.height), (0, 0, 0, 255))
        d = ImageDraw.Draw(strip)
        d.fontmode = "1"
        try:
            fill = ImageColor.getrgb(color or "#ffffff")
        except ValueError:
            fill = (255, 255, 255)
        d.text((1, self.height / 2), text, font=f, fill=fill, anchor="lm")
        end = max(0, strip.width - self.width)
        xs = list(range(0, end, step)) + [end]
        frames = [Frame(strip.crop((x, 0, x + self.width, self.height)), ms) for x in xs]
        frames[0] = Frame(frames[0].image, hold_ms)
        frames[-1] = Frame(frames[-1].image, hold_ms)
        return frames

    def travel(self, text: str) -> int:
        return max(0, int(self._font(self.font_size()).getlength(text)) + 2 - self.width)

    def build(self, items: list, min_seconds: float, speed: int, scroll: bool = False) -> list:
        """Frames for the whole playlist. Messages that fit stand still for min_seconds. Longer ones
        scroll (if `scroll`) or show as pages of whole words. Each item can say for itself
        (4th value: True = scroll, False = never scroll); without it, ready numbers don't scroll.
        Speed 0-100 sets scroll speed / how fast pages flip."""
        from coolledux import Frame
        page_ms = int(max(1000, 3200 - int(speed) * 20))          # speed 55 -> about 2.1 s a page
        f = self._font(self.font_size())
        plan_ = []
        for it in items:
            text, color = it[0], it[1]
            kind = it[2] if len(it) > 2 else ""
            own = it[3] if len(it) > 3 else None                 # the feed's own say: True / False / None
            if f.getlength(text) <= self.width:                     # fits: stands still
                plan_.append(("still", text, color))
                continue
            pages = self.pages(text)
            if len(pages) == 1 and f.getlength(pages[0]) <= self.width:
                plan_.append(("still", pages[0], color))
            elif scroll and (own is True or (own is None and kind != "ready")):
                plan_.append(("scroll", text, color))
            else:
                plan_.append(("pages", pages, color))
        # Always 1 dot a frame: tested on the real sign, 2-dot steps read as judder and strain the
        # eyes. Frame time is a multiple of the panel's 20 ms clock (see scroll_ms). If the
        # playlist is too long for the panel (360 frames), the longest scrolling messages show as
        # pages instead of moving in bigger steps.
        def count(pl):
            return sum(1 if k == "still" else len(x) if k == "pages" else self.travel(x) + 2 for k, x, _ in pl)
        while count(plan_) > 340 and any(k == "scroll" for k, _, _ in plan_):
            i = max((i for i, (k, _, _) in enumerate(plan_) if k == "scroll"), key=lambda i: self.travel(plan_[i][1]))
            k, x, color = plan_[i]
            plan_[i] = ("pages", self.pages(x), color)
            LOG.info("Long playlist: %r shows as pages so the rest can scroll smoothly", x[:40])
        step, frame_ms = 1, scroll_ms(speed)
        frames = []
        for k, x, color in plan_:
            if k == "still":
                frames.append(Frame(self.frame(x, color), int(max(1.0, min_seconds) * 1000)))
            elif k == "scroll":
                frames += self.strip_frames(x, color, step, frame_ms)
            else:
                frames += [Frame(self.frame(pg, color), page_ms) for pg in x]
        if not frames:
            frames = [Frame(self.frame("", "#000000"), 60000)]   # blank (sign "off")
        return frames[:360]                                         # 9 slots x 40 frames

    def _prepare(self, frames: list) -> list[tuple[bytes, bytes]]:
        """(program, compressed) per slot. Compressing is slow in Python (seconds on a Pi 3),
        so it runs off the main loop and each result is kept for next time."""
        from coolledux import plan, programs
        from coolledux import protocol as p
        out = []
        for prog in programs(plan(frames, self.width, self.height)):
            key = hash(prog)
            if key not in self._packed:
                if len(self._packed) > 40:
                    self._packed.clear()
                self._packed[key] = p.lzss_compress(prog)
            out.append((prog, self._packed[key]))
        return out

    async def _send_slots(self, slots: list[tuple[bytes, bytes]]) -> list[str]:
        """The coolledux upload steps (start, chunks, acks), with compression already done."""
        from coolledux import PanelError
        from coolledux import protocol as p
        pn, count, results = self.panel, len(slots), []
        for index, (program, packed) in enumerate(slots):
            await pn._send(p.start_packet(program, index=index, count=count, show_count=1))
            ack = await pn._ack(0x02, f"slot {index + 1} start")
            status = ack[1] if len(ack) >= 2 else 0
            if status == 1:                                     # the panel already has this slot
                results.append("cached")
                await asyncio.sleep(0.2)
                continue
            if status not in (0, 3):
                raise PanelError(f"panel rejected slot {index + 1} (status {status:02x})")
            for ci, chunk in enumerate(p.chunks(packed)):
                await pn._send(p.chunk_packet(packed, ci, chunk))
                ack = await pn._ack(0x03, f"slot {index + 1} chunk {ci + 1}")
                if len(ack) >= 2 and ack[1] != 0:
                    raise PanelError(f"slot {index + 1} chunk {ci + 1} rejected: {ack.hex(' ')}")
                await asyncio.sleep(0.03)
            results.append("sent")
            await asyncio.sleep(0.2)
        await asyncio.sleep(1.0)                                    # let the panel switch over
        return results

    async def _upload(self, frames: list) -> list[str]:
        slots = await asyncio.to_thread(self._prepare, frames)
        try:
            return await self._send_slots(slots)
        except asyncio.CancelledError:
            # stopped halfway (something new to show): drop acks that may still arrive
            await asyncio.sleep(0.4)
            q = getattr(self.panel, "_acks", None)
            while q is not None and not q.empty():
                q.get_nowait()
            raise

    @staticmethod
    def turned(frames: list, flip: bool) -> list:
        """Sign mounted upside down: turn every picture 180 degrees, so it reads the right way up
        (and scrolling still runs right to left for the people looking at it)."""
        if not flip:
            return frames
        from coolledux import Frame
        return [Frame(f.image.rotate(180), f.ms) for f in frames]

    async def show_playlist(self, items: list, min_seconds: float, speed: int, scroll: bool = False, flip: bool = False) -> list[str]:
        """Upload the playlist. With scrolling messages, the paged version goes up first (1-2 s),
        then the scrolling one (10-20 s). The gateway can stop the second step if something changes."""
        quick = self.turned(await asyncio.to_thread(self.build, items, min_seconds, speed, False), flip)
        if not scroll:
            return await self._upload(quick)
        full = self.turned(await asyncio.to_thread(self.build, items, min_seconds, speed, True), flip)
        if len(full) == len(quick):                                # nothing scrolls
            return await self._upload(quick)
        await self._upload(quick)
        return await self._upload(full)

    async def brightness(self, v: int) -> None:
        """Brightness never stops the sign: firmware versions differ (0x04 in coolledux-tools;
        some panels answer the older 0x08 instead), so try both and carry on if neither is confirmed."""
        from coolledux import PanelError
        from coolledux import protocol as p
        level = max(5, min(255, round(int(v) * 255 / 100)))
        ack, self.panel.ack_timeout = self.panel.ack_timeout, 3.0
        try:
            for kind in ((0x04,) if self._bright_kind is None else (self._bright_kind,)) + ((0x08,) if self._bright_kind is None else ()):
                try:
                    await self.panel._send(p.wrap(bytes([kind, level])))
                    await self.panel._ack(kind, "brightness")
                    self._bright_kind = kind
                    return
                except PanelError:
                    continue
            LOG.warning("Sign didn't confirm brightness; leaving it as set on the sign")
        finally:
            self.panel.ack_timeout = ack


# The Pi has one Bluetooth radio, and BlueZ runs one search at a time ("Operation already in
# progress"), so the two signs take turns to search and connect.
BT_LOCK = asyncio.Lock()


def scroll_ms(speed: int) -> int:
    """Time per 1-dot scroll step, in step with the panel's 20 ms clock (31 ms frames came out
    uneven). Speed 55 (default) -> 40 ms = 25 dots a second, the one picked on the real sign."""
    speed = int(speed)
    return 20 if speed >= 80 else 40 if speed >= 40 else 60 if speed >= 20 else 80


async def release(address: str) -> None:
    """Drop any Bluetooth link BlueZ still holds to this address (e.g. left from before a restart)."""
    try:
        p = await asyncio.create_subprocess_exec("bluetoothctl", "disconnect", address,
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(p.wait(), 6)
        await asyncio.sleep(2)
    except Exception:  # noqa: BLE001
        pass


def sign_lock(sign) -> str:
    """How well the sign itself is locked against phones nearby (reported to the staff portal):
    'pin' = a password of our own, 'default_pin' = 000000 (anyone with the CoolLED app can log in),
    'none' = this model has no password (only the Pi staying connected keeps phones out)."""
    if not hasattr(sign, "pin"):
        return "none"
    digits = "".join(c for c in (sign.pin or "") if c.isdigit())
    return "default_pin" if digits in ("", "000000") else "pin"


def pin_payloads(pin: str) -> list[bytes]:
    """CoolLEDUX password check (0x0D): a random byte, each digit XOR that byte, then an XOR
    checksum. The app's no-password login (0d 55x7 00) is PIN 000000 with byte 0x55 and the
    checksum over the scrambled digits; the other two checksum readings are fallbacks."""
    digits = [int(c) for c in (pin or "000000") if c.isdigit()][:6]
    digits += [0] * (6 - len(digits))
    nonce = random.randint(0x10, 0xFE)
    enc = bytes(d ^ nonce for d in digits)
    x = 0
    for b in enc:
        x ^= b
    return [bytes([0x0D, nonce]) + enc + bytes([x]),
            bytes([0x0D, nonce]) + enc + bytes([x ^ nonce]),
            bytes([0x0D, nonce]) + enc + bytes([x ^ nonce ^ 0x0D])]


def sign_size(adv) -> tuple[int, int]:
    """(width, height) from the advertisement if it carries them, else SIGN_WIDTH/HEIGHT or 96x16."""
    try:
        value = next(iter((adv.manufacturer_data or {}).values()))
        h, w = value[6], int.from_bytes(bytes(value[7:9]), "big")
        if 8 <= h <= 64 and 16 <= w <= 512:
            return w, h
    except (StopIteration, IndexError, AttributeError, TypeError):
        pass
    return int(env("SIGN_WIDTH") or 96), int(env("SIGN_HEIGHT") or 16)


async def find_sign(address: str | None, name: str | None, seconds: int = 12):
    """The sign by address (or name, or the first CoolLED one), with its advertisement."""
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    best = None
    for dev, adv in found.values():
        if address:
            ok = dev.address.lower() == address.lower()
        elif name:
            ok = (dev.name or "") == name
        else:
            ok = (dev.name or "").startswith(("CoolLED", "iLedBike"))
        if ok and (best is None or adv.rssi > best[1].rssi):
            best = (dev, adv)
    return best if best else (None, None)


async def scan(seconds: int = 8, everything: bool = False) -> list[dict]:
    from bleak import BleakScanner
    async with BT_LOCK:
        found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    out = []
    for dev, adv in found.values():
        if dev.name and (everything or dev.name.startswith(("CoolLED", "iLedBike"))):
            w, h = sign_size(adv)
            cool = dev.name.startswith(("CoolLED", "iLedBike")) or any(len(v) == 11 and v[1:3] == b"\x09\x08" for v in (adv.manufacturer_data or {}).values())
            out.append({"name": dev.name, "address": dev.address, "rssi": adv.rssi, "size": f"{w}x{h}" if cool else "-",
                        "adv": " ".join(f"{k}:{bytes(v).hex()}" for k, v in (adv.manufacturer_data or {}).items())})
    return sorted(out, key=lambda d: -d["rssi"])


class Gateway:
    """One sign. The Hub polls the feed and hands each sign its part (take)."""

    def __init__(self, feed: Feed | None, sign, poll: float = 3.0, px_per_sec: float | None = None, role: str = "main") -> None:
        self.feed, self.sign, self.poll, self.px_per_sec, self.role = feed, sign, poll, px_per_sec, role
        self.label = "Order Display" if role == "orders" else "Main Display"
        self.data: dict = {"power": True, "items": [], "brightness": 80, "speed": 55, "min_seconds": 6, "version": ""}
        self.changed = asyncio.Event()
        self.connected = False
        self.error = ""
        self.showing = ""
        self.last_ok = 0.0
        self.applied = {"power": None, "brightness": None, "speed": None}
        self.showing_key = ""

    # ---- what to show ----
    def items(self) -> list[dict]:
        items = [i for i in self.data.get("items") or [] if clean(i.get("text"))]
        if self.last_ok and time.time() - self.last_ok > OFFLINE_AFTER:
            items = [i for i in items if i.get("kind") not in STALE_KINDS]   # don't show old "ready" numbers offline
        return items

    def seconds_for(self, text: str, scroll: bool) -> float:
        min_s = float(self.data.get("min_seconds") or 6)
        if not scroll:
            return min_s
        pxps = self.px_per_sec or (8 + float(self.data.get("speed") or 55) * 0.45)   # rough; calibrate with SCROLL_PX_PER_SEC
        return max(min_s, (self.sign.text_px(text) + self.sign.width) / pxps + 0.5)

    def status(self) -> dict:
        return {"configured": True, "connected": self.connected, "width": self.sign.width, "height": self.sign.height,
                "showing": self.showing[:80], "error": self.error[:200], "at": int(time.time()), "lock": sign_lock(self.sign)}

    def take(self, d: dict) -> None:
        """New feed data for this sign."""
        self.last_ok = time.time()
        if d.get("version") != self.data.get("version"):
            self.data = d
            self.changed.set()
        else:
            self.data.update({k: d[k] for k in ("brightness", "speed", "min_seconds") if k in d})

    def lost_feed(self) -> None:
        if self.last_ok and time.time() - self.last_ok > OFFLINE_AFTER:
            self.changed.set()

    # ---- loops ----
    async def poll_loop(self) -> None:
        """Single-sign use (tests, older setups): poll the feed for this sign only."""
        await Hub(self.feed, {self.role: self}, self.poll).poll_loop()

    async def wait(self, seconds: float) -> bool:
        """Sleep, but wake early when the playlist changes. True if it changed."""
        try:
            await asyncio.wait_for(self.changed.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def apply_settings(self) -> None:
        want_on = bool(self.data.get("power", True)) and bool(self.items())
        if self.applied["power"] != want_on:
            await self.sign.power(want_on)
            self.applied["power"] = want_on
        for k in ("brightness", "speed"):
            v = int(self.data.get(k) or 0)
            if self.applied[k] != v:
                await getattr(self.sign, k)(v)
                self.applied[k] = v

    async def display_loop(self) -> None:
        backoff = 3
        while True:
            try:
                if not self.connected:
                    await self.sign.connect()
                    self.connected, self.error, backoff = True, "", 3
                    self.applied = {"power": None, "brightness": None, "speed": None}
                    self.showing, self.showing_key = "", ""
                await self.run_playlist()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.error = str(e) or e.__class__.__name__
                LOG.warning("%s problem: %s (retrying in %ss)", self.label, self.error, backoff)
                self.connected = False
                await self.sign.close()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def run_playlist_ux(self) -> None:
        """Panels that loop an uploaded playlist: upload when something changes, then wait."""
        self.changed.clear()
        items = self.items()
        on = bool(self.data.get("power", True)) and bool(items)
        b = int(self.data.get("brightness") or 0)
        if on and self.applied["brightness"] != b:
            await self.sign.brightness(b)
            self.applied["brightness"] = b
        shown = [(clean(i.get("text")), i.get("color") or "#ffffff", i.get("kind") or "", i.get("scroll")) for i in items] if on else []
        min_s, speed = float(self.data.get("min_seconds") or 6), int(self.data.get("speed") or 55)
        scroll = bool(self.data.get("scroll", True))
        flip = bool(self.data.get("flip", False))
        key = json.dumps([shown, min_s, speed, scroll, flip])
        if key != self.showing_key:
            t = time.time()
            self.showing_key = ""
            self.showing = " | ".join(x[0] for x in shown)[:80]
            up = asyncio.ensure_future(self.sign.show_playlist(shown, min_s, speed, scroll, flip))
            ch = asyncio.ensure_future(self.changed.wait())
            done, _ = await asyncio.wait({up, ch}, return_when=asyncio.FIRST_COMPLETED)
            if up not in done:                     # a new order is ready (or settings changed): show that first
                up.cancel()
                try:
                    await up
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
                LOG.info("%s update stopped after %.1fs: something new to show", self.label, time.time() - t)
                return
            ch.cancel()
            result = up.result()
            self.showing_key = key
            LOG.info("%s updated: %d message(s) in %.1fs (%s)%s%s", self.label, len(shown), time.time() - t, ", ".join(result),
                     ", scrolling" if scroll else ", pages", ", upside down" if flip else "")
        while True:
            if await self.wait(15):
                return
            if not self.sign.alive():
                raise RuntimeError("Sign disconnected")

    async def run_playlist(self) -> None:
        if getattr(self.sign, "playlist", False):
            return await self.run_playlist_ux()
        self.changed.clear()
        await self.apply_settings()
        items = self.items()
        if not self.applied["power"] or not items:
            self.showing = ""
            await self.wait(30)
            return
        for it in items:
            text, color = clean(it.get("text")), it.get("color") or "#ffffff"
            scroll = self.sign.text_px(text) > self.sign.width
            key = f"{color}|{text}"
            if key != self.showing:                       # one message only: send once, then just wait
                await self.sign.show(text, color, scroll)
                self.showing = key
            if await self.wait(self.seconds_for(text, scroll) if len(items) > 1 else 30):
                return                                     # new orders / settings: start over at once
            await self.apply_settings()


def view(role: str, d: dict) -> dict:
    """The part of the feed for one sign."""
    if role == "orders":
        o = dict(d.get("orders") or {"power": False, "items": [], "version": "none"})
        o.setdefault("brightness", d.get("brightness", 80))
        o.setdefault("speed", d.get("speed", 55))
        return o
    return d


class Hub:
    """Polls the feed once for all signs and reports each sign's status."""

    def __init__(self, feed: Feed, gateways: dict, poll: float = 3.0) -> None:
        self.feed, self.gateways, self.poll = feed, gateways, poll

    def status(self) -> dict:
        main = self.gateways.get("main")
        st = main.status() if main else {"configured": False, "connected": False}
        st["v"] = VERSION
        orders = self.gateways.get("orders")
        st["orders"] = orders.status() if orders else {"configured": False, "connected": False}
        return st

    async def poll_loop(self) -> None:
        while True:
            try:
                d = await asyncio.to_thread(self.feed.fetch, self.status())
                for role, gw in self.gateways.items():
                    gw.take(view(role, d))
            except urllib.error.HTTPError as e:
                LOG.warning("Feed refused (%s). Is the sign key right? Pair again in the staff portal if needed.", e.code)
            except Exception as e:  # noqa: BLE001
                LOG.warning("Feed not reachable: %s", e)
                for gw in self.gateways.values():
                    gw.lost_feed()
            await asyncio.sleep(self.poll)


def sign_roles() -> dict:
    """Which signs this Pi drives, from the env file: {"main": {...}, "orders": {...}}."""
    def read(prefix: str) -> dict:
        return {k: env(prefix + k) for k in ("ADDRESS", "NAME", "PIN", "TYPE")}
    main = read("MAIN_SIGN_")
    for k, v in read("SIGN_").items():
        main[k] = main[k] or v
    orders = read("ORDER_SIGN_")
    roles = {}
    if any(main.values()):
        roles["main"] = main
    if any(orders.values()):
        roles["orders"] = orders
    if not roles:
        roles["main"] = main   # nothing set: one sign, found by scanning
    return roles


async def pick_sign(address: str, name: str, font: str, kind: str = "", pin: str = ""):
    """CoolLEDUX panels speak their own protocol; everything else uses coolledx."""
    kind = (kind or "").lower()
    if not kind and not name:
        try:
            found = await scan(8)
            if address:
                found = [d for d in found if d["address"].lower() == address.lower()]
            name = found[0]["name"] if found else ""
        except Exception as e:  # noqa: BLE001
            LOG.warning("Couldn't scan to pick the sign type: %s", e)
    if kind == "ux" or (not kind and "UX" in (name or "").upper()[len("COOLLED"):]):
        LOG.info("Using the CoolLEDUX protocol")
        return UxSign(address, name, font, pin)
    return CoolLedSign(address, name, font)


async def main_async(args: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if "--scan" in args:
        found = await scan(10, "--all" in args)
        if not found:
            print("No CoolLED signs found. Switch the sign on, close the CoolLED1248 app on your phone, and try again.")
        for d in found:
            print(f"{d['name']:12s} {d['address']}  signal {d['rssi']} dBm  size {d['size']}  data {d['adv'] or 'none'}")
        return 0
    url, anon, key = env("SUPABASE_URL"), env("SUPABASE_ANON_KEY"), env("SIGN_KEY")
    if not (url and anon and key):
        print("Missing SUPABASE_URL / SUPABASE_ANON_KEY / SIGN_KEY (see /etc/truck-sign.env)")
        return 2
    feed = Feed(url, anon, key)
    if "--once" in args:
        d = feed.fetch({"v": VERSION, "connected": False, "note": "--once"})
        print(json.dumps(d, indent=2))
        return 0
    pxps = float(env("SCROLL_PX_PER_SEC") or 0) or None
    poll = float(env("POLL_SECONDS") or 3)
    gateways = {}
    for role, cfg in sign_roles().items():
        sign = await pick_sign(cfg["ADDRESS"], cfg["NAME"], find_font(), cfg["TYPE"], cfg["PIN"])
        gateways[role] = Gateway(feed, sign, poll, pxps, role)
        LOG.info("%s: %s %s", "Order Display" if role == "orders" else "Main Display", type(sign).__name__, cfg["ADDRESS"] or cfg["NAME"] or "(scan)")
    import signal
    task = asyncio.ensure_future(asyncio.gather(Hub(feed, gateways, poll).poll_loop(), *(g.display_loop() for g in gateways.values())))
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, task.cancel)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await task
    except asyncio.CancelledError:
        LOG.info("Stopping: letting go of the signs")
    finally:
        for g in gateways.values():   # disconnect cleanly, so the signs advertise again for the next start
            await g.sign.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main_async(sys.argv[1:])))
    except KeyboardInterrupt:
        sys.exit(0)
