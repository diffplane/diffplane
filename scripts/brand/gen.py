"""Generate the Diffplane "stacked planes" brand assets.

The mark: two isometric planes, one floating above the other. The top plane
carries a check cut out of it (an approved change); the lower plane is the
state underneath. Gradients run violet -> blue -> cyan.
"""
import os, sys

OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
os.makedirs(OUT, exist_ok=True)

DIFF_D = open(os.path.join(os.path.dirname(__file__), "diff.d")).read()
PLANE_D = open(os.path.join(os.path.dirname(__file__), "plane.d")).read()

# Plane geometry in a 64x64 box: left vertex L, edge vectors u (to the top
# vertex) and v (to the bottom vertex).
L = (6.0, 27.0)
U = (26.0, -12.5)
V = (27.0, 10.5)
DROP = (-0.6, 10.5)          # lower plane offset
_C = [(24.7, 26.2), (31.2, 30.1), (41.9, 23.5)]
_cx = sum(p[0] for p in _C) / 3; _cy = sum(p[1] for p in _C) / 3 + 0.4
CHECK = [(_cx + (x - _cx) * 1.18, _cy + (y - _cy) * 1.18) for x, y in _C]


def quad(off=(0, 0)):
    lx, ly = L[0] + off[0], L[1] + off[1]
    pts = [(lx, ly), (lx + U[0], ly + U[1]), (lx + U[0] + V[0], ly + U[1] + V[1]), (lx + V[0], ly + V[1])]
    return pts


def fmt(pts):
    return " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)


# centre the two planes in the 64 box
allp = quad() + quad(DROP)
cx = (min(p[0] for p in allp) + max(p[0] for p in allp)) / 2
cy = (min(p[1] for p in allp) + max(p[1] for p in allp)) / 2
SHIFT = (32 - cx, 32 - cy)

TOP_STOPS = [("0", "#7C3AED"), ("0.5", "#4F7BF7"), ("1", "#19C3FB")]
LOW_STOPS = [("0", "#6D28D9"), ("0.45", "#3F5FF2"), ("1", "#1FA8F7")]


def grad(gid, stops, x1, y1, x2, y2):
    s = "".join(f'<stop offset="{o}" stop-color="{c}"/>' for o, c in stops)
    return (f'<linearGradient id="{gid}" gradientUnits="userSpaceOnUse" '
            f'x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}">{s}</linearGradient>')


def mark(p="dp", gap=2.6, check_w=3.8, round_=2.2, shadow=True, transform=None):
    """Return (defs, body) for the mark in a 64x64 coordinate box."""
    top = quad()
    low = quad(DROP)
    # the top plane swept upwards: hides every part of the lower plane above it,
    # so only the chevron below the gap shows
    up = [(x, y - 30) for x, y in top]
    sweep = [up[0], up[1], up[2], top[2], top[3], top[0]]
    t = f'translate({SHIFT[0]:.2f} {SHIFT[1]:.2f})'
    if transform:
        t = f'{transform} {t}'
    chk = " ".join(f"{x:.2f},{y:.2f}" for x, y in CHECK)
    defs = [
        grad(f"{p}-top", TOP_STOPS, 6, 30, 59, 20),
        grad(f"{p}-low", LOW_STOPS, 4, 44, 58, 32),
        # lower plane: cut a gap around the top plane so it reads on any background
        f'<mask id="{p}-mlow" maskUnits="userSpaceOnUse" x="-8" y="-8" width="80" height="80">'
        f'<rect x="-8" y="-8" width="80" height="80" fill="#fff"/>'
        f'<polygon points="{fmt(sweep)}" fill="#000" stroke="#000" stroke-width="{round_ + 2 * gap:.2f}" stroke-linejoin="round"/>'
        f'</mask>',
        # top plane: the check is cut out of it
        f'<mask id="{p}-mtop" maskUnits="userSpaceOnUse" x="-8" y="-8" width="80" height="80">'
        f'<rect x="-8" y="-8" width="80" height="80" fill="#fff"/>'
        f'<polyline points="{chk}" fill="none" stroke="#000" stroke-width="{check_w}" stroke-linecap="round" stroke-linejoin="round"/>'
        f'</mask>',
    ]
    body = [f'<g transform="{t}">']
    body.append(f'<g mask="url(#{p}-mlow)">'
                f'<polygon points="{fmt(low)}" fill="url(#{p}-low)" stroke="url(#{p}-low)" stroke-width="{round_}" stroke-linejoin="round"/>')
    if shadow:
        # soft shade where the top plane overhangs the lower one (left side)
        defs.append(f'<linearGradient id="{p}-shade" gradientUnits="userSpaceOnUse" x1="8" y1="0" x2="40" y2="0">'
                    f'<stop offset="0" stop-color="#0B0620" stop-opacity="0.45"/>'
                    f'<stop offset="1" stop-color="#0B0620" stop-opacity="0"/></linearGradient>')
        defs.append(f'<mask id="{p}-mshade" maskUnits="userSpaceOnUse" x="-8" y="-8" width="80" height="80">'
                    f'<polygon points="{fmt(low)}" fill="#fff" stroke="#fff" stroke-width="{round_}" stroke-linejoin="round"/></mask>')
        body.append(f'<rect x="-8" y="-8" width="80" height="80" fill="url(#{p}-shade)" mask="url(#{p}-mshade)"/>')
    body.append('</g>')
    body.append(f'<polygon mask="url(#{p}-mtop)" points="{fmt(top)}" fill="url(#{p}-top)" stroke="url(#{p}-top)" stroke-width="{round_}" stroke-linejoin="round"/>')
    body.append('</g>')
    return "".join(defs), "".join(body)


HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" width="{w}" height="{h}" role="img" aria-label="Diffplane">\n'


def write(name, content):
    with open(os.path.join(OUT, name), "w") as f:
        f.write(content)


# --- icon (transparent, works on light and dark) -------------------------------
d, b = mark("dp")
icon = (HEAD.format(vb="0 0 64 64", w=64, h=64) +
        "  <!-- Diffplane: two stacked planes; the check is cut out of the top one,\n"
        "       the approved change sitting on the state below it. -->\n"
        f"  <defs>{d}</defs>\n  {b}\n</svg>\n")
write("icon.svg", icon)
write("icon-dark.svg", icon.replace("<!-- Diffplane:", "<!-- Diffplane (same mark on dark backgrounds):"))

# --- favicon: dark tile, heavier gap/check, mark scaled up ---------------------
TILE = "#0B0D1A"
d, b = mark("fv", gap=3.4, check_w=5.2, round_=2.6, shadow=False,
            transform="translate(32 32) scale(1.02) translate(-32 -32)")
fav = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="16" height="16">\n'
       "  <!-- Favicon: the mark on a dark tile, with a wider gap and heavier check for 16 px. -->\n"
       f'  <defs>{d}</defs>\n  <rect width="64" height="64" rx="14" fill="{TILE}"/>\n  {b}\n</svg>\n')
write("favicon.svg", fav)

# --- app icon (tile) for PNG export -------------------------------------------
d, b = mark("ap", transform="translate(32 32) scale(0.92) translate(-32 -32)")
tile = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="512" height="512">\n'
        f'  <defs>{d}</defs>\n  <rect width="64" height="64" fill="{TILE}"/>\n  {b}\n</svg>\n')
write("icon-tile.svg", tile)


# --- horizontal logos ---------------------------------------------------------
def logo(dark):
    p = "lgd" if dark else "lgl"
    d, b = mark(p, transform="translate(4 4)")
    diff_fill = "#F8FAFC" if dark else "#0F172A"
    stops = ([("0", "#7C4DFF"), ("0.55", "#5B7CFA"), ("1", "#3B9BF6")] if dark
             else [("0", "#6D28D9"), ("0.55", "#4F5BEA"), ("1", "#1D7FE0")])
    wg = grad(f"{p}-word", stops, 167, 0, 284, 0)
    note = ("<!-- Diffplane logo for dark backgrounds." if dark else
            "<!-- Diffplane logo for light backgrounds: mark and wordmark.")
    return (HEAD.format(vb="0 0 292 72", w=292, h=72) +
            f"  {note} The wordmark is Space Grotesk 600,\n"
            "       converted to outlines so it renders the same without the font. -->\n"
            f"  <defs>{d}{wg}</defs>\n  {b}\n"
            f'  <path fill="{diff_fill}" d="{DIFF_D}"/>\n'
            f'  <path fill="url(#{p}-word)" d="{PLANE_D}"/>\n</svg>\n')


write("logo.svg", logo(False))
write("logo-dark.svg", logo(True))


# --- stacked lockup (mark above wordmark), like the brand sheet ----------------
def stacked(bg):
    p = "stk"
    d, b = mark(p, transform="translate(54.4 14) scale(2.3)")
    wg = grad(f"{p}-word", [("0", "#7C4DFF"), ("0.55", "#5B7CFA"), ("1", "#3B9BF6")], 167, 0, 284, 0)
    rect = f'<rect width="256" height="256" fill="{bg}"/>' if bg else ""
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="512" height="512" role="img" aria-label="Diffplane">\n'
            f"  <defs>{d}{wg}</defs>\n  {rect}\n  {b}\n"
            f'  <g transform="translate(-57 158)">'
            f'<path fill="#F8FAFC" d="{DIFF_D}"/><path fill="url(#{p}-word)" d="{PLANE_D}"/></g>\n</svg>\n')


write("logo-stacked-dark.svg", stacked(TILE))

def avatar():
    d, b = mark("av", transform="translate(32 32) scale(0.66) translate(-32 -32)")
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="512" height="512">\n'
            f'  <defs>{d}{grad("av-ring", [("0", "#7C3AED"), ("0.5", "#4F6BF6"), ("1", "#1FA8F7")], 6, 58, 58, 6)}'
            '<radialGradient id="av-glow" cx="0.3" cy="0.75" r="0.8"><stop offset="0" stop-color="#2A1170" stop-opacity="0.55"/>'
            '<stop offset="1" stop-color="#05060F" stop-opacity="0"/></radialGradient></defs>\n'
            '  <rect width="64" height="64" fill="#000"/>\n'
            '  <circle cx="32" cy="32" r="29" fill="#05060F"/><circle cx="32" cy="32" r="29" fill="url(#av-glow)"/>\n'
            '  <circle cx="32" cy="32" r="29" fill="none" stroke="url(#av-ring)" stroke-width="1.1"/>\n'
            f'  {b}\n</svg>\n')


write("avatar.svg", avatar())
print("ok", SHIFT)
