"""Random events (Dec 2026, Igor's plan - research in PLAN.md).

How we notice one: the launcher turns on RuneLite's core "Random Events" plugin for every
bot. It notifies only when an event NPC targets OUR character (other players' events are
ignored and their Talk-to/Dismiss entries removed). Its notification is set to
  - flash the game canvas solid magenta (alpha 0x5A) for two seconds, and
  - post a game message "Random event spawned: <NPC name>" in the chat box.
A watcher thread grabs the window ~1.5x a second (no focus change, no clicks) and looks for
the flash: under a 35% magenta overlay every pixel has R >= 90 and B >= 90 and G <= ~166,
which normal frames never have over the chat box + side panel. The bot thread handles it at
its next loop step (ScriptControl.on_tick, called from propose_break() in every bot).

Phase 1 (now): WATCH only - read which event it is from the chat message, save screenshots,
count it (counts "randoms" + "re_<event>": Telegram sends a picture). No clicks.
Phase 2: react (1-5 s after it appears, dice per event): free-stuff events -> talk, take,
drop (bank in bank mode); others -> ignore / Dismiss / talk + option 2 (refuse).
"""
from __future__ import annotations

import os
import random
import re
import threading
import time

import numpy as np

# Plugin-notification settings written by the launcher (fleet/dashboard/launcher.py)
FLASH_ARGB = "#5AFF00FF"
NOTIFICATION = ('{"enabled":true,"initialized":true,"override":true,"tray":false,'
                '"requestFocus":"OFF","sound":"OFF","volume":0,"timeout":0,"gameMessage":true,'
                f'"flash":"SOLID_TWO_SECONDS","flashColor":"{FLASH_ARGB}","sendWhenFocused":true}}')

# NPC name in the notification -> our event key. Free stuff = talk and take an item, no
# teleport, no choice (wiki transcripts). Dialogue option 1 accepts, 2 refuses.
EVENTS = {
    "genie": ("Genie", "free"),
    "drunken dwarf": ("Drunken Dwarf", "free"),
    "rick turpentine": ("Rick Turpentine", "free"),
    "mysterious old man": ("Mysterious Old Man", "free_or_offer"),  # gift, or Maze/Mime offer
    "count check": ("Count Check", "talk"),
    "sandwich lady": ("Sandwich lady", "tray"),
    "sergeant damien": ("Drill Demon", "offer"),
    "freaky forester": ("Freaky Forester", "offer"),
    "leo": ("Gravedigger", "offer"),
    "bee keeper": ("Beekeeper", "offer"),
    "beekeeper": ("Beekeeper", "offer"),
    "flippa": ("Pinball", "offer"),
    "postie pete": ("Evil twin", "offer"),
    "capt' arnav": ("Capt' Arnav's Chest", "offer"),
    "dunce": ("Surprise Exam", "offer"),
    "evil bob": ("Evil Bob", "offer"),
    "prison pete": ("Prison Pete", "offer"),
    "pillory guard": ("Pillory", "offer"),
    "quiz master": ("Quiz Master", "offer"),
    "niles": ("Certers", "unknown"), "miles": ("Certers", "unknown"), "giles": ("Certers", "unknown"),
    "frog": ("Kiss the frog", "unknown"),
    "dr jekyll": ("Jekyll and Hyde", "unknown"),
    "strange plant": ("Strange plant", "unknown"),
}


def flash_score(sc, chat, toolplane) -> float:
    """Share of 'normal' pixels (min(R,B) < 85 or G > 175) in the chat box + side panel.
    Normal frames: lots (dark stone, black text, white text). Under the magenta flash: ~0."""
    parts = []
    for m in (chat, toolplane):
        if m is None:
            continue
        a = np.asarray(sc.crop((m.start_x, m.start_y, m.end_x, m.end_y)).convert("RGB"))[::3, ::3]
        parts.append(a.reshape(-1, 3))
    if not parts:
        return 1.0
    px = np.concatenate(parts).astype(np.int16)
    normal = (np.minimum(px[:, 0], px[:, 2]) < 85) | (px[:, 1] > 175)
    return float(normal.mean())


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def match_event(text: str) -> tuple[str, str, str] | None:
    """From OCR'd chat text: (npc name, event, kind) of the latest 'Random event spawned' line."""
    from core import tools
    best = None
    for line in (text or "").lower().splitlines():
        if "spawn" not in line and "random" not in line:
            continue
        tail = line.split(":")[-1].strip()
        for npc, (event, kind) in EVENTS.items():
            sim = max(tools.text_similarity(tail, npc), 1.0 if npc in line else 0.0)
            if sim >= 0.75 and (best is None or sim >= best[0]):
                best = (sim, npc, event, kind)
    return best[1:] if best else None


class RandomEventWatcher:
    """Watches one bot's RuneLite window for the random-event flash (own thread)."""

    PERIOD = 0.65        # s between looks (the flash lasts 2 s)
    THRESHOLD = 0.004    # flash_score below this = flash

    def __init__(self, bot):
        self.bot = bot
        self.log = bot.log
        self.pending_at = 0.0       # when a flash was first seen (0 = nothing to handle)
        self.flash_shot = None
        self._in_flash = False
        self._stop = threading.Event()
        self._thread = None
        self.seen = 0

    # ----------------------------------------------------------- watcher thread
    _active = None  # one watcher per bot app: a new bot's watcher stops the old one

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        old = RandomEventWatcher._active
        if old is not None and old is not self:
            old.stop()
        RandomEventWatcher._active = self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="random-events", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _grab(self):
        """The RuneLite window, without focusing it (mss straight from the screen)."""
        import mss
        from PIL import Image
        w = self.bot.client.window
        if w is None:
            return None
        with mss.mss() as sct:
            g = sct.grab((w.left, w.top, w.left + w.width, w.top + w.height))
        return Image.frombytes("RGB", g.size, g.rgb)

    def _run(self):
        misses = 0
        while not self._stop.is_set() and not self.bot.control.terminate:
            time.sleep(self.PERIOD)
            try:
                c = self.bot.client
                sc = self._grab()
                if sc is None:
                    continue
                score = flash_score(sc, c.sectors.chat, c.sectors.toolplane)
                misses = 0
            except Exception as e:
                misses += 1
                if misses in (3, 50):
                    self.log.debug(f"Random-event watcher: couldn't look ({e})")
                continue
            flash = score < self.THRESHOLD
            if flash and not self._in_flash and not self.pending_at:
                self.pending_at = time.time()
                self.flash_shot = sc
                self.log.info(f"Random event: RuneLite's flash seen (score {score:.4f})")
            self._in_flash = flash

    # ----------------------------------------------------------- bot thread
    def tick(self):
        """Called from the bot's loop (ScriptControl.on_tick). Handles a seen event once."""
        if not self.pending_at or time.time() - self.pending_at < 2.3:
            return  # wait out the 2 s flash: then the chat message and the NPC are clear
        t0, self.pending_at = self.pending_at, 0.0
        try:
            self._watch_only(t0)
        except Exception:
            self.log.warning("Random event: handling failed", exc_info=True)

    def _watch_only(self, t0: float):
        bot = self.bot
        try:
            text = bot.client.get_chat_text()
        except Exception as e:
            text = ""
            self.log.debug(f"Random event: chat OCR failed: {e}")
        found = match_event(text)
        npc, event, kind = found if found else ("?", "unknown", "unknown")
        self.seen += 1
        self.log.info(f"Random event #{self.seen}: {event} (NPC {npc}, {kind}) - watch-only, not reacting")
        if not found:
            lines = [l for l in (text or "").splitlines() if l.strip()][-4:]
            self.log.info(f"Random event: couldn't tell which one from the chat: {lines}")
        try:
            from core import instance
            d = "data/screenshots/random_events"
            os.makedirs(d, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(t0))
            base = f"{d}/slot{getattr(instance, 'SLOT', 0)}-{stamp}-{slug(event)}"
            if self.flash_shot is not None:
                self.flash_shot.save(f"{base}-flash.png")
            bot.client.get_screenshot().save(f"{base}.png")
            self.log.info(f"Random event: screenshots saved as {base}*.png")
        except Exception as e:
            self.log.debug(f"Random event: couldn't save screenshots: {e}")
        if hasattr(bot, "counts"):
            bot.counts["randoms"] = bot.counts.get("randoms", 0) + 1
            k = f"re_{slug(event)}"
            bot.counts[k] = bot.counts.get(k, 0) + 1
