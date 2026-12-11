"""
Player-like habits shared by the woodcutter and the slayer bot (Igor's TODO, Oct 2026):

- alt-tab: shortly after a successful tree / attack click, now and then look at another
  window (the RuneLite window loses the focus) for a few seconds, sometimes longer,
  then come back and look at what the character is doing;
- walk-away: after a finished cycle, now and then take a few steps via the minimap;
- home area: remember the minimap at the start, walk back when the bot wandered off;
- micro-idle: a short extra pause after a click;
- misclick: rarely click a little next to the target, then click the target again;
- a forced camera fidget when none happened for a while;
- fatigue (core/fatigue.py): slower and sloppier the longer it plays, attention lapses,
  more misclicks / pauses / alt-tabs / breaks when tired; a per-account "player" profile;
- breaks start "on cooldown" when a bot starts, a long break is forced after
  session_max_minutes, a short one after N actions without a break.

Bots use this as a mixin next to core.bot.Bot. Every setting comes from the bot's
config (fields named below); a missing field simply turns that habit off.
"""

from __future__ import annotations

import math
import random
import time

from core.control import ScriptTerminationException


def _v(cfg, name: str, default=None):
    p = getattr(cfg, name, None)
    if p is None:
        return default
    return getattr(p, "value", p)


class HumanMixin:
    """Needs self.cfg, self.client, self.control, self.log, self.camera (core.bot.Bot)."""

    # ------------------------------------------------------------ setup
    def human_init(self) -> None:
        now = time.time()
        self.last_alt_tab = now        # start "on cooldown"
        self.last_walk_away = now
        self.actions_since_fidget = 0
        self.actions_since_break = 0
        self._break_seen_until = 0.0
        c = self.control
        # treat the short and long break cooldowns as already running
        c.break_until = now
        c.long_break_end = now
        c.session_start = now
        c.session_max_seconds = 60.0 * float(_v(self.cfg, "session_max_minutes", 0) or 0)
        self._fatigue_init()
        self._random_events_init()
        self.log.info("Breaks, alt-tab and walk-away start on cooldown "
                      f"(long break forced after {c.session_max_seconds / 60:.0f} min of play)")

    def _random_events_init(self) -> None:
        """Watch for random events (core/random_events.py): a thread spots RuneLite's
        flash, the bot handles it at its next loop step (ScriptControl.on_tick)."""
        if not _v(self.cfg, "random_events_watch", True):
            return
        try:
            from core.random_events import RandomEventWatcher
            self.randoms = RandomEventWatcher(self)
            self.control.on_tick = self.randoms.tick
            self.randoms.start()
        except Exception:
            self.log.warning("Random-event watcher didn't start", exc_info=True)

    def _account_name(self) -> str:
        """The logged-in account (RuneLite's window title "RuneLite - Name"), else the slot."""
        try:
            title = str(self.client.window.title or "")
        except Exception:
            title = ""
        if " - " in title:
            return title.split(" - ", 1)[1].strip()
        import os
        return f"slot{os.environ.get('OSRS_SLOT', '0')}"

    def _fatigue_init(self) -> None:
        from core import fatigue
        strength = float(_v(self.cfg, "fatigue_strength", 0) or 0)
        fat = fatigue.get()
        c = self.control
        prof = fat.start(self._account_name(), strength, break_until_fn=lambda: c.break_until)
        if strength <= 0:
            self.log.info("Fatigue: off (fatigue_strength 0)")
            return
        # each "player" likes a different session length before a long break
        if c.session_max_seconds:
            c.session_max_seconds *= prof.session_mult
        self.log.info(f"Player profile for {prof.account}: {prof.describe()}; fatigue strength {strength:.1f}")

    @property
    def fatigue(self):
        from core import fatigue
        return fatigue.get()

    # ------------------------------------------------------------ small things
    def sleep_checked(self, seconds: float) -> None:
        """Sleep in short steps so a stop takes effect at once."""
        end = time.time() + seconds
        while time.time() < end:
            if self.control.terminate and not getattr(self, "_homing", False):
                raise ScriptTerminationException()
            time.sleep(min(0.25, max(0.0, end - time.time())))

    def micro_idle(self) -> None:
        """After a successful click, sometimes a short extra pause (looking at the screen).
        Tired: more often and a bit longer, and now and then an attention lapse (a few
        seconds of nothing - phone, drink, daydream)."""
        fat = self.fatigue
        if random.random() < fat.chance(float(_v(self.cfg, "micro_idle_chance", 0) or 0), 1.5):
            lo, hi = _v(self.cfg, "micro_idle", (0.25, 0.9))
            time.sleep(random.uniform(lo, hi) * fat.react_factor())
        lapse = fat.lapse_seconds()
        if lapse:
            prev = getattr(self, "activity", "")
            self.set_activity("short pause")
            self.log.info(f"Attention lapse: {lapse:.1f}s (fatigue {fat.level():.2f})")
            fat.rest(lapse)
            try:
                self.sleep_checked(lapse)
            finally:
                self.set_activity(prev or "working")

    def note_action(self) -> None:
        """One successful main action (tree chopped / monster killed): counts for the
        forced camera fidget and the forced short break."""
        self.actions_since_fidget += 1
        c = self.control
        if c.break_until > self._break_seen_until and time.time() >= c.break_until:
            # a break happened (and ended) since the last action
            self._break_seen_until = c.break_until
            self.actions_since_break = 0
        self.actions_since_break += 1

    def maybe_camera_fidget(self) -> bool:
        """camera_chance per action; if camera_force_every actions passed without one, force it."""
        chance = float(_v(self.cfg, "camera_chance", 0) or 0)
        every = int(_v(self.cfg, "camera_force_every", 0) or 0)
        forced = every and self.actions_since_fidget >= every
        if not forced and random.random() >= chance:
            return False
        self.camera.random_move(_v(self.cfg, "camera_rotate_time", (0.3, 1.2)),
                                float(_v(self.cfg, "camera_zoom_chance", 0.5)))
        time.sleep(random.uniform(0.2, 0.35))  # the view still eases out of the turn: don't aim yet
        if forced:
            self.log.info(f"Camera fidget (none for {self.actions_since_fidget} actions)")
        self.actions_since_fidget = 0
        return True

    def maybe_forced_break(self, limit_field: str) -> None:
        """No break for `limit` actions: take a short one now."""
        limit = int(_v(self.cfg, limit_field, 0) or 0)
        if not limit or self.actions_since_break < limit:
            return
        c = self.control
        if time.time() < c.break_until:
            return
        cfg = c.break_config
        lo, hi = cfg.break_duration.value if cfg else (12, 40)
        sec = int(random.uniform(lo, hi))
        self.log.info(f"{self.actions_since_break} actions without a break: short break of {sec}s")
        c.initialize_break(sec)
        if c.on_short_break and random.random() < c.on_short_break_chance:
            c._break_hook_pending = True
        self.actions_since_break = 0

    # ------------------------------------------------------------ alt-tab
    def maybe_alt_tab(self, still_busy, what: str = "action") -> bool:
        """Call 1-2 s after a successful main click. With alt_tab_chance (once the
        cooldown is over) the RuneLite window loses the focus for a while: mouse out of
        the window, click on the desktop, wait, mouse back in, look at the screen.
        `still_busy()` is asked after coming back (just for the log).
        Returns True when it alt-tabbed."""
        fat = self.fatigue
        # tired: alt-tabs more often (higher chance, shorter cooldown)
        chance = fat.chance(float(_v(self.cfg, "alt_tab_chance", 0) or 0), 1.0)
        cooldown = float(_v(self.cfg, "alt_tab_cooldown", 60) or 0) / (1 + 0.5 * fat.strength * fat.level())
        now = time.time()
        if not chance or now - self.last_alt_tab < cooldown:
            return False
        if time.time() < self.control.break_until or self.control.pause:
            return False
        if random.random() >= chance:
            self.last_alt_tab = now  # rolled: wait the cooldown before rolling again
            return False
        if random.random() < float(_v(self.cfg, "alt_tab_medium_chance", 0.22)):
            secs = random.uniform(*_v(self.cfg, "alt_tab_medium", (25.0, 90.0)))
            kind = "medium"
        else:
            secs = random.uniform(*_v(self.cfg, "alt_tab_short", (4.0, 18.0)))
            kind = "short"
        prev = getattr(self, "activity", "")
        fat.rest(secs)
        self.set_activity("alt tab")
        self.log.info(f"Alt-tab: another window for {secs:.0f}s ({kind}) while the {what} goes on")
        try:
            self._leave_window()
            self.sleep_checked(secs)
            self._return_to_window()
            busy = None
            try:
                busy = still_busy()
            except ScriptTerminationException:
                raise
            except Exception:
                pass
            self.log.info(f"Back from alt-tab: the {what} is " +
                          ("still going" if busy else "over" if busy is False else "?"))
        finally:
            self.last_alt_tab = time.time()
            self.set_activity(prev or "working")
        return True

    def _leave_window(self) -> None:
        """Mouse out of the RuneLite window onto the desktop and click there: the game
        loses the focus (what it sees when a player alt-tabs)."""
        import pyautogui
        from core.input import mouse_control
        w = self.client.window
        sw, sh = pyautogui.size()
        left, top = int(w.left), int(w.top)
        right, bottom = left + int(w.width), top + int(w.height)
        free = []
        if left > 60:
            free.append((10, left - 25, top + 20, bottom - 20))
        if sw - right > 60:
            free.append((right + 25, sw - 10, top + 20, bottom - 20))
        if top > 60:
            free.append((left + 20, right - 20, 10, top - 25))
        if sh - bottom > 60:
            free.append((left + 20, right - 20, bottom + 25, sh - 10))
        if not free:
            self.log.debug("No desktop around the window: just moving the mouse away")
            self.client.move_off_window()
            return
        x1, x2, y1, y2 = random.choice(free)
        x, y = random.randint(x1, max(x1, x2)), random.randint(y1, max(y1, y2))
        mouse_control.move_to(x, y)
        time.sleep(random.uniform(0.05, 0.2))
        mouse_control.press()
        time.sleep(0.3)
        try:
            still = self.client.window._is_active() if hasattr(self.client.window, "_is_active") else None
        except Exception:
            still = None
        if still:
            # the window manager kept the focus on RuneLite: give it to the desktop
            try:
                win = self.client.window
                X = win.Xlib.X
                win.display.set_input_focus(X.PointerRoot, X.RevertToPointerRoot, X.CurrentTime)
                win.display.flush()
            except Exception:
                self.log.debug("Couldn't move the focus off RuneLite", exc_info=True)
        self.log.debug(f"Alt-tab: clicked the desktop at ({x},{y}); RuneLite focused: "
                       f"{self.client.window._is_active() if hasattr(self.client.window, '_is_active') else '?'}")

    def _return_to_window(self) -> None:
        """Back: focus RuneLite, mouse to a random spot in the game view, look a moment."""
        from core.camera import GAME_VIEW
        self.client.bring_to_focus()
        x1, y1, x2, y2 = GAME_VIEW
        self.client.move_to((random.randint(x1, x2), random.randint(y1, y2)))
        time.sleep(random.uniform(0.4, 1.1))

    # ------------------------------------------------------------ walk away
    def maybe_walk_away(self, prefer: bool = False) -> bool:
        """After a finished cycle: with walk_away_chance (x3 when `prefer`, e.g. all trees
        are stumps / nothing to attack), once the cooldown is over, take one short walk
        via the minimap (3-8 tiles in a random direction), then maybe a short pause."""
        chance = float(_v(self.cfg, "walk_away_chance", 0) or 0)
        cooldown = float(_v(self.cfg, "walk_away_cooldown", 300) or 0)
        if not chance or time.time() - self.last_walk_away < cooldown:
            return False
        if random.random() >= min(1.0, chance * (3 if prefer else 1)):
            return False
        self.last_walk_away = time.time()
        prev = getattr(self, "activity", "")
        self.set_activity("roaming")
        try:
            tiles = random.uniform(*_v(self.cfg, "walk_away_tiles", (3, 8)))
            self.minimap_step(tiles)
            lo, hi = _v(self.cfg, "walk_away_pause", (0.8, 2.2))
            if random.random() < 0.7:
                self.sleep_checked(random.uniform(lo, hi))
            # wait for the walk to end (~0.6 s a tile when walking, half when running)
            self.sleep_checked(tiles * random.uniform(0.35, 0.55))
        finally:
            self.set_activity(prev or "working")
        return True

    MINIMAP_PX_PER_TILE = 4.5  # default minimap zoom (seen: 5-14 px = 1-3 tiles)

    def player_dot(self, sc=None) -> tuple[float, float]:
        """The player's white dot on the minimap (window coords). The minimap box comes from
        an offset of the world-map orb and can be a few px off; clicks 1 tile away need the
        real dot. Falls back to the box centre."""
        import numpy as np
        mm = self.client.minimap.map
        cx, cy = mm.get_center()
        try:
            sc = sc or self.client.get_screenshot()
            r = 10
            a = np.asarray(sc.convert("RGB").crop((cx - r, cy - r, cx + r, cy + r)), dtype=np.int16)
            ys, xs = np.nonzero((a.min(axis=2) >= 225))
            if 2 <= len(xs) <= 40:
                # the cluster nearest the centre (another player's dot may be close by)
                d = (xs - r) ** 2 + (ys - r) ** 2
                k = d.argmin()
                near = (np.abs(xs - xs[k]) <= 3) & (np.abs(ys - ys[k]) <= 3)
                px, py = cx - r + xs[near].mean() + 0.5, cy - r + ys[near].mean() + 0.5
                if not getattr(self, "_dot_logged", False):
                    self._dot_logged = True
                    self.log.info(f"Minimap: player dot at {px - cx:+.1f},{py - cy:+.1f} px from the box centre")
                return px, py
        except Exception:
            self.log.debug("player dot not found", exc_info=True)
        return cx, cy

    def minimap_step(self, tiles: float, toward: tuple[float, float] | None = None,
                     spread: float = 50.0, label: str = "Walk-away") -> tuple[int, int]:
        """Click the minimap `tiles` away from the player. `toward` = a minimap point: go
        roughly that way (+-`spread` degrees) instead of a random direction."""
        self._walked_at = time.time()
        mm = self.client.minimap.map
        cx, cy = mm.get_center()  # the player dot sits within ~1 px of it (measured)
        r = min(mm.width, mm.height) / 2 - 8
        dist = min(r, tiles * self.MINIMAP_PX_PER_TILE)
        if toward is not None and (toward[0] - cx or toward[1] - cy):
            ang = math.atan2(toward[1] - cy, toward[0] - cx) + math.radians(random.uniform(-spread, spread))
        else:
            ang = random.uniform(0, 2 * math.pi)
        pt = (int(cx + dist * math.cos(ang)), int(cy + dist * math.sin(ang)))
        self.client.click(pt)
        self.log.info(f"{label}: {tiles:.0f} tiles via the minimap (clicked {pt})")
        return pt

    # ------------------------------------------------------------ home area
    # Remember the minimap around the start area and walk back when the bot wandered off
    # (firemaking steps, chasing monsters, loot). The minimap turns with the camera, so the
    # remembered patch is also tried rotated: works whatever way the camera faces now.
    HOME_R = 32      # px radius kept (the rotated 44x44 core always fits inside it)
    HOME_PATCH = 22  # px half-size of the patch matched (~11 tiles across)
    HOME_ANGLE_STEP = 6  # degrees between the tried rotations

    def _minimap_full(self):
        """(grey minimap image, its top-left in window coords, centre in window coords).
        Median-filtered: the moving dots (NPCs yellow, players white, items/ashes red) are
        2-4 px and vanish, the map (paths, walls, icons) stays. Measured on the real
        minimap: plain grey matched the start area at 0.38-0.58, filtered at 0.72-0.85."""
        import cv2
        import numpy as np
        sc = self.client.get_screenshot()
        mm = self.client.minimap.map
        x1, y1, x2, y2 = mm.bounding_box
        cx, cy = mm.get_center()
        g = np.asarray(sc.convert("L").crop((x1, y1, x2, y2)), dtype=np.uint8)
        return cv2.medianBlur(g, 5).astype(np.float32), (x1, y1), (cx, cy)

    def remember_home(self) -> bool:
        """The character stands in its work area: remember where. Best: its world tile
        (World Location plugin panel, exact). Also the minimap around it (the fallback when
        the panel can't be read). A fixed `home_tile` ("x,y") in the bot's config wins."""
        fixed = str(_v(self.cfg, "home_tile", "") or "").replace(" ", "")
        tile = None
        if fixed:
            try:
                fx, fy = (int(v) for v in fixed.split(",")[:2])
                tile = (fx, fy, 0)
            except ValueError:
                self.log.warning(f"home_tile '{fixed}' is not 'x,y': ignored")
        if tile is None:
            tile = self.my_tile()
            # right after RuneLite's restart + login the panel isn't drawn yet for a few
            # seconds (Dec 2026: "not readable" at a bot start that followed a relogin)
            for _ in range(8):
                if tile is not None:
                    break
                self.sleep_checked(random.uniform(0.6, 1.0))
                tile = self.my_tile()
        self._home_tile = tile
        if tile:
            self.log.info(f"Start area: tile {tile[0]}, {tile[1]}"
                          + (" (from the home_tile setting)" if fixed else ""))
        else:
            self.log.warning("Start area: World Location panel not readable - walking back "
                             "uses the minimap picture instead (less reliable)")
        img, (x1, y1), (cx, cy) = self._minimap_full()
        r = self.HOME_R
        px, py = int(round(cx - x1)), int(round(cy - y1))
        patch = img[py - r:py + r, px - r:px + r]
        if patch.shape != (2 * r, 2 * r):
            return False
        self._home_patch = patch.copy()
        return True

    def find_home(self, rotations: bool = True):
        """Where the remembered area is on the minimap now: ((x, y) window coords,
        px from the player), or None (nothing remembered / not on the minimap)."""
        import cv2
        home = getattr(self, "_home_patch", None)
        if home is None:
            return None
        img, (x1, y1), (cx, cy) = self._minimap_full()
        r, h = self.HOME_R, self.HOME_PATCH
        best = (-1.0, None)
        thr = float(_v(self.cfg, "home_match", 0.6))
        angles = range(0, 360, self.HOME_ANGLE_STEP) if rotations else (0,)
        for a in angles:
            if a:
                m = cv2.getRotationMatrix2D((r - 0.5, r - 0.5), a, 1.0)
                rot = cv2.warpAffine(home, m, (2 * r, 2 * r), flags=cv2.INTER_LINEAR)
            else:
                rot = home
            tpl = rot[r - h:r + h, r - h:r + h]
            res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(res)
            if score > best[0]:
                best = (score, loc)
            if a == 0 and score >= thr + 0.1:
                break  # the camera didn't turn: no need to try the rotations
        score, loc = best
        if loc is None or score < thr:
            self.log.debug(f"Start area not found on the minimap (best match {score:.2f})")
            return None
        hx, hy = x1 + loc[0] + h, y1 + loc[1] + h
        self._home_score = score
        return (hx, hy), math.hypot(hx - cx, hy - cy)

    def go_home(self, max_tiles: float = 1.0, rotations: bool = True, label: str = "the start area") -> bool:
        """Walk back toward the remembered area if it is more than `max_tiles` away.
        Too far for one minimap click: click the minimap edge that way (look again later)."""
        home = getattr(self, "_home_tile", None)
        if home:
            cur = None
            for _ in range(3):  # a menu / the mouse can hide the panel for a moment
                cur = self.my_tile()
                if cur:
                    break
                time.sleep(random.uniform(0.25, 0.45))
            if cur:
                dist = math.hypot(home[0] - cur[0], home[1] - cur[1])
                if dist <= max(1.0, max_tiles):
                    return False
                self.log.info(f"Back to {label}: {dist:.0f} tiles away "
                              f"(at {cur[0]}, {cur[1]} -> {home[0]}, {home[1]})")
                prev = self.activity
                self.set_activity("walking")
                try:
                    ok = self.walk_to_tile(home, tol=random.uniform(0.8, 2.2), label=label)
                finally:
                    self.set_activity(prev if prev not in (None, "walking") else "working")
                if not ok:
                    self.log.warning(f"Couldn't get back to {label} (still "
                                     f"{self._tile_dist(home):.0f} tiles away)")
                return True
            # the minimap-picture fallback finds fake homes in forests: better wait
            self.log.debug("Tile not readable right now: not walking back this time")
            return False
        found = self.find_home(rotations)
        if not found:
            return False
        (hx, hy), dist = found
        if dist < max(4.0, max_tiles * self.MINIMAP_PX_PER_TILE):
            return False
        self.log.info(f"Back to {label}: {dist / self.MINIMAP_PX_PER_TILE:.0f} tiles away "
                      f"(minimap match {getattr(self, '_home_score', 0):.2f})")
        mm = self.client.minimap.map
        cx, cy = mm.get_center()
        rad = min(mm.width, mm.height) / 2 - 14
        if dist > rad:
            hx, hy = cx + (hx - cx) * rad / dist, cy + (hy - cy) * rad / dist
        self.set_activity("walking")
        self.client.click((int(hx + random.uniform(-2, 2)), int(hy + random.uniform(-2, 2))))
        self.sleep_checked(1.0 + min(dist, rad) / self.MINIMAP_PX_PER_TILE * 0.6 * random.uniform(0.8, 1.1))
        self.set_activity("working")
        return True

    # ------------------------------------------------------------ world tile + walking
    # The World Location plugin's Grid Info panel gives the exact tile (core/position.py).
    # Walking: click the minimap toward the target. The minimap turns with the camera, so
    # the bot learns that turn from where a click really took it (closed loop: every click
    # starts from a fresh tile reading, so a wrong guess is corrected on the next click).
    def my_tile(self, sc=None):
        """(x, y, plane) or None."""
        from core.position import read_tile
        try:
            sc = sc or self.client.get_screenshot()
            t = read_tile(sc)
        except Exception:
            self.log.debug("tile read failed", exc_info=True)
            t = None
        if t is None:
            self._tile_misses = getattr(self, "_tile_misses", 0) + 1
            if self._tile_misses in (3, 50):
                self.log.warning("Can't read the tile from the World Location panel "
                                 "(plugin off, or something covers the top-left corner?)")
        else:
            self._tile_misses = 0
        return t

    def _tile_dist(self, target) -> float:
        cur = self.my_tile()
        return math.hypot(target[0] - cur[0], target[1] - cur[1]) if cur else float("nan")

    def _wait_stopped(self, start, timeout: float, target=None, near: float = 0.0):
        """Poll the tile until the character stands still (or, with `near`, until it is
        that close to `target` - the next click can go in while it still walks)."""
        last, same, moved, t0 = start, 0, False, time.time()
        until = getattr(self, "_walk_until", None)
        while time.time() - t0 < timeout:
            self.sleep_checked(random.uniform(0.3, 0.4))  # the tile changes every game tick (0.6 s)
            if until is not None and self._run_target_seen(until):
                self._walk_stopped_early = True
                return self.my_tile() or last
            t = self.my_tile()
            if t is None:
                continue
            if near and target and math.hypot(target[0] - t[0], target[1] - t[1]) <= near:
                return t
            if t != last:
                moved, same, last = True, 0, t
            else:
                same += 1
                if (moved and same >= 2) or same >= 6:
                    break
        return last

    @staticmethod
    def _wrap(a: float) -> float:
        return (a + math.pi) % (2 * math.pi) - math.pi

    def minimap_turn(self, sc=None):
        """Camera turn in radians, clockwise (0 = north up), read from the compass; None
        when the compass doesn't match well."""
        from core.position import compass_yaw, COMPASS_FROM_GLOBE
        try:
            g = self.client.minimap.globe
            centre = (g.start_x + COMPASS_FROM_GLOBE[0], g.start_y + COMPASS_FROM_GLOBE[1])
            deg, score = compass_yaw(sc or self.client.get_screenshot(), centre)
        except Exception:
            self.log.debug("compass read failed", exc_info=True)
            return None
        if score < float(_v(self.cfg, "compass_match", 0.55)):
            self.log.debug(f"Compass not matched (score {score:.2f})")
            return None
        return math.radians(deg)

    def go_home_before_logout(self, why: str = "logging out") -> None:
        """Walk back to the start spot before the character logs out (end of the run,
        long break), so it always logs in where it works. Runs even after a stop."""
        home = getattr(self, "_home_tile", None)
        if not home:
            return
        self._homing = True
        try:
            cur = self.my_tile()
            if not cur or math.hypot(home[0] - cur[0], home[1] - cur[1]) <= 2:
                return
            self.log.info(f"Back to the start spot before {why}: {home[0]}, {home[1]}")
            self.set_activity("walking")
            self.walk_to_tile(home, tol=1.5, label="the start spot")
        except Exception:
            self.log.warning("Couldn't walk back before logging out", exc_info=True)
        finally:
            self._homing = False

    def minimap_centre(self) -> tuple[float, float]:
        """Where the character is on the minimap (window coords), from the world-map orb."""
        from core.position import MINIMAP_FROM_GLOBE
        g = self.client.minimap.globe
        return g.start_x + MINIMAP_FROM_GLOBE[0], g.start_y + MINIMAP_FROM_GLOBE[1]

    def walk_to_tile(self, target, tol: float = 1.5, label: str = "the target",
                     max_clicks: int = 14, near: float = 0.0) -> bool:
        """Walk to a world tile with minimap clicks. True when within `tol` tiles.
        Each click: read the tile (World Location panel) and the camera turn (compass),
        click the minimap toward the target, wait until the character stands still."""
        self._walked_at = time.time()  # the next click on the world waits until it stands still
        # minimap px per tile = RuneLite's minimap zoom (the launcher sets 4.0); refined below
        ppt = getattr(self, "_mm_ppt", float(_v(self.cfg, "minimap_px_per_tile", 4.0)))
        stuck = 0
        stall, last_dist = 0, None
        mm = self.client.minimap.map
        rad_px = min(mm.width, mm.height) / 2 - 14
        for i in range(max_clicks):
            if self.terminate and not getattr(self, "_homing", False):
                return False
            sc = self.client.get_screenshot()
            cur = self.my_tile(sc)
            if cur is None:
                return False
            dx, dy = target[0] - cur[0], target[1] - cur[1]
            dist = math.hypot(dx, dy)
            if dist <= tol:
                if i:
                    self.log.info(f"Back at {label} ({cur[0]}, {cur[1]}) after {i} click(s)")
                return True
            # within a few tiles but tiny clicks don't get closer (the tile is taken, or a
            # 1-tile minimap click lands next to it): near enough
            if last_dist is not None and dist <= 2.5 and dist >= last_dist - 0.3:
                stall += 1
                if stall >= 2:
                    self.log.info(f"Near {label} ({cur[0]}, {cur[1]}, {dist:.1f} tiles): good enough")
                    return True
            last_dist = dist
            yaw = self.minimap_turn(sc)
            sure = yaw is not None
            if not sure:
                yaw = getattr(self, "_mm_yaw", 0.0)
            a_world = math.atan2(-dy, dx)  # north-up minimap angle (screen y grows down)
            ang = a_world + yaw
            step = min(dist, rad_px / ppt if sure else 5.0)
            if stuck:
                # blocked (fence, wall, tree): try around it
                ang += math.radians(random.choice((-1, 1)) * random.uniform(35, 75))
                step = min(step, random.uniform(4, 7))
            step = max(1.0, step + random.uniform(-0.4, 0.3))
            cx, cy = self.minimap_centre()
            pt = (int(round(cx + step * ppt * math.cos(ang) + random.uniform(-1, 1))),
                  int(round(cy + step * ppt * math.sin(ang) + random.uniform(-1, 1))))
            self.client.click(pt)
            self.log.debug(f"Walk click at {pt} (minimap centre {cx:.1f},{cy:.1f}, {ppt:.2f} px/tile)")
            arriving = near and step >= dist - 0.5  # this click goes all the way
            self._walk_stopped_early = False
            end = self._wait_stopped(cur, timeout=3.0 + step * 0.7, target=target,
                                     near=near if arriving else 0.0)
            if self._walk_stopped_early:
                self.log.info(f"On the way to {label}: the target is in view, clicking it on the run")
                self._walked_at = 0   # no standing still before the next world click
                return True
            if arriving and math.hypot(target[0] - end[0], target[1] - end[1]) <= near:
                self.log.info(f"Almost at {label} ({end[0]}, {end[1]}): going on")
                return True
            mx, my = end[0] - cur[0], end[1] - cur[1]
            moved = math.hypot(mx, my)
            self.log.info(f"Walk: {cur[0]},{cur[1]} -> {end[0]},{end[1]} (wanted {step:.1f} tiles "
                          f"toward {target[0]},{target[1]}; camera turn "
                          f"{math.degrees(yaw):.0f} deg{'' if sure else ' (guess)'})")
            if moved < 1.0:
                stuck += 1
                if stuck >= 4:
                    return False
                continue
            stuck = 0
            if moved >= 2.5:
                err = self._wrap(ang - math.atan2(-my, mx) - yaw)
                if not sure:
                    self._mm_yaw = self._wrap(yaw + 0.6 * err)
                elif abs(math.degrees(err)) < 20 and abs(moved - step) > 0.8:
                    # walked the way we clicked but not as far: the minimap zoom differs
                    # from the px-per-tile guess (moved less = more px per tile)
                    ppt = min(8.0, max(2.5, ppt + 0.3 * (ppt * step / moved - ppt)))
                    self._mm_ppt = ppt
        return self._tile_dist(target) <= tol

    # ------------------------------------------------------------ one step aside
    PLAYER_PT = (260, 168)  # window coords: the character stands in the middle of the game view

    def step_aside(self, tries: int = 6) -> bool:
        """One small step: click the ground right next to the character in the game view
        (30-42 px away ~ one tile at the bots' zoom), only where the mouse-over says
        "Walk here" (not a tree, fire, NPC...). Falls back to a 1-tile minimap click."""
        from core.input.mouse_control import press
        px, py = self.PLAYER_PT
        start = random.uniform(0, 360)
        for i in range(tries):
            ang = math.radians(start + i * random.uniform(50, 70))
            d = random.uniform(30, 42)
            pt = (int(px + d * math.cos(ang)), int(py + d * 0.8 * math.sin(ang)))
            self.client.move_to(pt)
            time.sleep(random.uniform(0.1, 0.18))
            try:
                texts = [t.lower().strip() for t in self.client.get_hover_texts()]
            except Exception:
                texts = []
            words = " ".join(texts).strip()
            # "Walk here" often reads as '' or a few junk letters; anything else names a
            # thing under the mouse ("Chop down Tree", "Examine Fire"): a real word of 4+ letters
            import re as _re
            names = [w for w in _re.findall(r"[a-z]{4,}", words) if w not in ("walk", "here")]
            if not names:
                press()
                self.log.info(f"Step aside: clicked the ground next to the character at {pt}")
                time.sleep(random.uniform(0.9, 1.3))
                return True
            self.log.debug(f"Step aside: {pt} is not plain ground ({texts})")
        self.minimap_step(1, label="Step aside (minimap)")
        time.sleep(random.uniform(1.0, 1.4))
        return False

    # ------------------------------------------------------------ misclick
    def maybe_misclick(self, point: tuple[int, int], avoid=None) -> bool:
        """Rarely, right after a successful click: click 8-25 px next to it (the character
        walks there / stops), the caller then clicks its target again. `avoid(text)` -> True
        for mouse-over texts that must not be clicked (e.g. another monster)."""
        if random.random() >= self.fatigue.chance(float(_v(self.cfg, "misclick_chance", 0) or 0), 2.0):
            return False
        from core.input import mouse_control
        for _ in range(4):
            d = random.uniform(8, 25)
            a = random.uniform(0, 2 * math.pi)
            x, y = int(point[0] + d * math.cos(a)), int(point[1] + d * math.sin(a))
            self.client.move_to((x, y))
            time.sleep(random.uniform(0.05, 0.12))
            if avoid:
                try:
                    texts = self.client.get_hover_texts()
                except Exception:
                    texts = []
                if any(avoid(t) for t in texts):
                    continue
            mouse_control.press()
            self.log.info(f"Misclick at ({x},{y}), {d:.0f}px off: clicking the target again")
            time.sleep(random.uniform(0.15, 0.45) * self.fatigue.react_factor())
            return True
        return False

    # ------------------------------------------------------------ inventory clicks
    INV_MARGIN = 5      # px kept clear of the slot's edge
    INV_MIN_DIST = 4    # px: never (almost) the same pixel as one of the recent clicks

    def inv_slot(self, m):
        """The whole inventory slot (36x32) an item match lies in - aim there, not at the
        template's box."""
        from core import inventory
        from core.region_match import MatchResult
        cx, cy = m.get_center()
        col = max(0, min(3, round((cx - inventory.ORIGIN[0] - inventory.SLOT[0] / 2) / inventory.STEP[0])))
        row = max(0, min(6, round((cy - inventory.ORIGIN[1] - inventory.SLOT[1] / 2) / inventory.STEP[1])))
        x, y = inventory.ORIGIN[0] + col * inventory.STEP[0], inventory.ORIGIN[1] + row * inventory.STEP[1]
        return MatchResult(x, y, x + inventory.SLOT[0], y + inventory.SLOT[1])

    def inv_point(self, m) -> tuple[int, int]:
        """A random point in the item's slot, mostly near the middle, and never within a
        few px of the last clicks there (a player never hits the same pixel twice)."""
        slot = self.inv_slot(m)
        sx, sy, ex, ey = slot.bounding_box
        sx, sy, ex, ey = sx + self.INV_MARGIN, sy + self.INV_MARGIN, ex - self.INV_MARGIN, ey - self.INV_MARGIN
        cx, cy = (sx + ex) / 2, (sy + ey) / 2
        recent = getattr(self, "_inv_recent", None)
        if recent is None:
            recent = self._inv_recent = []
        pt = (int(cx), int(cy))
        for _ in range(40):
            pt = (int(round(min(ex, max(sx, random.gauss(cx, (ex - sx) / 4))))),
                  int(round(min(ey, max(sy, random.gauss(cy, (ey - sy) / 4))))))
            if all(abs(pt[0] - q[0]) + abs(pt[1] - q[1]) >= self.INV_MIN_DIST for q in recent):
                break
        recent.append(pt)
        del recent[:-8]
        return pt

    def click_inv(self, m, **kw) -> None:
        """Click an inventory item at a fresh random spot of its slot (speed varies per move)."""
        self.client.click(self.inv_point(m), **kw)

    def move_inv(self, m) -> None:
        self.client.move_to(self.inv_point(m))

    # ------------------------------------------------------------ quick / double clicks
    # ------------------------------------------------------------ clicking things that move
    # Igor (Dec 2026): quick clicks missed a lot - the character was still walking (a walk
    # that ends "almost there" goes on while the next action starts) or the camera still
    # turning, so the target slid away during the ~0.5 s mouse move. Now: after a walk,
    # wait until the character stands still before aiming; and look again when the mouse
    # is on the target, correcting the aim if it moved.
    def wait_still(self, timeout: float = 4.0) -> bool:
        """Until the World Location tile is the same on 3 looks (~0.9 s). True = still."""
        end = time.time() + timeout
        last, same = self.my_tile(), 0
        if last is None:
            return False
        while time.time() < end:
            if self.terminate and not getattr(self, "_homing", False):
                raise ScriptTerminationException()
            time.sleep(random.uniform(0.25, 0.33))
            t = self.my_tile()
            if t is None:
                continue
            if t == last:
                same += 1
                if same >= 2:
                    return True
            else:
                last, same = t, 0
        return False

    def settle_if_walked(self, timeout: float = 4.0) -> None:
        """After a walk (walk_to_tile / minimap_step): stand still first. No cost otherwise."""
        if not getattr(self, "_walked_at", 0):
            return
        self._walked_at = 0
        t0 = time.time()
        if self.wait_still(timeout):
            self.log.debug(f"Standing still after the walk ({time.time() - t0:.1f}s)")

    # ------------------------------------------------------------ moving targets
    def run_click_until(self, finder, max_px: float = 160.0):
        """For walk_to_tile (self._walk_until): a callable that says when to stop waiting
        for the walk and click the target on the run - `finder()` -> boxes of the target,
        one within max_px of the character. None when this approach walks all the way
        (1 - run_click_chance of them) or moving_aim is off."""
        if not _v(self.cfg, "moving_aim", False):
            return None
        if random.random() >= float(_v(self.cfg, "run_click_chance", 0) or 0):
            return None
        px, py = self.PLAYER_PT
        def seen():
            try:
                boxes = finder() or []
            except ScriptTerminationException:
                raise
            except Exception:
                return False
            # small targets (the fire, ~20 px) only from closer: from the top of the view it
            # slid too much before the press (Dec 10: 3 misses in a night; at 110 px the
            # Barbarian Village fire was still missed on 7 of 12 trips - now 70 px)
            near = [b for b in boxes if 25 <= math.hypot(b.get_center()[0] - px, b.get_center()[1] - py)
                    <= (max_px if max(b.width, b.height) >= 24 else min(max_px, 70))
                    and not b.contains(px, py)
                    and b.start_x > 30 and b.end_x < 482 and b.start_y > 30 and b.end_y < 305]
            if near:
                self.log.debug(f"Run click: target in view at {near[0].bounding_box}")
                try:
                    if getattr(self, "_debug_run_shots", 0) < 6:
                        self._debug_run_shots = getattr(self, "_debug_run_shots", 0) + 1
                        import os
                        root = "/mnt/d/osrs-fleet/" if os.path.isdir("/mnt/d/osrs-fleet") else ""
                        d = f"{root}data/screenshots/run_click"
                        os.makedirs(d, exist_ok=True)
                        self.client.get_screenshot().save(
                            f"{d}/{int(time.time())}-{near[0].bounding_box[0]}-{near[0].bounding_box[1]}.png")
                except Exception:
                    pass
            return bool(near)
        return seen

    def _run_target_seen(self, until) -> bool:
        """`until()` true: go (the reaction time is the looking itself - Igor: no extra
        random wait between seeing the target and clicking it)."""
        return bool(until())

    # The "world click" (Igor, Dec 2026): ONE way to click anything in the game world -
    # still or moving. Looks at the target 2-3 times to learn how it slides on screen,
    # moves the mouse (curved, as always) to where it will be, takes a last look and makes
    # a tiny correction toward where it will be at the PRESS (that delay is measured and
    # learnt per account), presses. Sometimes it glances at the mouse-over first (or always,
    # when the caller needs it); double clicks and misclicks stay as habits on top.
    def _look(self, refind, pt):
        """(box, centre, time) of the target near pt now, or None."""
        try:
            box = refind(pt)
        except ScriptTerminationException:
            raise
        except Exception:
            box = None
        if box is None:
            return None
        return box, box.get_center(), time.time()

    @staticmethod
    def _foot(box):
        """The target's bottom middle: steadier than its centre for flickering outlines (a
        fire's flames grow and shrink upward; the base stays)."""
        return ((box.start_x + box.end_x) / 2.0, float(box.end_y))

    @classmethod
    def _speed(cls, looks):
        """px/s from 2+ looks (first to last, by the targets' bottom middles; tiny = still,
        capped)."""
        (b0, _, t0), (b1, _, t1) = looks[0], looks[-1]
        c0, c1 = cls._foot(b0), cls._foot(b1)
        dt = max(0.03, t1 - t0)
        vx, vy = (c1[0] - c0[0]) / dt, (c1[1] - c0[1]) / dt
        sp = math.hypot(vx, vy)
        if sp < 20:
            return 0.0, 0.0
        if sp > 450:
            vx, vy = vx * 450 / sp, vy * 450 / sp
        return vx, vy

    @staticmethod
    def _same_shape(a, b, tol: float = 0.3) -> bool:
        """Same width (height may flicker - flames): a box half in view changes width."""
        return abs(a.width - b.width) <= tol * max(a.width, b.width, 1)

    @staticmethod
    def _capped(box, base, dx, dy):
        """base + (dx, dy), the lead capped to ~1.2 target sizes (a wrong speed reading
        never sends the click far off - Dec 2026: 100 px off a booth at the edge)."""
        cap = 1.2 * max(box.width, box.height, 12)
        d = math.hypot(dx, dy)
        if d > cap:
            dx, dy = dx * cap / d, dy * cap / d
        return int(base[0] + dx), int(base[1] + dy)

    def _fast_move(self, pt, moving: bool):
        """Mouse to a window point: the usual curved move; quicker toward a moving target
        (a hand flicks to something sliding away)."""
        if not moving:
            self.client.move_to(pt, rand_move_chance=0)
            return
        from core.input import mouse_control
        w = self.client.window
        mouse_control.move_to(pt[0] + w.left, pt[1] + w.top, speed=random.uniform(1300, 1900),
                              overshoot_prob=0.2)

    def world_click(self, pt, refind, words=None, need_hover: bool = False,
                    right: bool = False, double: bool = True) -> bool:
        """Click a target in the game world (see above). `refind(p)` -> the target's box near
        p on a fresh screenshot (None = gone). `words`: mouse-over words that name the
        target - read always when need_hover, else now and then (hover_glance_chance).
        True = pressed (whether the action started is the caller's check)."""
        from core.input.mouse_control import ClickType, click
        first = self._look(refind, pt)
        if first is None:
            return False
        # ~0.15-0.2 s between the looks: over 0.06 s the outline's own flicker (a few px)
        # looked like 90 px/s of motion (Dec 2026)
        time.sleep(random.uniform(0.1, 0.14))
        second = self._look(refind, first[1])
        if second is None:
            return False
        # a box whose size jumps between the looks (coming into view at the edge, half
        # behind something) moves its centre without the target moving: look once more;
        # still unsteady = trust no speed (the final look corrects)
        if not self._same_shape(first[0], second[0]):
            time.sleep(random.uniform(0.08, 0.12))
            third = self._look(refind, second[1])
            if third is None:
                return False
            first, second = second, third
        looks = [first, second]
        vx, vy = self._speed(looks) if self._same_shape(first[0], second[0]) else (0.0, 0.0)
        moving = bool(vx or vy)
        box, (cx, cy), t_seen = second
        # the spot inside the target: anywhere when it stands, near the middle when it moves
        ox, oy = pt[0] - first[1][0], pt[1] - first[1][1]
        if moving:
            ox, oy = ox * 0.35, oy * 0.35
        if not box.contains(int(cx + ox), int(cy + oy)):
            ox, oy = 0, 0
        # last look -> press = the small final move (its time is measured) + the rest (learnt)
        lag = getattr(self, "_final_move", 0.1) + getattr(self, "_press_lag", 0.03)
        lead = getattr(self, "_move_time", 0.3) + lag
        aim = self._capped(box, (cx + ox, cy + oy), vx * lead, vy * lead)
        t0 = time.time()
        self._fast_move(aim, moving)
        self._move_time = 0.7 * getattr(self, "_move_time", 0.3) + 0.3 * min(1.0, max(0.08, time.time() - t0))
        # last look: where it is now, and where it will be when the button goes down
        last = self._look(refind, aim)
        if last is None:
            self.log.debug(f"Target gone when the mouse got to {aim}: no click")
            return False
        looks.append(last)
        if moving:
            vx, vy = self._speed(looks[-2:]) if len(looks) >= 2 else (vx, vy)
        box, (cx, cy), t_last = last
        final = self._capped(box, (cx + ox, cy + oy), vx * lag, vy * lag)
        if not box.contains(*final) and not moving:
            final = box.get_point_within()
        if math.hypot(final[0] - aim[0], final[1] - aim[1]) >= 3:
            t1 = time.time()
            self._fast_move(final, moving)
            self._final_move = 0.7 * getattr(self, "_final_move", 0.1) + 0.3 * min(0.6, time.time() - t1)
        # mouse-over: always when needed, else a glance now and then
        glance = float(_v(self.cfg, "hover_glance_chance", 0.15) or 0)
        if words and (need_hover or random.random() < glance):
            ws = [w.lower() for w in ([words] if isinstance(words, str) else words)]
            time.sleep(random.uniform(0.05, 0.1))
            texts = [t.lower() for t in self.client.get_hover_texts() if t]
            # Igor (Dec 10): the mouse-over reading fails a lot ('', '_', 'ss' on the fire -
            # the bot then never clicked and gave up). Only a CLEAR other text stops the
            # click (e.g. "talk-to ..." when an NPC stands on the target); unreadable text
            # = click anyway, the result after the click decides (click_and_confirm)
            readable = [t for t in texts if sum(ch.isalpha() for ch in t) >= 6]
            if readable and not any(w in t for w in ws for t in readable):
                self.log.debug(f"Mouse-over {readable} doesn't name {ws}: no click")
                return False
        t_press = time.time()
        click(-1, -1, click_type=ClickType.RIGHT if right else ClickType.LEFT)
        # double clicks only on still targets: on a moving one (a walking chicken, a spot
        # sliding while the character runs) the second press lands on the ground a moment
        # later = "Walk here", which cancelled the attack (Dec 11: ~half the chicken attacks
        # needed a second click)
        if double and not right and not moving:
            self.double_press()
        if moving:
            self._learn_lag(refind, final, (vx, vy), t_last, t_press)
            self.log.debug(f"World click on a moving target ({vx:.0f},{vy:.0f} px/s) at {final}, "
                           f"lead {lead:.2f}s, final move {getattr(self, '_final_move', 0.1):.2f}s, "
                           f"extra lag {getattr(self, '_press_lag', 0.03):.2f}s")
        return True

    def click_and_confirm(self, do_click, started, label: str, tries: int = 3,
                          settle: float = 2.5, max_wait: float = 20.0) -> bool:
        """Igor's rule (Dec 10 2026) for every click in the game world: click, then judge
        the click by its RESULT, not by the mouse-over. `started()` = the expected action
        began (cooking box / cooking, bank open, fishing, chopping, a fight). After a click:
        while the character still walks, wait; once it stands, wait `settle` s more (an
        animation or the first game tick); still nothing = a misclick -> click again (up to
        `tries`). `do_click()` -> True when it pressed (False = target not in view)."""
        for attempt in range(1, tries + 1):
            if self.terminate and not getattr(self, "_homing", False):
                raise ScriptTerminationException()
            if started():
                return True
            if not do_click():
                self.log.info(f"{label}: target not in view (click {attempt}/{tries})")
                time.sleep(random.uniform(0.3, 0.6))
                continue
            if self.wait_result(started, settle=settle, max_wait=max_wait):
                if attempt > 1:
                    self.log.info(f"{label}: worked on click {attempt}")
                return True
            self.log.info(f"{label}: nothing happened after click {attempt}/{tries} - a misclick, clicking again")
        return False

    def wait_result(self, started, settle: float = 2.5, max_wait: float = 20.0) -> bool:
        """Until started() is true; the wait ends `settle` s after the character stopped
        moving (World Location tile unchanged) or at max_wait."""
        end = time.time() + max_wait
        last, still_since = self.my_tile(), time.time()
        while time.time() < end:
            if self.terminate and not getattr(self, "_homing", False):
                raise ScriptTerminationException()
            if started():
                return True
            time.sleep(random.uniform(0.2, 0.3))
            t = self.my_tile()
            if t is not None and t != last:
                last, still_since = t, time.time()
            elif time.time() - still_since >= settle:
                return bool(started())
        return bool(started())

    def _learn_lag(self, refind, pressed, v, t_last, t_press) -> None:
        """Right after a press on a moving target: where was it really at the press? The
        error along its direction says whether the bot clicks early or late - adjust the
        press lag a little (each account learns its own hand)."""
        after = self._look(refind, pressed)
        if after is None:
            self.log.debug("World click check: target not found right after the press")
            return
        abox, (cx, cy), t_after = after
        vx, vy = v
        sp2 = vx * vx + vy * vy
        if sp2 < 400:
            return
        # the target's centre at the press, estimated back from this look
        px, py = cx - vx * (t_after - t_press), cy - vy * (t_after - t_press)
        # how far behind (+) / ahead (-) of it we pressed, in seconds of its motion
        behind = ((px - pressed[0]) * vx + (py - pressed[1]) * vy) / sp2
        lag = getattr(self, "_press_lag", 0.03)
        self._press_lag = min(0.4, max(-0.05, lag + 0.3 * behind))
        # was the press inside the target (its box moved back to the press time)?
        dx, dy = px - cx, py - cy
        hit = abox.transform(int(round(dx)), int(round(dy))).contains(*pressed)
        self.counts_aim = getattr(self, "counts_aim", [0, 0])
        self.counts_aim[0 if hit else 1] += 1
        self.log.debug(f"World click check: {'HIT' if hit else 'MISS'} ({behind * 1000:+.0f} ms "
                       f"{'behind' if behind > 0 else 'ahead'}; hits {self.counts_aim[0]}, misses {self.counts_aim[1]})")

    # old names, kept for the callers
    def aim_hover_click(self, pt, refind, words, right: bool = False, tries: int = 2) -> bool:
        if _v(self.cfg, "moving_aim", False):
            for _ in range(tries + 1):
                if self.world_click(pt, refind, words, need_hover=True, right=right, double=False):
                    return True
                box = refind(pt)
                if box is None:
                    return False
                pt = box.get_point_within()
            return False
        from core.input.mouse_control import ClickType, click
        words = [w.lower() for w in ([words] if isinstance(words, str) else words)]
        for i in range(tries + 1):
            self.client.move_to(pt, rand_move_chance=0)
            box = refind(pt)
            if box is None:
                return False
            if not box.contains(*pt):
                pt = box.get_point_within()
                self.client.move_to(pt, rand_move_chance=0)
            time.sleep(random.uniform(0.06, 0.12))
            texts = [t.lower() for t in self.client.get_hover_texts() if t]
            if any(w in t for w in words for t in texts):
                click(-1, -1, click_type=ClickType.RIGHT if right else ClickType.LEFT)
                return True
            box = refind(pt)
            if box is None:
                return False
            pt = box.get_point_within()
        return False

    def aim_click(self, pt, refind=None, right: bool = False, double: bool = True) -> bool:
        """Mouse to `pt`, then look again: refind(pt) -> the target's box now (fresh
        screenshot), or None = it's gone. When `pt` is no longer inside it, a short
        correction to a new point inside before pressing. False = gone, nothing clicked."""
        from core.input.mouse_control import ClickType, click
        if refind is not None and _v(self.cfg, "moving_aim", False):
            return self.world_click(pt, refind, right=right, double=double)
        self.client.move_to(pt, rand_move_chance=0)
        if refind is not None:
            try:
                box = refind(pt)
            except ScriptTerminationException:
                raise
            except Exception:
                box = None
            if box is None:
                self.log.debug(f"Target gone when the mouse got to {pt}: no click")
                return False
            if not box.contains(*pt):
                new = box.get_point_within()
                self.log.debug(f"Target moved: aim {pt} -> {new}")
                pt = new
                self.client.move_to(pt, rand_move_chance=0)
        click(-1, -1, click_type=ClickType.RIGHT if right else ClickType.LEFT)
        if double and not right:
            self.double_press()
        return True

    @staticmethod
    def box_near(boxes, pt, max_dist: float = 90.0):
        """The box containing pt, else the nearest one within max_dist px (or None)."""
        best, bd = None, max_dist
        for b in boxes or []:
            if b.contains(*pt):
                return b
            cx, cy = b.get_center()
            d = math.hypot(cx - pt[0], cy - pt[1])
            if d < bd:
                best, bd = b, d
        return best

    def quick_click(self, target, **kw) -> bool:
        """A click without the mouse-over check; with double_click_chance it clicks a
        second time fast on the same spot (like an impatient player). True = doubled."""
        double = random.random() < float(_v(self.cfg, "double_click_chance", 0) or 0)
        if double:
            interval = random.uniform(*_v(self.cfg, "double_click_gap", (0.08, 0.16)))
            self.client.click(target, click_cnt=2, min_click_interval=interval, **kw)
        else:
            self.client.click(target, **kw)
        return double

    def double_press(self) -> bool:
        """After a raw press(): with double_click_chance a second fast press, same spot."""
        if random.random() >= float(_v(self.cfg, "double_click_chance", 0) or 0):
            return False
        from core.input.mouse_control import press
        lo, hi = _v(self.cfg, "double_click_gap", (0.08, 0.16))
        time.sleep(random.uniform(lo, hi))
        press()
        return True

    # ------------------------------------------------------------ status
    def set_activity(self, what: str) -> None:
        self.activity = what

    def count(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n
