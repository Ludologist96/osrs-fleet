"""Random events (Dec 2026, Igor's plan - research in PLAN.md).

How we notice one: the launcher turns on RuneLite's core "Random Events" plugin for every
bot. It notifies only when an event NPC targets OUR character (other players' events are
ignored and their Talk-to/Dismiss entries removed). Its notification is set to
  - flash the game canvas solid green (alpha 0x5A) for two seconds, and
  - post a game message "Random event spawned: <NPC name>" in the chat box.
A watcher thread grabs the window ~1.5x a second (no focus change, no clicks) and looks for
the flash: under a 35% green overlay every pixel has G >= 89 and R, B <= ~166, which
normal frames never have over the chat box + side panel. The bot thread handles it at
its next loop step (ScriptControl.on_tick, called from propose_break() in every bot).

Then (random_events_react on; off = watch only): 1-5 s later the bot decides, a dice roll
per event. Free-stuff events (Genie, Drunken Dwarf, Rick Turpentine, Mysterious Old Man's
gift): talk, space through the lines, the new item is dropped (bots without a bank) or banked
with the logs (woodcutter bank mode). Others: ignore / right-click Dismiss / Talk-to and
press 2 (every event's 2nd option refuses - wiki transcripts). No text reading for the
dialogue: blue "Click here to continue" pixels -> space; a dark-red title without the blue
line = an option menu -> "2". The NPC: its overhead text (yellow, naming us) is found near the
character and right-clicked; a menu with "Dismiss" is ours (the RuneLite plugin removes
Talk-to/Dismiss from other players' events). Everything is logged, screenshots saved, counted
(counts "randoms" + "re_<event>": Telegram sends a picture).
"""
from __future__ import annotations

import math
import os
import random
import re
import threading
import time

import numpy as np

# Plugin-notification settings written by the launcher (fleet/dashboard/launcher.py)
# green: magenta (the first try) is the tree-marker colour, a magenta tint made trees
# "appear" everywhere; under a green tint the markers lose their colour instead
FLASH_ARGB = "#5A00FF00"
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


def flash_score(sc, chat=None, toolplane=None) -> float:
    """Share of 'normal' pixels (G < 85, or R or B > 175) in the chat box + side panel (or,
    without those, most of the game canvas). Normal frames: lots (dark stone, black and
    white text). Under the green flash: ~0."""
    parts = []
    boxes = [m for m in (chat, toolplane) if m is not None]
    if boxes:
        crops = [sc.crop((m.start_x, m.start_y, m.end_x, m.end_y)) for m in boxes]
    else:
        crops = [sc.crop((12, 34, min(sc.width, 760), min(sc.height, 500)))]
    for c in crops:
        parts.append(np.asarray(c.convert("RGB"))[::3, ::3].reshape(-1, 3))
    px = np.concatenate(parts).astype(np.int16)
    if not len(px):
        return 1.0
    normal = (px[:, 1] < 85) | (px[:, 0] > 175) | (px[:, 2] > 175)
    return float(normal.mean())


def flashing(sc, chat=None, toolplane=None) -> bool:
    return flash_score(sc, chat, toolplane) < RandomEventWatcher.THRESHOLD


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
    # without the chat/side-panel boxes (whole canvas: the viewport has green grass, dark
    # spots) the share stays well above this in normal frames - measured on slot 8 frames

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
        if not self.pending_at:
            return
        bot = self.bot
        age = time.time() - self.pending_at
        if age < 2.3:
            return  # wait out the 2 s flash: then the chat message and the NPC are clear
        t0, self.pending_at = self.pending_at, 0.0
        try:
            npc, event, kind = self._identify(t0)
            react = bool(_cfg(bot, "random_events_react", True))
            if not react:
                self.log.info(f"Random event #{self.seen}: {event} (NPC {npc}, {kind}) - watch-only, not reacting")
            elif age > 45:
                # the bot was away (alt-tab, a long walk): the NPC leaves after ~1 min
                self.log.info(f"Random event #{self.seen}: {event} - seen {age:.0f} s ago, left it")
            else:
                self._react(npc, event, kind, t0)
        except Exception:
            self.log.warning("Random event: handling failed", exc_info=True)
        finally:
            self._save_shots(t0, getattr(self, "_event", "unknown"))

    def _identify(self, t0: float):
        bot = self.bot
        try:
            text = bot.client.get_chat_text()
        except Exception as e:
            text = ""
            self.log.debug(f"Random event: chat OCR failed: {e}")
        found = match_event(text)
        npc, event, kind = found if found else ("?", "unknown", "unknown")
        self.seen += 1
        self._event = event
        if not found:
            lines = [l for l in (text or "").splitlines() if l.strip()][-4:]
            self.log.info(f"Random event: couldn't tell which one from the chat: {lines}")
        if hasattr(bot, "counts"):
            bot.counts["randoms"] = bot.counts.get("randoms", 0) + 1
            k = f"re_{slug(event)}"
            bot.counts[k] = bot.counts.get(k, 0) + 1
        return npc, event, kind

    def _save_shots(self, t0: float, event: str):
        try:
            from core import instance
            d = "data/screenshots/random_events"
            os.makedirs(d, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(t0))
            base = f"{d}/slot{getattr(instance, 'SLOT', 0)}-{stamp}-{slug(event)}"
            if self.flash_shot is not None:
                self.flash_shot.save(f"{base}-flash.png")
            for i, sc in enumerate(getattr(self, "_shots", [])[:4]):
                sc.save(f"{base}-{i + 1}.png")
            self.bot.client.get_screenshot().save(f"{base}-end.png")
            self.log.info(f"Random event: screenshots saved as {base}*.png")
        except Exception as e:
            self.log.debug(f"Random event: couldn't save screenshots: {e}")
        self._shots = []

    # ----------------------------------------------------------- reacting
    def _react(self, npc: str, event: str, kind: str, t0: float):
        bot = self.bot
        self._shots = []
        # 1-5 s after it showed up (Igor), counted from the flash
        wait = _range(bot, "random_event_delay", (1.0, 5.0)) - (time.time() - t0)
        if wait > 0:
            bot.sleep_checked(wait)
        if kind in ("free", "free_or_offer"):
            choice = "take"
        else:
            w = [("ignore", _cfg(bot, "random_event_ignore", 0.4)),
                 ("dismiss", _cfg(bot, "random_event_dismiss", 0.35)),
                 ("refuse", _cfg(bot, "random_event_refuse", 0.25))]
            r, acc, choice = random.random() * sum(x for _, x in w), 0.0, "ignore"
            for name, x in w:
                acc += x
                if r < acc:
                    choice = name
                    break
        self.log.info(f"Random event #{self.seen}: {event} (NPC {npc}) -> {choice}")
        if choice == "ignore":
            return
        prev = getattr(bot, "activity", "")
        bot.set_activity("random event") if hasattr(bot, "set_activity") else None
        try:
            menu = self._open_npc_menu()
            if menu is None:
                self.log.info("Random event: couldn't find the NPC's menu - leaving it (it goes away by itself)")
                return
            lines, sc_menu = menu
            name = next((t for t, _ in lines if t.startswith("dismiss")), "")
            self.log.info(f"Random event: menu {[t for t, _ in lines]}")
            if choice == "dismiss":
                self._menu_click(lines, "dismiss")
                return
            before = self._used()
            if not self._menu_click(lines, "talk"):
                return
            self._dialogue(choice)
            if choice == "take":
                self._got_items(before)
        finally:
            self._close_menu()
            if hasattr(bot, "set_activity"):
                bot.set_activity(prev or "working")

    # where the character stands: the middle of the fixed-mode game view (4,4)-(516,338);
    # the camera follows it (top-down)
    VIEW = (4, 4, 516, 338)
    CENTRE = (260, 175)

    def _overhead_spots(self) -> list[tuple[int, int]]:
        """Yellow overhead text near the character (the event NPC says our name every few
        seconds): the NPC stands just below its text. Looks for ~2 s."""
        spots = []
        end = time.time() + 2.2
        while time.time() < end and not spots:
            sc = self.bot.client.get_screenshot()
            a = np.asarray(sc.crop(self.VIEW).convert("RGB")).astype(np.int16)
            m = (a[:, :, 0] > 215) & (a[:, :, 1] > 215) & (a[:, :, 2] < 70)
            ys, xs = np.nonzero(m)
            if len(xs) >= 25:
                x0, y0 = self.VIEW[:2]
                pts = np.stack([xs + x0, ys + y0], 1)
                d = np.hypot(pts[:, 0] - self.CENTRE[0], pts[:, 1] - self.CENTRE[1])
                pts = pts[d < 170]
                if len(pts) >= 25:
                    # text lines: group by row bands, take each band's middle
                    for band in np.unique(pts[:, 1] // 16):
                        b = pts[pts[:, 1] // 16 == band]
                        if len(b) >= 20:
                            spots.append((int(np.median(b[:, 0])), int(b[:, 1].max()) + 28))
            if not spots:
                time.sleep(0.3)
        return spots

    def _open_npc_menu(self):
        """Right-click where the event NPC should be until a menu with Dismiss shows.
        Overhead-text spots first, then a few spots around the character."""
        from core.input.mouse_control import ClickType
        cx, cy = self.CENTRE
        cand = self._overhead_spots()
        ring = []
        for r in (38, 60):
            for k in random.sample(range(8), 8):
                ang = k * math.pi / 4 + random.uniform(-0.2, 0.2)
                ring.append((int(cx + r * math.cos(ang)), int(cy + 0.8 * r * math.sin(ang))))
        tries = cand[:3] + ring[:7]
        if cand:
            self.log.info(f"Random event: overhead text near the character at {cand[:3]}")
        for x, y in tries:
            if self.bot.control.terminate:
                return None
            pt = (x + random.randint(-4, 4), y + random.randint(-4, 4))
            self.bot.client.click(pt, click_type=ClickType.RIGHT)
            time.sleep(random.uniform(0.2, 0.35))
            got = self._read_menu()
            if got is None:
                continue
            lines, sc = got
            if any(t.startswith("dismiss") for t, _ in lines):
                self._shots.append(sc)
                return got
            self._close_menu()
        return None

    def _read_menu(self):
        from core import ocr, tools
        from core.region_match import MatchResult
        client = self.bot.client
        for _ in range(3):
            sc = client.get_screenshot()
            try:
                menu = client.get_right_click_menu(sc)
                break
            except Exception:
                time.sleep(0.15)
        else:
            return None
        if menu.width < 20 or menu.height < 25:
            return None   # not a real menu (Dec 10: a sliver crashed the crop below)
        n = max(1, round((menu.height - 19) / 15))
        lines = []
        for i in range(n):
            y = menu.start_y + 19 + i * 15
            row = MatchResult(menu.start_x + 3, y, menu.end_x - 3, y + 15)
            img = tools.mask_above_color_value(row.crop_in(sc), 150)
            try:
                text = ocr.execute(img, font=ocr.FontChoice.RUNESCAPE_BOLD_12,
                                   psm=ocr.TessPsm.SINGLE_LINE, raise_on_blank=False).strip().lower()
            except Exception:
                text = ""
            # OCR: "dismlss", "talk-ta"
            fixed = text
            if text[:5] in ("dismi", "disml", "dlsmi") or text.startswith("dism"):
                fixed = "dismiss" + text[7:]
            if text.startswith("talk") or text.startswith("ta1k") or text.startswith("tak-"):
                fixed = "talk-to" + text[7:]
            lines.append((fixed, row))
        self._menu_box = menu
        return lines, sc

    def _menu_click(self, lines, verb: str) -> bool:
        from core.input.mouse_control import click
        from core.region_match import MatchResult
        for text, row in lines:
            if text.startswith(verb):
                target = MatchResult(row.start_x + 4, row.start_y + 3,
                                     min(row.end_x - 4, row.start_x + 60), row.end_y - 3)
                # no random detour: leaving the menu box closes it
                self.bot.client.move_to(target.get_point_within(), rand_move_chance=0)
                click(-1, -1)
                self.log.info(f"Random event: clicked '{text}'")
                time.sleep(random.uniform(0.6, 1.0))
                return True
        self.log.info(f"Random event: no '{verb}' line in the menu")
        return False

    def _close_menu(self):
        menu = getattr(self, "_menu_box", None)
        self._menu_box = None
        if menu is None:
            return
        try:
            self.bot.client.get_right_click_menu(self.bot.client.get_screenshot())
        except Exception:
            return  # already closed
        x = menu.start_x - random.randint(40, 80) if menu.start_x > 100 else menu.end_x + random.randint(40, 80)
        self.bot.client.move_to((x, menu.start_y + random.randint(0, 40)))

    # dialogue in the chat box, read by colour (no OCR)
    def _dialogue_state(self, sc) -> str:
        chat = self.bot.client.sectors.chat
        a = np.asarray(sc.crop((chat.start_x, chat.start_y, chat.end_x, chat.end_y)).convert("RGB")).astype(np.int16)
        h, w = a.shape[:2]
        bottom = a[int(h * 0.72):, int(w * 0.2):int(w * 0.8)]   # "Click here to continue"
        blue = int(((bottom[:, :, 2] > 170) & (bottom[:, :, 0] < 70) & (bottom[:, :, 1] < 70)).sum())
        top = a[:int(h * 0.28), int(w * 0.15):int(w * 0.85)]    # "Select an Option" / NPC name
        red = int(((top[:, :, 0] > 100) & (top[:, :, 1] < 40) & (top[:, :, 2] < 40)).sum())
        # the normal chat shows the input line "Name: *" bottom-left; a dialogue hides it
        left = a[int(h * 0.85):, :int(w * 0.35)]
        star = int(((left[:, :, 2] > 170) & (left[:, :, 0] < 70) & (left[:, :, 1] < 70)).sum())
        if blue >= 40:
            return "continue"
        if red >= 25 and star < 8:
            return "options"
        return "none"

    def _dialogue(self, choice: str, timeout: float = 20.0):
        """Space through the lines; an option menu -> "2" (refuse; free-stuff NPCs that
        offer a minigame instead - the Old Man's Maze/Mime - are refused too)."""
        from core.input import keys as keyboard
        end, idle_since, steps = time.time() + timeout, None, 0
        while time.time() < end and not self.bot.control.terminate:
            sc = self.bot.client.get_screenshot()
            st = self._dialogue_state(sc)
            if st == "none":
                idle_since = idle_since or time.time()
                if time.time() - idle_since > (2.5 if steps else 4.0):
                    break
                time.sleep(0.3)
                continue
            idle_since = None
            if len(self._shots) < 4:
                self._shots.append(sc)
            time.sleep(random.uniform(0.5, 1.6))   # reading the line
            key = "space" if st == "continue" else "2"
            keyboard.press_and_release(key)
            steps += 1
            self.log.info(f"Random event: dialogue {st} -> {key}")
            time.sleep(random.uniform(0.5, 0.9))
        self.log.info(f"Random event: dialogue done ({steps} step(s))")

    def _used(self):
        from core import inventory
        try:
            return inventory.used_slots(self.bot.client.get_screenshot())
        except Exception:
            return []

    def _got_items(self, before):
        """New inventory slots after a free-stuff event: the bot decides (bank mode keeps
        them for the bank trip); default: shift-drop them."""
        time.sleep(random.uniform(0.6, 1.2))
        now = self._used()
        new = [r for r in now if not any(b.contains(*r.get_center()) for b in before)]
        if not new:
            self.log.info("Random event: no new item in the inventory (full, or on the ground)")
            return
        self.log.info(f"Random event: got {len(new)} item(s)")
        hook = getattr(self.bot, "random_event_items", None)
        if hook is not None and hook(new):
            return
        self.drop_slots(new)

    def drop_slots(self, slots):
        from core.input import keys as keyboard
        from core.input.mouse_control import press
        bot = self.bot
        time.sleep(random.uniform(0.4, 1.0))
        keyboard.press("shift")
        try:
            for r in slots:
                bot.move_inv(r) if hasattr(bot, "move_inv") else bot.client.move_to(r.get_point_within())
                time.sleep(random.uniform(0.06, 0.14))
                press()
                time.sleep(random.uniform(0.15, 0.35))
        finally:
            keyboard.release("shift")
        self.log.info(f"Random event: dropped {len(slots)} item(s)")


def _cfg(bot, name, default):
    p = getattr(getattr(bot, "cfg", None), name, None)
    if p is None:
        return default
    return getattr(p, "value", p)


def _range(bot, name, default) -> float:
    v = _cfg(bot, name, default)
    try:
        lo, hi = v
    except Exception:
        lo, hi = default
    return random.uniform(float(lo), float(hi))
