"""Theme engine: JSON theme files -> the CSS variable block every page
(and every static export) carries.

A theme: {"name": str, "vars": {var: value}, "dark": {var: value}?,
"fonts": {"display","body","mono"}?}. `vars` is the light look; a theme
with a `dark` block auto-switches with the OS and supports the manual
toggle; without one it is a single-look theme. Values are sanitized on the
way in, so an imported theme file can restyle the app but never inject
markup or script.
"""
import json
import re
import time
from pathlib import Path

from . import db

BUNDLED_DIR = Path(__file__).resolve().parent / "themes"
USER_DIR = Path(__file__).resolve().parent.parent / "themes"

# Every variable a theme may set, grouped for the editor UI.
VAR_GROUPS = [
    ("Core", ["paper", "surface", "ink", "ink-soft", "line", "code-bg",
              "side-bg"]),
    ("Accent", ["accent", "accent-ink", "on-accent"]),
    ("Status", ["stale", "danger"]),
    ("Shadows", ["scrim-1", "scrim-2", "scrim-3", "backdrop"]),
    ("Entity types (graph & pills)", [
        "type-character", "type-location", "type-faction", "type-concept",
        "type-item"]),
    ("Relationships (graph)", [
        "rel-family", "rel-enemy", "rel-romantic", "rel-ally", "rel-other"]),
    ("Event categories (timeline)", [
        "evc-combat", "evc-travel", "evc-politics", "evc-romance",
        "evc-discovery", "evc-plans", "evc-other"]),
]
KNOWN_VARS = [v for _g, vs in VAR_GROUPS for v in vs]
FONT_KEYS = ("display", "body", "mono")

# A CSS value allowlist: colors, gradients-free lengths, font stacks.
# No braces, semicolons, slashes-into-url(), or angle brackets.
_SAFE_VALUE = re.compile(r"^[\w\s#,.%()'\"‐-―-]+$")


def _clean(value: str) -> str | None:
    value = str(value).strip()
    if 0 < len(value) <= 200 and _SAFE_VALUE.match(value) \
            and "url(" not in value.lower():
        return value
    return None


def _load_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("vars"), dict):
        return None
    theme = {"id": path.stem, "name": str(data.get("name") or path.stem)[:60],
             "vars": {}, "dark": {}, "fonts": {}}
    for k, v in data["vars"].items():
        if k in KNOWN_VARS and (cv := _clean(v)):
            theme["vars"][k] = cv
    for k, v in (data.get("dark") or {}).items():
        if k in KNOWN_VARS and (cv := _clean(v)):
            theme["dark"][k] = cv
    for k, v in (data.get("fonts") or {}).items():
        if k in FONT_KEYS and (cv := _clean(v)):
            theme["fonts"][k] = cv
    return theme if theme["vars"] else None


def list_themes() -> list[dict]:
    """Bundled first, then user themes; a user theme with a bundled id
    shadows it. Each entry additionally carries source: bundled|user."""
    out: dict[str, dict] = {}
    for source, folder in (("bundled", BUNDLED_DIR), ("user", USER_DIR)):
        if not folder.is_dir():
            continue
        for p in sorted(folder.glob("*.json")):
            t = _load_file(p)
            if t:
                out[t["id"]] = {**t, "source": source, "path": str(p)}
    return list(out.values())


def get_theme(theme_id: str) -> dict | None:
    for source, folder in (("user", USER_DIR), ("bundled", BUNDLED_DIR)):
        p = folder / f"{theme_id}.json"
        if p.is_file():
            t = _load_file(p)
            if t:
                return {**t, "source": source, "path": str(p)}
    return None


def active_theme(con) -> dict:
    t = get_theme(db.get_setting(con, "theme"))
    if t is None:
        t = get_theme("parchment")
    if t is None:  # bundled files missing: last-resort minimal palette
        t = {"id": "fallback", "name": "Fallback", "source": "bundled",
             "vars": {"paper": "#F7F8F6", "surface": "#FFFFFF",
                      "ink": "#1E2630", "accent": "#3E7C74"},
             "dark": {}, "fonts": {}}
    return t


# A theme built from nothing still has to be legible from its first second:
# css_block emits only the vars a theme names, so a genuinely empty theme
# renders an unstyled page. BLANK is therefore a COMPLETE neutral palette —
# every known var, light and dark — deliberately grey and characterless, so
# the author is starting from a blank canvas rather than from a copy of
# parchment with someone else's taste already in it.
BLANK = {
    "vars": {
        "paper": "#F6F7F8", "surface": "#FFFFFF", "ink": "#1B2026",
        "ink-soft": "#5C6672", "line": "#DCE0E5", "code-bg": "#F1F4F7",
        "side-bg": "#EDF0F3",
        "accent": "#4A6FA5", "accent-ink": "#35527D", "on-accent": "#FFFFFF",
        "stale": "#B07A2B", "danger": "#B3453C",
        "scrim-1": "rgba(0,0,0,0.06)", "scrim-2": "rgba(0,0,0,0.12)",
        "scrim-3": "rgba(0,0,0,0.22)", "backdrop": "rgba(0,0,0,0.45)",
        "type-character": "#4A6FA5", "type-location": "#3F7F6B",
        "type-faction": "#8A5A9E", "type-concept": "#A2762F",
        "type-item": "#A05252",
        "rel-family": "#8A5A9E", "rel-enemy": "#B3453C", "rel-romantic": "#B05A86",
        "rel-ally": "#3F7F6B", "rel-other": "#7D8A91",
        "evc-combat": "#B3453C", "evc-travel": "#A2762F", "evc-politics": "#4A6FA5",
        "evc-romance": "#B05A86", "evc-discovery": "#3F7F6B",
        "evc-plans": "#8A5A9E", "evc-other": "#7D8A91",
    },
    "dark": {
        "paper": "#14181C", "surface": "#1B2026", "ink": "#E4E8EA",
        "ink-soft": "#98A2AD", "line": "#2C3339", "code-bg": "#232B33",
        "side-bg": "#10151A",
        "accent": "#7FA8DC", "accent-ink": "#9DBEE8", "on-accent": "#0E1418",
        "stale": "#D9A84E", "danger": "#E0736A",
        "scrim-1": "rgba(0,0,0,0.30)", "scrim-2": "rgba(0,0,0,0.45)",
        "scrim-3": "rgba(0,0,0,0.60)", "backdrop": "rgba(0,0,0,0.62)",
        "type-character": "#7FA8DC", "type-location": "#6FB79E",
        "type-faction": "#B58ACB", "type-concept": "#D2AC63",
        "type-item": "#D18787",
        "rel-family": "#B58ACB", "rel-enemy": "#E0736A", "rel-romantic": "#DE93B6",
        "rel-ally": "#6FB79E", "rel-other": "#9BA7AE",
        "evc-combat": "#E0736A", "evc-travel": "#D2AC63", "evc-politics": "#7FA8DC",
        "evc-romance": "#DE93B6", "evc-discovery": "#6FB79E",
        "evc-plans": "#B58ACB", "evc-other": "#9BA7AE",
    },
    "fonts": {},
}


def new_theme_id(base: str = "new-theme") -> str:
    """An unused id, so clicking + twice makes two themes instead of
    overwriting the first."""
    taken = {t["id"] for t in list_themes()}
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


DEFAULT_FONTS = {
    "display": "Spectral, Georgia, serif",
    "body": '"Source Sans 3", system-ui, sans-serif',
    "mono": '"IBM Plex Mono", ui-monospace, Consolas, monospace',
}


def _decls(mapping: dict) -> str:
    return " ".join(f"--{k}:{v};" for k, v in mapping.items())


def css_block(theme: dict) -> str:
    """The <style id=theme> content: light vars on :root, dark vars under
    both the OS media query (unless the user forced light) and the forced-
    dark attribute — the pattern that makes auto AND manual modes work."""
    fonts = {**DEFAULT_FONTS, **theme.get("fonts", {})}
    light = {**theme["vars"],
             **{f"font-{k}": v for k, v in fonts.items()}}
    css = f":root {{ {_decls(light)} }}"
    dark = theme.get("dark") or {}
    if dark:
        css += (f'\n@media (prefers-color-scheme: dark) '
                f'{{ :root:not([data-theme="light"]) {{ {_decls(dark)} }} }}'
                f'\n:root[data-theme="dark"] {{ {_decls(dark)} }}')
    return css


_CACHE: dict = {}


def active_css(con) -> tuple[str, dict]:
    """(css block, theme) for the active theme, cached by file mtime."""
    theme = active_theme(con)
    path = theme.get("path")
    mtime = 0.0
    if path:
        try:
            mtime = Path(path).stat().st_mtime
        except OSError:
            mtime = time.time()
    key = (theme["id"], mtime)
    if _CACHE.get("key") != key:
        _CACHE.update(key=key, css=css_block(theme), theme=theme)
    return _CACHE["css"], _CACHE["theme"]


def save_user_theme(theme_id: str, data: dict) -> Path:
    """Write a sanitized user theme; returns its path."""
    from . import ingest
    safe_id = ingest.safe_filename(theme_id, "custom").lower().replace(" ", "-")
    USER_DIR.mkdir(parents=True, exist_ok=True)
    cleaned = {"name": str(data.get("name") or safe_id)[:60], "vars": {},
               "dark": {}, "fonts": {}}
    for k, v in (data.get("vars") or {}).items():
        if k in KNOWN_VARS and (cv := _clean(v)):
            cleaned["vars"][k] = cv
    for k, v in (data.get("dark") or {}).items():
        if k in KNOWN_VARS and (cv := _clean(v)):
            cleaned["dark"][k] = cv
    for k, v in (data.get("fonts") or {}).items():
        if k in FONT_KEYS and (cv := _clean(v)):
            cleaned["fonts"][k] = cv
    if not cleaned["dark"]:
        cleaned.pop("dark")
    if not cleaned["fonts"]:
        cleaned.pop("fonts")
    path = USER_DIR / f"{safe_id}.json"
    path.write_text(json.dumps(cleaned, indent=1), encoding="utf-8")
    _CACHE.clear()
    return path


def _hex_to_hsl(v: str) -> tuple[float, float, float] | None:
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", v.strip())
    if not m:
        return None
    r, g, b = (int(m.group(1)[i:i + 2], 16) / 255 for i in (0, 2, 4))
    hi, lo = max(r, g, b), min(r, g, b)
    lit = (hi + lo) / 2
    if hi == lo:
        return 0.0, 0.0, lit
    d = hi - lo
    s = d / (2 - hi - lo) if lit > 0.5 else d / (hi + lo)
    if hi == r:
        h = ((g - b) / d + (6 if g < b else 0)) / 6
    elif hi == g:
        h = ((b - r) / d + 2) / 6
    else:
        h = ((r - g) / d + 4) / 6
    return h, s, lit


def _hsl_to_hex(h: float, s: float, lit: float) -> str:
    def f(n):
        k = (n + h * 12) % 12
        a = s * min(lit, 1 - lit)
        c = lit - a * max(-1, min(k - 3, 9 - k, 1))
        return round(c * 255)
    return f"#{f(0):02X}{f(8):02X}{f(4):02X}"


def derive_dark(light_vars: dict) -> dict:
    """A mechanical dark-variant starting point: flip lightness around the
    midpoint (backgrounds go dark, text goes light), keep hue and most
    saturation, brighten accents slightly. Meant to be hand-tuned after."""
    out = {}
    for k, v in light_vars.items():
        if k in ("scrim-1", "scrim-2", "scrim-3", "backdrop"):
            out[k] = {"scrim-1": "#00000055", "scrim-2": "#00000077",
                      "scrim-3": "#000000AA", "backdrop": "#000000AA"}[k]
            continue
        hsl = _hex_to_hsl(v)
        if hsl is None:
            continue
        h, s, lit = hsl
        new_l = 1 - lit
        # Compress extremes so dark backgrounds aren't pure black and light
        # text isn't pure white.
        new_l = 0.08 + new_l * 0.84
        if k in ("accent", "accent-ink") or k.startswith(("type-", "rel-", "evc-")):
            new_l = max(new_l, 0.62)
            s = min(1.0, s * 0.9)
        out[k] = _hsl_to_hex(h, s, new_l)
    return out


def delete_user_theme(theme_id: str) -> bool:
    p = USER_DIR / f"{theme_id}.json"
    if p.is_file():
        p.unlink()
        _CACHE.clear()
        return True
    return False
