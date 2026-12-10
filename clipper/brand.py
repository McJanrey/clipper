"""Brand kit + app defaults, persisted as one settings JSON.

Logo files are COPIED into the settings dir at save time, so a render (or a project
delete) never reads or touches the user's original file again."""
import json
import os
import re
import shutil

from .captions import TEMPLATE_NAMES
from .layout import ASPECTS, POSITIONS, REFRAMES

LOGO_POS = ("top-left", "top-right", "bottom-left", "bottom-right")
LOGO_EXT = (".png", ".jpg", ".jpeg", ".webp")
MAX_LOGO = 5 * 1024 * 1024
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

DEFAULTS = {
    "brand": {"font": "", "primary": "", "secondary": "", "logo": "",
              "logo_pos": "top-right", "logo_opacity": 0.8, "logo_scale": 0.14},
    "defaults": {"aspects": ["9:16"], "reframe": "auto", "caption_style": "karaoke",
                 "position": "bottom", "silence_ms": 0, "remove_fillers": False, "voice": True},
}


def path(d):
    return os.path.join(d, "settings.json")


def validate(data, d=None):
    """Return (clean_settings, errors). Unknown keys dropped, every value clamped."""
    errs = []
    data = data if isinstance(data, dict) else {}
    b_in, d_in = data.get("brand") or {}, data.get("defaults") or {}
    b = dict(DEFAULTS["brand"])
    if "font" in b_in:
        f = str(b_in["font"] or "").strip()
        if len(f) > 60 or re.search(r"[,\{}\n]", f):
            errs.append("font: invalid name")
        else:
            b["font"] = f
    for k in ("primary", "secondary"):
        if k in b_in and b_in[k]:
            if HEX.match(str(b_in[k])):
                b[k] = str(b_in[k]).upper()
            else:
                errs.append(f"{k}: must be #RRGGBB")
    if b_in.get("logo_pos", "top-right") in LOGO_POS:
        b["logo_pos"] = b_in.get("logo_pos", b["logo_pos"])
    else:
        errs.append("logo_pos invalid")
    for k, lo, hi in (("logo_opacity", 0.05, 1.0), ("logo_scale", 0.05, 0.4)):
        if k in b_in:
            try:
                b[k] = max(lo, min(hi, float(b_in[k])))
            except (TypeError, ValueError):
                errs.append(f"{k}: must be a number")
    b["logo"] = str(b_in.get("logo") or "")
    if b["logo"] and (os.path.basename(b["logo"]) != b["logo"]):
        # a path was supplied: copy it into the settings dir (once, validated)
        src = b["logo"]
        ext = os.path.splitext(src)[1].lower()
        if ext not in LOGO_EXT or not os.path.isfile(src) or os.path.getsize(src) > MAX_LOGO:
            errs.append("logo: must be an existing png/jpg/webp under 5 MB")
            b["logo"] = ""
        elif d and not errs:
            os.makedirs(d, exist_ok=True)
            name = "brand_logo" + ext
            shutil.copyfile(src, os.path.join(d, name))
            b["logo"] = name
    dflt = dict(DEFAULTS["defaults"])
    if "aspects" in d_in:
        asp = [a for a in d_in["aspects"] if a in ASPECTS] if isinstance(d_in["aspects"], list) else []
        if asp:
            dflt["aspects"] = list(dict.fromkeys(asp))
        else:
            errs.append("aspects: choose from " + ", ".join(ASPECTS))
    if d_in.get("reframe", "auto") in REFRAMES:
        dflt["reframe"] = d_in.get("reframe", "auto")
    else:
        errs.append("reframe invalid")
    if d_in.get("caption_style", "karaoke") in TEMPLATE_NAMES:
        dflt["caption_style"] = d_in.get("caption_style", "karaoke")
    else:
        errs.append("caption_style invalid")
    if d_in.get("position", "bottom") in POSITIONS:
        dflt["position"] = d_in.get("position", "bottom")
    else:
        errs.append("position invalid")
    try:
        dflt["silence_ms"] = max(0, min(5000, int(d_in.get("silence_ms", 0))))
    except (TypeError, ValueError):
        errs.append("silence_ms must be a number")
    dflt["remove_fillers"] = bool(d_in.get("remove_fillers", False))
    dflt["voice"] = bool(d_in.get("voice", True))
    return {"brand": b, "defaults": dflt}, errs


def load(d):
    try:
        with open(path(d), encoding="utf-8") as f:
            clean, _ = validate(json.load(f))
            return clean
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULTS))


def save(d, data):
    """Merge `data` over the stored settings, validate, write. Returns (settings, errors)."""
    cur = load(d)
    data = data if isinstance(data, dict) else {}
    merged = {"brand": {**cur["brand"], **(data.get("brand") or {})},
              "defaults": {**cur["defaults"], **(data.get("defaults") or {})}}
    clean, errs = validate(merged, d)
    if errs:
        return None, errs
    os.makedirs(d, exist_ok=True)
    with open(path(d), "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
    return clean, []


def logo_file(d, brand):
    """Absolute path of the stored logo, or None."""
    n = (brand or {}).get("logo") or ""
    if not n or os.path.basename(n) != n:
        return None
    p = os.path.join(d, n)
    return p if os.path.isfile(p) else None
