"""
Cross-platform virtual mouse & keyboard input injection for RemotePlus.

- Windows 11 ("Windows"): uses `pynput` for keyboard, mouse, drag, scroll, and media volume keys.
- Linux ("Linux"):
    - X11 (`XDG_SESSION_TYPE=x11`): uses `pynput`.
    - Wayland (`XDG_SESSION_TYPE=wayland`): lazy-imports `python-uinput` (`/dev/uinput`) with
      automatic fallback to `ydotool` CLI if `/dev/uinput` is unavailable.
- All Linux-only modules (`uinput`, `fcntl`) are strictly lazy-imported so Windows 11 never
  encounters `ModuleNotFoundError`.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import threading
from abc import ABC, abstractmethod
from typing import Callable, Iterable, Optional

logger = logging.getLogger("remoteplus.input")


class InputBackend(ABC):
    """Abstract low-level OS input backend."""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        ...

    @abstractmethod
    def press_key(self, code: str) -> None:
        ...

    @abstractmethod
    def press_hotkey(self, keys: list[str]) -> None:
        ...

    @abstractmethod
    def type_text(self, value: str) -> None:
        ...

    @abstractmethod
    def move_mouse(self, dx: int, dy: int) -> None:
        ...

    @abstractmethod
    def click_mouse(self, button: str) -> None:
        ...

    @abstractmethod
    def mouse_down(self, button: str) -> None:
        ...

    @abstractmethod
    def mouse_up(self, button: str) -> None:
        ...

    @abstractmethod
    def scroll(self, dx: int, dy: int) -> None:
        ...

    def close(self) -> None:
        pass


class NullInputBackend(InputBackend):
    """Dry-run / test backend that logs events without touching real OS input."""

    def __init__(self) -> None:
        self.events: list[tuple] = []

    @property
    def backend_name(self) -> str:
        return "dry-run"

    def press_key(self, code: str) -> None:
        self.events.append(("key", code))
        logger.info("[dry-run] key: %s", code)

    def press_hotkey(self, keys: list[str]) -> None:
        self.events.append(("hotkey", tuple(keys)))
        logger.info("[dry-run] hotkey: %s", "+".join(keys))

    def type_text(self, value: str) -> None:
        self.events.append(("text", value))
        logger.info("[dry-run] text: %r", value)

    def move_mouse(self, dx: int, dy: int) -> None:
        self.events.append(("move", dx, dy))

    def click_mouse(self, button: str) -> None:
        self.events.append(("click", button))
        logger.info("[dry-run] click: %s", button)

    def mouse_down(self, button: str) -> None:
        self.events.append(("mouse_down", button))

    def mouse_up(self, button: str) -> None:
        self.events.append(("mouse_up", button))

    def scroll(self, dx: int, dy: int) -> None:
        self.events.append(("scroll", dx, dy))


class PynputBackend(InputBackend):
    """Windows 11 and Linux X11 backend powered by pynput."""

    def __init__(self) -> None:
        from pynput import keyboard as kb  # lazy import
        from pynput import mouse as ms  # lazy import

        self._kb_mod = kb
        self._ms_mod = ms
        self._keyboard = kb.Controller()
        self._mouse = ms.Controller()

        Key = kb.Key
        self._key_map = {
            "UP": Key.up,
            "DOWN": Key.down,
            "LEFT": Key.left,
            "RIGHT": Key.right,
            "ENTER": Key.enter,
            "BACK": Key.esc,
            "ESCAPE": Key.esc,
            "HOME": Key.home,
            "END": Key.end,
            "PAGE_UP": Key.page_up,
            "PAGE_DOWN": Key.page_down,
            "TAB": Key.tab,
            "BACKSPACE": Key.backspace,
            "DELETE": Key.delete,
            "SPACE": Key.space,
            "WIN": Key.cmd,
            "SUPER": Key.cmd,
            "CMD": Key.cmd,
            "CTRL": Key.ctrl,
            "ALT": Key.alt,
            "SHIFT": Key.shift,
            "CAPS_LOCK": getattr(Key, "caps_lock", None),
            "INSERT": getattr(Key, "insert", None),
            "PRINT_SCREEN": getattr(Key, "print_screen", None),
            "F1": Key.f1,
            "F2": Key.f2,
            "F3": Key.f3,
            "F4": Key.f4,
            "F5": Key.f5,
            "F6": Key.f6,
            "F7": Key.f7,
            "F8": Key.f8,
            "F9": Key.f9,
            "F10": Key.f10,
            "F11": Key.f11,
            "F12": Key.f12,
            "VOLUME_UP": getattr(Key, "media_volume_up", None),
            "VOLUME_DOWN": getattr(Key, "media_volume_down", None),
            "MUTE": getattr(Key, "media_volume_mute", None),
            "MEDIA_PLAY_PAUSE": getattr(Key, "media_play_pause", None),
            "MEDIA_NEXT": getattr(Key, "media_next", None),
            "MEDIA_PREV": getattr(Key, "media_previous", None),
        }

        self._button_map = {
            "left": ms.Button.left,
            "right": ms.Button.right,
            "middle": ms.Button.middle,
        }

    @property
    def backend_name(self) -> str:
        return f"pynput ({platform.system()})"

    def _resolve_key(self, code: str):
        upper = code.strip().upper()
        if upper in self._key_map:
            return self._key_map[upper]
        if len(code) == 1:
            return code
        return None

    def press_key(self, code: str) -> None:
        key = self._resolve_key(code)
        if key is None:
            logger.debug("Unmapped key code ignored: %s", code)
            return
        self._keyboard.tap(key)

    def press_hotkey(self, keys: list[str]) -> None:
        resolved = [self._resolve_key(k) for k in keys]
        resolved = [k for k in resolved if k is not None]
        if not resolved:
            return
        if len(resolved) == 1:
            self._keyboard.tap(resolved[0])
            return

        modifiers, final_key = resolved[:-1], resolved[-1]
        for mod in modifiers:
            self._keyboard.press(mod)
        try:
            self._keyboard.tap(final_key)
        finally:
            for mod in reversed(modifiers):
                self._keyboard.release(mod)

    def type_text(self, value: str) -> None:
        if value:
            self._keyboard.type(value)

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx or dy:
            self._mouse.move(dx, dy)

    def click_mouse(self, button: str) -> None:
        btn = self._button_map.get(button.lower(), self._ms_mod.Button.left)
        self._mouse.click(btn, 1)

    def mouse_down(self, button: str) -> None:
        btn = self._button_map.get(button.lower(), self._ms_mod.Button.left)
        self._mouse.press(btn)

    def mouse_up(self, button: str) -> None:
        btn = self._button_map.get(button.lower(), self._ms_mod.Button.left)
        self._mouse.release(btn)

    def scroll(self, dx: int, dy: int) -> None:
        if dx or dy:
            self._mouse.scroll(dx, dy)


class WaylandUinputBackend(InputBackend):
    """Linux Wayland backend using kernel uinput via python-uinput (lazy-imported)."""

    def __init__(self) -> None:
        import uinput  # type: ignore  # Linux-only lazy import

        self._uinput = uinput
        self._key_map = {
            "UP": uinput.KEY_UP,
            "DOWN": uinput.KEY_DOWN,
            "LEFT": uinput.KEY_LEFT,
            "RIGHT": uinput.KEY_RIGHT,
            "ENTER": uinput.KEY_ENTER,
            "BACK": uinput.KEY_ESC,
            "ESCAPE": uinput.KEY_ESC,
            "HOME": uinput.KEY_HOME,
            "END": uinput.KEY_END,
            "PAGE_UP": uinput.KEY_PAGEUP,
            "PAGE_DOWN": uinput.KEY_PAGEDOWN,
            "TAB": uinput.KEY_TAB,
            "BACKSPACE": uinput.KEY_BACKSPACE,
            "DELETE": uinput.KEY_DELETE,
            "SPACE": uinput.KEY_SPACE,
            "WIN": uinput.KEY_LEFTMETA,
            "SUPER": uinput.KEY_LEFTMETA,
            "CTRL": uinput.KEY_LEFTCTRL,
            "ALT": uinput.KEY_LEFTALT,
            "SHIFT": uinput.KEY_LEFTSHIFT,
            "CAPS_LOCK": uinput.KEY_CAPSLOCK,
            "INSERT": uinput.KEY_INSERT,
            "PRINT_SCREEN": uinput.KEY_SYSRQ,
            "F1": uinput.KEY_F1,
            "F2": uinput.KEY_F2,
            "F3": uinput.KEY_F3,
            "F4": uinput.KEY_F4,
            "F5": uinput.KEY_F5,
            "F6": uinput.KEY_F6,
            "F7": uinput.KEY_F7,
            "F8": uinput.KEY_F8,
            "F9": uinput.KEY_F9,
            "F10": uinput.KEY_F10,
            "F11": uinput.KEY_F11,
            "F12": uinput.KEY_F12,
            "VOLUME_UP": uinput.KEY_VOLUMEUP,
            "VOLUME_DOWN": uinput.KEY_VOLUMEDOWN,
            "MUTE": uinput.KEY_MUTE,
            "MEDIA_PLAY_PAUSE": uinput.KEY_PLAYPAUSE,
            "MEDIA_NEXT": uinput.KEY_NEXTSONG,
            "MEDIA_PREV": uinput.KEY_PREVIOUSSONG,
        }

        self._char_map = self._build_char_map(uinput)
        self._button_map = {
            "left": uinput.BTN_LEFT,
            "right": uinput.BTN_RIGHT,
            "middle": uinput.BTN_MIDDLE,
        }

        events = list(
            {
                *self._key_map.values(),
                *(ev for ev, _ in self._char_map.values()),
                uinput.KEY_LEFTSHIFT,
                uinput.BTN_LEFT,
                uinput.BTN_RIGHT,
                uinput.BTN_MIDDLE,
                uinput.REL_X,
                uinput.REL_Y,
                uinput.REL_WHEEL,
                uinput.REL_HWHEEL,
            }
        )
        self._device = uinput.Device(events, name="RemotePlus Virtual Input")

    @staticmethod
    def _build_char_map(uinput_mod) -> dict[str, tuple[tuple[int, int], bool]]:
        chars: dict[str, tuple[tuple[int, int], bool]] = {}
        for ch in "abcdefghijklmnopqrstuvwxyz":
            code = getattr(uinput_mod, f"KEY_{ch.upper()}")
            chars[ch] = (code, False)
            chars[ch.upper()] = (code, True)
        digits = [
            ("0", ")"), ("1", "!"), ("2", "@"), ("3", "#"), ("4", "$"),
            ("5", "%"), ("6", "^"), ("7", "&"), ("8", "*"), ("9", "("),
        ]
        for d, shifted in digits:
            code = getattr(uinput_mod, f"KEY_{d}")
            chars[d] = (code, False)
            chars[shifted] = (code, True)
        punctuation = {
            " ": (uinput_mod.KEY_SPACE, False),
            "\n": (uinput_mod.KEY_ENTER, False),
            "\t": (uinput_mod.KEY_TAB, False),
            "-": (uinput_mod.KEY_MINUS, False),
            "_": (uinput_mod.KEY_MINUS, True),
            "=": (uinput_mod.KEY_EQUAL, False),
            "+": (uinput_mod.KEY_EQUAL, True),
            "[": (uinput_mod.KEY_LEFTBRACE, False),
            "{": (uinput_mod.KEY_LEFTBRACE, True),
            "]": (uinput_mod.KEY_RIGHTBRACE, False),
            "}": (uinput_mod.KEY_RIGHTBRACE, True),
            ";": (uinput_mod.KEY_SEMICOLON, False),
            ":": (uinput_mod.KEY_SEMICOLON, True),
            "'": (uinput_mod.KEY_APOSTROPHE, False),
            '"': (uinput_mod.KEY_APOSTROPHE, True),
            ",": (uinput_mod.KEY_COMMA, False),
            "<": (uinput_mod.KEY_COMMA, True),
            ".": (uinput_mod.KEY_DOT, False),
            ">": (uinput_mod.KEY_DOT, True),
            "/": (uinput_mod.KEY_SLASH, False),
            "?": (uinput_mod.KEY_SLASH, True),
            "\\": (uinput_mod.KEY_BACKSLASH, False),
            "|": (uinput_mod.KEY_BACKSLASH, True),
            "`": (uinput_mod.KEY_GRAVE, False),
            "~": (uinput_mod.KEY_GRAVE, True),
        }
        chars.update(punctuation)
        return chars

    @property
    def backend_name(self) -> str:
        return "linux-uinput (Wayland)"

    def press_key(self, code: str) -> None:
        ev = self._key_map.get(code.strip().upper())
        if ev is not None:
            self._device.emit_click(ev)
        elif len(code) == 1 and code in self._char_map:
            key_ev, need_shift = self._char_map[code]
            if need_shift:
                self._device.emit_combo([self._uinput.KEY_LEFTSHIFT, key_ev])
            else:
                self._device.emit_click(key_ev)

    def press_hotkey(self, keys: list[str]) -> None:
        combo = []
        for k in keys:
            upper = k.strip().upper()
            if upper in self._key_map:
                combo.append(self._key_map[upper])
            elif len(k) == 1 and k.lower() in self._char_map:
                combo.append(self._char_map[k.lower()][0])
        if combo:
            self._device.emit_combo(combo)

    def type_text(self, value: str) -> None:
        for ch in value:
            mapping = self._char_map.get(ch)
            if not mapping:
                continue
            key_ev, need_shift = mapping
            if need_shift:
                self._device.emit_combo([self._uinput.KEY_LEFTSHIFT, key_ev])
            else:
                self._device.emit_click(key_ev)

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx:
            self._device.emit(self._uinput.REL_X, dx, syn=False)
        if dy:
            self._device.emit(self._uinput.REL_Y, dy, syn=False)
        if dx or dy:
            self._device.syn()

    def click_mouse(self, button: str) -> None:
        btn = self._button_map.get(button.lower(), self._uinput.BTN_LEFT)
        self._device.emit_click(btn)

    def mouse_down(self, button: str) -> None:
        btn = self._button_map.get(button.lower(), self._uinput.BTN_LEFT)
        self._device.emit(btn, 1)

    def mouse_up(self, button: str) -> None:
        btn = self._button_map.get(button.lower(), self._uinput.BTN_LEFT)
        self._device.emit(btn, 0)

    def scroll(self, dx: int, dy: int) -> None:
        if dy:
            self._device.emit(self._uinput.REL_WHEEL, dy, syn=False)
        if dx:
            self._device.emit(self._uinput.REL_HWHEEL, dx, syn=False)
        if dx or dy:
            self._device.syn()

    def close(self) -> None:
        try:
            self._device.destroy()
        except Exception:
            pass


class YdotoolFallbackBackend(InputBackend):
    """Linux Wayland fallback using the `ydotool` CLI."""

    KEYCODE_MAP = {
        "UP": "103",
        "DOWN": "108",
        "LEFT": "105",
        "RIGHT": "106",
        "ENTER": "28",
        "BACK": "1",
        "ESCAPE": "1",
        "HOME": "102",
        "TAB": "15",
        "BACKSPACE": "14",
        "DELETE": "111",
        "SPACE": "57",
        "WIN": "125",
        "CTRL": "29",
        "ALT": "56",
        "SHIFT": "42",
        "CAPS_LOCK": "58",
        "INSERT": "110",
        "PRINT_SCREEN": "99",
        "END": "107",
        "PAGE_UP": "104",
        "PAGE_DOWN": "109",
        "F1": "59",
        "F2": "60",
        "F3": "61",
        "F4": "62",
        "F5": "63",
        "F6": "64",
        "F7": "65",
        "F8": "66",
        "F9": "67",
        "F10": "68",
        "F11": "87",
        "F12": "88",
        "VOLUME_UP": "115",
        "VOLUME_DOWN": "114",
        "MUTE": "113",
        "MEDIA_PLAY_PAUSE": "164",
    }

    BUTTON_CLICK_HEX = {
        "left": "0xC0",
        "right": "0xC1",
        "middle": "0xC2",
    }
    BUTTON_DOWN_HEX = {"left": "0x40", "right": "0x41", "middle": "0x42"}
    BUTTON_UP_HEX = {"left": "0x80", "right": "0x81", "middle": "0x82"}

    def __init__(self, binary: str) -> None:
        self._bin = binary

    @property
    def backend_name(self) -> str:
        return "ydotool (Wayland fallback)"

    def _run(self, *args: str) -> None:
        try:
            subprocess.run(
                [self._bin, *args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=2.0,
            )
        except Exception as exc:
            logger.debug("ydotool invocation failed: %s", exc)

    def press_key(self, code: str) -> None:
        kc = self.KEYCODE_MAP.get(code.strip().upper())
        if kc:
            self._run("key", f"{kc}:1", f"{kc}:0")

    def press_hotkey(self, keys: list[str]) -> None:
        codes = [self.KEYCODE_MAP.get(k.strip().upper()) for k in keys]
        codes = [c for c in codes if c]
        if not codes:
            return
        seq = [f"{c}:1" for c in codes] + [f"{c}:0" for c in reversed(codes)]
        self._run("key", *seq)

    def type_text(self, value: str) -> None:
        if value:
            self._run("type", value)

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx or dy:
            self._run("mousemove", "--", str(dx), str(dy))

    def click_mouse(self, button: str) -> None:
        code = self.BUTTON_CLICK_HEX.get(button.lower(), "0xC0")
        self._run("click", code)

    def mouse_down(self, button: str) -> None:
        code = self.BUTTON_DOWN_HEX.get(button.lower(), "0x40")
        self._run("click", code)

    def mouse_up(self, button: str) -> None:
        code = self.BUTTON_UP_HEX.get(button.lower(), "0x80")
        self._run("click", code)

    def scroll(self, dx: int, dy: int) -> None:
        if dy:
            self._run("mousemove", "-w", "--", str(dx), str(dy))


class InputController:
    """
    Thread-safe facade over OS-specific InputBackend with sub-pixel fractional
    accumulation for smooth touchpad movement and scrolling.
    """

    def __init__(
        self,
        backend: InputBackend,
        on_home: Optional[Callable[[], None]] = None,
    ) -> None:
        self._backend = backend
        self._on_home = on_home
        self._lock = threading.Lock()
        self._rem_x = 0.0
        self._rem_y = 0.0
        self._scroll_rem_x = 0.0
        self._scroll_rem_y = 0.0

    @property
    def backend_name(self) -> str:
        return self._backend.backend_name

    def press_key(self, code: str) -> None:
        normalized = code.strip().upper()
        if normalized == "HOME" and self._on_home is not None:
            self._on_home()
            return
        with self._lock:
            self._backend.press_key(normalized)

    def press_hotkey(self, keys: Iterable[str]) -> None:
        cleaned = [str(k).strip() for k in keys if str(k).strip()]
        if not cleaned:
            return
        with self._lock:
            self._backend.press_hotkey(cleaned)

    def type_text(self, value: str) -> None:
        if not value:
            return
        with self._lock:
            self._backend.type_text(value)

    def move_mouse(self, dx: float, dy: float) -> None:
        with self._lock:
            self._rem_x += float(dx)
            self._rem_y += float(dy)
            step_x = int(self._rem_x)
            step_y = int(self._rem_y)
            self._rem_x -= step_x
            self._rem_y -= step_y
            if step_x or step_y:
                self._backend.move_mouse(step_x, step_y)

    def click_mouse(self, button: str = "left") -> None:
        with self._lock:
            self._backend.click_mouse(button)

    def mouse_down(self, button: str = "left") -> None:
        with self._lock:
            self._backend.mouse_down(button)

    def mouse_up(self, button: str = "left") -> None:
        with self._lock:
            self._backend.mouse_up(button)

    def scroll(self, dy: float, dx: float = 0.0) -> None:
        with self._lock:
            self._scroll_rem_x += float(dx)
            self._scroll_rem_y += float(dy)
            step_x = int(self._scroll_rem_x)
            step_y = int(self._scroll_rem_y)
            self._scroll_rem_x -= step_x
            self._scroll_rem_y -= step_y
            if step_x or step_y:
                self._backend.scroll(step_x, step_y)

    def close(self) -> None:
        self._backend.close()


def detect_session_type() -> str:
    """Return a friendly OS display/input session tag (`win32`, `wayland`, `x11`, etc.)."""
    sys_name = platform.system()
    if sys_name == "Windows":
        return "win32"
    if sys_name == "Linux":
        return os.environ.get("XDG_SESSION_TYPE", "x11").strip().lower() or "x11"
    return sys_name.lower()


def create_input_controller(
    dry_run: bool = False,
    on_home: Optional[Callable[[], None]] = None,
) -> InputController:
    """Select and initialize the appropriate cross-platform input backend."""
    if dry_run:
        return InputController(NullInputBackend(), on_home=on_home)

    sys_name = platform.system()
    if sys_name == "Windows":
        try:
            return InputController(PynputBackend(), on_home=on_home)
        except Exception as exc:
            logger.warning("pynput unavailable on Windows (%s); falling back to dry-run", exc)
            return InputController(NullInputBackend(), on_home=on_home)

    if sys_name == "Linux":
        session = detect_session_type()
        if session == "wayland":
            try:
                return InputController(WaylandUinputBackend(), on_home=on_home)
            except Exception as exc:
                logger.warning("python-uinput unavailable on Wayland (%s); checking ydotool", exc)
                ydotool_bin = shutil.which("ydotool")
                if ydotool_bin:
                    return InputController(YdotoolFallbackBackend(ydotool_bin), on_home=on_home)
                logger.warning("ydotool not found; falling back to pynput / dry-run")
        try:
            return InputController(PynputBackend(), on_home=on_home)
        except Exception as exc:
            logger.warning("pynput unavailable on Linux (%s); falling back to dry-run", exc)
            return InputController(NullInputBackend(), on_home=on_home)

    # macOS or other POSIX fallback
    try:
        return InputController(PynputBackend(), on_home=on_home)
    except Exception:
        return InputController(NullInputBackend(), on_home=on_home)
