"""F2P fishing: net (shrimps / anchovies) or fly fishing (trout / salmon), cooking on a fire,
then banking or dropping.

Built Dec 2026 for Draynor Village (net spots by the willows, a permanent fire by the bank,
Draynor bank). Dec 10 2026: Barbarian Village fly fishing (rod + feathers, the permanent fire
west of the spots, cook + DROP - the bank is far). The place it starts at (PLACES) decides
the fish, the gear and bank vs drop, so the same settings work at both.

The player, second by second:
  - click the nearest fishing spot (RuneLite's Fishing plugin draws its tile in cyan; the
    launcher sets that), wait while "Fishing" shows, click the next spot when it moves
  - inventory full: walk to the fire (Object Markers, magenta - the player marks it once),
    left-click "Cook" (or use a raw fish on it), Space in the "how many" box = cook all
  - walk to the bank, open it on a banker (NPC Indicators, green), deposit everything but
    the net, close, walk back to the fishing spot
Everything the woodcutter and slayer do as a player (breaks, alt-tabs, misclicks, quick and
double clicks, camera fidgets, random events, walk back before logout) comes from
HumanMixin + HabitsConfig. Banking reuses the woodcutter's bank code.
"""
from bots.core.habits import HabitsConfig
from bots.core.cfg_types import (StringListParam, BooleanParam, StringParam, IntParam, FloatParam,
                                 RGBParam, RangeParam, RouteParam)
from bots.woodcutter import BotExecutor as _WoodcutterBot
from core.bot import Bot
from core.bank import BankInterface
from core import inventory
from core.camera import Camera
from core.region_match import MatchResult
from core.control import ScriptTerminationException
from core.logger import get_logger
from core.input import keys as keyboard  # works on Windows and on fleet virtual displays

import math
import random
import time


class BotConfig(HabitsConfig):
    # --- fishing ---
    # The Fishing plugin's spot tile colour (fishing.overlayColor; the launcher sets it).
    # Not cyan: RuneLite writes object names in the mouse-over in cyan ("Willow tree") and
    # the bot aimed at that text next to the character (Dec 2026).
    spot_color: RGBParam = RGBParam(0, 140, 255)
    # Mouse-over a spot must show before a checked click ("Net Fishing spot").
    # (OCR reads "Small Net Fishing spot" as "Small Nat Fishing spat")
    spot_hover: StringListParam = StringListParam(["Fishing sp", "Small N", "Net Fishing", "Fishing spot"])
    raw_fish: StringListParam = StringListParam(["Raw shrimps", "Raw anchovies"])
    # Never deposited / dropped.
    keep_items: StringListParam = StringListParam(["Small fishing net"])
    inv_full_at: IntParam = IntParam(28)            # used slots = full (net + 27 fish)
    fish_start_timeout: FloatParam = FloatParam(20.0)  # s max for "Fishing" to show after a click (gives up sooner when it stands still)
    fish_check_delay: RangeParam = RangeParam(1.6, 3.4)  # s between looks while fishing
    skip_hover_chance: FloatParam = FloatParam(0.40)   # quick click on a spot, checked after
    skip_hover_check: RangeParam = RangeParam(1.0, 1.6)
    pre_click_wiggle_chance: FloatParam = FloatParam(0.08)
    max_spot_waits: IntParam = IntParam(40)          # no spot visible this many times: stop
    spot_wait: RangeParam = RangeParam(1.2, 3.0)
    max_spots_before_forced_break: IntParam = IntParam(0)

    # --- cooking ---
    cook: BooleanParam = BooleanParam(True)          # off = bank the raw fish
    # Object Markers colour of the fire: its own colour (not the willows' magenta), so a
    # click can go straight to it; the launcher recolours marked fires to it
    fire_color: RGBParam = RGBParam(128, 0, 255)
    cook_timeout: FloatParam = FloatParam(100.0)     # s for one cooking round
    cook_stall: FloatParam = FloatParam(4.5)         # s without a raw fish leaving = stopped
    cooked_items: StringListParam = StringListParam(["Shrimps", "Anchovies"])
    burnt_items: StringListParam = StringListParam(["Burnt shrimp", "Burnt fish"])
    fire_tile: StringParam = StringParam("")         # "x,y" where it stands to cook (learnt)

    # --- banking ---
    drop_items: BooleanParam = BooleanParam(False)   # True = drop everything instead of banking
    # Object Markers colour of the bank booths (left-click "Bank" opens the bank in one
    # click, as most players do; the launcher recolours marked booths to it)
    booth_color: RGBParam = RGBParam(0, 255, 128)
    bank_tile: RGBParam = RGBParam(0, 255, 0)        # NPC Indicators colour of the bankers (fallback)
    bank_max_tiles: IntParam = IntParam(80)
    # The game's locked inventory slots (bank settings -> Deposit Lock Settings, Jan 2025):
    # with the keep items' slots locked (once per account), "Deposit inventory" banks
    # everything else in one click. Not locked (no red frame on the slot): per kind.
    deposit_lock: BooleanParam = BooleanParam(True)
    # Test/setup aid: wait this many seconds with the bank open before depositing (0 = off)
    bank_setup_wait: IntParam = IntParam(0)
    bank_to_trees: RouteParam = RouteParam([])       # unused (the woodcutter's bank code reads it)

    # --- start area / walking ---
    home_tile: StringParam = StringParam("")         # "x,y" of the fishing spot (empty = where it starts)
    home_max_tiles: FloatParam = FloatParam(10.0)
    # Igor (Dec 2026): aim at moving targets and click them on the run - tried on the
    # fishing bot first (shared code in core/human.py, off in the other bots for now)
    moving_aim: BooleanParam = BooleanParam(True)
    # 2 notches farther out than the other bots: the spots sit along the shore and from a few
    # tiles inland they were hidden behind the chat box (Draynor, Dec 2026)
    start_zoom_in: IntParam = IntParam(12)
    camera_search: BooleanParam = BooleanParam(True)
    camera_search_time: RangeParam = RangeParam(0.6, 1.4)
    max_retries: IntParam = IntParam(3)


class BotExecutor(_WoodcutterBot):
    name: str = "Fisher Bot"
    description: str = "Net / fly fishing, cooks on a fire, banks or drops the fish"
    tier: str = "B"
    instructions: str = """
    F2P net fishing (Draynor: small fishing net, banks) or fly fishing (Barbarian Village:
    fly fishing rod + feathers, drops after cooking). Start at the spots. Mark the fire with Object Markers in the fire colour (magenta) once.
    When the inventory is full it cooks everything on the fire, banks cooked and burnt fish
    (keeps the net) and walks back. The launcher turns on the Fishing plugin's spot tiles
    and highlights the bankers.
    """

    PLAYER_PT = (260, 168)
    # F2P fishing places. "spot" = a land tile right by the spots (walked to when no spot
    # is in view and it hasn't fished yet this run). The place nearest to the start tile
    # adds its fish / gear / mouse-over words to the settings (in memory only) and decides
    # bank or drop - Igor: Barbarian Village = cook on the fire, then drop (Dec 10 2026).
    PLACES = {
        "Draynor": {"spot": (3089, 3229), "drop": False,
                    "gear": ["Small fishing net"], "raw": ["Raw shrimps", "Raw anchovies"],
                    "cooked": ["Shrimps", "Anchovies"], "burnt": ["Burnt shrimp", "Burnt fish"],
                    "hover": []},
        # fly fishing (left-click "Lure"; never "Bait"); the spot tile = where Igor parked
        # the test account on Dec 10 (3108,3433, region 12341); the fire is at 3106,3432
        "Barbarian Village": {"spot": (3108, 3433), "fire": (3107, 3432), "drop": True,
                              # the two spot areas (minimap fishing icons, Dec 10): by the fire
                              # and ~8 tiles south by the bridge; sometimes one has no spot -
                              # then it runs to the other (_try_other_spots)
                              "spots": [(3109, 3433), (3104, 3426)],
                              "gear": ["Fly fishing rod", "Feather"], "raw": ["Raw trout", "Raw salmon"],
                              "cooked": ["Trout", "Salmon"], "burnt": ["Burnt fish"],
                              "hover": ["Lure", "Lure Fishing"]},
    }
    KNOWN_SPOT_AREAS = {k: v["spot"] for k, v in PLACES.items()}
    PLACE_MAX_TILES = 40
    # chat lines when a fishing click took (net / rod / fly fishing)
    FISH_START_CHAT = ["cast out your", "attempt to catch"]
    # chat lines when the bait / feathers ran out (exact text to be confirmed live)
    NO_SUPPLY_CHAT = ["any feathers", "feathers left", "dont have any bait", "need some fishing bait"]

    def __init__(self, config: BotConfig, user=''):
        # not the woodcutter's __init__ (tree settings): the parts its bank code needs
        Bot.__init__(self, user, break_cfg=config.break_cfg, long_break_cfg=config.long_break_cfg,
                     break_ui_browse_chance=config.break_ui_browse_chance.value)
        self.cfg: BotConfig = config
        self.log = get_logger('FisherBot')
        self.consecutive_failures = 0
        self.spot_waits = 0
        self.fished_once = False
        self.camera = Camera(self.client, self.cfg.zoom_min.value, self.cfg.zoom_max.value,
                             self.cfg.start_zoom_in.value)
        self._last_used = None
        self._fire_spot = self._parse_tile(self.cfg.fire_tile.value)
        self.place = None          # name of the PLACES entry it fishes at
        self._gear_slots = set()   # inventory slots that held the gear at the start
        self.exit_reason = None
        if not self.cfg.drop_items.value:  # (before the place is known)
            self.bank = BankInterface(self.client, self.client.item_db)

    # ------------------------------------------------------------------ main loop
    def start(self):
        self.log.info(f"Starting Fisher Bot ({'cook + ' if self.cfg.cook.value else ''}"
                      f"{'drop' if self._dropping() else 'bank'})")
        self.human_init()
        self.set_activity("working")
        try:
            self._setup_place()
        except ScriptTerminationException:
            return
        except Exception:
            self.log.warning("Couldn't work out the fishing place", exc_info=True)
        if not self._dropping():
            self._close_bank()
        try:
            self._remember_gear()
        except ScriptTerminationException:
            return
        except Exception:
            self.log.warning("Couldn't read the gear slots", exc_info=True)
        try:
            self.remember_home()
            if str(self.cfg.home_tile.value or "").strip():
                self.go_home(max_tiles=self.cfg.home_max_tiles.value, label="the fishing spot")
        except ScriptTerminationException:
            self.log.info("Terminated while walking to the fishing spot")
            return
        except Exception:
            self.log.warning("Couldn't remember the fishing area yet", exc_info=True)

        while not self.terminate:
            try:
                if not self.watchdog():
                    break
                if self._inv_full():
                    self.log.info("Inventory is full")
                    self._handle_catch()
                    self.set_activity("working")
                if not self._fishing():
                    if self._out_of_supplies():
                        return
                    if self.fished_once:
                        self.note_action()
                        self.maybe_camera_fidget()
                        self.maybe_forced_break("max_spots_before_forced_break")
                    try:
                        self.set_activity("working")
                        self.click_spot()
                        self.spot_waits = 0
                        self.__dict__.pop("_spots_tried", None)
                        self.fished_once = True
                    except ScriptTerminationException:
                        raise
                    except Exception as e:
                        if self.terminate:
                            break
                        if self._lost_check():
                            return
                        self.spot_waits += 1
                        self.set_activity("searching")
                        if self.spot_waits > self.cfg.max_spot_waits.value:
                            self.log.error(f"No fishing spot for {self.spot_waits} tries in a row. Stopping.")
                            return
                        if not self._dropping() and self.my_tile() is None:
                            self._make_sure_bank_closed()   # an open bank hides everything
                        if self._go_trees(max_tiles=4):  # walked off: back to the spot first
                            continue
                        if self._to_known_spots():
                            continue
                        if self._try_other_spots():   # the spot moved out of view
                            continue
                        if self.cfg.camera_search.value and self.spot_waits >= 3:
                            self.camera.search(self.cfg.camera_search_time.value, self.spot_waits - 1)
                        wait = self.cfg.spot_wait.choose()
                        self.log.info(f"No fishing spot ({e}); waiting {wait:.1f}s "
                                      f"({self.spot_waits}/{self.cfg.max_spot_waits.value})")
                        time.sleep(wait)
                        self.control.propose_break()
                        continue
                self._fish_wait()
                self.consecutive_failures = 0
                self.control.propose_break()
            except ScriptTerminationException:
                break
            except Exception as e:
                if self.terminate:
                    break
                if self.recover_window(e):
                    self.consecutive_failures = 0
                    continue
                self.consecutive_failures += 1
                self.log.error(f"Error in fishing: {e}", exc_info=True)
                if self.consecutive_failures > self.cfg.max_retries.value:
                    self.log.critical(f"Failed {self.consecutive_failures} times in a row. Exiting.")
                    return
                if not self._dropping():
                    self._close_bank()
                time.sleep(3)

    # ------------------------------------------------------------------ inventory
    def _inv_full(self) -> bool:
        from core import random_events
        try:
            sc = self.client.get_screenshot()
            # RuneLite's green random-event flash makes every slot look full (Dec 10: an
            # inventory of 8 raw fish read as full and got dropped uncooked) - not now
            if random_events.flashing(sc):
                return False
            n = len(inventory.used_slots(sc))
            if n >= self.cfg.inv_full_at.value:
                time.sleep(random.uniform(0.25, 0.4))   # confirm on a second look
                sc = self.client.get_screenshot()
                if random_events.flashing(sc):
                    return False
                n = len(inventory.used_slots(sc))
        except Exception:
            return False
        if self._last_used is not None and n > self._last_used:
            self.count("fish", n - self._last_used)
        self._last_used = n
        return n >= self.cfg.inv_full_at.value

    # masked match (only the item's own pixels) per inventory slot: mean squared difference
    # per pixel; the right item scores ~35, any other item 600+ (Dec 10, Barbarian Village)
    SLOT_MATCH_MAX = 350.0
    SLOT_PAD = 14   # px searched around each slot (the grid was 12 px off on the fleet)

    def _classify(self, sc=None) -> dict:
        """{slot key (x, y): (name, score, slot box)} for every used slot whose picture is
        surely one of the fish or gear items. The plain template match was too weak here:
        the fly fishing rod scored 0.72 on its own slot and its slot read as a raw trout
        (0.83) - the drop then threw the rod away (Dec 10). Masked matching only compares
        the item's own pixels: rod 0.99 / ~38 px error, trout ~35, wrong items 600+. Slots
        that match nothing well (a feather stack - its number covers the icon - or a random
        event item) are left out: never dropped as fish."""
        import cv2
        import numpy as np
        sc = sc or self.client.get_screenshot()
        names = (self._list("raw_fish") + self._list("cooked_items") + self._list("burnt_items")
                 + self._list("keep_items"))
        tpl = self._masked_icons(names)
        a = np.asarray(sc.convert("RGB"))
        out = {}
        offsets = []
        for u in inventory.used_slots(sc):
            slot = self.inv_slot(u)
            x0, y0, x1, y1 = slot.bounding_box
            crop = a[max(0, y0 - self.SLOT_PAD):y1 + self.SLOT_PAD, max(0, x0 - self.SLOT_PAD):x1 + self.SLOT_PAD]
            best = (None, 1e9, (0, 0))
            for name, t, m, npx in tpl:
                if crop.shape[0] < t.shape[0] or crop.shape[1] < t.shape[1]:
                    continue
                r = cv2.matchTemplate(crop, t, cv2.TM_SQDIFF, mask=m)
                mn, _, loc, _ = cv2.minMaxLoc(r)
                score = float(mn) / npx
                if score < best[1]:
                    best = (name, score, (loc[0] - (x0 - max(0, x0 - self.SLOT_PAD)),
                                          loc[1] - (y0 - max(0, y0 - self.SLOT_PAD))))
            if best[0] and best[1] <= self.SLOT_MATCH_MAX:
                out[(x0, y0)] = (best[0], best[1], slot)
                offsets.append(best[2])
        self._last_offsets = offsets
        return out

    def _masked_icons(self, names):
        """[(name, rgb template, 3-channel mask, pixels)] for _classify (cached)."""
        import numpy as np
        cache = self.__dict__.setdefault("_mask_cache", {})
        out = []
        for name, icon in self._icons(names):
            key = (name, id(icon))
            if key not in cache:
                arr = np.asarray(icon.convert("RGBA"))
                m = (arr[:, :, 3] > 0).astype(np.uint8) * 255
                npx = max(1.0, float((m > 0).sum()) * 3)
                cache[key] = (name, np.ascontiguousarray(arr[:, :, :3]),
                              np.ascontiguousarray(np.dstack([m, m, m])), npx)
            out.append(cache[key])
        return out

    def _inv_kinds(self) -> dict:
        """{fish name: [slot boxes]}: the slots _classify reads surely as a raw / cooked /
        burnt fish (gear and unknown slots left out)."""
        fish = {n.lower() for n in (self._list("raw_fish") + self._list("cooked_items")
                                    + self._list("burnt_items"))}
        out: dict = {}
        for name, _, slot in self._classify().values():
            if name.lower() in fish:
                out.setdefault(name, []).append(slot)
        return out

    def _icons(self, names):
        """(name, icon) for every F2P item with each name: "Burnt fish" is several items with
        different pictures (burnt trout/salmon is not burnt anchovies), the item DB's name
        lookup gives only one of them."""
        cache = self.__dict__.setdefault("_icon_cache", {})
        out = []
        for name in names:
            if name not in cache:
                icons = []
                try:
                    found = self.client.item_db.search_items(name, limit=40) or {}
                    same = [i for i in found.values() if i.name.lower() == name.lower()]
                    same = [i for i in same if not getattr(i, "noted", False)] or same
                    f2p = [i for i in same if not getattr(i, "members", False)] or same
                except Exception:
                    f2p = []
                if not f2p:
                    itm = self.client.item_db.get_item(name)
                    f2p = [itm] if itm else []
                for itm in f2p:
                    try:
                        if itm.icon:
                            icons.append(itm.icon)
                    except Exception:
                        pass
                cache[name] = icons
            out += [(name, ic) for ic in cache[name]]
        return out

    def _count_items(self, names) -> int:
        try:
            kinds = self._inv_kinds()
        except ScriptTerminationException:
            raise
        except Exception:
            self.log.debug("inventory read failed", exc_info=True)
            return 0
        return sum(len(kinds.get(n, [])) for n in names)

    def _handle_catch(self) -> None:
        if self.cfg.cook.value:
            try:
                self.cook_all()
            except ScriptTerminationException:
                raise
            except Exception:
                self.log.error("Cooking failed", exc_info=True)
        if self._dropping():
            self.set_activity("dropping")
            self.drop_logs()  # everything but the gear slots, shift-click
            self._go_trees(max_tiles=self.cfg.home_max_tiles.value)
        elif not self.bank_trip():
            self.log.error("Banking failed twice in a row. Stopping.")
            self.exit_reason = "bank_failed"
            self.control.terminate = True
        self._last_used = None
        self.maybe_walk_away()

    # ------------------------------------------------------------------ place + gear
    def _setup_place(self) -> None:
        """The place nearest to the start tile adds its fish, gear and mouse-over words to the
        settings (in memory, nothing saved) and decides bank vs drop."""
        t = self.my_tile()
        if not t:
            self.log.info("Fishing place: unknown (no tile) - using the settings as they are")
            return
        name, pl = min(self.PLACES.items(), key=lambda kv: math.hypot(kv[1]["spot"][0] - t[0],
                                                                       kv[1]["spot"][1] - t[1]))
        d = math.hypot(pl["spot"][0] - t[0], pl["spot"][1] - t[1])
        if d > self.PLACE_MAX_TILES:
            self.log.info(f"Fishing place: none known near {t[0]},{t[1]} - using the settings as they are")
            return
        self.place = name
        self._extra = {"keep_items": pl["gear"], "raw_fish": pl["raw"], "cooked_items": pl["cooked"],
                       "burnt_items": pl["burnt"], "spot_hover": pl["hover"]}
        self._drop_mode = pl["drop"]
        self.log.info(f"Fishing place: {name} ({d:.0f} tiles away) - "
                      f"{'cook + drop' if self._dropping() else 'bank'}; gear {', '.join(pl['gear'])}")

    def _list(self, field: str) -> list:
        """A list setting plus what the fishing place adds (in memory only: the config
        objects are shared, and Draynor must not inherit Barbarian Village's drop mode)."""
        out = list(getattr(self.cfg, field).value)
        for item in getattr(self, "_extra", {}).get(field, []):
            if item.lower() not in [x.lower() for x in out]:
                out.append(item)
        return out

    def _dropping(self) -> bool:
        return bool(self.cfg.drop_items.value or getattr(self, "_drop_mode", False))

    def _remember_gear(self) -> None:
        """The slots the gear sits in = the used slots at the start that aren't surely a fish
        (_classify). These slots are never dropped; one of them going empty = out of
        supplies (the last feather used)."""
        sc = self.client.get_screenshot()
        used = {self.inv_slot(u).bounding_box[:2] for u in inventory.used_slots(sc)}
        seen = self._classify(sc)
        fish_names = {n.lower() for n in (self._list("raw_fish") + self._list("cooked_items")
                                          + self._list("burnt_items"))}
        fish = {k for k, (name, _, _) in seen.items() if name.lower() in fish_names}
        self._gear_slots = used - fish
        self._confirm_gear(seen)
        named = sorted({name for k, (name, _, _) in seen.items() if k in self._gear_slots})
        unknown = len([k for k in self._gear_slots if k not in seen])
        self.log.info(f"Gear in {len(self._gear_slots)} slot(s) ({', '.join(named) or 'none recognised'}"
                      f"{f' + {unknown} unread (feather stack?)' if unknown else ''}); "
                      f"{len(fish)} fish already in the inventory")

    def _confirm_gear(self, seen: dict) -> None:
        """Igor (Dec 10): make sure by the mouse-over. Rest the mouse on each slot it would
        keep and read the text ("Use Fly fishing rod", "Use Feather"). A slot whose text
        names none of the gear is not gear (it gets dropped with the fish); a slot whose
        text can't be read twice stays kept (never drop what might be the rod)."""
        gear = self.PLACES[self.place]["gear"] if self.place else self._list("keep_items")
        words = [item.lower() for item in gear]   # full names: "fly fishing rod", "feather"
        if not words or not self._gear_slots:
            return
        found = {}
        for key in sorted(self._gear_slots, key=lambda k: (k[1], k[0])):
            slot = self.inv_slot(MatchResult(key[0], key[1], key[0] + inventory.SLOT[0],
                                             key[1] + inventory.SLOT[1]))
            self.move_inv(slot)
            text = self._steady_hover()
            said = self._names_word(text, words) if text else None
            if text is None or (not said and not self._names_item(text)):
                # nothing (or junk like "ll") read: keep it - never drop what might be the rod
                self.log.info(f"Gear check: slot {self._slot_name(key)} mouse-over unclear ({text!r}) - keeping it")
            elif said:
                found[key] = said
            else:
                self.log.info(f"Gear check: slot {self._slot_name(key)} is {text!r}, not gear - it will be dropped")
                self._gear_slots.discard(key)
        self.log.info("Gear check (mouse-over): " + (", ".join(
            f"{w} in slot {self._slot_name(k)}" for k, w in found.items()) or "nothing confirmed"))
        missing = [w for w in words if w not in found.values()]
        if missing and self.place:
            self.log.warning(f"Gear check: no {', '.join(missing)} confirmed by the mouse-over")

    def _steady_hover(self):
        """The mouse-over text once it stops changing (it lags the mouse by a frame or two:
        the first read on a new slot still named the previous item). None = unreadable."""
        last = None
        for _ in range(4):
            time.sleep(random.uniform(0.22, 0.32))
            texts = [t.lower().strip() for t in self.client.get_hover_texts() if t and t.strip()]
            cur = max(texts, key=len) if texts else ""
            if cur and cur == last:
                return cur
            last = cur
        return last or None

    @staticmethod
    def _names_word(text: str, words) -> str:
        """The gear item the text names ("fly fishing rod", "feather"): the text after the
        verb compared with each full item name, OCR-tolerant ("use faather", "wield fly
        fishimg rad", "use small fishing nat") but strict enough that "eat trout" is not a
        feather (it was at 0.55 similarity per word)."""
        from difflib import SequenceMatcher
        t = text.lower().split("/")[0].replace(">", " ").strip()
        parts = t.split(None, 1)
        rest = parts[1] if len(parts) > 1 else t
        best, best_r = "", 0.0
        for w in words:
            r = max(SequenceMatcher(None, rest, w).ratio(), SequenceMatcher(None, t, w).ratio())
            if w in t:
                r = 1.0
            if r > best_r:
                best, best_r = w, r
        return best if best_r >= 0.72 else ""

    def _names_item(self, text: str) -> bool:
        """The text clearly names something else: a verb and an item word (e.g. "eat
        trout", "use burnt fish") - only then is a slot taken as "not gear"."""
        toks = [t for t in text.replace("/", " ").split() if len(t) >= 3]
        return len(toks) >= 2 and toks[0] in ("eat", "use", "drop", "wield", "wear", "drink", "read",
                                               "open", "rub", "bury", "check")

    @staticmethod
    def _slot_name(key) -> str:
        return (f"{(key[0] - inventory.ORIGIN[0]) // inventory.STEP[0] + 1},"
                f"{(key[1] - inventory.ORIGIN[1]) // inventory.STEP[1] + 1}")

    def _out_of_supplies(self) -> bool:
        """A gear slot went empty (the last feather used) or the chat says so: stop the run,
        log out where it stands (the launcher + Telegram tell Igor). Never buys anything."""
        if not self._gear_slots:
            return False
        sc = self.client.get_screenshot()
        used = {self.inv_slot(u).bounding_box[:2] for u in inventory.used_slots(sc)}
        gone = self._gear_slots - used
        said = False
        if not gone:
            said = self._says(self._chat_newest(sc), self.NO_SUPPLY_CHAT)
            if not said:
                return False
        self.log.warning(f"Out of supplies ({'a gear slot is empty' if gone else 'chat'}): "
                         f"stopping and logging out")
        self.exit_reason = "out_of_supplies"
        self.set_activity("idle")
        try:
            self.logout_after_stop()
        except Exception:
            self.log.warning("Couldn't log out", exc_info=True)
        return True

    def drop_logs(self):
        """(name kept for the woodcutter's code) Shift-drop every used slot except the gear
        slots found at the start (rod + feathers), row by row like a player (sometimes a
        row right-to-left)."""
        from core.osrs_client import ToolplaneTab
        sc = self.client.get_screenshot()
        if self.client.toolplane.get_active_tab(sc) != ToolplaneTab.INVENTORY.value:
            self.client.click_toolplane(ToolplaneTab.INVENTORY)
            time.sleep(random.uniform(0.3, 0.5))
            sc = self.client.get_screenshot()
        # Igor (Dec 10): find the gear at the start, then drop everything else
        if self._gear_slots:
            to_drop = [self.inv_slot(u) for u in inventory.used_slots(sc)
                       if self.inv_slot(u).bounding_box[:2] not in self._gear_slots]
        else:   # gear unknown: only what is surely a fish
            to_drop = [slot for name, _, slot in self._classify(sc).values()
                       if name.lower() in {n.lower() for n in (self._list("raw_fish") + self._list("cooked_items")
                                                              + self._list("burnt_items"))}]
        if not to_drop:
            self.log.warning("Nothing to drop")
            return
        rows: dict = {}
        for r in to_drop:
            rows.setdefault(r.start_y, []).append(r)
        order = []
        for i, y in enumerate(sorted(rows)):
            row = sorted(rows[y], key=lambda r: r.start_x)
            if i % 2 and random.random() < 0.5:
                row.reverse()
            order += row
        self.log.info(f"Dropping {len(order)} fish (keeping {len(self._gear_slots)} gear slot(s))")
        t0 = time.time()
        total, dropped = len(order), 0
        for attempt in range(2):
            clicked = []
            try:
                keyboard.press('shift')
                for rect in order:
                    self.click_inv(rect)
                    clicked.append((rect, time.time() - t0))
                    time.sleep(random.uniform(0.1, 0.3))
            finally:
                keyboard.release('shift')
            # the bot's screenshots include the mouse cursor: resting on the last slot it
            # made that (empty) slot look full (Dec 10, slot 4,7 every trip) - move it
            # off the inventory toward the game view first, as a player would
            self._mouse_off_inventory()
            time.sleep(random.uniform(0.5, 0.8))   # the game drops on its next tick
            still = {self.inv_slot(u).bounding_box[:2] for u in inventory.used_slots(self.client.get_screenshot())}
            left = [(r, t) for r, t in clicked if r.bounding_box[:2] in still]
            dropped += len(clicked) - len(left)
            if not left:
                break
            # which clicks didn't take (slot column,row and when it was clicked) - to find
            # out why some drops are missed (Dec 10: 8 of 26 left behind, not only burnt)
            self.log.info("Drop clicks that didn't take: " + ", ".join(
                f"slot {(r.start_x - inventory.ORIGIN[0]) // inventory.STEP[0]},"
                f"{(r.start_y - inventory.ORIGIN[1]) // inventory.STEP[1]} at {t:.1f}s" for r, t in left))
            self._debug_shot("drop-left")
            order = [r for r, _ in left]   # a player clicks the ones that stayed again
        self.count("dropped", dropped)
        self.log.info(f"Dropped {dropped} of {total} in {time.time() - t0:.1f}s"
                      + (f" ({total - dropped} still there)" if dropped < total else ""))
        self._last_used = None

    # ------------------------------------------------------------------ fishing spots
    def _color_blobs(self, rgb, tol: int = 40, min_area: int = 25, dilate: int = 5, shaded: bool = False,
                     min_w: int = 6, min_h: int = 4, max_fill: float = 1.0):
        """Boxes of `rgb` outlines in the clickable game view, nearest to the character first.
        shaded: the colour drawn darker (the Fishing plugin's tiles show at ~0.6-0.7 of
        their colour, e.g. 0,140,255 -> 0,98,178): compare the colour scaled to its
        brightest channel, and need some brightness."""
        import cv2
        import numpy as np
        sc = self._tree_view(self.client.get_screenshot())
        a = np.asarray(sc).astype(int)
        r, g, b = rgb
        if shaded:
            mx = a.max(axis=2)
            k = 255.0 / np.maximum(mx, 1)[:, :, None]
            n = a * k
            tm = max(r, g, b) or 1
            r, g, b = (c * 255.0 / tm for c in (r, g, b))
            m = ((mx >= 110) & (abs(n[:, :, 0] - r) <= tol) & (abs(n[:, :, 1] - g) <= tol)
                 & (abs(n[:, :, 2] - b) <= tol)).astype(np.uint8)
        else:
            m = ((abs(a[:, :, 0] - r) <= tol) & (abs(a[:, :, 1] - g) <= tol)
                 & (abs(a[:, :, 2] - b) <= tol)).astype(np.uint8)
        raw = m
        if dilate:
            m = cv2.dilate(m, np.ones((dilate, dilate), np.uint8))
        n, _, st, _ = cv2.connectedComponentsWithStats(m)
        px, py = self.PLAYER_PT
        out = []
        for k in range(1, n):
            x, y, w, h, area = st[k]
            if area < min_area or w < min_w or h < min_h:
                continue
            if y < 6 or y + h > 330:   # cut off at the edge of the game view: not a whole tile
                continue
            if max_fill < 1.0 and raw[y:y + h, x:x + w].sum() > max_fill * w * h:
                continue   # a filled patch (a player's blue clothes), not a thin tile outline
            box = MatchResult(x + w // 5, y + h // 5, x + w - w // 5, y + h - h // 5)
            out.append((math.hypot(x + w / 2 - px, y + h / 2 - py), box))
        return [b for _, b in sorted(out, key=lambda t: t[0])]

    def _spot_boxes(self):
        # a spot tile is at least ~14x10 px at the bots' zoom (Dec 2026: a 15x6 sliver at the top
        # edge of the view counted as a spot and the run click went to nothing)
        px, py = self.PLAYER_PT
        return [b for b in self._color_blobs(self.cfg.spot_color.value, tol=25, min_area=30, shaded=True,
                                             min_w=16, min_h=12, max_fill=0.35)
                if not b.contains(px, py)]   # blue on the character's own clothes

    def click_spot(self) -> None:
        """Click a fishing spot (nearest, sometimes the 2nd) and wait until fishing starts."""
        if not self.cfg.moving_aim.value:
            self.settle_if_walked()
        self._walked_at = 0
        boxes = self._spot_boxes()
        if not boxes:
            raise RuntimeError("no fishing spot in view")
        tried = 0
        for box in boxes[:3] if random.random() > 0.15 else boxes[1:3] + boxes[:1]:
            tried += 1
            refind = lambda p: self.box_near(self._spot_boxes(), p, 60)
            t_click = time.time()
            if self.cfg.moving_aim.value:
                # the world click: aim (moving or not), a mouse-over glance now and then,
                # the result = fishing starts
                if not self.world_click(box.get_point_within(), refind, self._spot_words()):
                    continue
            else:
                if random.random() < self.cfg.skip_hover_chance.value:
                    if not self.aim_click(box.get_point_within(), refind):
                        continue
                    self.log.debug("Clicked a spot without the mouse-over check")
                    time.sleep(self.cfg.skip_hover_check.choose())
                    if self._wait_fish_start():
                        self._after_spot_click(box, t_click)
                        return
                    self.log.debug("Not fishing after the quick click: checking the mouse-over")
                self._wiggle(box.get_center())
                if not self.aim_hover_click(box.get_point_within(), refind, self._spot_words()):
                    self.log.debug("Skipping spot (mouse-over)")
                    continue
            t_click = time.time()
            if self._wait_fish_start():
                self._after_spot_click(box, t_click)
                return
        raise RuntimeError(f"fishing didn't start ({tried} spot(s) tried)")

    def _spot_words(self):
        return [w.lower() for w in self._list("spot_hover")]

    def _after_spot_click(self, box: MatchResult, t_click: float) -> None:
        self.count("spots")
        self._note_tree_spot()
        if self.maybe_misclick(box.get_center()):
            self.aim_hover_click(box.get_center(), lambda p: self.box_near(self._spot_boxes(), p, 60),
                                 self._spot_words())
            self._wait_fish_start()
        self.micro_idle()
        wait = t_click + random.uniform(1.0, 2.0) - time.time()
        if wait > 0:
            time.sleep(wait)
        self.maybe_alt_tab(lambda: self._fishing(), "fishing")

    def _debug_shot(self, what: str, limit: int = 4) -> None:
        """A few screenshots of odd moments per run, for checking them later
        (D:\\osrs-fleet\\data\\screenshots\\fisher on the fleet)."""
        n = getattr(self, "_debug_shots", 0)
        if n >= limit:
            return
        self._debug_shots = n + 1
        try:
            import os
            root = "/mnt/d/osrs-fleet/" if os.path.isdir("/mnt/d/osrs-fleet") else ""
            d = f"{root}data/screenshots/fisher"
            os.makedirs(d, exist_ok=True)
            self.client.get_screenshot().save(f"{d}/{time.strftime('%m%d-%H%M%S')}-{what}.png")
        except Exception:
            self.log.debug("debug screenshot failed", exc_info=True)

    def _wait_while_walking(self, done, max_s: float = 25.0) -> bool:
        """After a click on something (maybe from far away, on the run): wait until
        `done()`, as long as the character still walks there (its tile changes); standing
        still ~1.5 s without it = the click didn't take. A click from across the area
        (the booth from the fire: around the bank building) takes longer than a fixed wait."""
        t0, end = time.time(), time.time() + max_s
        last, still = None, 0
        while time.time() < end and not self.terminate:
            if done():
                return True
            time.sleep(random.uniform(0.18, 0.28))
            t = self.my_tile()
            if t is not None and t == last:
                still += 1
                if still >= 6 and time.time() - t0 > 2.0:
                    return bool(done())
            else:
                last, still = t, 0
        return False

    def _wait_fish_start(self) -> bool:
        """Until the Fishing overlay says "Fishing" (walking there first), or it stands
        still ~2 s without fishing (the click didn't take), or a timeout."""
        end = time.time() + self.cfg.fish_start_timeout.value
        last, still = None, 0
        while time.time() < end and not self.terminate:
            if self.client.is_fishing:
                return True
            time.sleep(random.uniform(0.4, 0.6))
            t = self.my_tile()
            if t is not None and t == last:
                still += 1
                # the Fishing plugin's "Fishing" box only shows after the first catch of a
                # session: before that the chat line "You cast out your net..." tells
                if still >= 2 and self._says(self._chat_newest(), self.FISH_START_CHAT):
                    self._chat_fishing_at, self._fish_tile = time.time(), t
                    return True
                if still >= 4 and not self.client.is_fishing:
                    return False
            else:
                last, still = t, 0
        return False

    def _fishing(self) -> bool:
        """Fishing now: the Fishing plugin's box says so - or, before the first catch of a
        session (no box yet), it started by the chat line and stands still since."""
        if self.client.is_fishing:
            return True
        since = getattr(self, "_chat_fishing_at", 0)
        if since and time.time() - since < 60:
            t = self.my_tile()
            if t is not None and getattr(self, "_fish_tile", None) in (None, t):
                self._fish_tile = t
                return self._says(self._chat_newest(), self.FISH_START_CHAT)
        return False

    def _fish_wait(self) -> None:
        """Wait while fishing; react soon after it stops (spot moved / inventory full)."""
        end = time.time() + self.cfg.fish_check_delay.choose()
        idle = 0
        while not self.terminate:
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(left, random.uniform(0.4, 0.75)))
            if self._fishing():
                idle = 0
                continue
            idle += 1
            if idle >= 2:
                time.sleep(random.uniform(0.1, 0.5))
                return

    def _walk_with(self, finder, target, **kw) -> bool:
        """walk_to_tile that may stop early: when the target (`finder` boxes) comes into
        view nearby, it returns while the character still runs and the next click goes
        to the target on the run (moving_aim + run_click_chance)."""
        self._walk_until = self.run_click_until(finder)
        try:
            return self.walk_to_tile(target, **kw)
        finally:
            self._walk_until = None

    def bank_trip(self) -> bool:
        """The woodcutter's bank trip, with the walk to the bank stopping as soon as a
        marked booth is in view (clicked on the run)."""
        self._walk_until = self.run_click_until(self._booth_boxes)
        try:
            return super().bank_trip()
        finally:
            self._walk_until = None

    def _note_tree_spot(self) -> None:
        """Where it stands fishing = the fishing spot it walks back to after the bank. Every
        such tile is also remembered as a place the spots move to (_try_other_spots)."""
        t = self.my_tile()
        if t:
            seen = self.__dict__.setdefault("_fished_tiles", [])
            if all(math.hypot(t[0] - f[0], t[1] - f[1]) > 4 for f in seen):
                seen.append((t[0], t[1]))
            if not getattr(self, "_tree_spot", None) or t[:2] != self._tree_spot[:2]:
                self.log.debug(f"Fishing spot: {t[0]}, {t[1]}")
            self._tree_spot = t

    def _to_known_spots(self) -> bool:
        """Not fished yet this run and no spot in view: walk to the nearest known net-spot
        shore (if it's close to the start area). Once per run."""
        if getattr(self, "_tree_spot", None) or getattr(self, "_known_walked", False):
            return False
        cur = self.my_tile()
        if not cur:
            return False
        name, t = min(self.KNOWN_SPOT_AREAS.items(),
                      key=lambda kv: math.hypot(kv[1][0] - cur[0], kv[1][1] - cur[1]))
        d = math.hypot(t[0] - cur[0], t[1] - cur[1])
        if d > 25 or d <= 1.5:
            return False
        self._known_walked = True
        self.log.info(f"No spot in view: walking to the {name} fishing spots ({d:.0f} tiles)")
        self.set_activity("walking")
        self._walk_with(self._spot_boxes, (t[0], t[1], 0), tol=1.5, label=f"the {name} fishing spots")
        self._tree_spot = (t[0], t[1], 0)
        self.set_activity("working")
        return True

    def _try_other_spots(self) -> bool:
        """No spot in view twice in a row: the spot moved along the river. Walk to the next
        place the spots jump between (the place's list + tiles it fished from this run),
        nearest first, stopping as soon as a spot comes into view - instead of spinning the
        camera (Igor, Dec 10: the turning looked botlike)."""
        if self.spot_waits < 2 or not self.place:
            return False
        spots = [tuple(s) for s in self.PLACES[self.place].get("spots", [])]
        for f in getattr(self, "_fished_tiles", []):
            if all(math.hypot(f[0] - s[0], f[1] - s[1]) > 4 for s in spots):
                spots.append(tuple(f))
        cur = self.my_tile()
        if not cur:
            return False
        far = [s for s in spots if math.hypot(s[0] - cur[0], s[1] - cur[1]) > 4]
        if not far:
            return False
        tried = self.__dict__.setdefault("_spots_tried", set())
        left = [s for s in far if s not in tried]
        if not left:
            if len(tried) >= len(spots) and self.spot_waits < 6:
                return False   # all tried once: a camera look / wait before the next round
            tried.clear()
            left = far
        t = min(left, key=lambda s: math.hypot(s[0] - cur[0], s[1] - cur[1]))
        tried.add(t)
        d = math.hypot(t[0] - cur[0], t[1] - cur[1])
        self.log.info(f"No spot in view: walking to the other spots at {t[0]},{t[1]} ({d:.0f} tiles)")
        self.set_activity("walking")
        try:
            self._walk_with(self._spot_boxes, (t[0], t[1], 0), tol=2.0, label="the other fishing spots")
        finally:
            self.set_activity("working")
        self._tree_spot = (t[0], t[1], 0)
        return True

    # the woodcutter's "tree spot" = here the fishing spot (where it stood fishing)
    def _go_trees(self, max_tiles: float, near: float = 0.0) -> bool:
        spot = getattr(self, "_tree_spot", None)
        if not spot:
            # not fished yet: the start tile may be inland (by the trees); _to_known_spots
            # and the camera search find the spots instead of walking back there
            return False
        cur = self.my_tile()
        if not cur or math.hypot(spot[0] - cur[0], spot[1] - cur[1]) <= max(1.0, max_tiles):
            return False
        self.log.info(f"Back to the fishing spot: {math.hypot(spot[0] - cur[0], spot[1] - cur[1]):.0f} tiles away")
        prev = self.activity
        self.set_activity("walking")
        try:
            self._walk_with(self._spot_boxes, spot, tol=2.0, label="the fishing spot", near=near)
        finally:
            self.set_activity(prev if prev not in (None, "walking") else "working")
        return True

    # ------------------------------------------------------------------ cooking
    def _fire_boxes(self):
        """Marked objects in the fire colour, smallest first."""
        boxes = self._color_blobs(self.cfg.fire_color.value, tol=40, min_area=15, dilate=3)
        return sorted(boxes, key=lambda b: b.width * b.height)

    def _make_box_open(self, sc=None) -> bool:
        """The "how many?" cooking box (in the chat box): the normal chat's input line
        (blue "*") is gone and no "Click here to continue" line shows."""
        import numpy as np
        sc = sc or self.client.get_screenshot()
        chat = self.client.sectors.chat
        a = np.asarray(sc.crop((chat.start_x, chat.start_y, chat.end_x, chat.end_y)).convert("RGB")).astype(np.int16)
        h, w = a.shape[:2]
        left = a[int(h * 0.85):, :int(w * 0.35)]
        star = int(((left[:, :, 2] > 170) & (left[:, :, 0] < 70) & (left[:, :, 1] < 70)).sum())
        bottom = a[int(h * 0.72):, int(w * 0.2):int(w * 0.8)]
        cont = int(((bottom[:, :, 2] > 170) & (bottom[:, :, 0] < 70) & (bottom[:, :, 1] < 70)).sum())
        return star < 8 and cont < 40

    def _continue_shown(self, sc=None) -> bool:
        import numpy as np
        sc = sc or self.client.get_screenshot()
        chat = self.client.sectors.chat
        a = np.asarray(sc.crop((chat.start_x, chat.start_y, chat.end_x, chat.end_y)).convert("RGB")).astype(np.int16)
        h, w = a.shape[:2]
        bottom = a[int(h * 0.72):, int(w * 0.2):int(w * 0.8)]
        return int(((bottom[:, :, 2] > 170) & (bottom[:, :, 0] < 70) & (bottom[:, :, 1] < 70)).sum()) >= 40

    def _fire_waypoints(self):
        """Where to look for the fire: the learnt cooking spot; else from here, halfway
        to the bank, then just outside the bank (the Draynor fire is by its south wall -
        the bank tile itself is inside, where the walls hid the fire, Dec 2026)."""
        if self._fire_spot:
            return [tuple(self._fire_spot[:2])]
        if self.place and self.PLACES[self.place]["drop"]:
            # the fire is next to the spots (Barbarian Village: west of them): look from
            # here, then from the spot tile
            sp = self.PLACES[self.place].get("fire") or self.PLACES[self.place]["spot"]
            return [None, (sp[0], sp[1])]
        cur = self.my_tile()
        name, bank = self._bank_target()
        pts = [None]  # look from here first
        if cur and bank:
            pts.append(((cur[0] + bank[0]) // 2, (cur[1] + bank[1]) // 2))
            pts.append((bank[0], bank[1] - 5))
        return pts

    def _walk_fire(self, target) -> None:
        if target is None:
            return
        cur = self.my_tile()
        if cur and math.hypot(target[0] - cur[0], target[1] - cur[1]) <= 2.5:
            return
        self.set_activity("walking to fire")
        self._walk_with(self._fire_boxes, (target[0], target[1], 0), tol=2.0, label="the fire", near=2)
        self.set_activity("cooking")

    def _click_fire(self) -> bool:
        """Click the marked fire: like the spots, sometimes straight away (quick click, the
        cooking box shows whether it worked), else after the mouse-over says "Cook"."""
        if not self.cfg.moving_aim.value:
            self.settle_if_walked()
        self._walked_at = 0
        for attempt in range(3):
            boxes = self._fire_boxes()
            if not boxes:
                if attempt == 0:
                    time.sleep(random.uniform(0.4, 0.8))
                else:
                    self.camera.search(self.cfg.camera_search_time.value, attempt)
                continue
            for box in boxes[:3]:
                refind = lambda p: self.box_near(self._fire_boxes(), p, 60)
                if self.cfg.moving_aim.value:
                    # always read the mouse-over on the fire: a Draynor character often stands
                    # on it and a click talked to him (3 of 6 trips, Dec 10)
                    if self.world_click(box.get_point_within(), refind, ["cook"], need_hover=True, double=False):
                        self._after_fire_click(box)
                        return True
                    continue
                if random.random() < self.cfg.skip_hover_chance.value:
                    if self.aim_click(box.get_point_within(), refind, double=False):
                        self.log.debug("Clicked the fire without the mouse-over check")
                        self._after_fire_click(box)
                        return True
                    continue
                self._wiggle(box.get_center())
                if self.aim_hover_click(box.get_point_within(), refind, ["cook"]):
                    self._after_fire_click(box)
                    return True
                self.log.debug("Not the fire (mouse-over)")
        return False

    def _after_fire_click(self, box) -> None:
        if self.maybe_misclick(box.get_center()):
            self.aim_hover_click(box.get_center(), lambda p: self.box_near(self._fire_boxes(), p, 60), ["cook"])
        self.micro_idle()

    def cook_all(self) -> None:
        raw_names = self._list("raw_fish")
        raw0 = self._count_items(raw_names)
        if not raw0:
            self.log.info("No raw fish to cook")
            return
        cooked0 = self._count_items(self._list("cooked_items"))
        burnt0 = self._count_items(self._list("burnt_items"))
        self.log.info(f"Cooking {raw0} raw fish")
        self.set_activity("cooking")
        fails = 0
        t_all = time.time()
        found = False
        for wp in self._fire_waypoints():   # get the fire on screen
            if self.terminate:
                return
            self._walk_fire(wp)
            if self._click_fire():
                found = True
                break
        if not found:
            self.log.warning("Couldn't find the marked fire: banking the raw fish")
            return
        first = True
        while not self.terminate and fails < 4 and time.time() - t_all < 240:
            raw = self._count_items(raw_names)
            if raw == 0:
                break
            if not first:
                if self._continue_shown():  # a level-up message stopped the cooking
                    time.sleep(random.uniform(0.4, 1.2))
                    keyboard.press_and_release("space")
                    time.sleep(random.uniform(0.5, 0.9))
                if not self._click_fire():
                    fails += 1
                    self.log.info(f"Fire not found ({fails}/4)")
                    if self._fire_spot:
                        self._walk_fire(tuple(self._fire_spot[:2]))
                    continue
            first = False
            # the "how many" box (it walks to the fire first)
            # the "how many" box - or the cooking already going (it went on without the
            # box: 3 "no cooking box" in a night while the fish got cooked anyway)
            # "Cooking" in the plugin box alone isn't enough: it still shows for a few
            # seconds after the previous kind finished, and the bot then skipped the box,
            # waited, and clicked the fire a second time (Dec 10, every trip). Cooking going
            # on = the box says so AND a raw fish has left the inventory since the click.
            going = lambda: self.client.is_cooking and self._count_items(raw_names) < raw
            opened = self._wait_while_walking(lambda: self._make_box_open() or going())
            if not opened:
                # a click on the run: the character arrives, then the first fish takes a
                # few ticks - give it that time before calling it a miss (Dec 10: every
                # trip clicked the fire a second time here)
                end = time.time() + 4.0
                while not opened and time.time() < end and not self.terminate:
                    time.sleep(random.uniform(0.25, 0.4))
                    opened = self._make_box_open() or going()
            if not opened:
                fails += 1
                self.log.info(f"No cooking box after the fire click ({fails}/4)")
                self._debug_shot("no-cook-box")
                continue
            already = not self._make_box_open() and going()
            t = self.my_tile()
            if t and not self._fire_spot:
                self._fire_spot = (t[0], t[1])
                self.log.info(f"Fire spot: {t[0]}, {t[1]}")
            if already:
                self.log.info("Cooking started without the box")
            else:
                time.sleep(random.uniform(0.3, 0.9))
                keyboard.press_and_release("space")   # cook all (the box remembers "All")
            self.note_action()
            # one click cooks every fish of the chosen kind: wait until that kind is gone
            # from the inventory (raw -> cooked / burnt) - no more clicks meanwhile. The
            # Cooking plugin's box ("Cooking" / "NOT cooking", top left) tells a stop
            # (level-up message, interrupted) from a slow tick.
            kinds0 = {n: len(v) for n, v in self._inv_kinds().items() if n in raw_names}
            kind = None
            last, last_t, end = raw, time.time(), time.time() + self.cfg.cook_timeout.value
            alt_tabbed, idle = False, 0
            while time.time() < end and not self.terminate:
                time.sleep(random.uniform(0.6, 1.0))
                kinds = {n: len(v) for n, v in self._inv_kinds().items() if n in raw_names}
                now = sum(kinds.values())
                if kind is None:
                    gone = [n for n in kinds0 if kinds.get(n, 0) < kinds0[n]]
                    if gone:
                        kind = gone[0]
                        self.log.debug(f"Cooking the {kind.lower()} ({kinds0[kind]})")
                if now == 0 or (kind and kinds.get(kind, 0) == 0):
                    break   # this kind is done (the next kind gets its own click)
                if now < last:
                    last, last_t, idle = now, time.time(), 0
                    if not alt_tabbed:
                        alt_tabbed = True
                        self.maybe_alt_tab(lambda: self.client.is_cooking, "cooking")
                    continue
                idle = 0 if self.client.is_cooking else idle + 1
                if idle >= 2 and time.time() - last_t > self.cfg.cook_stall.value:
                    self.log.info("Cooking stopped before the fish were done")
                    break   # level up / interrupted: the outer loop clicks the fire again
            if last == raw:
                fails += 1
            time.sleep(random.uniform(0.2, 0.6))
        cooked = self._count_items(self._list("cooked_items")) - cooked0
        burnt = self._count_items(self._list("burnt_items")) - burnt0
        if cooked > 0:
            self.count("cooked", cooked)
        if burnt > 0:
            self.count("burnt", burnt)
        left = self._count_items(raw_names)
        self.log.info(f"Cooked {max(0, cooked)}, burnt {max(0, burnt)}, raw left {left} "
                      f"({time.time() - t_all:.0f}s)")
        self._last_used = None

    # ------------------------------------------------------------------ banking
    def random_event_items(self, slots) -> bool:
        return not self._dropping()

    def bank_logs(self):
        """(name kept for the woodcutter's bank_trip) Open the bank, deposit everything
        but keep_items (the net), close it."""
        self.log.info("Banking fish...")
        keep_slots = set()
        try:
            for m in self.client.get_inv_items(self._list("keep_items"), min_confidence=0.9):
                keep_slots.add(self.inv_slot(m).bounding_box[:2])
        except Exception:
            self.log.debug("Couldn't read the keep items' slots", exc_info=True)
        before = sum(len(v) for v in self._inv_kinds().values())
        if not self._open_bank():
            self.log.warning("Couldn't open the bank")
            return False
        if self.cfg.bank_setup_wait.value > 0:
            self.log.info(f"Bank setup: waiting {self.cfg.bank_setup_wait.value}s with the bank open")
            self.sleep_checked(self.cfg.bank_setup_wait.value)
        done = False
        if self.cfg.deposit_lock.value and keep_slots:
            done = self._deposit_locked(keep_slots)
        if not done:
            self._deposit_fish()
            self._deposit_leftovers(keep_slots)
        after = sum(len(v) for v in self._inv_kinds().values())
        n = max(0, before - after)
        self.count("banked", n)
        self.log.info(f"Banked {n} fish" + (f" ({after} left in the inventory)" if after else ""))
        self._last_used = None
        self._close_bank()
        self._make_sure_bank_closed()
        return True

    def _make_sure_bank_closed(self) -> None:
        """The bank window covers the tile panel: no tile = still open, even when the bank
        check says closed (Dec 2026, after "Deposit inventory": it stayed open and the bot
        looked for fishing spots behind it). X button, else Escape."""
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

    def _booth_boxes(self):
        return self._color_blobs(self.cfg.booth_color.value, tol=40, min_area=20, dilate=3)

    def _open_bank(self) -> bool:
        """Left-click a marked bank booth ("Bank Bank booth": one click, like a player);
        no marked booth in view or it doesn't open: the woodcutter's way (bankers)."""
        self._walked_at = 0
        # stand still first: clicked while still walking in, the booth slid away under the
        # mouse and the first click never opened the bank (8 s lost every trip, Dec 2026)
        if not self.cfg.moving_aim.value:
            self.wait_still(3.0)
        for attempt in range(3):
            if self.terminate:
                return False
            if self.bank.is_open:
                return True
            boxes = self._booth_boxes()
            if not boxes:
                if attempt == 0:
                    time.sleep(random.uniform(0.4, 0.7))
                    continue
                break
            box = boxes[min(len(boxes) - 1, random.choice((0, 0, 0, 1)))]
            refind = lambda p: self.box_near(self._booth_boxes(), p, 60)
            if self.cfg.moving_aim.value:
                if not self.world_click(box.get_point_within(), refind, ["bank bank", "bank booth"], double=False):
                    continue
            elif random.random() < self.cfg.skip_hover_chance.value:
                if not self.aim_click(box.get_point_within(), refind, double=False):
                    continue
                self.log.debug("Clicked the bank booth without the mouse-over check")
            elif not self.aim_hover_click(box.get_point_within(), refind, ["bank bank", "bank booth"]):
                self.log.debug("Not a bank booth (mouse-over)")
                continue
            if self._wait_while_walking(lambda: self.bank.is_open):
                self.log.info("Bank open (booth)")
                return True
            self.log.info("The bank didn't open from the booth")
        self.log.info("No marked bank booth worked: using the bankers")
        return super()._open_bank()

    def _slot_locked(self, xy, sc=None) -> bool:
        """A locked inventory slot has a red frame while the bank is open (Deposit Lock,
        Dec 2026: seen on the test account's net slot). Counts red frame pixels."""
        import numpy as np
        sc = sc or self.client.get_screenshot()
        x, y = xy
        a = np.asarray(sc.convert("RGB").crop((x - 3, y - 3, x + 39, y + 35))).astype(int)
        red = (a[:, :, 0] > 140) & (a[:, :, 1] < 70) & (a[:, :, 2] < 70)
        border = red.copy()
        border[6:-6, 6:-6] = False   # only the frame, not the item's own pixels
        n = int(border.sum())
        self.log.debug(f"Slot {xy}: {n} red frame px")
        return n >= 30

    def _deposit_locked(self, keep_slots: set) -> bool:
        """All keep slots locked (the game's Deposit Lock, set once per account in the bank
        settings) -> one click on "Deposit inventory" banks everything else. False = not
        locked / button not found: the caller deposits per kind."""
        from core.bank import BANK_DEPO_INV
        sc = self.client.get_screenshot()
        if not all(self._slot_locked(xy, sc) for xy in keep_slots):
            if not getattr(self, "_lock_note", False):
                self._lock_note = True
                self.log.info("Keep slots aren't locked (bank settings -> Deposit Lock Settings): "
                              "depositing item by item")
            return False
        btn = self.client.find_in_window(BANK_DEPO_INV, min_scale=1, max_scale=1)
        if btn.confidence < 0.9:
            self.log.info(f"Deposit inventory button not found ({btn.confidence:.2f})")
            return False
        self.client.click(btn)
        end = time.time() + 4.5
        while time.time() < end and not self.terminate:
            time.sleep(random.uniform(0.15, 0.25))
            sc = self.client.get_screenshot()
            rest = [u for u in inventory.used_slots(sc) if self.inv_slot(u).bounding_box[:2] not in keep_slots]
            if not rest:
                break
        # the net must still be there (a lock that wasn't there after all)
        kept = len(self.client.get_inv_items(self._list("keep_items"), min_confidence=0.9,
                                             verify_tab=False))
        if not kept:
            self.log.error("The keep item was deposited too: the lock didn't hold - taking it out")
            for name in self._list("keep_items"):
                try:
                    self.bank.withdraw(name, 1)
                    time.sleep(random.uniform(0.6, 1.0))
                except Exception:
                    self.log.warning(f"Couldn't withdraw {name}", exc_info=True)
        return True

    def _deposit_fish(self) -> None:
        """Igor's banking (as the woodcutter): quantity "All" (set once per run), click one
        fish of a kind, wait until that kind is gone, next kind (raw, cooked, burnt).
        (The woodcutter's generic deposit judged clicks after 1.5 s as "took nothing" -
        through the proxy the game answered later - and clicked on, Dec 2026.)"""
        if not getattr(self, "_qty_all_done", False):
            try:
                self.bank.set_quantity_setting("All")
                self._qty_all_done = True
                time.sleep(random.uniform(0.15, 0.3))
            except Exception:
                self.log.debug("couldn't set the bank quantity to All", exc_info=True)
        t0, clicks = time.time(), 0
        tried: dict = {}
        while not self.terminate and time.time() - t0 < 25:
            kinds = self._inv_kinds()
            kinds = {k: v for k, v in kinds.items() if tried.get(k, 0) < 2}
            if not kinds:
                break
            name = random.choice(list(kinds))
            tried[name] = tried.get(name, 0) + 1
            self.click_inv(random.choice(kinds[name][:4]))
            clicks += 1
            self.client.move_to((random.randint(120, 400), random.randint(90, 250)))
            end = time.time() + 4.5   # through the proxy the game took 3+ s at times
            while time.time() < end and not self.terminate:
                time.sleep(random.uniform(0.12, 0.2))
                if not self._inv_kinds().get(name):
                    break
        self.log.debug(f"Deposit: {clicks} click(s) in {time.time() - t0:.1f}s")

    def _deposit_leftovers(self, keep_slots: set) -> None:
        """Anything else left (random-event gifts...): right-click -> Deposit-All, only on
        slots that really hold an item (the menu shows more than Cancel)."""
        from core.input.mouse_control import ClickType
        for _ in range(3):
            if self.terminate:
                return
            sc = self.client.get_screenshot()
            rest = [u for u in inventory.used_slots(sc) if self.inv_slot(u).bounding_box[:2] not in keep_slots]
            if not rest:
                return
            pick = random.choice(rest[:3])
            self.client.click(self.inv_point(pick), click_type=ClickType.RIGHT)
            time.sleep(random.uniform(0.2, 0.35))
            if not self._menu_click(["deposit-all", "deposit-al", "-all"]):
                return   # an empty slot misread as used (only "Cancel"): nothing left
            self.log.info("Deposited a leftover item (Deposit-All)")
            self.client.move_to((random.randint(120, 400), random.randint(90, 250)))
            time.sleep(random.uniform(0.8, 1.2))

    def _parse_tile(self, text):
        try:
            x, y = (int(v) for v in str(text or "").replace(" ", "").split(",")[:2])
            return (x, y)
        except Exception:
            return None
