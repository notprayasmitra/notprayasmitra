#!/usr/bin/env python3
"""Render the profile README cards as self-contained animated SVGs.

    python scripts/build_cards.py            # animated cards -> cards/
    STATIC=1 python scripts/build_cards.py   # final frame, no animation -> preview/ (+ preview/index.html)

Cards are shown through <img> tags on GitHub, which means: no scripts, no external
requests, no HTML. Everything here is therefore inline: a <style> block with CSS
keyframes, SMIL <animate> elements, and fonts subset with pyftsubset and embedded
as base64 WOFF2 data URIs.

Reduced motion: every CSS animation is cancelled under prefers-reduced-motion, and
the purely decorative SMIL elements carry class "smil" and are hidden there (CSS
cannot pause SMIL, so nothing essential is ever animated with SMIL).

Data comes from data/profile.json, refreshed daily by .github/workflows/profile-cards.yml.
Requires: fonttools, brotli (woff2), pillow (optional, portrait). See requirements.txt.
"""
import base64
import hashlib
import json
import re
import math
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = os.environ.get("STATIC") == "1"
OUT = ROOT / ("preview" if STATIC else "cards")

# ───────────────────────────── config ─────────────────────────────
LOGIN = "notprayasmitra"
SITE = "https://prayasmitra.dev"
NAME = "Prayas Mitra"
KICKER = "SOFTWARE DEVELOPER"
TAGLINE = "I'm not lazy, I'm just in energy-saving mode."
PORTRAIT = ROOT / "images" / "avatar.jpg"  # optional: delete the file to drop the portrait

# (file stem, link, icon, small label, title). Rendered at 270x112, shown at width 32.5%.
TILES = [
    ("tile-website", SITE, "globe", "WEBSITE", "prayasmitra.dev"),
    ("tile-resume", f"{SITE}/june-2026-resume.pdf", "file", "DOWNLOAD · PDF", "Resume"),
    ("tile-contact", "mailto:notprayasmitra@proton.me", "mail", "CONTACT", "Say hello"),
]
# (role, organisation, dates, duration · place) — copied from prayasmitra.dev, newest first.
EXPERIENCE = [
    ("Full Stack Developer Intern", "Skylabs Co.", "Oct 2026 – Dec 2026", "3 mos · Chennai, Tamil Nadu"),
    ("Software Development Intern", "Intl. Assn. for Data Quality, Governance & Analytics (IADQGA)", "Jul 2026 – Dec 2026", "6 mos · Remote"),
    ("Software Engineer Intern", "Indian Oil Corporation Ltd. (IOCL)", "May 2026 – Jun 2026", "2 mos · Vadodara, Gujarat"),
]
# (name, issuer · kind, issued)
CERTIFICATIONS = [
    ("Microsoft Elevate Educator – Explorer", "Microsoft Elevate · Credential", "Issued Sep 2026"),
    ("Machine Learning Specialization", "Coursera · Course", "Issued Jun 2026"),
    ("Microsoft Applied Skills: Generate reports with AI research agents", "Microsoft Learn · Certification", "Issued Dec 2025"),
]
# Shown when GitHub has no description for the repo (copy from the portfolio site).
DESC_FALLBACK = {
    "api-resilience": "A FastAPI proxy that sits in front of external APIs and adds retries, exponential "
                      "backoff, timeouts and Retry-After handling, with a live dashboard showing every attempt.",
    "winterhacks26-snow-triage": "An optimiser and map dashboard for disaster-recovery planners that orders "
                                 "snow-road clearance to reconnect the most people to hospitals and supplies "
                                 "per crew-hour. Not a navigation app.",
}

# Palette: the default dark theme of prayasmitra.dev (CSS custom properties, verbatim).
BG, CHIP = "#0a0a0a", "#111111"   # --card, --chip
FG, MUTED, SUBTLE = "#ededed", "#8f8f8f", "#5c5c5c"
ACCENT = "#ffffff"
BORDER = "#ffffff"; BORDER_OP = 0.09            # --border: #ffffff17
HEAT = ["#161616", "#3a3a3a", "#6e6e6e", "#b0b0b0", "#ffffff"]  # greyscale ramp ending in the accent

W = 830
# Page-level timeline: when each card starts playing (seconds). Top to bottom.
T0 = {"hero": 0.0, "activity": 0.9, "repo": 2.0, "graph": 2.0, "tiles": 3.4, "experience": 4.1, "certs": 4.8}

FONT_FILES = {
    "sans": ROOT / "fonts" / "DMSans-latin-var.woff2",   # site body + headings (DM Sans)
    "mono": ROOT / "fonts" / "GeistMono-latin-var.woff2",  # site labels/numbers (Geist Mono)
}
FONT_FAMILY = {"sans": "DM Sans", "mono": "Geist Mono"}
FONT_FALLBACK = {"sans": "system-ui,-apple-system,Segoe UI,sans-serif", "mono": "ui-monospace,SFMono-Regular,Menlo,monospace"}

# ───────────────────────────── fonts ─────────────────────────────
_metrics = {}


def text_width(s, font="sans", size=14, weight=400):
    """Advance width from the real font file (used for wrapping/layout)."""
    from fontTools.ttLib import TTFont
    if font not in _metrics:
        f = TTFont(FONT_FILES[font])
        _metrics[font] = (f.getBestCmap(), f["hmtx"], f["head"].unitsPerEm)
    cmap, hmtx, upem = _metrics[font]
    w = sum(hmtx[cmap[ord(c)]][0] if ord(c) in cmap else upem * 0.5 for c in s)
    return w * size / upem * (1 + max(0, weight - 400) * 0.00012)


def wrap(s, max_w, font, size, weight=400, max_lines=2):
    lines, cur = [], ""
    words = s.split()
    for i, w in enumerate(words):
        trial = (cur + " " + w).strip()
        if text_width(trial, font, size, weight) <= max_w:
            cur = trial
            continue
        lines.append(cur)
        cur = w
        if len(lines) == max_lines:
            break
    else:
        lines.append(cur)
        return lines
    # Overflowed max_lines: ellipsise the last kept line.
    last = lines[max_lines - 1]
    while text_width(last + "…", font, size, weight) > max_w and " " in last:
        last = last.rsplit(" ", 1)[0]
    lines = lines[: max_lines - 1] + [last.rstrip(" ,.;") + "…"]
    return lines


def subset_b64(font, chars):
    """Subset `font` to `chars` with pyftsubset; return base64 of the WOFF2."""
    chars = "".join(sorted(set(chars) | {" "}))
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "s.woff2"
        exe = shutil.which("pyftsubset")
        cmd = [exe] if exe else [sys.executable, "-m", "fontTools.subset"]
        cmd += [str(FONT_FILES[font]), f"--text={chars}", "--flavor=woff2", f"--output-file={out}",
                "--layout-features=kern,tnum", "--no-hinting", "--notdef-outline", "--name-IDs="]
        subprocess.run(cmd, check=True, capture_output=True)
        return base64.b64encode(out.read_bytes()).decode()


# ───────────────────────────── svg helpers ─────────────────────────────
ICONS = {
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.8 3 2.8 15 0 18M12 3c-2.8 3-2.8 15 0 18"/>',
    "file": '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h6"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    "briefcase": '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M3 13h18"/>',
    "award": '<circle cx="12" cy="8.5" r="5.5"/><path d="m8.6 13.4-1.4 8 4.8-2.8 4.8 2.8-1.4-8"/>',
    "arrow": '<path d="M7 17 17 7M8 7h9v9"/>',
    "book": '<path d="M4 19.5V5a2 2 0 0 1 2-2h13v15H6a2 2 0 0 0-2 2zm0 0A2 2 0 0 0 6 21h13"/>',
    "star": '<path d="m12 2.8 2.8 6 6.5.7-4.9 4.4 1.4 6.4-5.8-3.3-5.8 3.3 1.4-6.4-4.9-4.4 6.5-.7z"/>',
    "fork": '<circle cx="6" cy="5" r="2.2"/><circle cx="18" cy="5" r="2.2"/><circle cx="12" cy="19" r="2.2"/>'
            '<path d="M6 7.2v2a3 3 0 0 0 3 3h6a3 3 0 0 0 3-3v-2M12 12.2v4.6"/>',
}


def icon(name, x, y, size, color=MUTED, width=1.7):
    return (f'<g transform="translate({x:g} {y:g}) scale({size / 24:.4f})" fill="none" stroke="{color}" '
            f'stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</g>')


def anim(kind, delay, extra=""):
    """Class + stagger delay for a CSS-keyframe animation (nothing in STATIC mode)."""
    if STATIC:
        return extra
    return f'class="a {kind}" style="--d:{delay:.2f}s"' + (" " + extra if extra else "")


def smil(xml):
    """Decorative SMIL: hidden under reduced motion, omitted entirely in STATIC mode."""
    return "" if STATIC else xml


class Card:
    def __init__(self, name, w, h, title, desc):
        self.name, self.w, self.h, self.title, self.desc = name, w, h, title, desc
        self.parts = []
        self.chars = {"sans": set(), "mono": set()}

    def add(self, xml):
        self.parts.append(xml)

    def text(self, x, y, s, font="sans", size=14, weight=400, fill=FG, anchor=None, ls=None, cls="", opacity=None):
        """s is a string or a list of (string, {attr: value}) runs rendered as tspans."""
        runs = [(s, {})] if isinstance(s, str) else s
        for t, _ in runs:
            self.chars[font].update(t)
        body = "".join(
            f"<tspan{''.join(f' {k}={chr(34)}{v}{chr(34)}' for k, v in a.items())}>{escape(t)}</tspan>" if a else escape(t)
            for t, a in runs)
        at = f' text-anchor="{anchor}"' if anchor else ""
        at += f' letter-spacing="{ls}"' if ls else ""
        at += f' fill-opacity="{opacity}"' if opacity is not None else ""
        c = f"{font} {cls}".strip()
        return (f'<text x="{x:g}" y="{y:g}" class="{c}" font-size="{size:g}" font-weight="{weight}" '
                f'fill="{fill}"{at}>{body}</text>')

    def css(self):
        faces = "".join(
            f"@font-face{{font-family:'{FONT_FAMILY[f]}';font-weight:100 1000;"
            f"src:url(data:font/woff2;base64,{subset_b64(f, ''.join(cs))}) format('woff2')}}"
            for f, cs in self.chars.items() if cs)
        base = (f".sans{{font-family:'DM Sans',{FONT_FALLBACK['sans']}}}"
                f".mono{{font-family:'Geist Mono',{FONT_FALLBACK['mono']};font-variant-numeric:tabular-nums}}"
                "text{text-rendering:geometricPrecision}")
        motion = ""
        if not STATIC:
            motion = (
                "@keyframes rise{from{opacity:0;transform:translateY(10px)}}"
                "@keyframes fade{from{opacity:0}}"
                "@keyframes pop{from{opacity:0;transform:scale(.86)}}"
                "@keyframes grow{from{transform:scaleY(0)}}"
                "@keyframes growx{from{transform:scaleX(0)}}"
                "@keyframes draw{from{stroke-dashoffset:var(--len)}}"
                "@keyframes spin{to{transform:rotate(360deg)}}"
                "@keyframes blink{50%{opacity:0}}"
                "@keyframes nudge{50%{transform:translate(2px,-2px)}}"
                ".a{animation-duration:.75s;animation-timing-function:cubic-bezier(.2,.7,.2,1);"
                "animation-fill-mode:both;animation-delay:var(--d,0s)}"
                ".rise{animation-name:rise}.fade{animation-name:fade}.pop{animation-name:pop}"
                ".grow{animation-name:grow;transform-box:fill-box;transform-origin:50% 100%}"
                ".growx{animation-name:growx;transform-box:fill-box;transform-origin:0 50%}"
                ".growy{animation-name:grow;transform-box:fill-box;transform-origin:50% 0}"
                ".pop{transform-box:fill-box;transform-origin:50% 50%}"
                ".draw{animation-name:draw;animation-duration:.9s}"
                ".spin{transform-box:fill-box;transform-origin:50% 50%;animation:spin 60s linear infinite}"
                ".blink{animation:blink 1.1s steps(1) infinite}"
                ".nudge{animation:nudge 2.8s ease-in-out infinite;animation-delay:var(--d,0s)}"
                # Reduced motion: no animation at all; the base styles are the final frame.
                "@media (prefers-reduced-motion:reduce){*{animation:none!important}.smil{display:none}}")
        return faces + base + motion

    def render(self):
        body = "\n".join(self.parts)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                f'width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" role="img" aria-labelledby="t d">\n'
                f'<title id="t">{escape(self.title)}</title><desc id="d">{escape(self.desc)}</desc>\n'
                f'<style>{self.css()}</style>\n{body}\n</svg>\n')

    def frame(self, extra_defs=""):
        self.add(f"<defs>{extra_defs}</defs>")
        self.add(f'<rect x=".5" y=".5" width="{self.w - 1}" height="{self.h - 1}" rx="16" fill="{BG}" '
                 f'stroke="{BORDER}" stroke-opacity="{BORDER_OP}"/>')


# ───────────────────────────── data ─────────────────────────────
def load():
    d = json.loads((ROOT / "data" / "profile.json").read_text())
    d["days"] = [(datetime.strptime(x["date"], "%Y-%m-%d").date(), x["count"]) for x in d["days"]]
    d["generated"] = datetime.strptime(d["generated"], "%Y-%m-%d").date()
    return d


def months_back(end, n):
    """The n calendar months ending with end's month, oldest first, as (year, month)."""
    out, y, m = [], end.year, end.month
    for _ in range(n):
        out.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def streaks(days):
    counts = [c for _, c in days]
    longest = run = 0
    for c in counts:
        run = run + 1 if c else 0
        longest = max(longest, run)
    cur, i = 0, len(counts) - 1
    if i >= 0 and counts[i] == 0:  # today not done yet: the streak is still alive
        i -= 1
    while i >= 0 and counts[i]:
        cur += 1
        i -= 1
    return cur, longest


def fmt_day(d):
    return d.strftime("%b ") + str(d.day) + d.strftime(", %Y")


def ago(pushed, today):
    d = (today - datetime.strptime(pushed[:10], "%Y-%m-%d").date()).days
    if d <= 0:
        return "today"
    if d == 1:
        return "yesterday"
    if d < 14:
        return f"{d}d ago"
    if d < 60:
        return f"{d // 7}w ago"
    p = datetime.strptime(pushed[:10], "%Y-%m-%d")
    return p.strftime("%b ") + str(p.day) + (p.strftime(", %Y") if p.year != today.year else "")


# ───────────────────────────── cards ─────────────────────────────
def card_hero():
    h = 240
    c = Card("hero", W, h, f"{NAME}", f"{NAME} — {KICKER.title()}. {TAGLINE}")
    t = T0["hero"]
    cx, cy = 726, 120
    has_portrait = PORTRAIT.exists()
    c.frame(
        f'<radialGradient id="glow" cx="{cx}" cy="{cy}" r="320" gradientUnits="userSpaceOnUse">'
        f'<stop offset="0" stop-color="{ACCENT}" stop-opacity=".09"/><stop offset="1" stop-color="{ACCENT}" stop-opacity="0"/></radialGradient>'
        '<pattern id="dots" width="22" height="22" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r=".9" fill="#fff" fill-opacity=".07"/></pattern>'
        f'<clipPath id="card"><rect width="{W}" height="{h}" rx="16"/></clipPath>'
        f'<clipPath id="face"><circle cx="{cx}" cy="{cy}" r="62"/></clipPath>')
    c.add('<g clip-path="url(#card)"><rect width="100%" height="100%" fill="url(#dots)"/>'
          '<rect width="100%" height="100%" fill="url(#glow)"/></g>')
    # Ring, echoing the circle in the old banner.
    c.add(f'<g {anim("fade", t + 0.1)}><circle cx="{cx}" cy="{cy}" r="82" fill="none" stroke="{BORDER}" stroke-opacity=".14" stroke-width="1.5"/>'
          f'<circle class="spin" cx="{cx}" cy="{cy}" r="82" fill="none" stroke="{ACCENT}" stroke-width="2" stroke-linecap="round" stroke-dasharray="46 470"/></g>')
    if has_portrait:
        import io
        data = PORTRAIT.read_bytes()
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data)).convert("RGB").resize((248, 248), Image.LANCZOS)
            buf = io.BytesIO(); im.save(buf, "JPEG", quality=84, optimize=True); data = buf.getvalue()
        except ImportError:
            pass
        b64 = base64.b64encode(data).decode()
        c.add(f'<g {anim("pop", t + 0.25)}><image x="{cx - 62}" y="{cy - 62}" width="124" height="124" clip-path="url(#face)" '
              f'preserveAspectRatio="xMidYMid slice" href="data:image/jpeg;base64,{b64}" xlink:href="data:image/jpeg;base64,{b64}"/>'
              f'<circle cx="{cx}" cy="{cy}" r="62" fill="none" stroke="{BORDER}" stroke-opacity=".16"/></g>')
    # Text block: kicker (the old banner's spaced caps), name, accent rule, line.
    c.add(f'<g {anim("rise", t + 0.15)}><rect x="48" y="68" width="8" height="8" rx="2" fill="{ACCENT}"/>'
          + c.text(66, 77, KICKER, "mono", 12, 500, MUTED, ls="3.2") + "</g>")
    c.add(f'<g {anim("rise", t + 0.30)}>' + c.text(46, 142, NAME, "sans", 60, 700, FG, ls="-1.8") + "</g>")
    c.add(f'<line x1="49" y1="164" x2="109" y2="164" stroke="{ACCENT}" stroke-width="3" stroke-linecap="round" '
          + (f'stroke-dasharray="60" style="--len:60;--d:{t + 0.55:.2f}s" class="a draw"' if not STATIC else "") + "/>")
    lines = wrap(TAGLINE, 520 if has_portrait else 700, "sans", 18)
    c.add(f'<g {anim("rise", t + 0.70)}>' + "".join(
        c.text(48, 196 + i * 26, ln, "sans", 18, 400, MUTED) for i, ln in enumerate(lines)) + "</g>")
    return c


def card_tile(stem, icon_name, label, title, idx):
    w, h = 270, 112
    c = Card(stem, w, h, f"{title} ({label.title()})", f"Link tile: {title}")
    t = T0["tiles"] + idx * 0.15
    c.frame()
    c.add(f'<g {anim("rise", t)}>'
          f'<rect x="18" y="18" width="38" height="38" rx="10" fill="{CHIP}" stroke="{BORDER}" stroke-opacity="{BORDER_OP}"/>'
          + icon(icon_name, 26, 26, 22, ACCENT) +
          f'<g {anim("nudge", t + 1.2)}>' + icon("arrow", w - 40, 20, 20, SUBTLE) + "</g>"
          + c.text(20, 80, label, "mono", 10.5, 500, MUTED, ls="1.6")
          + c.text(20, 100, title, "sans", 18, 600, FG, ls="-0.3") + "</g>")
    # Accent line draws along the bottom edge.
    c.add(f'<rect x="1" y="{h - 3}" width="{w - 2}" height="2" fill="{ACCENT}" fill-opacity=".85" {anim("growx", t + 0.35)} '
          f'clip-path="url(#edge)"/>')
    c.parts.insert(0, f'<defs><clipPath id="edge"><rect x="1" y="{h - 20}" width="{w - 2}" height="19" rx="14"/></clipPath></defs>')
    return c


def card_activity(data):
    h = 308
    days = data["days"]
    today = days[-1][0]
    months = months_back(today, 12)
    totals = {m: 0 for m in months}
    for d, n in days:
        if (d.year, d.month) in totals:
            totals[(d.year, d.month)] += n
    vals = [totals[m] for m in months]
    total = sum(vals)
    cur, longest = streaks(days)
    active = sum(1 for _, n in days if n)
    busiest_d, busiest_n = max(days, key=lambda x: (x[1], x[0]))
    c = Card("activity", W, h, "Contributions per month",
             f"Bar chart of contributions per month, {total} in total. Current streak {cur} days, "
             f"{active} active days, busiest day {busiest_n} contributions on {fmt_day(busiest_d)}.")
    t = T0["activity"]
    c.frame()
    c.add(f'<g {anim("rise", t)}>' + c.text(32, 46, "Contributions per month", "sans", 17, 600, FG, ls="-0.2")
          + c.text(32, 66, f"{total:,} in the last 12 months · current month to date", "mono", 11, 400, MUTED) + "</g>")
    # Plot area
    x0, pitch, bw, top, bot = 66, 40, 26, 100, 262
    mx = max(vals) or 1
    step = next(s for s in [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000] if math.ceil(mx / s) <= 4)
    ymax = math.ceil(mx / step) * step
    sy = (bot - top) / ymax
    grid = []
    for v in range(0, ymax + 1, step):
        y = bot - v * sy
        grid.append(f'<line x1="{x0 - 8}" x2="{x0 + 12 * pitch - 8}" y1="{y:.1f}" y2="{y:.1f}" stroke="#fff" '
                    f'stroke-opacity="{.22 if v == 0 else .07}"/>')
        grid.append(c.text(x0 - 16, y + 3.5, str(v), "mono", 10, 400, SUBTLE, anchor="end"))
    c.add(f'<g {anim("fade", t + 0.1)}>' + "".join(grid) + "</g>")
    peak = vals.index(max(vals))
    for i, ((yy, mm), v) in enumerate(zip(months, vals)):
        x = x0 + i * pitch
        bh = max(v * sy, 0)
        r = min(4, bh)
        d_ = (f"M{x},{bot} V{bot - bh + r:.1f} a{r:.1f},{r:.1f} 0 0 1 {r:.1f},{-r:.1f} h{bw - 2 * r:.1f} "
              f"a{r:.1f},{r:.1f} 0 0 1 {r:.1f},{r:.1f} V{bot} Z") if bh > 0 else ""
        last = i == len(vals) - 1
        if d_:
            c.add(f'<path d="{d_}" fill="{ACCENT}" {anim("grow", t + 0.25 + i * 0.05)}/>')
        lab = date(yy, mm, 1).strftime("%b")
        c.add(c.text(x + bw / 2, bot + 20, lab, "mono", 10.5, 500 if last else 400, FG if last else MUTED, anchor="middle"))
        if i in (peak, len(vals) - 1) and v:
            ly = bot - bh - 7
            c.add(f'<g {anim("fade", t + 0.25 + 12 * 0.05 + 0.1)}>' + c.text(x + bw / 2, ly, str(v), "mono", 11, 500, FG, anchor="middle") + "</g>")
        if last and bh > 0:  # decorative pulse on the current month's bar
            c.add(smil(f'<circle class="smil" cx="{x + bw / 2}" cy="{bot - bh:.1f}" r="3" fill="{ACCENT}">'
                       '<animate attributeName="r" values="3;9;3" dur="2.4s" repeatCount="indefinite"/>'
                       '<animate attributeName="opacity" values=".7;0;.7" dur="2.4s" repeatCount="indefinite"/></circle>'))
    # Stats panel
    px = 604
    c.add(f'<line x1="{px - 26}" x2="{px - 26}" y1="34" y2="{h - 34}" stroke="#fff" stroke-opacity=".09"/>')
    stats = [
        ("CURRENT STREAK", str(cur), "days" if cur != 1 else "day", f"Longest this year: {longest} days"),
        ("ACTIVE DAYS", str(active), f"of {len(days)}", f"{round(100 * active / len(days))}% of the year"),
        ("BUSIEST DAY", str(busiest_n), "contributions", fmt_day(busiest_d)),
    ]
    for i, (lab, big, unit, sub) in enumerate(stats):
        y = 44 + i * 82
        c.add(f'<g {anim("rise", t + 0.35 + i * 0.15)}>' + c.text(px, y + 10, lab, "mono", 10.5, 500, MUTED, ls="1.4")
              + c.text(px, y + 44, [(big, {}), (" " + unit, {"font-size": "13", "font-weight": "400", "fill": MUTED})], "sans", 32, 700, FG, ls="-0.5")
              + c.text(px, y + 64, sub, "mono", 11, 400, MUTED)
              + (f'<line x1="{px}" x2="{W - 32}" y1="{y + 76}" y2="{y + 76}" stroke="#fff" stroke-opacity=".07"/>' if i < 2 else "")
              + "</g>")
    return c


def card_repo(r, idx, today):
    h = 146
    desc = r["description"] or DESC_FALLBACK.get(r["name"], "")
    c = Card(f"repo-{r['name']}", W, h, f"{LOGIN}/{r['name']}", f"{r['name']}: {desc}")
    t = T0["repo"] + idx * 0.22
    c.frame(f'<clipPath id="edge"><rect x="1" y="1" width="{W - 2}" height="{h - 2}" rx="15"/></clipPath>')
    c.add(f'<g clip-path="url(#edge)"><rect x="0" y="0" width="4" height="{h}" fill="{ACCENT}" {anim("growy", t + 0.1)}/></g>')
    c.add(f'<g {anim("rise", t)}>' + icon("book", 32, 26, 20, MUTED)
          + c.text(62, 42, [(f"{LOGIN} / ", {"fill": MUTED, "font-weight": "400"}), (r["name"], {})], "sans", 18, 600, FG, ls="-0.2")
          + icon("arrow", W - 52, 24, 20, SUBTLE) + "</g>")
    lines = wrap(desc, W - 32 - 62 - 40, "sans", 14.5) if desc else []
    c.add(f'<g {anim("rise", t + 0.12)}>' + "".join(c.text(62, 70 + i * 20, ln, "sans", 14.5, 400, MUTED) for i, ln in enumerate(lines)) + "</g>")
    # meta row
    y, x = h - 22, 62
    meta = []
    if r.get("language"):
        lc = r.get("language_color") or MUTED
        meta.append(f'<circle cx="{x + 5}" cy="{y - 4}" r="5" fill="{lc}"/>')
        meta.append(c.text(x + 16, y, r["language"], "mono", 12, 400, FG))
        x += 16 + text_width(r["language"], "mono", 12) + 24
    meta.append(icon("star", x, y - 13, 15, MUTED))
    meta.append(c.text(x + 20, y, str(r["stars"]), "mono", 12, 400, MUTED))
    x += 20 + text_width(str(r["stars"]), "mono", 12) + 22
    meta.append(icon("fork", x, y - 13, 15, MUTED))
    meta.append(c.text(x + 20, y, str(r["forks"]), "mono", 12, 400, MUTED))
    meta.append(c.text(W - 32, y, "Updated " + ago(r["pushed"], today), "mono", 12, 400, SUBTLE, anchor="end"))
    c.add(f'<g {anim("fade", t + 0.3)}>' + "".join(meta) + "</g>")
    return c


def card_graph(data):
    days = data["days"]
    h = 226
    total = sum(n for _, n in days)
    c = Card("graph", W, h, "Contribution graph", f"Contribution calendar for the last year, {total} contributions.")
    t = T0["graph"]
    c.frame()
    c.add(f'<g {anim("rise", t)}>' + c.text(32, 46, "Contribution graph", "sans", 17, 600, FG, ls="-0.2")
          + c.text(W - 32, 45, f"{total:,} contributions in the last year", "mono", 11, 400, MUTED, anchor="end") + "</g>")
    nz = sorted(n for _, n in days if n)
    q = [nz[int(len(nz) * p)] for p in (0.25, 0.5, 0.75)] if nz else [1, 2, 3]

    def level(n):
        return 0 if n == 0 else 1 + sum(n > x for x in q) if n > q[0] else 1

    first = days[0][0]
    lead = (first.weekday() + 1) % 7  # Sunday-first rows
    cells = [None] * lead + days
    cols = math.ceil(len(cells) / 7)
    gx, gy = 66, 86
    pitch = (W - 32 - gx) / cols
    cs = pitch - 3
    month_marks, seen = [], None
    for col in range(cols):
        grp = []
        for row in range(7):
            k = col * 7 + row
            if k >= len(cells) or cells[k] is None:
                continue
            d, n = cells[k]
            grp.append(f'<rect x="{gx + col * pitch:.2f}" y="{gy + row * pitch:.2f}" width="{cs:.2f}" height="{cs:.2f}" '
                       f'rx="2.5" fill="{HEAT[level(n)]}"/>')
            if row == 0 and d.day <= 7 and d.month != seen and col > 0:
                seen = d.month
                month_marks.append((gx + col * pitch, d.strftime("%b")))
            elif row == 0 and seen is None:
                seen = d.month
        c.add(f'<g {anim("fade", t + 0.2 + col * 0.016)}>' + "".join(grp) + "</g>")
    c.add(f'<g {anim("fade", t + 0.15)}>' + "".join(c.text(x, gy - 9, m, "mono", 10, 400, MUTED) for x, m in month_marks)
          + "".join(c.text(gx - 12, gy + r * pitch + cs - 1.5, lbl, "mono", 9.5, 400, SUBTLE, anchor="end")
                    for r, lbl in ((1, "Mon"), (3, "Wed"), (5, "Fri"))) + "</g>")
    # Legend
    ly = gy + 7 * pitch + 18
    lx = W - 32 - 5 * pitch - text_width("More", "mono", 10) - 8
    c.add(f'<g {anim("fade", t + 1.2)}>' + c.text(lx - 8, ly + 9, "Less", "mono", 10, 400, MUTED, anchor="end")
          + "".join(f'<rect x="{lx + i * pitch:.1f}" y="{ly}" width="{cs:.1f}" height="{cs:.1f}" rx="2.5" fill="{HEAT[i]}"/>' for i in range(5))
          + c.text(lx + 5 * pitch + 5, ly + 9, "More", "mono", 10, 400, MUTED) + "</g>")
    # Decorative pulse on the last day.
    lr = (len(cells) - 1) % 7
    lcx, lcy = gx + (cols - 1) * pitch + cs / 2, gy + lr * pitch + cs / 2
    c.add(smil(f'<rect class="smil" x="{lcx - cs / 2 - 1.5:.2f}" y="{lcy - cs / 2 - 1.5:.2f}" width="{cs + 3:.2f}" height="{cs + 3:.2f}" rx="3.5" '
               f'fill="none" stroke="{ACCENT}" stroke-width="1.2"><animate attributeName="stroke-opacity" values="1;.1;1" dur="2.2s" repeatCount="indefinite"/></rect>'))
    return c


def stamp_readme(cards):
    """Append ?v=<content hash> to each card URL in README.md.

    GitHub serves README images through a caching proxy keyed by URL, so an unchanged URL can
    show a stale card for a long time. A new hash is a new URL, i.e. a guaranteed fresh fetch.
    """
    readme = ROOT / "README.md"
    text = readme.read_text()
    for c in cards:
        h = hashlib.sha1((OUT / f"{c.name}.svg").read_bytes()).hexdigest()[:8]
        text = re.sub(rf"(\./cards/{re.escape(c.name)}\.svg)(\?v=[0-9a-f]+)?", rf"\1?v={h}", text)
    readme.write_text(text)


def card_list(name, title, count, icon_name, rows, t, timeline):
    """A titled list: (primary, secondary, right-top, right-bottom) rows, optionally on a timeline."""
    h = 84 + len(rows) * 64 + 12
    c = Card(name, W, h, title, title + ": " + "; ".join(f"{r[0]} — {r[1]}" for r in rows))
    c.frame()
    c.add(f'<g {anim("rise", t)}>' + icon(icon_name, 32, 28, 20, FG)
          + c.text(62, 44, title, "sans", 17, 600, FG, ls="-0.2")
          + c.text(W - 32, 44, count, "mono", 11, 400, MUTED, anchor="end") + "</g>")
    if timeline and len(rows) > 1:
        y1, y2 = 104, 84 + (len(rows) - 1) * 64 + 20
        c.add(f'<line x1="41" x2="41" y1="{y1}" y2="{y2}" stroke="#fff" stroke-opacity=".14" '
              + (f'stroke-dasharray="{y2 - y1}" style="--len:{y2 - y1};--d:{t + 0.2:.2f}s" class="a draw"' if not STATIC else "") + "/>")
    for i, (a, b, rt, rb) in enumerate(rows):
        y = 100 + i * 64
        d = t + 0.2 + i * 0.16
        right = W - 32
        name_w = right - 62 - 190
        a_ln = wrap(a, name_w, "sans", 15.5, 600, 1)[0]
        b_ln = wrap(b, name_w, "sans", 13.5, 400, 1)[0]
        marker = (f'<circle cx="41" cy="{y - 5}" r="4.5" fill="{FG}"/>' if timeline
                  else f'<rect x="32" y="{y - 20}" width="30" height="30" rx="8" fill="{CHIP}" stroke="{BORDER}" stroke-opacity="{BORDER_OP}"/>'
                       + icon("award", 38, y - 14, 18, MUTED, 1.6))
        tx = 62 if timeline else 76
        c.add(f'<g {anim("rise", d)}>' + marker + c.text(tx, y, a_ln, "sans", 15.5, 600, FG)
              + c.text(tx, y + 21, b_ln, "sans", 13.5, 400, MUTED)
              + c.text(right, y, rt, "mono", 12, 400, FG, anchor="end")
              + (c.text(right, y + 21, rb, "mono", 11, 400, MUTED, anchor="end") if rb else "") + "</g>")
    return c


def card_experience():
    rows = [(r, o, d, m) for r, o, d, m in EXPERIENCE]
    return card_list("experience", "Internships", f"{len(rows)} roles", "briefcase", rows, T0["experience"], True)


def card_certs():
    rows = [(n, i, d, "") for n, i, d in CERTIFICATIONS]
    return card_list("certifications", "Certifications & Courses", f"{len(rows)} credentials", "award", rows, T0["certs"], False)


# ───────────────────────────── main ─────────────────────────────
def main():
    data = load()
    cards = [card_hero(), card_activity(data)]
    cards += [card_repo(r, i, data["generated"]) for i, r in enumerate(data["repos"])]
    cards += [card_graph(data)]
    cards += [card_tile(s, ic, lab, title, i) for i, (s, _, ic, lab, title) in enumerate(TILES)]
    cards += [card_experience(), card_certs()]
    OUT.mkdir(exist_ok=True)
    keep = {f"{c.name}.svg" for c in cards}
    for stale in OUT.glob("repo-*.svg"):  # repo cards that are no longer featured
        if stale.name not in keep:
            stale.unlink()
    for c in cards:
        (OUT / f"{c.name}.svg").write_text(c.render())
    sizes = ", ".join(f"{c.name} {len((OUT / (c.name + '.svg')).read_bytes()) // 1024}K" for c in cards)
    print(f"{'STATIC ' if STATIC else ''}wrote {len(cards)} cards to {OUT.relative_to(ROOT)}/ ({sizes})")
    if not STATIC:
        stamp_readme(cards)
    if STATIC:  # a page laid out like the README, for screenshots
        tiles = "".join(f'<a href="#"><img src="{s}.svg" width="32.5%"></a>' for s, *_ in TILES)
        repos = "".join(f'<a href="#"><img src="repo-{r["name"]}.svg" width="100%"></a>' for r in data["repos"])
        (OUT / "index.html").write_text(
            "<!doctype html><meta charset=utf-8><title>README preview</title><style>"
            "body{margin:0;padding:24px 0;background:#0d1117}"
            "@media (prefers-color-scheme:light){body{background:#fff}}"
            "main{width:830px;margin:0 auto}main img{vertical-align:top}main>*{display:block;margin:0 0 16px;font-size:0}"
            ".row{text-align:justify;text-align-last:justify}</style><main>"
            f'<a href="#"><img src="hero.svg" width="100%"></a><a href="#"><img src="activity.svg" width="100%"></a>{repos}'
            f'<a href="#"><img src="graph.svg" width="100%"></a><div class="row">{tiles}</div>'
            f'<a href="#"><img src="experience.svg" width="100%"></a><a href="#"><img src="certifications.svg" width="100%"></a></main>')


if __name__ == "__main__":
    main()
