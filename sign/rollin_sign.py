#!/usr/bin/env python3
"""
Roll-In Shawarma LED sign gateway (Raspberry Pi in the truck).

Every few seconds it asks Supabase (sign_feed) what the sign should show, then sends it to
the CoolLED1248 sign over Bluetooth: order-ready numbers, events, holiday greetings and the
usual messages, all set in Staff portal -> LED sign.

  python3 rollin_sign.py          run (systemd does this)
  python3 rollin_sign.py --scan   list CoolLED signs nearby (name + address)
  python3 rollin_sign.py --once   fetch once and print what would show (no Bluetooth)

Settings come from /etc/rollin-sign.env (written by install.sh):
  SUPABASE_URL, SUPABASE_ANON_KEY (public key), SIGN_KEY (from the staff portal),
  SIGN_ADDRESS (optional, e.g. AA:BB:CC:DD:EE:FF), SIGN_NAME (optional, e.g. CoolLEDX),
  SIGN_FONT (optional .ttf), POLL_SECONDS (default 3), SCROLL_PX_PER_SEC (optional calibration),
  SIGN_WIDTH / SIGN_HEIGHT (optional; only used when the sign doesn't advertise its size)

Only order numbers (and first names if you turn that on) reach this device. Nothing is stored.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request

VERSION = "1.0.2"
LOG = logging.getLogger("rollin-sign")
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
    """The driver uses < > as color markers; keep text plain and one line."""
    return " ".join(str(text or "").replace("<", "(").replace(">", ")").split())[:160]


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


def sign_size(adv) -> tuple[int, int]:
    """(width, height) from the advertisement if it carries them, else SIGN_WIDTH/HEIGHT or 96x16."""
    try:
        value = next(iter((adv.manufacturer_data or {}).values()))
        h, w = value[6], value[8]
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


async def scan(seconds: int = 8) -> list[dict]:
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    out = []
    for dev, adv in found.values():
        if dev.name and dev.name.startswith(("CoolLED", "iLedBike")):
            w, h = sign_size(adv)
            out.append({"name": dev.name, "address": dev.address, "rssi": adv.rssi, "size": f"{w}x{h}",
                        "adv": " ".join(f"{k}:{bytes(v).hex()}" for k, v in (adv.manufacturer_data or {}).items())})
    return sorted(out, key=lambda d: -d["rssi"])


class Gateway:
    def __init__(self, feed: Feed, sign, poll: float = 3.0, px_per_sec: float | None = None) -> None:
        self.feed, self.sign, self.poll, self.px_per_sec = feed, sign, poll, px_per_sec
        self.data: dict = {"power": True, "items": [], "brightness": 80, "speed": 55, "min_seconds": 6, "version": ""}
        self.changed = asyncio.Event()
        self.connected = False
        self.error = ""
        self.showing = ""
        self.last_ok = 0.0
        self.applied = {"power": None, "brightness": None, "speed": None}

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

    # ---- loops ----
    async def poll_loop(self) -> None:
        while True:
            status = {"v": VERSION, "connected": self.connected, "width": self.sign.width, "height": self.sign.height,
                      "showing": self.showing[:80], "error": self.error[:200], "at": int(time.time())}
            try:
                d = await asyncio.to_thread(self.feed.fetch, status)
                self.last_ok = time.time()
                if d.get("version") != self.data.get("version"):
                    self.data = d
                    self.changed.set()
                else:
                    self.data.update({k: d[k] for k in ("brightness", "speed", "min_seconds") if k in d})
            except urllib.error.HTTPError as e:
                LOG.warning("Feed refused (%s). Is the sign key right? Pair again in the staff portal if needed.", e.code)
            except Exception as e:  # noqa: BLE001
                LOG.warning("Feed not reachable: %s", e)
                if self.last_ok and time.time() - self.last_ok > OFFLINE_AFTER:
                    self.changed.set()
            await asyncio.sleep(self.poll)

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
                    self.showing = ""
                await self.run_playlist()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.error = str(e) or e.__class__.__name__
                LOG.warning("Sign problem: %s (retrying in %ss)", self.error, backoff)
                self.connected = False
                await self.sign.close()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def run_playlist(self) -> None:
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


async def main_async(args: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if "--scan" in args:
        found = await scan(10)
        if not found:
            print("No CoolLED signs found. Switch the sign on, close the CoolLED1248 app on your phone, and try again.")
        for d in found:
            print(f"{d['name']:12s} {d['address']}  signal {d['rssi']} dBm  size {d['size']}  data {d['adv'] or 'none'}")
        return 0
    url, anon, key = env("SUPABASE_URL"), env("SUPABASE_ANON_KEY"), env("SIGN_KEY")
    if not (url and anon and key):
        print("Missing SUPABASE_URL / SUPABASE_ANON_KEY / SIGN_KEY (see /etc/rollin-sign.env)")
        return 2
    feed = Feed(url, anon, key)
    if "--once" in args:
        d = feed.fetch({"v": VERSION, "connected": False, "note": "--once"})
        print(json.dumps(d, indent=2))
        return 0
    sign = CoolLedSign(env("SIGN_ADDRESS"), env("SIGN_NAME"), find_font())
    pxps = float(env("SCROLL_PX_PER_SEC") or 0) or None
    gw = Gateway(feed, sign, float(env("POLL_SECONDS") or 3), pxps)
    await asyncio.gather(gw.poll_loop(), gw.display_loop())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main_async(sys.argv[1:])))
    except KeyboardInterrupt:
        sys.exit(0)
