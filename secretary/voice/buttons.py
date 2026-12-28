"""The key or button the owner holds to talk: any key, mouse button or short combination, kept as plain words."""
from __future__ import annotations

import re

# Windows key numbers -> (the word that is saved, what the owner reads)
_KEYS: dict[int, tuple[str, str]] = {
    0x04: ("middle mouse", "Middle mouse button"), 0x05: ("mouse 4", "Mouse side button (back)"),
    0x06: ("mouse 5", "Mouse side button (forward)"), 0x08: ("backspace", "Backspace"), 0x09: ("tab", "Tab"),
    0x0D: ("enter", "Enter"), 0x10: ("shift", "Shift"), 0x11: ("ctrl", "Ctrl"), 0x12: ("alt", "Alt"),
    0x13: ("pause", "Pause"), 0x14: ("caps lock", "Caps Lock"), 0x1B: ("esc", "Esc"), 0x20: ("space", "Space"),
    0x21: ("page up", "Page Up"), 0x22: ("page down", "Page Down"), 0x23: ("end", "End"), 0x24: ("home", "Home"),
    0x25: ("left", "Left arrow"), 0x26: ("up", "Up arrow"), 0x27: ("right", "Right arrow"), 0x28: ("down", "Down arrow"),
    0x2C: ("print screen", "Print Screen"), 0x2D: ("insert", "Insert"), 0x2E: ("delete", "Delete"),
    0x5B: ("left win", "Left Windows key"), 0x5C: ("right win", "Right Windows key"), 0x5D: ("menu", "Menu key"),
    0x6A: ("numpad *", "Numpad *"), 0x6B: ("numpad plus", "Numpad +"), 0x6D: ("numpad -", "Numpad -"),
    0x6E: ("numpad .", "Numpad ."), 0x6F: ("numpad /", "Numpad /"), 0x90: ("num lock", "Num Lock"),
    0x91: ("scroll lock", "Scroll Lock"), 0xA0: ("left shift", "Left Shift"), 0xA1: ("right shift", "Right Shift"),
    0xA2: ("left ctrl", "Left Ctrl"), 0xA3: ("right ctrl", "Right Ctrl"), 0xA4: ("left alt", "Left Alt"),
    0xA5: ("right alt", "Right Alt"), 0xAD: ("volume mute", "Volume mute"), 0xAE: ("volume down", "Volume down"),
    0xAF: ("volume up", "Volume up"), 0xB0: ("next track", "Next track"), 0xB1: ("previous track", "Previous track"),
    0xB2: ("stop track", "Stop track"), 0xB3: ("play pause", "Play/Pause"), 0xBA: (";", ";"), 0xBB: ("=", "="),
    0xBC: (",", ","), 0xBD: ("-", "-"), 0xBE: (".", "."), 0xBF: ("/", "/"), 0xC0: ("`", "`"), 0xDB: ("[", "["),
    0xDC: ("\\", "\\"), 0xDD: ("]", "]"), 0xDE: ("'", "'"),
}
_KEYS |= {n: (chr(n).lower(), chr(n)) for n in (*range(0x30, 0x3A), *range(0x41, 0x5B))}
_KEYS |= {0x60 + n: (f"numpad {n}", f"Numpad {n}") for n in range(10)}
_KEYS |= {0x6F + n: (f"f{n}", f"F{n}") for n in range(1, 25)}
_NUMBER = {word: n for n, (word, _) in _KEYS.items()}
_ALSO = {"control": "ctrl", "rctrl": "right ctrl", "lctrl": "left ctrl", "ralt": "right alt", "lalt": "left alt",
         "altgr": "right alt", "capslock": "caps lock", "escape": "esc", "return": "enter", "spacebar": "space",
         "windows": "left win", "win": "left win", "mouse back": "mouse 4", "mouse forward": "mouse 5",
         "mouse side button": "mouse 4", "side mouse button": "mouse 4", "middle mouse button": "middle mouse",
         "pageup": "page up", "pagedown": "page down", "printscreen": "print screen", "scrolllock": "scroll lock",
         "mute": "volume mute", "del": "delete", "ins": "insert"}
_FAMILY = ((0x10, 0xA0, 0xA1), (0x11, 0xA2, 0xA3), (0x12, 0xA4, 0xA5))  # either side, left, right
_HOLDERS = frozenset(k for f in _FAMILY for k in f) | {0x5B, 0x5C}
_TYPES = {0x20, 0x09, *range(0x21, 0x29), *range(0x30, 0x3A), *range(0x41, 0x5B), *range(0x60, 0x70), *range(0xBA, 0xC1),
          *range(0xDB, 0xE0), 0xE2}
_HARMFUL = {0x08: "it deletes text", 0x2E: "it deletes things", 0x0D: "it sends messages and presses buttons",
            0x1B: "it closes things", 0x5B: "it opens the Start menu", 0x5C: "it opens the Start menu", 0x5F: "it puts the PC to sleep"}
MOST = 3
DEFAULT = "right ctrl"


class ButtonError(ValueError):
    """This cannot be the talk key; the text says why."""


def _order(keys: set[int]) -> tuple[int, ...]:
    return tuple(sorted(keys, key=lambda k: (k not in _HOLDERS, k)))


def word_of(keys: set[int] | tuple[int, ...]) -> str:
    return " + ".join(_KEYS[k][0] if k in _KEYS else f"key {k}" for k in _order(set(keys)))


def parse(text: str) -> tuple[int, ...]:
    """The key numbers for words such as "right ctrl", "F13" or "ctrl + alt + m"; refuses keys that would do harm."""
    said = " ".join((text or "").casefold().split())
    keys: set[int] = set()
    parts = [said] if said in _NUMBER else re.split(r"\s*\+\s*", said)
    if len(parts) == 1 and said not in _ALSO:  # "ctrl d", "ctrl-alt-m"
        m = re.fullmatch(r"((?:(?:(?:left|right) )?(?:ctrl|control|alt|shift|win|windows)[ -]+)+)(.+)", said)
        if m:
            parts = [*re.findall(r"(?:(?:left|right) )?[a-z]+", m.group(1)), m.group(2)]
    for part in parts:
        part = re.sub(r"^the | (?:key|button)$", "", part.strip()) if part not in _ALSO else part
        part = _ALSO.get(part, part)
        m = re.fullmatch(r"key (\d{1,3})", part)
        n = int(m.group(1)) if m else _NUMBER.get(part)
        if n is None or not 3 < n < 0xFF:
            raise ButtonError("I do not know that key. Say its name, such as F9, right alt or ctrl + alt + m, or press it "
                              "yourself in Settings, Talk to the AI.")
        keys.add(n)
    if len(keys) > MOST:
        raise ButtonError("Use at most three keys together.")
    for k in keys & set(_HARMFUL):
        # Windows or Ctrl together with another key is a shortcut; on its own the key does its harm each time
        if len(keys) == 1 or k not in _HOLDERS:
            raise ButtonError(f"{name_of(word_of({k}))} cannot be the talk key, because {_HARMFUL[k]}. Choose another one.")
    if 0x73 in keys and keys & {0x12, 0xA4, 0xA5}:
        raise ButtonError("Alt + F4 closes windows. Choose another one.")
    return _order(keys)


def name_of(word: str) -> str:
    """What the owner reads for a saved key."""
    parts = [word] if word in _NUMBER else word.split(" + ")
    return " + ".join(_KEYS[_NUMBER[p]][1] if p in _NUMBER else p[:1].upper() + p[1:] for p in parts)


def mine(keys: tuple[int, ...]) -> set[int]:
    """Everything Windows reports as down while only these keys are held."""
    out = set(keys)
    for either, left, right in _FAMILY:
        if either in out:
            out |= {left, right}
        elif out & {left, right}:
            out.add(either)
    if 0xA5 in out:  # AltGr on some keyboards also reports Left Ctrl
        out |= {0x11, 0xA2}
    return out


def tidy(seen: set[int]) -> set[int]:
    """The real keys behind what Windows reported: Right Ctrl is seen as Right Ctrl and as Ctrl."""
    out = set(seen)
    if 0xA5 in out:
        out -= {0x11, 0xA2}
    for either, left, right in _FAMILY:
        if out & {left, right}:
            out.discard(either)
            if out - _HOLDERS:  # Ctrl + D: the Ctrl on either side will do
                out = (out - {left, right}) | {either}
    return out


def can_claim(keys: tuple[int, ...]) -> bool:
    """Windows can give this key to us alone, so that the program in front does not act on it too. Not for holding keys
    alone, mouse buttons, lock keys, or a key the owner types with."""
    main = set(keys) - _HOLDERS
    return len(main) == 1 and not main & {0x04, 0x05, 0x06, 0x14, 0x90, 0x91} and not (
        main & _TYPES and not set(keys) - main - {0x10, 0xA0, 0xA1})


def caution(word: str, *, taken: bool = False) -> str:
    """A plain warning for a key that also does something else while it is held, or ""."""
    keys = set(parse(word))
    main = keys - _HOLDERS
    if main & _TYPES and not keys - main - {0x10, 0xA0, 0xA1}:
        return (f"{name_of(word)} is used for typing, so holding it also types or moves in the window you are using. "
                "A key you do not type with is better.")
    if can_claim(tuple(keys)):
        if taken:
            return (f"Another program already uses {name_of(word)}, so it will act on the key too. "
                    "Turn it off there, or choose another key.")
        return f"While this is on, {name_of(word)} only talks to the AI. It does nothing else in other programs."
    if main:
        return f"{name_of(word)} keeps its usual job too, if it has one in the window you are using."
    return ""
