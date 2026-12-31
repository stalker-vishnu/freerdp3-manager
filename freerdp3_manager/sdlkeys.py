"""Hotkeys of sdl-freerdp3: ~/.config/freerdp/sdl-freerdp.json (per user, read by every SDL client).

Format (client/SDL/common/sdl_prefs.cpp, 3.34):
    SDL_KeyModMask  array of SDL_Keymod names; ALL of them must be held ((mods & mask) == mask)
    SDL_Fullscreen / SDL_Minimize / SDL_Resizeable / SDL_Grab / SDL_Disconnect / SDL_Info
                    SDL scancode names, e.g. "SDL_SCANCODE_RETURN"
Keys of the file we do not know are kept when saving.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_MASK = ["KMOD_RSHIFT"]

# label -> SDL_KeyModMask. Generic KMOD_CTRL/ALT/SHIFT mean "left AND right" for this mask test,
# so only the one-sided names are offered.
MODIFIERS: dict[str, list[str]] = {
    "Right Shift (FreeRDP default)": ["KMOD_RSHIFT"],
    "Right Ctrl": ["KMOD_RCTRL"],
    "Left Ctrl + left Alt": ["KMOD_LCTRL", "KMOD_LALT"],
    "Left Ctrl + left Shift": ["KMOD_LCTRL", "KMOD_LSHIFT"],
    "Right Alt (AltGr)": ["KMOD_RALT"],
    "Disable hotkeys": ["KMOD_NONE"],
}

MOD_SHORT = {
    "KMOD_RSHIFT": "right Shift", "KMOD_LSHIFT": "left Shift",
    "KMOD_RCTRL": "right Ctrl", "KMOD_LCTRL": "Ctrl",
    "KMOD_RALT": "AltGr", "KMOD_LALT": "Alt",
    "KMOD_LGUI": "Super", "KMOD_RGUI": "right Super",
}

# json key -> (action, default scancode); order = order shown to the user
ACTIONS: dict[str, tuple[str, str]] = {
    "SDL_Fullscreen": ("Fullscreen", "SDL_SCANCODE_RETURN"),
    "SDL_Minimize": ("Minimize window", "SDL_SCANCODE_M"),
    "SDL_Grab": ("Grab keyboard and mouse", "SDL_SCANCODE_G"),
    "SDL_Disconnect": ("Disconnect", "SDL_SCANCODE_D"),
    "SDL_Info": ("Built-in FreeRDP overlay", "SDL_SCANCODE_I"),
    "SDL_Resizeable": ("Allow window resizing", "SDL_SCANCODE_R"),
}


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "freerdp" / "sdl-freerdp.json"


def load() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def current_mask(data: dict | None = None) -> list[str]:
    data = load() if data is None else data
    mask = data.get("SDL_KeyModMask", DEFAULT_MASK)
    if isinstance(mask, str):
        mask = [mask]
    return [str(m) for m in mask] or DEFAULT_MASK


def enabled(mask: list[str]) -> bool:
    return "KMOD_NONE" not in mask


def modifier_label(mask: list[str]) -> str | None:
    """Label from MODIFIERS for this mask, or None for a hand-written one."""
    for label, m in MODIFIERS.items():
        if sorted(m) == sorted(mask):
            return label
    return None


def key_name(scancode: str) -> str:
    name = scancode.removeprefix("SDL_SCANCODE_")
    return {"RETURN": "Enter", "SPACE": "Space", "ESCAPE": "Esc"}.get(name, name.capitalize() if len(name) > 1 else name)


def combo(mask: list[str], scancode: str) -> str:
    mods = "+".join(MOD_SHORT.get(m, m.removeprefix("KMOD_")) for m in mask)
    return f"{mods}+{key_name(scancode)}"


def shortcuts(data: dict | None = None) -> dict[str, str]:
    """json action key -> human-readable shortcut ("" when hotkeys are off)."""
    data = load() if data is None else data
    mask = current_mask(data)
    if not enabled(mask):
        return {k: "" for k in ACTIONS}
    return {k: combo(mask, str(data.get(k, default))) for k, (_a, default) in ACTIONS.items()}


def save_mask(mask: list[str]) -> Path:
    """Write SDL_KeyModMask, keep everything else in the file. Atomic replace."""
    path = config_path()
    data = load()
    if mask == DEFAULT_MASK:
        data.pop("SDL_KeyModMask", None)
    else:
        data["SDL_KeyModMask"] = mask
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
