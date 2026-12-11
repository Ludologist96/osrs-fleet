from bots.core import BotConfigMixin
from bots.core.habits import HabitsConfig
from bots.core.cfg_types import StringListParam, BooleanParam, StringParam, IntParam, FloatParam, RGBParam, RangeParam, BreakCfgParam, RGBListParam, RouteParam, WaypointParam, ItemParam
from core.bot import Bot
from core.bank import BankInterface
from core.human import HumanMixin

from core import tools, inventory
from core.camera import Camera
from core.region_match import MatchResult
from core.osrs_client import ToolplaneTab
from core.control import ScriptControl, ScriptTerminationException

from PIL import Image
import math
import random
import time
import pyautogui
from core.logger import get_logger
import sys
from core.input import keys as keyboard  # works on Windows and on fleet virtual displays

class BotConfig(HabitsConfig):
    # Configuration parameters

    # Tree configuration
    tree_tiles: RGBListParam = RGBListParam([
        RGBParam(255, 0, 255),  # Magenta by default
        RGBParam(255, 0, 200),  # Another shade
        #RGBParam(255, 0, 150),  # Yet another shade
    ])
    # Retry configuration
    max_retries: IntParam = IntParam(3)  # Maximum number of retries before giving up
    
    # Optional configuration
    chop_click_delay: RangeParam = RangeParam(0.25, 0.65)
    inventory_check_delay: RangeParam = RangeParam(1.6, 3.4)
    # Wait until the player stops walking after clicking a tree. Needs RuneLite's
    # player position overlay; without it every click wastes ~5 s retrying.
    wait_while_walking: BooleanParam = BooleanParam(False)
    

    # --- player habits: the shared ones are in bots/core/habits.py; woodcutter-only below ---
    # Sometimes click a tree without waiting for its mouse-over text (checked after).
    skip_hover_chance: FloatParam = FloatParam(0.40)
    skip_hover_check: RangeParam = RangeParam(0.9, 1.4)    # s until "is it chopping?"
    # Tree colours: sometimes a random order instead of cycling through them.
    color_shuffle_chance: FloatParam = FloatParam(0.20)
    # Before a click, sometimes move the mouse a bit away and back.
    pre_click_wiggle_chance: FloatParam = FloatParam(0.08)

    ###########################################
    # Willows at Draynor Village
    ###########################################
    log_type: ItemParam = ItemParam("Willow logs")  # Default log name
    # Mouse-over text a marked tree must show before the bot clicks it, so a marked
    # tree of the wrong type is skipped. "Chop down Tree" = normal trees only;
    # e.g. "Chop down Oak" for oaks, "Chop down Willow" for willows.
    tree_hover: StringParam = StringParam("Chop down Tree")
    trees_per_color: IntParam = IntParam(4)  # marked trees of one colour to try per round
    # Drop mode: never drop these (an axe carried in the inventory).
    keep_items: StringListParam = StringListParam([
        "Bronze axe", "Iron axe", "Steel axe", "Black axe", "Mithril axe", "Adamant axe", "Rune axe",
        "Tinderbox",
    ])
    # After clicking a tree, wait up to this long (seconds) for chopping to start,
    # e.g. while the character walks there, before clicking anything else.
    chop_start_timeout: FloatParam = FloatParam(11.0)
    drop_items: BooleanParam = BooleanParam(False)  # True = drop logs, False = bank logs
    # Firemaking: after each tree, light the logs right away (left-click the tinderbox, then
    # a log). The character steps aside after each fire; where a fire can't be lit (a fire
    # already there, a blocked tile) it walks a few tiles and tries again.
    burn_logs: BooleanParam = BooleanParam(False)
    # Firemaking: light the logs once about this many are in the inventory (a new number
    # each round), then all of them, then back to the trees (Igor, Dec 11 2026: 28 logs
    # in one go meant long fire lines through other people's fires).
    burn_at: RangeParam = RangeParam(8, 12)
    tinderbox: ItemParam = ItemParam("Tinderbox")
    fire_timeout: FloatParam = FloatParam(6.0)         # s for the log to leave the inventory (else: can't light here)
    fire_timeout_max: FloatParam = FloatParam(60.0)    # s kneeling until the fire catches (low level: long)
    fire_step_px: FloatParam = FloatParam(1.0)         # minimap move (px) = the character stepped off the fire
    fire_step_diff: FloatParam = FloatParam(8.0)       # ...or this much change of the minimap picture
    home_match: FloatParam = FloatParam(0.6)           # minimap match needed to walk back to the trees
    home_max_tiles: FloatParam = FloatParam(8.0)       # farther than this from the trees -> walk back
    home_tile: StringParam = StringParam("")           # "x,y" world tile of the trees (empty = where the bot starts)
    fire_moves: IntParam = IntParam(3)                 # moves to another spot before giving up on a log
    fire_move_tiles: RangeParam = RangeParam(1, 1)      # can't light here: step this far (1 tile is enough)
    fire_click_gap: RangeParam = RangeParam(0.15, 0.45)  # between tinderbox and log click
    fire_step_wait: RangeParam = RangeParam(0.3, 0.8)    # after a fire: a short look before the next log
    fire_tile: StringParam = StringParam("")           # no longer used (Dec 11: no fixed fire spot) - kept for old saved configs
    fire_lane_tiles: IntParam = IntParam(12)           # no longer used (Dec 11) - kept for old saved configs
    # Fire lines (Igor, Dec 11 2026: going back to one remembered fire spot every round met
    # the old fires there - 33 "can't light" for 21 fires - and looked robotic). Now each
    # round starts on a fresh tile near where it stands, on a row the screen shows free of
    # fires toward the west (fires push the character west); blocked = one row aside.
    fire_tile_px: FloatParam = FloatParam(29.0)        # one tile on screen at the home zoom (learnt from fire spacing)
    fire_start_max: IntParam = IntParam(4)             # line start at most this many tiles from where it stands
    fire_line_check: IntParam = IntParam(8)            # free tiles wanted west of the start (fewer logs: that many)
    fire_flame_px: IntParam = IntParam(4)              # flame-coloured px around a tile = a fire there
    fire_asides: IntParam = IntParam(4)                # rows aside for one log before a new line start
    # The character's own tile middle on the screen is this many px below PLAYER_PT (that
    # point is its body; the fires of its row sat 9 px lower, Dec 11)
    ground_dy: IntParam = IntParam(9)
    xp_drop_match: FloatParam = FloatParam(0.75)       # firemaking XP drop icon match (= the fire is lit)
    bank_tile: RGBParam = RGBParam(0, 255, 0)  # colour the launcher highlights the bankers in (bank mode)
    # Object Markers colour of bank booths (the launcher recolours every marked booth to it,
    # so a booth is never taken for a tree): left-click "Bank" in one click, as players do
    booth_color: RGBParam = RGBParam(0, 255, 128)
    # The game's Deposit Lock (bank wrench -> Deposit Lock Settings, set once per account):
    # with the axe/tinderbox slots locked, "Deposit inventory" banks everything else
    deposit_lock: BooleanParam = BooleanParam(True)
    # Igor (Dec 10 2026): the new world click - follow the target, click, judge the click by
    # its result (chopping / bank open), click again on a miss; rolled out bot by bot
    moving_aim: BooleanParam = BooleanParam(True)
    bank_max_tiles: IntParam = IntParam(80)    # use the nearest known F2P bank when it's this close to the trees
    bank_to_trees: RouteParam = RouteParam([
        # WaypointParam(3094, 3244, 0, 790933, 8),
        WaypointParam(3105, 3240, 0, 790932, 8),
        WaypointParam(3091, 3230, 0, 790932, 5)
    ])  # Empty default route, configure in UI
    inv_full_at: IntParam = IntParam(27)  # Default inventory capacity

    # Drop mode: when every marked tree is a stump, wait here for one to grow back
    # instead of walking the bank route.
    tree_respawn_wait: RangeParam = RangeParam(1.5, 4.0)
    max_tree_waits: IntParam = IntParam(40)  # stop after this many waits in a row
    # Trees cut without any break: take a short one (0 = off).
    max_trees_before_forced_break: IntParam = IntParam(0)

    # No marked tree visible: turn the camera to look for one (from the 2nd miss in a row)
    camera_search: BooleanParam = BooleanParam(True)
    camera_search_time: RangeParam = RangeParam(0.6, 1.4)
    camera_search_every: IntParam = IntParam(6)  # after the first two looks: one look per N waits

    
    
    ###########################################
    # Oaks at east Varrock
    ###########################################
    # log_type: StringParam = StringParam("Oak logs")  # Default log name
    # drop_items: BooleanParam = BooleanParam(False)  # True = drop logs, False = bank logs
    # bank_tile: RGBParam = RGBParam(0, 255, 0)  # Green by default, only used when banking
    # bank_to_trees: RouteParam = RouteParam([
    #     WaypointParam(3253, 3428, 0, 838060, 5),
    #     WaypointParam(3275, 3428, 0, 838060, 5)
    # ])  # Empty default route, configure in UI
    # inv_full_at: IntParam = IntParam(28)  # Default inventory capacity
    
    
class BotExecutor(HumanMixin, Bot):
    name: str = "Woodcutter Bot"
    description: str = "A bot that chops trees and banks or drops logs when inventory is full"
    tier: str = "B"
    instructions: str = """
    This bot will chop trees of the specified type and either drop or bank the logs when the inventory is full.
    Banking function will drop reliability since the movement orchestrator is not perfect.
    Dropping should be more reliable but not profitable.
    """
    
    
    def __init__(self, config: BotConfig, user=''):
        super().__init__(user, break_cfg=config.break_cfg, long_break_cfg=config.long_break_cfg,
                         break_ui_browse_chance=config.break_ui_browse_chance.value)
        self.cfg: BotConfig = config
        self.log = get_logger('WoodcutterBot')
        self.consecutive_failures = 0
        self.exit_reason: str | None = None  # why it stopped by itself (the launcher reads it)
        self._inv_full_seen = False
        self.tree_index = 0  # Used to cycle through tree tiles
        self.tree_waits = 0  # drop mode: waits in a row with no marked tree
        self.camera = Camera(self.client, self.cfg.zoom_min.value, self.cfg.zoom_max.value,
                             self.cfg.start_zoom_in.value)
        self.chopped_once = False
        # firemaking: no left/right camera turns, so the minimap keeps its orientation and
        # the bot can walk back to the trees by finding a remembered minimap patch
        if self.cfg.burn_logs.value:
            self.camera.allow_rotate = False
        self._last_used: int | None = None  # inventory slots used at the last look (log counter)
        
        if not self.cfg.drop_items.value and not self.cfg.bank_to_trees.value:
            self.log.warning("Banking enabled but no route specified. Please set bank_to_trees in the config.")
            
        if not self.cfg.drop_items.value:
            self.bank = BankInterface(self.client, self.client.item_db)
        
    def start(self):
        self.log.info(f"Starting Woodcutter Bot for {self.cfg.log_type.name} "
                      f"({'drop' if self.cfg.drop_items.value else 'bank'} mode)")
        self.human_init()
        self.set_activity("working")
        if not self.cfg.drop_items.value:
            self._close_bank()  # left open (a restart in the middle of a bank trip)
        # the run starts at the trees: remember where (World Location tile; minimap fallback)
        try:
            self.remember_home()
            # a fixed tree spot (home_tile) and the bot started elsewhere: walk there first
            if str(self.cfg.home_tile.value or "").strip():
                self.go_home(max_tiles=self.cfg.home_max_tiles.value, label="the trees")
        except ScriptTerminationException:
            self.log.info("Terminated while walking to the trees")
            return
        except Exception:
            self.log.warning("Couldn't remember the tree area yet", exc_info=True)
        
        while not self.terminate:
            try:
                if not self.watchdog():  # logged out / disconnected and couldn't get back in
                    break
                # Check if inventory is full
                if self.check_inventory_full():
                    if self.cfg.drop_items.value and self.cfg.burn_logs.value:
                        # firemaking: light all logs once the inventory is full, then back to the trees
                        self.log.info("Lighting the logs...")
                        self.burn_logs()
                        self._go_trees(max_tiles=2)
                        if self.check_inventory_full():  # some logs couldn't be lit: drop them
                            self.set_activity("dropping")
                            self.drop_logs()
                    elif self.cfg.drop_items.value:
                        self.log.info("Inventory is full. Dropping logs...")
                        self.set_activity("dropping")
                        self.drop_logs()
                        self._go_trees(max_tiles=self.cfg.home_max_tiles.value)
                    else:
                        self.log.info("Inventory is full. Banking logs...")
                        if not self.bank_trip():
                            self.log.error("Banking failed twice in a row. Stopping.")
                            self.exit_reason = "bank_failed"
                            return
                    self.set_activity("working")
                    # a finished cycle: now and then a few steps elsewhere
                    self.maybe_walk_away()
                
                # Check if we're woodcutting, if not, click on tree
                if not self.client.is_woodcutting:
                    try:
                        self.log.info("Not woodcutting. Clicking tree...")
                        self.set_activity("working")
                        # a tree was just cut: sometimes fidget with the camera first
                        if self.chopped_once:
                            self.note_action()
                            self.maybe_camera_fidget()
                            self.maybe_forced_break("max_trees_before_forced_break")
                        self._inv_full_seen = False
                        self.chop_tree()
                        if not self._inv_full_seen:  # a full inventory returns without a tree click
                            self._note_tree_spot()
                        self.chopped_once = True
                        self.tree_waits = 0
                    except ScriptTerminationException:
                        raise
                    except Exception as e:
                        if self.terminate:
                            break
                        if not self.cfg.drop_items.value:
                            self._close_bank()
                        if self._lost_check():
                            return
                        # drop and bank mode alike: marked trees are stumps (marker gone) - wait for respawn
                        self.tree_waits += 1
                        self.set_activity("waiting for trees")
                        if self.tree_waits > self.cfg.max_tree_waits.value:
                            self.log.error(f"No marked tree for {self.tree_waits} tries in a row. Stopping.")
                            self.exit_reason = "no_trees"
                            return
                        # firemaking drifts away from the trees (one tile per fire): go back
                        if self.tree_waits >= 1 and self._go_trees(max_tiles=3):
                            self.tree_waits = 0
                            continue
                        # all stumps: a good moment to wander a few steps
                        if self.tree_waits >= 2 and self.maybe_walk_away(prefer=True):
                            continue
                        # look around on the 2nd and 3rd miss (trees out of view); after that
                        # they're stumps growing back - a person just waits, glancing around
                        # now and then (Edgeville yews, Dec 2026: 31 turns in one 45 s wait)
                        every = max(1, self.cfg.camera_search_every.value)
                        if self.cfg.camera_search.value and (
                                2 <= self.tree_waits <= 3
                                or (self.tree_waits > 3 and (self.tree_waits - 3) % every == 0)):
                            self.camera.search(self.cfg.camera_search_time.value, self.tree_waits - 1)
                        wait = self.cfg.tree_respawn_wait.choose()
                        self.log.info(f"No marked tree available ({e}); waiting {wait:.1f}s "
                                      f"({self.tree_waits}/{self.cfg.max_tree_waits.value})")
                        time.sleep(wait)
                        self.control.propose_break()
                        continue
                
                # Wait a bit before checking status again (looks sooner when the tree falls)
                self._chop_wait()
                
                # Reset consecutive failures counter on successful cycle
                self.consecutive_failures = 0

                # Check if we should propose a break
                self.control.propose_break()
                
            except ScriptTerminationException:
                break
            except Exception as e:
                if self.terminate:
                    break
                if self.exit_reason == "drop_failed":  # shift-click drop off: retrying can't help
                    self.log.critical(f"{e}. Stopping.")
                    return
                if self.recover_window(e):  # RuneLite restarted: back in, carry on
                    self.consecutive_failures = 0
                    continue
                self.consecutive_failures += 1
                self.log.error(f"Error in woodcutting process: {e}")
                
                if self.consecutive_failures > self.cfg.max_retries.value:
                    self.log.critical(f"Failed {self.consecutive_failures} times in a row. Exiting.")
                    self.exit_reason = "errors"
                    return
                else:
                    self.log.warning(f"Retry attempt {self.consecutive_failures}/{self.cfg.max_retries.value}")
                    time.sleep(3)  # Wait a bit before retrying

    # ------------------------------------------------------------------ banking
    # ------------------------------------------------------------------ the tree spot
    def _note_tree_spot(self) -> None:
        """Where it stands when it clicks a tree = the tree spot (where it walks back to
        after the bank, or when no tree is in view). Learnt from chopping, so a run
        started somewhere else (e.g. in the bank) still finds its way to the trees."""
        t = self.my_tile()
        if t:
            if not getattr(self, "_tree_spot", None):
                self.log.info(f"Tree spot: {t[0]}, {t[1]}")
            self._tree_spot = t

    def _go_trees(self, max_tiles: float, near: float = 0.0) -> bool:
        spot = getattr(self, "_tree_spot", None)
        if not spot:
            return self.go_home(max_tiles=max_tiles, label="the trees")
        cur = self.my_tile()
        if not cur:
            return False
        dist = math.hypot(spot[0] - cur[0], spot[1] - cur[1])
        if dist <= max(1.0, max_tiles):
            return False
        self.log.info(f"Back to the trees: {dist:.0f} tiles away")
        prev = self.activity
        self.set_activity("walking")
        try:
            self.walk_to_tile(spot, tol=1.5, label="the trees", near=near)
        finally:
            self.set_activity(prev if prev not in (None, "walking") else "working")
        return True

    # F2P banks: a tile inside, near the bankers (the walk only needs to get the bankers on
    # screen; the bank click walks the rest). Nearest one to the trees is used.
    KNOWN_BANKS = {
        "Draynor": (3092, 3243), "Varrock West": (3185, 3438), "Varrock East": (3253, 3421),
        "Falador East": (3013, 3356), "Falador West": (2946, 3369), "Edgeville": (3094, 3491),
        "Al Kharid": (3269, 3167), "Grand Exchange": (3166, 3487),
    }

    def _bank_target(self):
        """(name, tile) of the bank to use: the known F2P bank nearest to the trees, else
        the bank end of the saved route."""
        home = getattr(self, "_home_tile", None) or self.my_tile()
        if home:
            name, t = min(self.KNOWN_BANKS.items(),
                          key=lambda kv: math.hypot(kv[1][0] - home[0], kv[1][1] - home[1]))
            if math.hypot(t[0] - home[0], t[1] - home[1]) <= self.cfg.bank_max_tiles.value:
                return name, (t[0], t[1], 0)
        route = list(self.cfg.bank_to_trees.value or [])
        if route:
            wp = route[0].value if hasattr(route[0], "value") else route[0]
            x, y = (wp["x"], wp["y"]) if isinstance(wp, dict) else (wp.x, wp.y)
            return "route", (x, y, 0)
        return None, None

    def bank_trip(self) -> bool:
        """Walk to the nearest bank (world tiles, `walk_to_tile`), open it on a banker
        (NPC Indicators highlight "Banker" in the bank_tile colour; the launcher sets that),
        deposit everything but the keep items, walk back to the start spot. Tried twice."""
        name, bank = self._bank_target()
        if not bank:
            self.log.error("No bank known near the trees")
            return False
        for attempt in (1, 2):
            if self.terminate:
                return True
            try:
                self.set_activity("walking to bank")
                self.log.info(f"To the {name} bank ({bank[0]}, {bank[1]})")
                if not self._booth_boxes_near():
                    # the walk stops as soon as a marked booth is in view (clicked on the run)
                    self._walk_until = self.run_click_until(self._booth_boxes)
                    try:
                        self.walk_to_tile(bank, tol=3.0, label=f"the {name} bank", near=3)
                    finally:
                        self._walk_until = None
                self.set_activity("banking")
                if not self.bank_logs():
                    raise RuntimeError("couldn't bank the logs")
                self.set_activity("walking to trees")
                self._walk_until = self.run_click_until(self._all_tree_boxes)
                try:
                    self._go_trees(max_tiles=2, near=4)
                finally:
                    self._walk_until = None
                return True
            except ScriptTerminationException:
                raise
            except Exception as e:
                self.log.error(f"Bank trip failed (attempt {attempt}/2): {e}", exc_info=True)
                time.sleep(random.uniform(1.5, 3.0))
        self._go_trees(max_tiles=2)
        return False

    # ------------------------------------------------------------------ the bank itself
    def _banker_blobs(self, sc):
        """Boxes of the highlighted bankers (NPC Indicators hull in the bank_tile colour)
        in the game view, nearest to the character first."""
        import cv2
        import numpy as np
        from core.camera import GAME_VIEW
        x1, y1, x2, y2 = 4, 4, 512, 334  # the game view (window coords)
        a = np.asarray(sc.convert("RGB").crop((x1, y1, x2, y2))).astype(int)
        r, g, b = self.cfg.bank_tile.value
        m = ((abs(a[:, :, 0] - r) <= 30) & (abs(a[:, :, 1] - g) <= 30) & (abs(a[:, :, 2] - b) <= 30)).astype(np.uint8)
        # the top-left overlays (tile panel...) never hold a banker
        m[:150, :160] = 0
        n, lab, st, cen = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((5, 5), np.uint8)))
        px, py = self.PLAYER_PT
        boxes = []
        for k in range(1, n):
            x, y, w, h, area = st[k]
            if area < 60 or w < 10 or h < 15:
                continue
            boxes.append((math.hypot(x1 + x + w / 2 - px, y1 + y + h / 2 - py),
                          MatchResult(x1 + x + w // 4, y1 + y + h // 4, x1 + x + 3 * w // 4, y1 + y + 3 * h // 4)))
        return [b for _, b in sorted(boxes, key=lambda t: t[0])]

    def _menu_click(self, words) -> bool:
        """Read the open right-click menu line by line; click the first line naming one of
        `words`. Leaves the menu (closing it) when nothing matches."""
        from core import ocr
        from core.input.mouse_control import click
        menu = None
        for _ in range(3):  # the menu can take a frame or two to show
            sc = self.client.get_screenshot()
            try:
                menu = self.client.get_right_click_menu(sc)
                break
            except Exception as e:
                self.log.debug(f"No right-click menu yet: {e}")
                time.sleep(random.uniform(0.15, 0.25))
        if menu is None:
            return False
        header, line = 19, 15
        n = max(1, round((menu.height - header) / line))
        seen = []
        for i in range(n):
            y = menu.start_y + header + i * line
            row = MatchResult(menu.start_x + 3, y, menu.end_x - 3, y + line)
            img = tools.mask_above_color_value(row.crop_in(sc), 150)
            try:
                text = ocr.execute(img, font=ocr.FontChoice.RUNESCAPE_BOLD_12,
                                   psm=ocr.TessPsm.SINGLE_LINE, raise_on_blank=False).strip().lower()
            except Exception:
                text = ""
            seen.append(text)
            # the action is the line's first word ("Bank Banker", "Bank Bank booth"; not
            # "Examine Closed bank booth")
            if any(text.startswith(w) or (w.startswith("-") and w in text.split(" ")[0]) for w in words):
                target = MatchResult(row.start_x + 4, y + 3, min(row.end_x - 4, row.start_x + 60), y + line - 3)
                self.client.move_to(target.get_point_within(), rand_move_chance=0)
                click(-1, -1)
                self.log.debug(f"Menu {seen}: clicked '{text}'")
                return True
        self.log.info(f"Menu {seen}: no bank option")
        # move clearly off the menu: it closes
        self.client.move_to((max(10, menu.start_x - random.randint(40, 80)), menu.start_y + random.randint(0, 40)))
        return False

    # ------------------------------------------------------------------ booths (Dec 10)
    def _booth_boxes(self):
        """Marked bank booths (the booth colour) in the game view, nearest first."""
        import cv2
        import numpy as np
        sc = self._tree_view(self.client.get_screenshot())
        a = np.asarray(sc).astype(int)
        r, g, b = self.cfg.booth_color.value
        m = ((abs(a[:, :, 0] - r) <= 40) & (abs(a[:, :, 1] - g) <= 40) & (abs(a[:, :, 2] - b) <= 40)).astype(np.uint8)
        n, lab, st, cen = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((3, 3), np.uint8)))
        px, py = self.PLAYER_PT
        boxes = []
        for k in range(1, n):
            x, y, w, h, area = st[k]
            if area < 20 or w < 8 or h < 8:
                continue
            boxes.append((math.hypot(x + w / 2 - px, y + h / 2 - py), MatchResult(x, y, x + w, y + h)))
        return [bx for _, bx in sorted(boxes, key=lambda t: t[0])]

    def _booth_boxes_near(self, max_px: float = 200.0):
        px, py = self.PLAYER_PT
        return [b for b in self._booth_boxes()
                if math.hypot(b.get_center()[0] - px, b.get_center()[1] - py) <= max_px]

    def _booth_click_once(self) -> bool:
        boxes = self._booth_boxes()
        if not boxes:
            return False
        box = boxes[min(len(boxes) - 1, random.choice((0, 0, 0, 1)))]
        refind = lambda p: self.box_near(self._booth_boxes(), p, 60)
        return self.world_click(box.get_point_within(), refind, ["bank"], double=False)

    def _open_bank(self) -> bool:
        """A marked booth in view: left-click it ("Bank"), judged by the bank opening
        (click_and_confirm). Else / no luck: the bankers (right-click -> Bank)."""
        if self.bank.is_open:
            return True
        if self.cfg.moving_aim.value and self._booth_boxes():
            if self.click_and_confirm(self._booth_click_once, lambda: self.bank.is_open, "Bank booth",
                                      tries=3, settle=2.0):
                self.log.info("Bank open (booth)")
                return True
            self.log.info("The booth didn't open the bank: trying the bankers")
        return self._open_bank_banker()

    def _slot_locked(self, xy, sc=None) -> bool:
        """A locked inventory slot has a red frame while the bank is open (Deposit Lock)."""
        import numpy as np
        sc = sc or self.client.get_screenshot()
        x, y = xy
        a = np.asarray(sc.convert("RGB").crop((x - 3, y - 3, x + 39, y + 35))).astype(int)
        red = (a[:, :, 0] > 140) & (a[:, :, 1] < 70) & (a[:, :, 2] < 70)
        border = red.copy()
        border[6:-6, 6:-6] = False   # only the frame, not the item's own pixels
        return int(border.sum()) >= 30

    def _deposit_inventory_locked(self) -> bool:
        """Locked slots (red frames) in the inventory -> one click on "Deposit inventory"
        banks everything else; checked afterwards that only the locked slots are left.
        False = nothing locked / button not found (the caller deposits per kind)."""
        from core.bank import BANK_DEPO_INV
        sc = self.client.get_screenshot()
        used = {self.inv_slot(u).bounding_box[:2] for u in inventory.used_slots(sc)}
        locked = {xy for xy in used if self._slot_locked(xy, sc)}
        if not locked:
            if not getattr(self, "_lock_note", False):
                self._lock_note = True
                self.log.info("No locked inventory slots (bank settings -> Deposit Lock): depositing per kind")
            return False
        btn = self.client.find_in_window(BANK_DEPO_INV, min_scale=1, max_scale=1)
        if btn.confidence < 0.9:
            self.log.info(f"Deposit inventory button not found ({btn.confidence:.2f})")
            return False
        self.client.click(btn)
        end = time.time() + 4.5
        rest = used - locked
        while time.time() < end and not self.terminate:
            time.sleep(random.uniform(0.15, 0.25))
            now = {self.inv_slot(u).bounding_box[:2] for u in inventory.used_slots(self.client.get_screenshot())}
            rest = now - locked
            if not rest:
                break
        self.log.info(f"Deposit inventory: {len(used - locked)} slot(s) banked, {len(locked)} locked slot(s) kept"
                      + (f", {len(rest)} still there" if rest else ""))
        return not rest

    def _open_bank_banker(self) -> bool:
        # Dec 2026: the right-click went in while the character still walked ("almost at
        # the bank: going on"): the banker had slid away -> a "Walk here" menu. Now the aim
        # is checked again when the mouse is on the banker (aim_click) - no waiting.
        self._walked_at = 0
        for i in range(4):
            if self.terminate:
                return False
            if self.bank.is_open:
                return True
            boxes = self._banker_blobs(self.client.get_screenshot())
            if not boxes:
                if i < 2:  # still walking in / a player in front: look again first
                    time.sleep(random.uniform(0.5, 0.8))
                    continue
                self.log.info(f"No highlighted banker on screen ({i + 1}/4): looking around")
                self.camera.search(self.cfg.camera_search_time.value, i - 1)
                continue
            target = boxes[min(len(boxes) - 1, random.choice((0, 0, 0, 1)))]
            refind = lambda p: self.box_near(self._banker_blobs(self.client.get_screenshot()), p, 60)
            if not self.aim_click(target.get_point_within(), refind, right=True):
                time.sleep(random.uniform(0.3, 0.5))
                continue
            time.sleep(random.uniform(0.15, 0.3))
            if not self._menu_click(["bank"]):
                continue
            end = time.time() + 10  # it walks to the banker first
            while time.time() < end and not self.terminate:
                time.sleep(random.uniform(0.15, 0.25))
                if self.bank.is_open:
                    self.log.info("Bank open")
                    return True
            self.log.info("The bank didn't open")
        return False

    def _deposit_all_but_keep(self, keep_slots: set) -> int:
        """Click every inventory slot that isn't a keep item (axe, tinderbox - `keep_slots`,
        read before the bank opened; deposits leave gaps, nothing moves) with the bank's
        quantity on "All": one click deposits all of that kind. After each click the mouse
        moves off the inventory (the cursor on a slot looks like an item - that made it
        click empty slots for 20 s). Returns the clicks."""
        from core.input.mouse_control import ClickType
        try:
            self.bank.set_quantity_setting("All")
            time.sleep(random.uniform(0.2, 0.4))
        except Exception:
            self.log.debug("couldn't set the bank quantity to All", exc_info=True)
        clicks = 0
        menu_mode = False  # the quantity button isn't on All: right-click -> Deposit-All
        t0 = time.time()
        last_gone = 0
        dud: set = set()  # slots whose click deposited nothing (Dec 2026: 12 clicks / 29 s on
        #                   "used" slots that held nothing): never clicked again this trip
        for _ in range(30):
            if self.terminate or time.time() - t0 > 12:
                break
            used = inventory.used_slots(self.client.get_screenshot())
            rest = [u for u in used if self.inv_slot(u).bounding_box[:2] not in keep_slots
                    and self.inv_slot(u).bounding_box[:2] not in dud]
            if not rest:
                break
            pick = random.choice(rest[:4])
            if menu_mode:
                self.client.click(self.inv_point(pick), click_type=ClickType.RIGHT)
                time.sleep(random.uniform(0.2, 0.35))
                if not self._menu_click(["deposit-all", "deposit-al", "-all"]):
                    menu_mode = False  # fall back to plain clicks
            else:
                self.click_inv(pick)
            clicks += 1
            # off the inventory (into the bank window), then wait for the game's tick
            self.client.move_to((random.randint(120, 400), random.randint(90, 250)))
            before, end = len(rest), time.time() + 1.5
            gone = 0
            while time.time() < end:
                time.sleep(random.uniform(0.12, 0.2))
                now = [u for u in inventory.used_slots(self.client.get_screenshot())
                       if self.inv_slot(u).bounding_box[:2] not in keep_slots
                       and self.inv_slot(u).bounding_box[:2] not in dud]
                gone = before - len(now)
                if gone > 0:
                    break
            if gone <= 0:
                dud.add(self.inv_slot(pick).bounding_box[:2])
                self.log.debug(f"Deposit click on slot {self.inv_slot(pick).bounding_box[:2]} took nothing: skipping it")
                # right after a click that took a whole load: the rest are empty slots the
                # detector misreads with the bank open (seen: 2 wasted clicks, ~5 s)
                if last_gone >= 3:
                    break
            last_gone = gone
            if gone == 1 and before > 3 and not menu_mode:
                self.log.info("One item per click: using right-click Deposit-All")
                menu_mode = True
        self.log.debug(f"Deposit: {clicks} click(s) in {time.time() - t0:.1f}s")
        return clicks

    def _deposit_logs(self) -> int:
        """Igor's way (Dec 2026): quantity on "All" (checked once per run), click a log,
        wait until the logs are gone from the inventory. Returns the clicks (0-3)."""
        if not getattr(self, "_qty_all_done", False):
            try:
                self.bank.set_quantity_setting("All")
                self._qty_all_done = True
                time.sleep(random.uniform(0.15, 0.3))
            except Exception:
                self.log.debug("couldn't set the bank quantity to All", exc_info=True)
        name = self.cfg.log_type.name
        t0 = time.time()
        for clicks in range(3):
            logs = self.client.get_inv_items([name], min_confidence=0.9, verify_tab=False)
            if not logs:
                self.log.debug(f"Deposit: {clicks} click(s) in {time.time() - t0:.1f}s")
                return clicks
            self.click_inv(random.choice(logs[:4]))
            end = time.time() + 2.5
            while time.time() < end and not self.terminate:
                time.sleep(random.uniform(0.1, 0.16))
                if not self.client.get_inv_items([name], min_confidence=0.9, verify_tab=False):
                    self.log.debug(f"Deposit: {clicks + 1} click(s) in {time.time() - t0:.1f}s")
                    return clicks + 1
        self.log.warning("Logs still in the inventory after 3 deposit clicks")
        return 3

    def random_event_items(self, slots) -> bool:
        """Items from a random event (core/random_events.py): bank mode keeps them for the
        next bank trip (deposited with the logs); drop mode lets them be dropped."""
        if not self.cfg.drop_items.value:
            self.log.info("Random event item(s) stay for the bank")
            return True
        return False

    def bank_logs(self):
        """Open the bank on a banker, deposit the logs, close the bank."""
        self.log.info("Banking logs...")
        try:
            n_logs = len(self.client.get_inv_items([self.cfg.log_type.name], min_confidence=0.9))
        except Exception:
            n_logs = 0
        keep_slots = set()
        if self.cfg.keep_items.value:
            try:
                for m in self.client.get_inv_items(list(self.cfg.keep_items.value), min_confidence=0.9):
                    keep_slots.add(self.inv_slot(m).bounding_box[:2])
            except Exception:
                self.log.debug("Couldn't read the keep items' slots", exc_info=True)
        if not self._open_bank():
            self.log.warning("Couldn't open the bank")
            return False
        if self.cfg.deposit_lock.value and self._deposit_inventory_locked():
            keep_slots = set()   # everything else is banked already
            self._qty_all_done = True
        else:
            self._deposit_logs()
        # anything else that isn't a keep item (random-event gifts: gems, coins, a kebab...)
        # gets banked too - a log click only deposits the logs (Igor, Dec 2026)
        if keep_slots or not self.cfg.keep_items.value:
            try:
                extra = [u for u in inventory.used_slots(self.client.get_screenshot())
                         if self.inv_slot(u).bounding_box[:2] not in keep_slots]
                if extra:
                    self.log.info(f"Banking {len(extra)} other item(s) too")
                    self._deposit_all_but_keep(keep_slots)
            except ScriptTerminationException:
                raise
            except Exception:
                self.log.warning("Couldn't bank the other items", exc_info=True)
        left = 0
        try:
            left = len(self.client.get_inv_items([self.cfg.log_type.name], min_confidence=0.9, verify_tab=False))
        except Exception:
            pass
        if n_logs:
            self.count("banked", max(0, n_logs - left))
        self.log.info(f"Banked {max(0, n_logs - left)} logs")
        if left:
            self.log.warning(f"{left} log(s) left in the inventory after banking")
        self._last_used = None
        self._close_bank()
        self._make_sure_bank_closed()
        return True

    def _make_sure_bank_closed(self) -> None:
        """The bank window covers the World Location panel: no tile = still open, even when
        the bank check says closed (Dec 10, GE: after "Deposit inventory" it stayed open, the
        bot couldn't read where it was, didn't walk back and looked for trees at the bank -
        21 waits in a 30-min run). X button, else Escape."""
        from core.bank import BANK_CLOSE
        for i in range(3):
            if self.my_tile() is not None:
                return
            try:
                btn = self.client.find_in_window(BANK_CLOSE, min_scale=1, max_scale=1)
                if btn.confidence > 0.8:
                    self.log.info("The bank is still open: closing it")
                    self.client.click(btn)
                else:
                    keyboard.press_and_release("esc")
            except Exception:
                self.log.debug("bank close failed", exc_info=True)
            time.sleep(random.uniform(0.6, 0.9))

    def _close_bank(self) -> None:
        """Close the bank window if it is open (it covers the tile panel and the trees:
        a bot left with an open bank - e.g. restarted mid-trip - saw nothing at all).
        The X button; else Escape; else a short minimap click (any walk closes it)."""
        bank = getattr(self, "bank", None)
        if bank is None:
            return
        for step in ("x", "esc", "walk"):
            try:
                if not bank.is_open:
                    return
                if step == "x":
                    from core.bank import BANK_CLOSE
                    btn = self.client.find_in_window(BANK_CLOSE, min_scale=1, max_scale=1)
                    if btn.confidence > 0.85:
                        self.client.click(btn)
                elif step == "esc":
                    keyboard.press_and_release("esc")
                else:
                    self.minimap_step(1, label="Closing the bank")
                end = time.time() + 1.2
                while time.time() < end and bank.is_open:
                    time.sleep(0.12)
            except Exception:
                self.log.debug(f"bank close ({step}) failed", exc_info=True)
        if bank.is_open:
            self.log.warning("The bank window stays open")

    # ------------------------------------------------------------------ chopping
    def _color_order(self) -> list:
        """Tree colours to try: usually cycling (start after the last one used),
        sometimes a random order."""
        tiles = list(self.cfg.tree_tiles.value)
        if random.random() < self.cfg.color_shuffle_chance.value:
            random.shuffle(tiles)
            return [(None, c) for c in tiles]
        return [((self.tree_index + i) % len(tiles), tiles[(self.tree_index + i) % len(tiles)])
                for i in range(len(tiles))]

    def chop_tree(self):
        """Click a marked tree. Tries every tree colour once, so a stump (its marker is
        gone) costs no extra waiting."""
        tree_tiles = self.cfg.tree_tiles.value

        if not tree_tiles:
            self.log.error("No tree tile colors specified")
            return False

        errors = []
        clicked = False
        for idx, current_tree in self._color_order():
            try:
                clicked = self._click_tree_of_color(current_tree)
            except ScriptTerminationException:
                raise
            except Exception as e:
                errors.append(f"{current_tree.to_hex()}: {e}")
                continue
            if clicked:
                if idx is not None:
                    self.tree_index = idx + 1
                break
            errors.append(f"{current_tree.to_hex()}: no tree showing '{self.cfg.tree_hover.value}'")
        if not clicked:
            raise RuntimeError("no marked tree found (" + "; ".join(errors) + ")")

        if not self.cfg.wait_while_walking.value:
            return

        # Wait until character stops moving
        start_time = time.time()
        timeout = 15  # Timeout after 15 seconds
        
        while time.time() - start_time < timeout and not self.terminate:
            if not self.client.is_moving():
                break
            time.sleep(0.2)
    
    def _wait_for_chop_start(self, timeout: float | None = None) -> bool:
        """Don't click another tree while the character is still walking to this one:
        wait until the Woodcutting overlay says we're chopping (or a timeout)."""
        deadline = time.time() + float(timeout if timeout is not None else self.cfg.chop_start_timeout.value)
        last, still = None, 0
        while time.time() < deadline and not self.terminate:
            if self.client.is_woodcutting:
                return True
            time.sleep(random.uniform(0.4, 0.6))
            # standing still ~2 s and not chopping: that click didn't take (Dec 2026: it sat
            # out the whole 12-20 s timeout after a click that missed while walking)
            t = self.my_tile()
            if t is not None and t == last:
                still += 1
                if still >= 4 and not self.client.is_woodcutting:
                    self.log.debug("Standing still and not chopping: the click didn't take")
                    return False
            else:
                last, still = t, 0
        self.log.debug("Chopping didn't start before the timeout")
        return False

    def _chop_wait(self) -> None:
        """Wait up to inventory_check_delay while it chops, glancing every ~0.6 s: when
        chopping stops (tree down / inventory full) go on after a short reaction time
        instead of sitting out the rest of the wait. Two "not chopping" looks in a row,
        so a one-frame overlay flicker doesn't count."""
        end = time.time() + self.cfg.inventory_check_delay.choose()
        idle = 0
        while not self.terminate:
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(left, random.uniform(0.4, 0.75)))
            if self.client.is_woodcutting:
                idle = 0
                continue
            idle += 1
            if idle >= 2:
                time.sleep(random.uniform(0.1, 0.45))  # a player's reaction
                return

    def _wiggle(self, near: tuple[int, int]) -> None:
        """Mouse a little away from the target and back (a player's hand isn't still)."""
        if random.random() >= self.cfg.pre_click_wiggle_chance.value:
            return
        import math
        d, a = random.uniform(25, 60), random.uniform(0, 2 * math.pi)
        self.client.move_to((int(near[0] + d * math.cos(a)), int(near[1] + d * math.sin(a))))
        time.sleep(random.uniform(0.08, 0.3))

    def _lost_check(self, far: float = 40.0) -> bool:
        """No tree in sight and far from the start area = the character died (respawn in
        Lumbridge) or was teleported (Dec 2026: the test account suddenly stood in Lumbridge castle
        and the bot searched for willows there for minutes). Stop, leave it there, and
        report it like the slayer's death (exit_reason "died": the launcher marks the run
        dead, no restart, Telegram alert)."""
        home, t = getattr(self, "_home_tile", None), self.my_tile()
        if not home or not t:
            return False
        d = math.hypot(home[0] - t[0], home[1] - t[1])
        if d < far:
            return False
        try:
            text = self.client.get_chat_text().lower()
        except Exception:
            text = ""
        dead = "you are dead" in text or "oh dear" in text
        self.log.critical(f"{d:.0f} tiles from the start area (at {t[0]}, {t[1]}): "
                          f"{'the character died' if dead else 'died or teleported'}. "
                          "Stopping and leaving it there.")
        self.exit_reason = "died"
        return True

    def _tree_view(self, sc):
        """The screenshot with everything that is not clickable game view blacked out:
        the top-left overlay panels (World Location tile, Woodcutting stats - a tree
        reaching under them got quick-clicked there and the character walked off,
        Edgeville yews Dec 2026), the chat box, minimap and side panel."""
        from PIL import ImageDraw
        x1, y1, x2, y2 = 4, 4, 512, 334  # the game view (window coords), as _banker_blobs
        sc = sc.convert("RGB").copy()
        d = ImageDraw.Draw(sc)
        d.rectangle((x1, y1, x1 + 160, y1 + 150), fill=(0, 0, 0))   # overlay panels
        d.rectangle((x2, 0, sc.width, sc.height), fill=(0, 0, 0))   # minimap + side panel
        d.rectangle((0, y2, sc.width, sc.height), fill=(0, 0, 0))   # chat box
        return sc

    def _refind_tree(self, color, target, margin: int = 25):
        """The same marked tree on a fresh screenshot: looked for only within its old box
        + `margin` px (it moves a few px during the ~0.5 s mouse move; a wider search found
        a bigger neighbouring tree instead - the aim jumped 46 px). None = gone."""
        sc = self._tree_view(self.client.get_screenshot())
        bx1, by1, bx2, by2 = (int(v) for v in target.bounding_box)
        x1, y1 = max(0, bx1 - margin), max(0, by1 - margin)
        x2, y2 = min(sc.width, bx2 + margin), min(sc.height, by2 + margin)
        try:
            m = tools.find_color_box(sc.crop((x1, y1, x2, y2)), color.value, tol=40).transform(x1, y1)
        except ValueError:
            return None
        # a much shifted box is a neighbouring tree whose outline reaches into the window
        # (seen: aim jumped 95 px): keep aiming at our tree then
        (ax, ay), (bx, by) = target.get_center(), m.get_center()
        if math.hypot(ax - bx, ay - by) > 30:
            return target
        return m

    def _instant_click(self, target: MatchResult, color=None) -> bool:
        """Click the tree without reading its mouse-over first, then check that chopping
        started. False = it didn't (walking, wrong spot, wrong tree): caller verifies.
        The aim is checked again when the mouse gets there (aim_click)."""
        pt = target.get_point_within()
        tile0 = self.my_tile()
        refind = (lambda p: self._refind_tree(color, target)) if color is not None else None
        if not self.aim_click(pt, refind):
            return False
        self.log.debug(f"Clicked a tree without the mouse-over check at {pt}")
        time.sleep(self.cfg.skip_hover_check.choose())
        if self.client.is_woodcutting:
            return True
        # still walking to that tree: wait for it (clicking other trees meanwhile - their
        # boxes slide across the screen while it walks - only sent it back and forth)
        t = self.my_tile()
        if tile0 and t and t[:2] != tile0[:2]:
            self.log.debug(f"Walking to the tree ({tile0[0]},{tile0[1]} -> {t[0]},{t[1]}): waiting")
            if self._wait_for_chop_start():
                return True
        return False

    def _after_click(self, target: MatchResult) -> None:
        """A tree was clicked: maybe a misclick + re-click, wait until chopping starts,
        maybe a short pause, maybe alt-tab while it chops."""
        t_click = time.time()
        if self.maybe_misclick(target.get_center()):
            self.client.smart_click_match(target, self._tree_words(), retry_hover=3)
            t_click = time.time()
        time.sleep(self.cfg.chop_click_delay.choose())
        started = self._wait_for_chop_start()
        self.micro_idle()
        if started:
            wait = t_click + random.uniform(1.0, 2.0) - time.time()
            if wait > 0:
                time.sleep(wait)
            self.maybe_alt_tab(lambda: self.client.is_woodcutting, "chopping")

    # Letters the mouse-over OCR mixes up in tree names (seen Dec 2026 at the Edgeville
    # yews: "Chop down Yew tree" read as "Chop down Vew tree" every time).
    OCR_TREE_MIXUPS = (("Yew", "Vew"), ("Yew", "Yaw"), ("Oak", "Oek"), ("Willow", "Wiilow"))

    def _tree_words(self) -> list[str]:
        """tree_hover plus its usual OCR misreads (the hover check is a plain substring test)."""
        want = str(self.cfg.tree_hover.value)
        words = [want]
        for good, bad in self.OCR_TREE_MIXUPS:
            if good in want:
                words.append(want.replace(good, bad))
        return words

    def _tree_boxes(self, color, sc=None):
        """Every marked tree of this colour in the game view, nearest to the character first."""
        import cv2
        import numpy as np
        sc = self._tree_view(sc or self.client.get_screenshot())
        a = np.asarray(sc).astype(int)
        r, g, b = color.value
        m = ((abs(a[:, :, 0] - r) <= 40) & (abs(a[:, :, 1] - g) <= 40) & (abs(a[:, :, 2] - b) <= 40)).astype(np.uint8)
        n, lab, st, cen = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((3, 3), np.uint8)))
        px, py = self.PLAYER_PT
        boxes = []
        for k in range(1, n):
            x, y, w, h, area = st[k]
            if area < 30 or w < 14 or h < 14:
                continue
            boxes.append((math.hypot(x + w / 2 - px, y + h / 2 - py), MatchResult(x, y, x + w, y + h)))
        return [bx for _, bx in sorted(boxes, key=lambda t: t[0])]

    def _all_tree_boxes(self):
        sc = self.client.get_screenshot()
        out = []
        for c in self.cfg.tree_tiles.value:
            out += self._tree_boxes(c, sc)
        return out

    def _click_tree_world(self, color: RGBParam) -> bool:
        """Igor's click (Dec 10 2026): the nearest marked tree, followed while it slides on
        screen (world_click), judged by the RESULT - chopping started - not the mouse-over;
        nothing after the character stopped = a misclick -> click again (click_and_confirm).
        A tree that never starts (wrong kind, blocked) is skipped for the next one."""
        skip: list = []
        for _ in range(self.cfg.trees_per_color.value):
            sc = self.client.get_screenshot()
            used0 = len(inventory.used_slots(sc))
            if used0 >= 28:
                # a full inventory can't chop (Dec 10: 4-6 tree clicks with 28/28 before the
                # bank trip): back to the main loop, which banks / drops
                self.log.info("Inventory is full: no more tree clicks")
                self._inv_full_seen = True  # the caller must not take this spot for the tree spot
                return True
            # trees well inside the view: one cut off at the top edge was lost between the
            # looks ("target gone" at y 20)
            boxes = [b for b in self._tree_boxes(color, sc)
                     if not any(b.contains(*s.get_center()) or s.contains(*b.get_center()) for s in skip)
                     and 30 <= b.get_center()[1] and b.get_center()[0] <= 495 and b.height >= 20]
            if not boxes:
                return False
            target = boxes[0] if len(boxes) == 1 or random.random() < 0.75 else boxes[1]
            state = {"box": target}

            def refind(p):
                b = self.box_near(self._tree_boxes(color), p, 70)
                if b is not None:
                    state["box"] = b
                return b

            def do_click():
                b = refind(state["box"].get_center())
                if b is None:
                    return False
                self._wiggle(b.get_center())
                return self.world_click(b.get_point_within(), refind, [w.lower() for w in self._tree_words()])

            # the click worked = chopping started OR a new log is already in the inventory: a
            # normal tree often falls after one log before the Woodcutting box shows - then
            # it was counted as a miss and the next click found the tree gone (Dec 10: most
            # of the 35 "failed" clicks of the GE test run)
            def started():
                if self.client.is_woodcutting:
                    return True
                try:
                    return len(inventory.used_slots(self.client.get_screenshot())) > used0
                except Exception:
                    return False

            if self.click_and_confirm(do_click, started, "Tree", tries=2,
                                      settle=2.0, max_wait=self.cfg.chop_start_timeout.value):
                self.micro_idle()
                wait = random.uniform(1.0, 2.0)
                time.sleep(wait)
                self.maybe_alt_tab(lambda: self.client.is_woodcutting, "chopping")
                return True
            self.log.info("That tree didn't start: trying another one")
            x1, y1, x2, y2 = state["box"].bounding_box
            skip.append(MatchResult(x1 - 4, y1 - 4, x2 + 4, y2 + 4))
        return False

    def _click_tree_of_color(self, color: RGBParam) -> bool:
        """Click a marked tree of this colour whose mouse-over text matches tree_hover.
        Tries the biggest marked tree first; if it is the wrong kind (e.g. an oak
        at low level), hides it and tries the next one."""
        if self.cfg.moving_aim.value:
            return self._click_tree_world(color)
        skip: list[MatchResult] = []
        self.settle_if_walked()  # never aim while the character (= the view) still moves
        for _ in range(self.cfg.trees_per_color.value):
            sc = self.client.get_screenshot()
            sc = self._tree_view(sc)
            for m in skip:
                sc = m.remove_from(sc)
            match = tools.find_color_box(sc, color.value, tol=40)  # raises when none left
            inner = match  # the clickbox outline (a polygon): aim inside it
            if random.random() < self.cfg.skip_hover_chance.value:
                if self._instant_click(inner, color):
                    self._after_click(inner)
                    return True
                self.log.debug("No chopping after the quick click: checking the mouse-over")
            try:
                self._wiggle(match.get_center())
                self.client.smart_click_match(match, self._tree_words(),
                                              retry_hover=3, center_point=False)
                self._after_click(match)
                return True
            except RuntimeError as e:
                self.log.debug(f"Skipping marked tree ({e})")
                x1, y1, x2, y2 = match.bounding_box
                skip.append(MatchResult(x1 - 4, y1 - 4, x2 + 4, y2 + 4))
        return False

    # ------------------------------------------------------------------ inventory
    # ------------------------------------------------------------------ firemaking
    def _inv(self, name: str) -> list[MatchResult]:
        try:
            return self.client.get_inv_items([name], min_confidence=0.9)
        except ScriptTerminationException:
            raise
        except Exception:
            return []

    def _hover_has(self, *words: str) -> bool:
        """The mouse-over text names all these words (OCR-tolerant: a word may lose a letter)."""
        from difflib import SequenceMatcher
        texts = [t.lower() for t in self.client.get_hover_texts() if t]
        def has(t, w):
            if w in t:
                return True
            # OCR misreads letters ("Tinderbox" -> "timdarbax", "Logs" -> "lags")
            return any(SequenceMatcher(None, tok, w).ratio() >= 0.55 for tok in t.replace(">", " ").split())
        ok = any(all(has(t, w.lower()) for w in words) for t in texts)
        if not ok:
            self.log.debug(f"Mouse-over {texts} doesn't name {words}")
        return ok

    SELECTED_WHITE = 15  # white px in a slot: a selected item has a white outline (seen 39-67; else 0)

    def _selected(self, slot: MatchResult, sc=None) -> bool:
        """The item in this inventory slot is selected ("Use ... ->"): the game draws a white
        outline around it. Checked on the screen, not via the (often cut) mouse-over OCR."""
        import numpy as np
        sc = sc or self.client.get_screenshot()
        x1, y1, x2, y2 = slot.bounding_box
        a = np.asarray(sc.convert("RGB").crop((x1, y1, x2, y2)))
        return int((a.min(axis=2) >= 240).sum()) >= self.SELECTED_WHITE

    def _press_and_check(self, slot: MatchResult, quick: bool) -> bool:
        """Click an inventory slot (quick, or after the mouse is on it) and return whether
        the item is selected afterwards."""
        from core.input.mouse_control import press
        if quick:
            self.click_inv(slot)
        else:
            press()
        time.sleep(random.uniform(0.05, 0.11))
        return self._selected(slot)

    def _wait_selected(self, slot: MatchResult, want: bool, timeout: float) -> bool:
        """Poll until the slot's white "selected" outline is there (want=True) or gone."""
        end = time.time() + timeout
        while True:
            if self._selected(slot) == want:
                return True
            if time.time() >= end:
                return False
            time.sleep(random.uniform(0.06, 0.1))

    def _light(self, tinder: MatchResult, log: MatchResult) -> str:
        """Tinderbox, then the log - every step checked on the screen, no mouse-over OCR
        (it read "Use Tinderbox -> Oak logs" as 'hl', '_', '' and kept the bot stuck).
          tinderbox click -> its white outline must show (else click it again, 3 tries)
          log click       -> the log leaves its slot = the game put it on the ground
        Returns 'started', 'cant' (chat: no fire on this tile) or 'missed'."""
        sc = self.client.get_screenshot()
        log_slot = self.inv_slot(log)
        if not self._selected(tinder, sc):
            sel_log = next((m for m in self._inv(self.cfg.log_type.name)
                            if self._selected(self.inv_slot(m), sc)), None)
            if sel_log is not None:
                # a log is selected: clicking the tinderbox uses it on the log = lights it
                self.log.debug("A log was selected: using it on the tinderbox")
                log_slot = self.inv_slot(sel_log)
                self.click_inv(tinder)
                self._mouse_off_inventory()
                return "started" if self._wait_gone(log_slot, 1.2) else "missed"
            for i in range(3):
                self.click_inv(tinder)
                if self._wait_selected(tinder, True, 0.6):
                    break
                self.log.info(f"The tinderbox didn't get selected: clicking it again ({i + 1}/3)")
            else:
                self._tinder = None  # maybe it isn't where we think: look again
                return "missed"
        time.sleep(self.cfg.fire_click_gap.choose())
        try:
            chat_before = self._chat_box()
        except Exception:
            chat_before = None
        for i in range(2):
            self.click_inv(log_slot)
            # the cursor on the slot looks like an item: move it off before looking
            self._mouse_off_inventory()
            # the game answers on its next tick (0.6 s) - through the proxy sometimes later:
            # clicking again too soon selects the log instead (seen: deselected after 0.9 s)
            if self._wait_gone(log_slot, 1.8, while_selected=tinder):
                return "started"
            if self._selected(tinder):
                self.log.info("The log click didn't land (tinderbox still selected): clicking it again")
                continue
            break
        # the tinderbox let go but the log is still here: the tile doesn't allow a fire
        # (the chat says so), or the click went elsewhere
        if self._wait_gone(log_slot, 0.6):
            return "started"
        try:
            ev, _ = self._chat_event(chat_before)
        except Exception:
            ev = None
        if ev == "cant":
            self.log.info("Chat: can't light a fire here")
            return "cant"
        if ev == "notlog":
            self.log.info("Chat: nothing interesting happens - that slot isn't a log")
            if self._selected(tinder):
                self.click_inv(tinder)
            return "notlog"
        if self._selected(tinder):
            self.click_inv(tinder)  # put it down for a clean next try
        return "missed"

    def _mouse_off_inventory(self) -> None:
        """Mouse into the game view (where it rests while the fire is lit)."""
        from core.camera import GAME_VIEW
        x1, y1, x2, y2 = GAME_VIEW
        self.client.move_to((random.randint(x1 + 20, x2 - 20), random.randint(y1 + 20, y2 - 20)))

    def _wait_gone(self, slot: MatchResult, timeout: float, while_selected: MatchResult | None = None) -> bool:
        """Poll until the slot is empty. With `while_selected`, give up early once that
        item is no longer selected (the click was used up without lighting)."""
        end = time.time() + timeout
        unselected_at = None
        while time.time() < end:
            time.sleep(random.uniform(0.08, 0.13))
            if self._slot_empty(slot):
                return True
            if while_selected is not None and not self._selected(while_selected):
                unselected_at = unselected_at or time.time()
                if time.time() - unselected_at > 0.4:
                    return False
        return False

    def _slot_empty(self, slot: MatchResult) -> bool:
        used = inventory.used_slots(self.client.get_screenshot())
        return not any(abs(r.start_x - slot.start_x) < 4 and abs(r.start_y - slot.start_y) < 4 for r in used)

    def _minimap_gray(self):
        """The minimap as a grey float image (for measuring how far the view moved)."""
        import numpy as np
        sc = self.client.get_screenshot()
        mm = self.client.minimap.map
        x1, y1, x2, y2 = mm.bounding_box
        # the middle of the minimap: no compass/orbs at the edges
        w, h = x2 - x1, y2 - y1
        box = (x1 + w // 5, y1 + h // 5, x2 - w // 5, y2 - h // 5)
        return np.asarray(sc.convert("L").crop(box), dtype=np.float32)

    @staticmethod
    def _shift(a, b) -> tuple[float, float]:
        """(px the minimap moved, mean pixel difference). Measured while lighting: kneeling
        0.0 px / diff < 1; the step off the fire 1.2-1.6 px / diff ~30."""
        import cv2
        import numpy as np
        if a is None or b is None or a.shape != b.shape:
            return 0.0, 0.0
        win = cv2.createHanningWindow(a.shape[::-1], cv2.CV_32F)
        (dx, dy), resp = cv2.phaseCorrelate(a, b, win)
        px = float(np.hypot(dx, dy)) if resp > 0.05 else 0.0
        return px, float(np.abs(a - b).mean())

    def _stepped(self, ref) -> bool:
        px, diff = self._shift(ref, self._minimap_gray())
        return px >= self.cfg.fire_step_px.value or diff >= self.cfg.fire_step_diff.value

    # ------------------------------------------------------------ chat (newest line)
    CANT_LIGHT = ("light a fire here", "cant light", "can't light")
    NOTHING = ("nothing interesting",)  # the tinderbox used on something that isn't a log
    FIRE_CAUGHT = ("fire catches", "begin to burn")
    LIGHTING = ("attempt to light",)

    def _chat_box(self, sc=None):
        """Grey image of the chat messages (to notice a new message cheaply)."""
        import numpy as np
        sc = sc or self.client.get_screenshot()
        c = self.client.sectors.chat
        return np.asarray(sc.convert("L").crop((c.start_x + 6, c.start_y + 4, c.end_x - 17, c.end_y - 22)),
                          dtype=np.float32)

    def _chat_newest(self, sc=None) -> str:
        """OCR of the newest chat message line (just above the typing line), lower case."""
        from core import ocr
        sc = sc or self.client.get_screenshot()
        c = self.client.sectors.chat
        line = sc.crop((c.start_x + 6, c.end_y - 37, c.end_x - 17, c.end_y - 22))
        line = line.resize((line.width * 2, line.height * 2))
        try:
            return ocr.execute(line, font=ocr.FontChoice.RUNESCAPE_PLAIN_12, psm=ocr.TessPsm.SINGLE_LINE,
                               raise_on_blank=False, preprocess=True).lower().replace("’", "'")
        except Exception:
            self.log.debug("chat OCR failed", exc_info=True)
            return ""

    @staticmethod
    def _says(text: str, phrases) -> bool:
        from difflib import SequenceMatcher
        t = text.replace("'", "")
        for p in phrases:
            p2 = p.replace("'", "")
            if p2 in t:
                return True
            n = len(p2)
            if any(SequenceMatcher(None, t[i:i + n], p2).ratio() >= 0.8 for i in range(0, max(1, len(t) - n + 1))):
                return True
        return False

    def _chat_event(self, before):
        """(event, chat image now): 'cant' / 'caught' / 'lighting' when the chat got a new
        message saying so, else None. `before` = the chat image last looked at."""
        import numpy as np
        sc = self.client.get_screenshot()
        now = self._chat_box(sc)
        if before is None or now.shape != before.shape or float(np.abs(now - before).mean()) < 0.4:
            return None, now
        text = self._chat_newest(sc)
        self.log.debug(f"Chat: {text!r}")
        if self._says(text, self.CANT_LIGHT):
            return "cant", now
        if self._says(text, self.NOTHING):
            return "notlog", now
        if self._says(text, self.FIRE_CAUGHT):
            return "caught", now
        if self._says(text, self.LIGHTING):
            return "lighting", now
        return None, now

    # ------------------------------------------------------------ "the fire is lit" signals
    def _xp_drops(self, sc=None) -> list[int]:
        """y of every firemaking XP drop (flame icon) rising on the right of the game view.
        A drop shows ~2 s and moves up ~65 px/s; the XP bar's icon at the top is skipped."""
        import cv2
        import numpy as np
        if getattr(self, "_xp_tpl", None) is None:
            self._xp_tpl = cv2.cvtColor(np.asarray(Image.open("data/ui/xp-drop-firemaking.png").convert("RGB")),
                                        cv2.COLOR_RGB2GRAY).astype(np.float32)
        sc = sc or self.client.get_screenshot()
        x1, y1, x2, y2 = self.XP_DROP_AREA
        a = cv2.cvtColor(np.asarray(sc.convert("RGB").crop((x1, y1, x2, y2))), cv2.COLOR_RGB2GRAY).astype(np.float32)
        r = cv2.matchTemplate(a, self._xp_tpl, cv2.TM_CCOEFF_NORMED)
        ys = []
        thr = float(self.cfg.xp_drop_match.value)
        while True:
            _, mx, _, (lx, ly) = cv2.minMaxLoc(r)
            if mx < thr or len(ys) >= 4:
                break
            ys.append(y1 + ly)
            r[max(0, ly - 12):ly + 12, :] = -1  # next drop (they're ~25 px apart at least)
        return ys

    XP_DROP_AREA = (420, 35, 545, 330)  # window coords: right part of the game view, under the XP bar

    def _new_drop(self, before: list[int], sc=None) -> bool:
        """A drop that wasn't there before: lower on the screen than every old one (new
        drops start at the bottom and rise)."""
        now = self._xp_drops(sc)
        if not now:
            return False
        if not before:
            return True
        return max(now) > max(before) + 10

    def _wait_fire(self, drops_before: list[int]) -> str:
        """The log is on the ground and the character kneels. Clicking anything now stops
        it. Lit = a firemaking XP drop appears, or the character steps off the fire (its
        tile changes / the minimap moves). Returns 'lit' or 'failed'."""
        t0 = time.time()
        tile0 = self.my_tile()
        self._fire_step = None  # (dx, dy) of the step off the fire, when seen
        ref = self._minimap_gray()
        tabbed = False
        while not self.terminate and time.time() - t0 < self.cfg.fire_timeout_max.value:
            time.sleep(random.uniform(0.2, 0.35))
            sc = self.client.get_screenshot()
            if self._new_drop(drops_before, sc):
                self.log.debug(f"Fire lit after {time.time() - t0:.1f}s (XP drop)")
                return "lit"
            t = self.my_tile(sc)
            step = max(abs(t[0] - tile0[0]), abs(t[1] - tile0[1])) if tile0 and t else 0
            if step > 1 and time.time() - t0 < 1.2:
                tile0 = t  # more than one tile: it was still walking - watch from here
            elif step:
                # one tile = the step off a new fire, even right away (Dec 11: a fire lit within
                # 1.2 s, its step was taken for walking and the bot waited 60 s for nothing)
                self.log.debug(f"Fire lit after {time.time() - t0:.1f}s (stepped {tile0[:2]} -> {t[:2]})")
                self._fire_step = (t[0] - tile0[0], t[1] - tile0[1])
                return "lit"
            if not tile0:
                px, diff = self._shift(ref, self._minimap_gray())
                if px >= self.cfg.fire_step_px.value or diff >= self.cfg.fire_step_diff.value:
                    self.log.debug(f"Fire lit after {time.time() - t0:.1f}s (minimap {px:.1f}px)")
                    return "lit"
            if not tabbed and time.time() - t0 >= random.uniform(1.0, 2.0):
                tabbed = True
                if self.maybe_alt_tab(lambda: not self._stepped(ref), "fire lighting"):
                    drops_before = []  # an XP drop seen now may be ours; the tile check decides
                    t = self.my_tile()
                    if tile0 and t and t[:2] != tile0[:2]:
                        return "lit"
        self.log.debug(f"No fire after {time.time() - t0:.0f}s")
        return "failed"

    # ------------------------------------------------------------ where the fires go
    def _parse_tile(self, text) -> tuple[int, int] | None:
        txt = str(text or "").replace(" ", "")
        if not txt:
            return None
        try:
            x, y = (int(v) for v in txt.split(",")[:2])
            return x, y
        except ValueError:
            self.log.warning(f"Tile setting '{txt}' is not 'x,y': ignored")
            return None

    def _settle(self, timeout: float = 4.0) -> None:
        """Wait until the character stands still (a walk or step finished): a tile change
        while it still walks would look like "the fire is lit"."""
        # the same tile on three looks in a row (~1 s) = standing (the old way waited for 6
        # looks, ~2 s, whenever it already stood still - most of the time between fires)
        end = time.time() + timeout
        last, same = self.my_tile(), 0
        if last is None:
            return
        while time.time() < end and not self.terminate:
            time.sleep(random.uniform(0.25, 0.35))
            t = self.my_tile()
            if t is None:
                continue
            if t == last:
                same += 1
                if same >= 3:
                    return
            else:
                last, same = t, 0

    # ------------------------------------------------------------ fires on the screen
    # The camera looks straight down (home view); the compass gives the turn. One world tile
    # is fire_tile_px on screen (learnt from the spacing of the fires it sees).
    FLAME_AREA = (4, 4, 415, 332)      # window coords: game view, right part left out (XP drops have a flame icon)
    # RuneLite info panels top-left, the XP tracker's flame icon top-right
    FLAME_SKIP = ((0, 0, 148, 142), (380, 0, 415, 50))

    def _axes(self, sc=None):
        """(east, south) screen vectors of one world tile."""
        th = self.minimap_turn(sc)
        if th is None:
            th = getattr(self, "_last_turn", 0.0)
        self._last_turn = th
        t = float(getattr(self, "_tile_px", None) or self.cfg.fire_tile_px.value)
        return (math.cos(th) * t, math.sin(th) * t), (-math.sin(th) * t, math.cos(th) * t)

    def _flame_mask(self, sc):
        """Bright yellow-orange pixels (fire flames; measured Dec 11: hue 20-37, sat 190+)."""
        import cv2
        import numpy as np
        hsv = cv2.cvtColor(np.asarray(sc.convert("RGB")), cv2.COLOR_RGB2HSV)
        m = (hsv[:, :, 0] >= 15) & (hsv[:, :, 0] <= 36) & (hsv[:, :, 1] >= 150) & (hsv[:, :, 2] >= 160)
        x1, y1, x2, y2 = self.FLAME_AREA
        keep = np.zeros_like(m)
        keep[y1:y2, x1:x2] = True
        for a, b, c, d in self.FLAME_SKIP:
            keep[b:d, a:c] = False
        # the character's own outfit has a few orange pixels (seen: 35 px on its head)
        px, py = self.PLAYER_PT
        keep[max(0, py - 26):py + 12, max(0, px - 12):px + 12] = False
        return m & keep

    def _fires(self, mask) -> list[tuple[float, float, int]]:
        """(x, y, px) of each flame blob on the screen (a burning fire is ~150 px; a fire
        flickers down to ~25)."""
        import cv2
        import numpy as np
        n, _, st, cen = cv2.connectedComponentsWithStats(
            cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)), 8)
        return [(float(cen[i][0]), float(cen[i][1]), int(st[i][4])) for i in range(1, n)
                if st[i][4] >= int(self.cfg.fire_flame_px.value) * 5]

    def _learn_tile_px(self, fires) -> None:
        """Neighbouring fires of a line are one tile apart: their spacing = the tile size."""
        import numpy as np
        pts = [np.array(f[:2]) for f in fires if f[2] >= 60]  # whole fires, not specks
        ds = []
        for i in range(len(pts)):
            near = [float(np.hypot(*(pts[i] - pts[j]))) for j in range(len(pts)) if j != i]
            d = min(near) if near else 0
            # one tile at the home zoom ~29 px (camera fidgets change it +-20%); the diagonal
            # neighbour of a fire in the next row (~41 px) once taught it 39 px
            if 20 <= d <= 36:
                ds.append(d)
        if len(ds) >= 2:
            seen = (getattr(self, "_tile_seen", []) + [float(np.median(ds))])[-9:]
            self._tile_seen = seen
            self._tile_px = float(np.median(seen))

    @staticmethod
    def _fire_near(fires, pt, tile: float) -> bool:
        """A fire on that tile: a flame blob within ~0.6 tile of its middle (the view follows
        the character smoothly, so mid-step everything is up to half a tile off)."""
        return any(math.hypot(x - pt[0], y - pt[1]) <= 0.6 * tile for x, y, _ in fires)

    def _in_area(self, pt) -> bool:
        x1, y1, x2, y2 = self.FLAME_AREA
        if not (x1 + 6 <= pt[0] <= x2 - 6 and y1 + 6 <= pt[1] <= y2 - 6):
            return False
        return not any(a <= pt[0] <= c and b <= pt[1] <= d for a, b, c, d in self.FLAME_SKIP)

    def _free_run(self, fires, start, west, tile: float, n: int) -> int:
        """Tiles free of fire from `start` going west (start included), up to n. A tile that
        can't be seen (under an info panel, off the view) counts as free - the game will say."""
        for k in range(n):
            p = (start[0] + k * west[0], start[1] + k * west[1])
            if self._in_area(p) and self._fire_near(fires, p, tile):
                return k
        return n

    def _rows_around(self, sc, dxs, dys, need: int):
        """[(dx, dy, free tiles west)] for tiles dx east / dy south of the character."""
        fires = self._fires(self._flame_mask(sc))
        self._learn_tile_px(fires)
        e, so = self._axes(sc)
        tile = math.hypot(*e)
        px, py = self.PLAYER_PT[0], self.PLAYER_PT[1] + int(self.cfg.ground_dy.value)
        out = []
        for dy in dys:
            for dx in dxs:
                pt = (px + dx * e[0] + dy * so[0], py + dx * e[1] + dy * so[1])
                out.append((dx, dy, self._free_run(fires, pt, (-e[0], -e[1]), tile, need)))
        return out

    def _walk_rel(self, dx: int, dy: int, why: str) -> None:
        """Walk to the tile dx east / dy south of where it stands. Close by (up to 2 tiles):
        a click on that ground tile in the game view, like a player (1-tile minimap clicks
        landed on the wrong tile, Dec 11); farther, or when that missed: the minimap."""
        cur = self.my_tile()
        if not cur or (dx == 0 and dy == 0):
            return
        target = (cur[0] + dx, cur[1] - dy, cur[2] if len(cur) > 2 else 0)
        prev = self.activity
        self.set_activity("walking")
        try:
            if max(abs(dx), abs(dy)) <= 2:
                e, so = self._axes()
                px, py = self.PLAYER_PT[0], self.PLAYER_PT[1] + int(self.cfg.ground_dy.value)
                cx, cy = px + dx * e[0] + dy * so[0], py + dx * e[1] + dy * so[1]
                j = 0.22 * math.hypot(*e)
                pt = (int(cx + random.gauss(0, j / 2)), int(cy + random.gauss(0, j / 2)))
                pt = (max(int(cx - j), min(int(cx + j), pt[0])), max(int(cy - j), min(int(cy + j), pt[1])))
                self.client.click(pt)
                self._walked_at = time.time()
                self._settle(3.0)
                now = self.my_tile()
                if now and now[0] == target[0] and now[1] == target[1]:
                    self.log.debug(f"Stepped to {target[:2]} ({why}) with a ground click")
                    return
                self.log.info(f"Ground click for {why} landed on {now[:2] if now else '?'}, not "
                              f"{target[:2]}: minimap")
            self.walk_to_tile(target, tol=0.6, label=why, max_clicks=3)
        finally:
            self.set_activity(prev or "firemaking")

    def _go_line_start(self, n_logs: int) -> None:
        """A fresh place for this round's line of fires: a tile near where it stands with free
        ground (no fires on the screen) toward the west. Not the same place as last round."""
        need = max(3, min(n_logs, int(self.cfg.fire_line_check.value)))
        rng = int(self.cfg.fire_start_max.value)
        try:
            sc = self.client.get_screenshot()
            rows = self._rows_around(sc, range(-2, rng + 1), range(-rng, rng + 1), need)
        except ScriptTerminationException:
            raise
        except Exception:
            self.log.warning("Couldn't look for fires on the screen: lighting where it stands", exc_info=True)
            return
        cur = self.my_tile()
        last = getattr(self, "_last_start", None)
        best = None
        for dx, dy, free in rows:
            score = -3.0 * free + math.hypot(dx, dy) + random.uniform(0, 2.5)
            if free < need:
                score += 8
            if cur and last and abs(cur[0] + dx - last[0]) <= 1 and abs(cur[1] - dy - last[1]) <= 1:
                score += 6  # a new place each round
            if best is None or score < best[0]:
                best = (score, dx, dy, free)
        if best is None:
            return
        _, dx, dy, free = best
        self.log.info(f"Fire line start: {dx:+d} east, {dy:+d} south of here ({free} free tiles west, "
                      f"tile {getattr(self, '_tile_px', None) or self.cfg.fire_tile_px.value:.0f}px)")
        self._walk_rel(dx, dy, "the fire line start")
        if cur:
            self._last_start = (cur[0] + dx, cur[1] - dy)

    def _step_aside(self) -> bool:
        """The tile is blocked (a fire, an object): one row north or south - the side with
        more free ground to the west on the screen. False when nothing looks free."""
        try:
            sc = self.client.get_screenshot()
            rows = self._rows_around(sc, (0,), (-1, 1, -2, 2), 6)
        except ScriptTerminationException:
            raise
        except Exception:
            self.log.debug("fire check failed", exc_info=True)
            rows = [(0, random.choice((-1, 1)), 1)]
        rows.sort(key=lambda r: -r[2] + 0.8 * abs(r[1]) + random.uniform(0, 0.6))
        _, dy, free = rows[0]
        if free == 0:
            return False
        self.log.info(f"Can't light here: one row {'south' if dy > 0 else 'north'}"
                      f"{' (2 rows)' if abs(dy) == 2 else ''} ({free} free tiles west)")
        self._walk_rel(0, dy, "the next row")
        return True

    def _logs(self, name: str) -> list[MatchResult]:
        """Log slots, minus slots found not to be logs ("nothing interesting happens")."""
        bad = getattr(self, "_not_logs", set())
        return [m for m in self._inv(name) if self.inv_slot(m).bounding_box not in bad]

    def burn_logs(self) -> int:
        """Light every log in the inventory, one after another. The line starts on a fresh
        tile near where it stands (no fires toward the west on the screen); each fire moves
        the character one tile west; a blocked tile -> one row aside and carry on."""
        name = self.cfg.log_type.name
        burned = 0
        self._not_logs = set()  # slots that turned out not to be logs this round
        self.set_activity("firemaking")
        self._settle()
        self._go_line_start(len(self._logs(name)))
        self._settle()
        logs = []
        for _ in range(28):
            if self.terminate:
                break
            # the log slots: looked up once, then the lit ones are taken off the list (a
            # full inventory search per log cost ~1 s); looked up again when it runs out
            logs = [m for m in logs if not self._slot_empty(self.inv_slot(m))] if logs else self._logs(name)
            if not logs:
                logs = self._logs(name)
            if not logs:
                break
            # the tinderbox stays in its slot: find it once per run
            if getattr(self, "_tinder", None) is None:
                found = self._inv(self.cfg.tinderbox.name)
                if not found:
                    self.log.error("No tinderbox in the inventory: can't light the logs")
                    return burned
                self._tinder = self.inv_slot(found[0])
                self.log.info(f"Tinderbox in inventory slot at {self._tinder.bounding_box[:2]}")
            self.set_activity("firemaking")
            lit = False
            asides = 0
            restarted = False
            misses = 0
            while not self.terminate:
                log = random.choice(logs[:3])  # not always the first one
                drops = self._xp_drops()
                res = self._light(self._tinder, log)
                if res == "started":
                    self.micro_idle()
                    t_fire = time.time()
                    if self._wait_fire(drops) == "lit":
                        lit = True
                        self.log.debug(f"Lit after {time.time() - t_fire:.1f}s")
                        break
                    logs = self._logs(name)
                    if not logs:
                        break  # the log lies on the ground unlit; nothing left to light
                    self.log.info("No fire: using the tinderbox again")
                    continue
                if res == "notlog":
                    # Dec 11: two misread slots took a minute of "can't light" + row changes
                    bad = self.inv_slot(log).bounding_box
                    self._not_logs = getattr(self, "_not_logs", set()) | {bad}
                    logs = [m for m in logs if self.inv_slot(m).bounding_box != bad]
                    if not logs:
                        break
                    continue
                if res == "missed":
                    misses += 1
                    if misses <= 3:
                        time.sleep(random.uniform(0.3, 0.7))
                        logs = self._logs(name) or logs
                        continue
                    misses = 0  # missed 3 times here: maybe the tile is the problem
                # 'cant' (or many misses): a fire / object is on this tile
                asides += 1
                if asides > int(self.cfg.fire_asides.value) or not self._step_aside():
                    if restarted:
                        break
                    restarted, asides = True, 0
                    self.log.info("Rows around are blocked: a new place for the line")
                    self._go_line_start(len(logs))
                self._settle()
                self.set_activity("firemaking")
                logs = self._logs(name) or logs
            if lit:
                used = self.inv_slot(log)
                logs = [m for m in logs if self.inv_slot(m).bounding_box != used.bounding_box]
            if not lit:
                self.log.warning("Gave up lighting this log")
                self._tinder = None  # check where the tinderbox is next time
                break
            burned += 1
            self.count("burned")
            self.log.info(f"Fire lit ({self.counts.get('burned', 0)} so far)")
            stepped = getattr(self, "_fire_step", None)
            # the character steps off the fire now; a log click during that step is often
            # ignored by the game (tinderbox stays selected): let it finish first. The
            # tinderbox can be picked up meanwhile (selecting doesn't stop the step), and
            # the short look (fire_step_wait) counts from the moment the fire lit.
            t_lit = time.time()
            if len(logs) and random.random() < 0.85 and not (stepped and stepped[0] >= 0):
                try:
                    self.click_inv(self._tinder)
                    if not self._wait_selected(self._tinder, True, 0.5):
                        self.log.debug("Tinderbox not selected during the step: _light will retry")
                except ScriptTerminationException:
                    raise
                except Exception:
                    self.log.debug("tinderbox pre-select failed", exc_info=True)
            self._settle(3.0)
            # at least ~2 s after the fire lit: log clicks sooner than that were often
            # ignored by the game (1.1-1.5 s: every 2nd log click missed, ~3 s lost each)
            rest = max(self.cfg.fire_step_wait.choose(), random.uniform(1.8, 2.2)) - (time.time() - t_lit)
            if rest > 0:
                time.sleep(rest)
            # the game steps the character west off a new fire; east (or north/south) means
            # the west is blocked - the next log there failed every time (it stood on its own
            # earlier fire, Dec 11): change rows now, like a player would
            if stepped and stepped[0] >= 0 and len(logs):
                self.log.info(f"Stepped {('east' if stepped[0] > 0 else 'north/south')} off the fire "
                              f"(west blocked): next row before the next log")
                if self._selected(self._tinder):
                    self.click_inv(self._tinder)  # put it down: the ground click must walk
                    self._wait_selected(self._tinder, False, 0.5)
                if not self._step_aside():
                    self._go_line_start(len(logs))
                self._settle()
            self.control.propose_break()
        self._last_used = None
        self.set_activity("working")
        return burned

    def check_inventory_full(self):
        """Full = every inventory slot holds something (logs, gems, anything)."""
        try:
            sc = self.client.get_screenshot()
            if self.client.toolplane.get_active_tab(sc) != ToolplaneTab.INVENTORY.value:
                self.client.click_toolplane(ToolplaneTab.INVENTORY)
                sc = self.client.get_screenshot()
            used = len(inventory.used_slots(sc))
            # Another panel read as the inventory (Dec 2026: "17/28" for 19 min with a full
            # inventory after a break left the combat tab open - it clicked trees and never
            # banked). Signs: fewer slots without a bank trip, or no change for 90 s.
            now = time.time()
            if used != getattr(self, "_used_seen", (None, 0))[0]:
                self._used_seen = (used, now)
            stale = now - self._used_seen[1] > 90
            if (self._last_used is not None and used < self._last_used) or stale:
                self.log.warning(f"Inventory reading looks wrong ({self._last_used} -> {used} slots"
                                 f"{', unchanged 90 s' if stale else ''}): opening the inventory tab again")
                self._open_inventory(force=True)
                sc = self.client.get_screenshot()
                used = len(inventory.used_slots(sc))
                self._used_seen = (used, time.time())
            if self.client.toolplane.get_active_tab(sc) != ToolplaneTab.INVENTORY.value:
                # another panel (or a form in the chat box) is showing: its pixels look
                # like a full inventory (Dec 2026: skills tab -> 28/28 -> "Banked 0 logs"
                # over and over). Close a chat form, open the inventory, decide next time.
                self.client.close_chat_popup(sc)
                self._open_inventory(force=True)
                self.log.warning(f"Can't see the inventory tab (read {used}/28): not banking/dropping on that")
                return False
            if self._last_used is not None and used > self._last_used:
                self.count("logs", used - self._last_used)
            self._last_used = used
            self.log.info(f"Inventory: {used}/28 slots used")
            if self.cfg.drop_items.value:
                if self.cfg.burn_logs.value and used < 28:
                    if getattr(self, "_burn_at", None) is None:
                        lo, hi = self.cfg.burn_at.value
                        self._burn_at = random.randint(int(lo), int(hi))
                    # logs = every slot but the kept tools (axe, tinderbox): counting only
                    # log_type ("Willow logs") never reached burn_at when other trees were
                    # cut, and it lit only at 28
                    keep = self.client.get_inv_items(list(self.cfg.keep_items.value), min_confidence=0.9,
                                                     verify_tab=False) if self.cfg.keep_items.value else []
                    logs = [None] * max(0, used - len(keep))
                    if len(logs) >= self._burn_at:
                        self.log.info(f"{len(logs)} logs (lighting at {self._burn_at})")
                        self._burn_at = None  # a new number for the next round
                        return True
                    return False
                return used >= 28
            # banking mode keeps the old rule (count of logs)
            logs = self.client.get_inv_items([self.cfg.log_type.name], min_confidence=0.9, verify_tab=False)
            return len(logs) >= self.cfg.inv_full_at.value or used >= 28
        except ScriptTerminationException:
            raise
        except Exception as e:
            self.log.warning(f"Error checking inventory: {e}")
            return False

    def drop_logs(self):
        """Drop everything in the inventory except keep_items (the axe), with shift-click."""
        try:
            self.client.click_toolplane(ToolplaneTab.INVENTORY)
            time.sleep(0.4)
            sc = self.client.get_screenshot()
            slots = inventory.used_slots(sc)
            keep = []
            if self.cfg.keep_items.value:
                try:
                    keep = self.client.get_inv_items(list(self.cfg.keep_items.value), min_confidence=0.9)
                except Exception:
                    keep = []
            keep_pts = [k.get_center() for k in keep]
            to_drop = [r for r in slots if not any(r.contains(*p) for p in keep_pts)]
            if not to_drop:
                self.log.warning("Nothing to drop")
                return
            # drop row by row like a player, sometimes going right-to-left
            rows: dict[int, list] = {}
            for r in to_drop:
                rows.setdefault(r.start_y, []).append(r)
            order = []
            for i, y in enumerate(sorted(rows)):
                row = sorted(rows[y], key=lambda r: r.start_x)
                if i % 2 and random.random() < 0.5:
                    row.reverse()
                order += row
            self.log.info(f"Dropping {len(order)} items (keeping {len(keep)})")
            total, dropped = len(order), 0
            for attempt in range(2):
                try:
                    keyboard.press('shift')
                    for rect in order:
                        self.click_inv(rect)
                        time.sleep(random.uniform(0.1, 0.3))
                finally:
                    keyboard.release('shift')
                # check the drops took (like the fisher): the cursor on a slot makes it look
                # used, so move it off first; the game drops on its next tick
                self._mouse_off_inventory()
                time.sleep(random.uniform(0.5, 0.8))
                still = {(u.start_x, u.start_y) for u in inventory.used_slots(self.client.get_screenshot())}
                left = [r for r in order if (r.start_x, r.start_y) in still]
                dropped += len(order) - len(left)
                if not left:
                    break
                self.log.info(f"{len(left)} drop click(s) didn't take: clicking them again")
                order = left
            self.count("dropped", dropped)
            self._last_used = None
            if dropped == 0:
                # nothing left the inventory at all: without shift-click drop a click
                # "Use"s the log - the inventory stays full and the bot would loop forever
                self.exit_reason = "drop_failed"
                raise RuntimeError("no drop click dropped anything - is shift-click drop on?")
            self.log.info(f"Dropped {dropped} of {total}"
                          + (f" ({total - dropped} still there)" if dropped < total else ""))
        except ScriptTerminationException:
            raise
        except Exception as e:
            raise RuntimeError(f"Failed to drop items: {e}")

# For direct execution
if __name__ == "__main__":
    config = BotConfig()
    # Override default values if needed
    # config.log_type.value = "Oak logs"
    
    bot = BotExecutor(config)
    bot.start()
