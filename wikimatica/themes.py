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
# The app's own theme: what it falls back to, and what an explicit
# light/dark choice moves to when the current theme cannot honour it.
DEFAULT_THEME_ID = "parchment"
USER_DIR = Path(__file__).resolve().parent.parent / "themes"

# Every variable a theme may set, grouped for the editor UI.
VAR_GROUPS = [
    ("Core", ["paper", "surface", "ink", "ink-soft", "line", "code-bg",
              "side-bg"]),
    ("Accent", ["accent", "accent-ink", "on-accent"]),
    # `stale` is content staleness; the rest are the notification
    # severities from notify.py. Kept apart on purpose: recolouring
    # "this entity has gone stale" should not recolour every warning.
    ("Status", ["stale", "danger", "ok", "info", "warn", "blocked"]),
    ("Shadows", ["scrim-1", "scrim-2", "scrim-3", "backdrop"]),
    ("Entity types (graph & pills)", [
        "type-character", "type-species", "type-location", "type-faction",
        "type-concept", "type-item"]),
    ("Relationships (graph)", [
        "rel-family", "rel-enemy", "rel-romantic", "rel-ally", "rel-other"]),
    ("Event categories (timeline)", [
        "evc-combat", "evc-travel", "evc-politics", "evc-romance",
        "evc-discovery", "evc-plans", "evc-other"]),
]
KNOWN_VARS = [v for _g, vs in VAR_GROUPS for v in vs]
FONT_KEYS = ("display", "body", "mono")

# What a theme IS, declared rather than guessed (his call, 2026-08-29).
#
#   "light"  one look, and it is a light one. Never switches.
#   "dark"   one look, and it is a dark one. Never switches.
#   "both"   a light palette and a dark one; the viewer may follow the system.
#
# It used to be DERIVED — a theme had light/dark switching if and only if it
# happened to carry a `dark` block. That gets two cases wrong. A theme built
# dark with no second palette (midnight) was called light and offered a
# light/dark toggle it could not honour; and a theme with a dark block could
# never say "actually, only use the light one". Deriving a property from the
# presence of data is a guess, and this is a decision the person who made the
# theme is entitled to make.
THEME_MODES = ("light", "dark", "both")


def clean_mode(value, theme: dict | None = None) -> str:
    """The declared mode, or the best reading of a theme that predates the
    field. A theme carrying a dark palette meant "both" before this existed,
    and that is the only inference that cannot be wrong for old files."""
    if value in THEME_MODES:
        return value
    return "both" if (theme or {}).get("dark") else "light"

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
             "vars": {}, "dark": {}, "fonts": {},
             "mode": clean_mode(data.get("mode"), data)}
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
        t = get_theme(DEFAULT_THEME_ID)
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
        "ok": "#3F7F6B", "info": "#4A6FA5", "warn": "#B07A2B",
        "blocked": "#C2622F",
        "scrim-1": "rgba(0,0,0,0.06)", "scrim-2": "rgba(0,0,0,0.12)",
        "scrim-3": "rgba(0,0,0,0.22)", "backdrop": "rgba(0,0,0,0.45)",
        "type-character": "#4A6FA5", "type-species": "#6E8B3D",
        "type-location": "#3F7F6B",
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
        "ok": "#6FB79E", "info": "#7FA8DC", "warn": "#D9A84E",
        "blocked": "#E39A63",
        "scrim-1": "rgba(0,0,0,0.30)", "scrim-2": "rgba(0,0,0,0.45)",
        "scrim-3": "rgba(0,0,0,0.60)", "backdrop": "rgba(0,0,0,0.62)",
        "type-character": "#7FA8DC", "type-species": "#A9C46C",
        "type-location": "#6FB79E",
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


# Families the browser already has, or that are generic. Asking Google for
# these gets a 404 for the whole stylesheet, which is why a bad name used to
# take the good fonts down with it.
_LOCAL_FAMILIES = {
    "serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui",
    "ui-monospace", "ui-serif", "ui-sans-serif", "-apple-system",
    "blinkmacsystemfont", "segoe ui", "helvetica", "helvetica neue", "arial",
    "georgia", "times", "times new roman", "courier", "courier new",
    "consolas", "menlo", "monaco", "cambria", "verdana", "tahoma", "inherit",
}


def google_families(theme: dict) -> list[str]:
    """The FIRST family of each font stack, when it is one Google might have.

    base.html used to hardcode a link for exactly three families, so a theme
    naming any other Google font referenced it in CSS and never loaded it —
    the browser fell through to the next entry in the stack and the choice
    silently did nothing. "Not every Google font works automagically" was
    precisely right: only the three that were hardcoded did.

    Only the first family is requested, because the rest of a stack IS the
    fallback and asking for a fallback defeats the point."""
    out = []
    fonts = {**DEFAULT_FONTS, **(theme.get("fonts") or {})}
    for key in FONT_KEYS:
        stack = str(fonts.get(key) or "")
        first = stack.split(",")[0].strip().strip("'\"")
        if not first or first.lower() in _LOCAL_FAMILIES:
            continue
        # A family name Google could have: letters, digits, spaces, hyphens.
        if re.fullmatch(r"[A-Za-z0-9 \-]{2,40}", first) and first not in out:
            out.append(first)
    return out


def _decls(mapping: dict) -> str:
    return " ".join(f"--{k}:{v};" for k, v in mapping.items())


# --- what happens when a theme has never heard of a variable ------------
#
# THE STANDING RULE (Nate, 2026-08-28), so adding a colour later costs nothing:
# **a known variable a theme does not define falls back to the generic button
# colour, `var(--accent)`.** Add the var to VAR_GROUPS and BLANK, use it, and
# every existing theme — bundled, user-made, or one exported months ago —
# renders something sensible in that theme's own accent instead of nothing.
# There is no migration step and no theme file to go and edit.
#
# `var(--accent)` rather than a copied literal, because CSS custom properties
# resolve where they are USED, not where they are declared. A missing var
# therefore tracks the accent of whichever mode is active, and a theme with a
# dark block gets the right dark colour for free.
#
# THE ONE GUARD: the structural variables below ARE the page — its background,
# its text, its rules and its scrims. Falling those back to the accent would
# paint text on top of its own colour, which is worse than the unstyled page
# this replaced. They fall back to BLANK's considered neutral instead, per
# mode. Every bundled theme defines all of them, so this only fires for a
# hand-written theme file.
STRUCTURAL = {"paper", "surface", "ink", "ink-soft", "line", "code-bg",
              "side-bg", "on-accent", "accent", "accent-ink",
              "scrim-1", "scrim-2", "scrim-3", "backdrop"}


def _fallbacks(named: dict, mode: str) -> dict:
    """Declarations for every known var `named` does not carry."""
    out = {}
    for v in KNOWN_VARS:
        if v in named:
            continue
        if v in STRUCTURAL:
            out[v] = (BLANK[mode].get(v) or BLANK["vars"].get(v) or "#7D8A91")
        else:
            out[v] = "var(--accent)"
    return out


def _font(stack: str) -> str:
    """A font setting as CSS. A bare name is quoted: `Source Sans 3` is not
    valid without quotes, so the whole declaration was dropped and every page
    in that theme was set in Times New Roman. A stack somebody wrote out is
    theirs."""
    stack = str(stack or "").strip()
    if not stack or re.search(r"[,\"']", stack) or re.fullmatch(
            r"(?i)(?:ui-)?(?:sans-serif|serif|monospace|rounded)|system-ui|"
            r"cursive|fantasy|inherit|initial", stack):
        return stack
    return f'"{stack}"'


def css_block(theme: dict) -> str:
    """The <style id=theme> content: light vars on :root, dark vars under
    both the OS media query (unless the user forced light) and the forced-
    dark attribute — the pattern that makes auto AND manual modes work.

    Fallbacks are emitted BEFORE the theme's own values inside the same block,
    so a later declaration for the same property wins and a theme always
    overrides its own defaults."""
    fonts = {**DEFAULT_FONTS, **theme.get("fonts", {})}
    named = theme["vars"]
    light = {**_fallbacks(named, "vars"), **named,
             **{f"font-{k}": _font(v) for k, v in fonts.items()}}
    mode = clean_mode(theme.get("mode"), theme)
    # DECLARING A THEME DARK MAKES IT DARK. Saying "dark only" and then
    # rendering the light palette was the worst of both: the theme announced
    # itself as dark, showed light colours, and the dark palette the author
    # had actually written became unreachable — there was no mode in which
    # anything used it. A single-look dark theme IS its dark palette, laid
    # over the light one so anything the dark block does not name still has a
    # value.
    if mode == "dark":
        light = {**light, **{k: v for k, v in (theme.get("dark") or {}).items() if v}}
    css = f":root {{ {_decls(light)} }}"
    # A theme that declares ONE look emits one palette, whatever else is in
    # the file. A dark block left over from an earlier edit must not quietly
    # reintroduce switching to a theme whose author has said it is permanent.
    dark = (theme.get("dark") or {}) if mode == "both" else {}
    if dark:
        # Only STRUCTURAL fallbacks need repeating here: an accent-derived one
        # re-resolves against the dark accent by itself. A var missing from
        # dark but present in light deliberately keeps its light value, which
        # is how partial dark palettes have always worked.
        missing = {k: v for k, v in _fallbacks(dark, "dark").items()
                   if k in STRUCTURAL and k not in named}
        decls = _decls({**missing, **dark})
        css += (f'\n@media (prefers-color-scheme: dark) '
                f'{{ :root:not([data-theme="light"]) {{ {decls} }} }}'
                f'\n:root[data-theme="dark"] {{ {decls} }}')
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
    cleaned = {"name": str(data.get("name") or safe_id)[:60],
               "mode": clean_mode(data.get("mode"), data),
               "vars": {}, "dark": {}, "fonts": {}}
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
