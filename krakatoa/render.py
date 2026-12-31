#!/usr/bin/env python3
"""Krakatoa short, 1080x1920. Usage: render.py ASSETS FONTS OUT [--fake-voice]"""
import asyncio, json, math, subprocess, sys, wave
from pathlib import Path
import cv2, numpy as np
from PIL import Image, ImageDraw, ImageFont

A, F, O = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
FAKE = "--fake-voice" in sys.argv
O.mkdir(parents=True, exist_ok=True)
W, H, FPS, SR = 1080, 1920, 30, 48000
VOICE, RATE = "en-US-ChristopherNeural", "-4%"
LAVA, PAPER = (255, 107, 44), (240, 226, 196)

# id, spoken text, silence after
LINES = [
 ("guns",   "In 1883, a police chief on a small island reported the sound of heavy guns.", .28),
 ("none",   "There were no guns.", .42),
 ("map",    "It was a volcano, almost 3,000 miles away.", .30),
 ("name",   "Its name was Krakatoa.", .45),
 ("blast",  "On August 27, around ten in the morning, came its biggest explosion.", .35),
 ("island", "Most of the island fell into the sea.", .45),
 ("dead",   "The eruption and its tsunamis killed more than 36,000 people.", 1.15),
 ("still",  "And the blast was still travelling.", .30),
 ("wave",   "A wave of air raced around the whole planet.", .25),
 ("instr",  "Soon it was too faint to hear, but weather instruments caught it.", .35),
 ("pass1",  "It passed.", .30),
 ("pass2",  "Then it came back.", .30),
 ("pass3",  "Then it came back again.", .35),
 ("seven",  "In five days, some stations recorded it seven times.", .45),
 ("loop",   "And the strangest part is still how it began.", .22),
]

def sh(*a, **k):
    r = subprocess.run([str(x) for x in a], capture_output=True, **k)
    if r.returncode: raise SystemExit(r.stderr.decode()[-1500:])
    return r.stdout

# ---------------------------------------------------------------- voice
async def speak(text, dst):
    import edge_tts
    words, audio = [], b""
    c = edge_tts.Communicate(text, VOICE, rate=RATE, boundary="WordBoundary")
    async for ch in c.stream():
        if ch["type"] == "audio": audio += ch["data"]
        elif ch["type"] == "WordBoundary":
            words.append((ch["offset"] / 1e7, (ch["offset"] + ch["duration"]) / 1e7, ch["text"]))
    dst.write_bytes(audio); return words

def pcm(path):
    return np.frombuffer(sh("ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", SR, "-"), np.float32)

def align(wb, toks):
    """Give every written token its spoken span; numbers count for more because they take longer to say."""
    key = lambda w: "".join(c for c in w.lower() if c.isalnum())
    wt, left = [], list(toks)
    for a, b, w in wb:
        grp, want = [], len(key(w)); 
        while want > 0: tk = left.pop(0); grp.append(tk); want -= len(key(tk))
        assert want == 0, (w, grp)
        size = [sum(3.2 if c.isdigit() else 1 for c in key(g)) for g in grp]; c = 0
        for z in size: wt.append((a + (b - a) * c / sum(size), a + (b - a) * (c + z) / sum(size))); c += z
    assert not left and len(wt) == len(toks), left
    return wt

def voice():
    lead, t, seg, parts = .12, .12, {}, []
    for k, text, gap in LINES:
        toks = text.split()
        if FAKE:
            d = .36 * len(toks) + .2
            wt = [(i * .36, i * .36 + .33) for i in range(len(toks))]; x = np.zeros(int(d * SR), np.float32)
        else:
            mp3 = O / f"v_{k}.mp3"
            for n in range(4):
                try: wb = asyncio.run(speak(text, mp3)); break
                except Exception as e:
                    print("voice retry", k, e)
                    if n == 3: raise
                    import time; time.sleep(4 * (n + 1))
            x = pcm(mp3)
            lo = np.abs(x) > .006; idx = np.flatnonzero(lo)
            s, e = max(idx[0] - int(.03 * SR), 0), min(idx[-1] + int(.09 * SR), len(x))
            x = x[s:e].copy(); off = s / SR
            n = min(240, len(x)); x[:n] *= np.linspace(0, 1, n); m = min(1200, len(x)); x[-m:] *= np.linspace(1, 0, m)
            wt = align([(max(p - off, 0), q - off, w) for p, q, w in wb], toks)
            d = len(x) / SR
        seg[k] = dict(t=t, d=d, end=t + d, next=t + d + gap, words=[(t + a, t + b, w) for (a, b), w in zip(wt, toks)])
        parts.append((t, x)); t += d + gap
    y = np.zeros(int(t * SR) + 1, np.float32)
    for s, x in parts:
        i = int(s * SR); y[i:i + len(x)] += x[:len(y) - i]
    return seg, y, t

# ---------------------------------------------------------------- helpers
def ease(x): x = min(max(x, 0), 1); return x * x * (3 - 2 * x)
def out3(x): x = min(max(x, 0), 1); return 1 - (1 - x) ** 3
def window(img, cx, cy, w, pad=None):
    """Sub-pixel crop: window of width w (source px) centred at cx,cy -> full frame."""
    s = W / w
    M = np.float32([[s, 0, W / 2 - cx * s], [0, s, H / 2 - cy * s]])
    mode = dict(borderMode=cv2.BORDER_CONSTANT, borderValue=pad) if pad is not None else dict(borderMode=cv2.BORDER_REFLECT)
    return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA, **mode)
def grade(im, con=1.1, sat=1.0, bri=0., tint=(1, 1, 1)):
    x = im.astype(np.float32)
    g = x.mean(2, keepdims=True); x = g + (x - g) * sat
    x = (x - 128) * con + 128 + bri * 255
    return x * np.float32(tint[::-1])
yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
VIG = (1 - .5 * np.clip(((xx / W - .5) ** 2 * 1.3 + (yy / H - .46) ** 2 * 1.1) * 2.2, 0, 1))[..., None]
LOW = (1 - .5 * np.clip(1 - np.abs(yy - 1330) / 330, 0, 1) ** 1.4)[..., None]   # soft shade behind captions
TOPF = np.clip((yy - 430) / 260, .10, 1)[..., None]
rng = np.random.default_rng(5)
GRAIN = [cv2.resize(rng.normal(0, 1, (H // 2, W // 2)).astype(np.float32), (W, H))[..., None] * 5.5 for _ in range(6)]

FC = {}
def font(n, s):
    if (n, s) not in FC: FC[n, s] = ImageFont.truetype(str(F / f"{n}.ttf"), s)
    return FC[n, s]
def text(im, s, xy, f, col=(255, 255, 255), a=1., anchor="mm", scale=1., shadow=.75, blur=14, track=0):
    """Text with a soft shadow, drawn on a float BGR frame."""
    if a <= 0: return im
    fo = font(f[0], max(4, int(round(f[1] * scale))))
    wtot = sum(fo.getlength(c) + track for c in s) - track if track else fo.getlength(s)
    asc, desc = fo.getmetrics(); pw, ph = int(wtot + 90), int(asc + desc + 90)
    L = Image.new("L", (pw, ph), 0); d = ImageDraw.Draw(L)
    if track:
        x = 45
        for c in s: d.text((x, 45), c, font=fo, fill=255); x += fo.getlength(c) + track
    else: d.text((45, 45), s, font=fo, fill=255)
    m = np.asarray(L, np.float32) / 255
    cx = {"l": -45, "m": -pw / 2, "r": -pw + 45}[anchor[0]]; x0, y0 = int(xy[0] + cx), int(xy[1] - ph / 2)
    X0, Y0, X1, Y1 = max(x0, 0), max(y0, 0), min(x0 + pw, W), min(y0 + ph, H)
    if X1 <= X0 or Y1 <= Y0: return im
    sl = (slice(Y0 - y0, Y1 - y0), slice(X0 - x0, X1 - x0)); R = im[Y0:Y1, X0:X1]
    if shadow:
        sm = np.clip(cv2.GaussianBlur(m, (0, 0), blur) * 1.7, 0, 1)[sl][..., None] * shadow * a; R *= 1 - sm
    mm = m[sl][..., None] * a; R *= 1 - mm; R += np.float32(col[::-1]) * mm
    return im
def label(im, s, t0, t, y=270):
    a = ease((t - t0) / .3)
    if a > 0:
        cv2.rectangle(im, (64, y - 20), (70, y + 20), tuple(float(c) for c in LAVA[::-1]), -1)
        text(im, s, (86, y), ("label", 44), (240, 240, 240), a, "lm", blur=8, shadow=.9)
    return im

# ---------------------------------------------------------------- assets
def clip(path, x, y, w, h, ss=0, dur=30, fps=FPS, ow=W, oh=H):
    raw = sh("ffmpeg", "-v", "error", "-ss", ss, "-t", dur, "-i", path, "-vf",
             f"crop={w}:{h}:{x}:{y},scale={ow}:{oh}:flags=lanczos,fps={fps}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-")
    return np.frombuffer(raw, np.uint8).reshape(-1, oh, ow, 3)
def probe(p):
    s = json.loads(sh("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration", "-of", "json", p))
    return s["streams"][0]["width"], s["streams"][0]["height"], float(s["format"]["duration"])

SEG, VO, TOTAL = voice()
N = int(round(TOTAL * FPS))
json.dump(dict(total=TOTAL, seg=SEG), open(O / "timing.json", "w"), indent=1)
print(f"length {TOTAL:.2f}s", {k: round(v['t'], 2) for k, v in SEG.items()})

vw, vh, vd = probe(A / "sea.ogv")
SEA = clip(A / "sea.ogv", int(vw * .30), 0, int(vh * .86 * 9 / 16), int(vh * .86), 0, vd, 30)
kw, kh, kd = probe(A / "kanlaon.webm")
KAN = clip(A / "kanlaon.webm", int(kw * .235), int(kh * .032), int(kh * .80 * 9 / 16), int(kh * .80), 0, kd, 30)
gw, gh, gd = probe(A / "tonga.mp4")
TON = clip(A / "tonga.mp4", 0, 0, gw, gh, 0, gd, 15, 1080, 1080)
LITHO = cv2.imread(str(A / "litho.jpg")); MAPS = cv2.imread(str(A / "maps.jpg")); BARO = cv2.imread(str(A / "barograph.jpg"))
MAPS = cv2.resize(MAPS, (2940, 1743)); BARO = cv2.resize(BARO, (4879, 3312)); LITHO = cv2.resize(LITHO, (2726, 3468))
print("clips", len(SEA), len(KAN), len(TON))

# old map as light ink on deep navy; ghost of the lost land in lava
def ink(im):
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    return np.clip((.92 - g) / .7, 0, 1)
NAVY, INK = np.float32([34, 22, 14]), np.float32([196, 226, 240])
INKM = ink(MAPS); BEF = INKM[40:1700, 90:1420]; SHIFT = 1440; AFT = INKM[40:1700, 90 + SHIFT:1420 + SHIFT]
OLD = [(345,105),(560,110),(585,215),(740,275),(790,290),(805,370),(870,470),(940,500),(950,600),(980,655),(960,690),(985,740),(940,795),(870,850),(830,910),(790,920),(700,925),(570,920),(550,850),(495,790),(460,770),(470,690),(430,655),(435,595),(455,590),(425,530),(425,470),(360,435),(360,380),(405,340),(400,280),(385,250),(350,275),(300,265),(285,220),(300,180),(375,190),(380,130)]
def old_island():                                   # outline traced from the 1884 "before" map
    c = np.int32([(380 + x / 2 - 90, 1130 + y / 2 - 40) for x, y in OLD]); f = np.zeros(BEF.shape, np.float32)
    cv2.fillPoly(f, [c], .34, cv2.LINE_AA); cv2.polylines(f, [c], True, 1., 6, cv2.LINE_AA); return f
GHOST = old_island()

# world map
def land():
    t = json.load(open(A / "land-50m.json")); s, tr = t["transform"]["scale"], t["transform"]["translate"]
    arcs = []
    for a in t["arcs"]:
        p = np.cumsum(np.array(a, float), 0) * s + tr; arcs.append(p)
    polys = []
    for g in t["objects"]["land"]["geometries"]:
        for poly in (g["arcs"] if g["type"] == "MultiPolygon" else [g["arcs"]]):
            polys.append(np.concatenate([arcs[i] if i >= 0 else arcs[~i][::-1] for i in poly[0]]))
    return polys
LON0, LON1, PPD = 40., 128., 34.
MW = int((LON1 - LON0) * PPD); LAT1 = 45.; MH = int(100 * PPD)
def ll(lon, lat): return ((lon - LON0) * PPD, (LAT1 - lat) * PPD)
WM = np.zeros((MH, MW, 3), np.float32); WM[:] = (30, 19, 11)
for g in range(-50, 50, 10): cv2.line(WM, (0, int(ll(0, g)[1])), (MW, int(ll(0, g)[1])), (46, 32, 20), 2)
for g in range(40, 130, 10): cv2.line(WM, (int(ll(g, 0)[0]), 0), (int(ll(g, 0)[0]), MH), (46, 32, 20), 2)
PL = [np.int32([ll(*q) for q in p]) for p in land() if np.ptp(p[:, 0]) < 200]
cv2.fillPoly(WM, PL, (74, 58, 44)); cv2.polylines(WM, PL, True, (128, 108, 88), 3, cv2.LINE_AA)
KR, RO = np.float32(ll(105.42, -6.1)), np.float32(ll(63.43, -19.72))

# ---------------------------------------------------------------- shots
S = lambda k: SEG[k]
def sea(i): return SEA[int(i) % len(SEA)]
D_LOOP = S("loop")["next"] - (S("seven")["next"])
LOOP_I = int(round(D_LOOP * FPS))
SEA0 = LOOP_I + 4                                  # opening continues exactly where the ending stops

def shot_open(t, fr):
    im = window(sea(SEA0 + fr), W / 2, H / 2 - 10, W / (1.0 + .010 * t))
    im = grade(im, 1.18, .9, .03, (.97, 1.0, 1.05))
    a = ease((t + .14) / .2) * (1 - ease((t - 1.75) / .35))
    text(im, "1883", (W / 2, 660 - 14 * t), ("anton", 400), (255, 255, 255), a * .96, scale=1 + .02 * t, blur=30)
    return im
def shot_none(t, u): return np.zeros((H, W, 3), np.float32)
def shot_map(t, d):
    p = ease(t / (d * .80)); r = ease((t - .05) / .5)
    cen = RO * (1 - p) + KR * p; mid = (RO + KR) / 2
    z = ease((t - d * .62) / (d * .30)); c = cen * (1 - z) + mid * z
    w = 900 + (2060 - 900) * z
    s = W / w; im = window(WM, float(c[0]), float(c[1]) + w * .01, w, (30, 19, 11)).astype(np.float32)
    q = lambda P: (float((P[0] - c[0]) * s + W / 2), float((P[1] - c[1] - w * .01) * s + H / 2))
    a, b = q(RO), q(RO * (1 - p) + KR * p); lava = tuple(float(v) for v in LAVA[::-1])
    glow = np.zeros((H, W, 3), np.float32)
    n = 26
    for i in range(n):
        if i % 2 == 0:
            P0 = RO + (KR - RO) * p * i / n; P1 = RO + (KR - RO) * p * (i + 1) / n
            cv2.line(im, tuple(map(int, q(P0))), tuple(map(int, q(P1))), (235, 235, 235), 5, cv2.LINE_AA)
    if p > .9:
        for j in range(4):
            ph = ((t * .75 + j / 4) % 1); rad = int(20 + 560 * ph)
            cv2.circle(glow, tuple(map(int, q(KR))), rad, tuple(v * (1 - ph) for v in lava), 6, cv2.LINE_AA)
        cv2.circle(glow, tuple(map(int, q(KR))), 60, lava, -1, cv2.LINE_AA); glow = cv2.GaussianBlur(glow, (0, 0), 7)
        im += glow * ease((p - .9) / .1); cv2.circle(im, tuple(map(int, q(KR))), 17, (255, 255, 255), -1, cv2.LINE_AA)
    cv2.circle(im, tuple(map(int, a)), 15, (255, 255, 255), -1, cv2.LINE_AA); cv2.circle(im, tuple(map(int, a)), 27, (255, 255, 255), 3, cv2.LINE_AA)
    text(im, "RODRIGUES", (a[0] + (0 if z < .5 else 20), a[1] + 66), ("label", 46), a=r, track=3)
    if p > .93: text(im, "?", (q(KR)[0], q(KR)[1] - 92), ("anton", 120), LAVA, ease((p - .93) / .07))
    m = ease((t - d * .55) / .35)
    text(im, "ALMOST", (W / 2, 430), ("label", 62), a=m, track=8)
    text(im, "3,000 MILES", (W / 2, 560), ("anton", 200), a=m, scale=1.08 - .08 * out3((t - d * .55) / .4))
    return im
def shot_name(t, d):
    p = out3(t / (d + .3)); w = 1750 - 560 * p
    im = grade(window(LITHO, 1235 - 90 * p, 1500 + 560 * p, w), 1.12, 1.15, -.03)
    label(im, "PRINT, 1888. SHOWS MAY 1883", .15 if t > 0 else 0, t)
    return im
def shot_blast(t, d):
    hit = S("blast")["words"][-1][0] - S("blast")["t"] - .15
    i = 20 + t * FPS * 1.35
    im = KAN[min(int(i), len(KAN) - 1)]; k = max(0, t - hit)
    sk = 16 * math.exp(-k * 3.2) if t > hit else 0
    im = window(im, W / 2 + sk * math.sin(t * 71), H / 2 - 30 * t / d + sk * math.cos(t * 57), W / (1.03 + .05 * t / d + (.05 * math.exp(-k * 2.5) if t > hit else 0)))
    im = grade(im, 1.22, 1.05, -.05 + (.22 * math.exp(-k * 7) if t > hit else 0), (1.04, .99, .93))
    a = ease((t - .1) / .25)
    text(im, "AUGUST 27, 1883", (W / 2, 420), ("anton", 128), a=a, scale=1.05 - .05 * out3(t / .5))
    label(im, "FILE FOOTAGE: KANLAON, PHILIPPINES, 2025", 0, t + .3)
    return im
def shot_island(t, d):
    w0 = S("island")["words"]; flip = w0[4][0] - S("island")["t"]           # "fell"
    m = ease((t - flip) / .9); z = 850 - 70 * ease(t / d); cx, cy = 650, 1370
    f = lambda M: window(M, cx, cy + z * .05, z, 0.)[..., None]
    b, a = f(BEF), f(AFT)
    im = NAVY + (INK - NAVY) * (b * (1 - m) + a * m)
    ghost = f(GHOST) * m * (1 - .6 * np.clip(a, 0, 1)); im = im * (1 - ghost) + np.float32(LAVA[::-1]) * ghost
    im = NAVY + (im - NAVY) * TOPF
    text(im, "BEFORE", (W / 2, 430), ("anton", 190), a=1 - ease((t - flip) / .3), scale=1.05 - .05 * out3(t / .35))
    text(im, "AFTER", (W / 2, 430), ("anton", 190), LAVA, ease((t - flip - .2) / .3))
    label(im, "MAPS PUBLISHED IN 1884", 0, t + .3)
    return im
def shot_dead(t, d, fr):
    im = window(sea(60 + fr * .55), W / 2, H / 2, W / (1.18 + .012 * t))
    im = grade(im, 1.1, .35, -.10, (.95, 1, 1.05)) * (.85 * ease(t / .5 + .35))
    wd = [w for w in S("dead")["words"] if "36" in w[2]][0][0] - S("dead")["t"]
    a = ease((t - wd) / .3)
    text(im, "36,000", (W / 2, 640), ("anton", 330), a=a, blur=26); text(im, "MORE THAN", (W / 2, 420), ("label", 64), a=a, track=8)
    e = S("dead")["d"] + .55
    return im * (1 - ease((t - e) / .45))
GLOBE = np.clip(536 - np.hypot(*np.mgrid[-540:540, -540:540].astype(np.float32)), 0, 3)[..., None] / 3   # keep the globe, drop the burnt-in clock and scale
def shot_tonga(t, d):
    fr = 4 + t / (d + .15) * (len(TON) - 8); i = min(int(fr), len(TON) - 2); q = fr - i if i < len(TON) - 2 else 0
    g = cv2.addWeighted(TON[i], 1 - q, TON[i + 1], q, 0)
    im = window(cv2.convertScaleAbs(g * GLOBE), 540, 540 + 10, 1080 / (.93 + .20 * ease(t / d)), (0, 0, 0))
    im = grade(im, 1.25, .75, -.02, (1.0, .98, .95)) * ease(t / .25 + .1)
    label(im, "SATELLITE VIEW: TONGA ERUPTION, 2022. NASA", 0, t)
    return im
def baro(cx, cy, w): return grade(window(BARO, cx, cy, w), 1.18, .8, -.10, (1.04, .99, .92))
def shot_baro(t, d):
    p = ease(t / d); im = baro(1720 - 220 * p, 1640 - 120 * p, 1700 - 640 * p)
    label(im, "A BAROGRAPH, THE KIND OF INSTRUMENT USED", 0, t); return im
def shot_pass(n):
    pos = [(1460, 1440, 860), (1380, 1420, 660), (1300, 1400, 480)][n]
    def f(t, d):
        im = baro(pos[0] + 30 * t, pos[1], pos[2] * (1 - .05 * t))
        text(im, str(n + 1), (W / 2, 640), ("anton", 620), a=ease(t / .10), scale=1.12 - .12 * out3(t / .28), blur=40); return im
    return f
HRS = [.35, 1.05, 1.80, 2.50, 3.25, 3.95, 4.65]
def shot_seven(t, d):
    im = np.zeros((H, W, 3), np.float32); im[:] = NAVY; X0, X1, Y = 96, W - 96, 860
    for i in range(6):
        x = int(X0 + (X1 - X0) * i / 5); cv2.line(im, (x, 560), (x, 1090), (62, 46, 34), 2)
        if i < 5: text(im, f"DAY {i + 1}", (x + (X1 - X0) / 10, 1130), ("label", 40), (190, 190, 190), shadow=0)
    for y in range(560, 1091, 106): cv2.line(im, (X0, y), (X1, y), (50, 36, 26), 1)
    xs = np.arange(X0, X1); day = (xs - X0) / (X1 - X0) * 5
    ys = 6 * np.sin(day * 5.1) + 4 * np.sin(day * 13.7)
    for i, h in enumerate(HRS):
        u = (day - h) / .045; ys = ys - (230 * .86 ** i) * np.exp(-u * u) + (120 * .86 ** i) * np.exp(-(u - 2.0) ** 2)
    p = min(max(t - .1, 0) / (d * .78), 1); n = max(2, int(len(xs) * p))
    pts = np.int32(np.stack([xs[:n], Y + ys[:n]], 1)); g = np.zeros_like(im); lava = tuple(float(v) for v in LAVA[::-1])
    cv2.polylines(g, [pts], False, lava, 12, cv2.LINE_AA); im += cv2.GaussianBlur(g, (0, 0), 12) * .8
    cv2.polylines(im, [pts], False, (225, 235, 255), 6, cv2.LINE_AA); cv2.circle(im, tuple(int(v) for v in pts[-1]), 12, (255, 255, 255), -1, cv2.LINE_AA)
    c = sum(1 for h in HRS if day[n - 1] >= h); last = ([0] + [h for h in HRS if day[n - 1] >= h])[-1]
    if c: text(im, str(c), (W / 2 - 150, 380), ("anton", 300), LAVA if c == 7 else (255, 255, 255), scale=1.0 + .12 * math.exp(-(day[n - 1] - last) * 9)); text(im, "TIMES" if c > 1 else "TIME", (W / 2 + 90, 400), ("anton", 130))
    label(im, "ILLUSTRATION, NOT ORIGINAL DATA", 0, t + .3, 1220)
    return im
def shot_loop(t, fr):
    im = window(sea(SEA0 - LOOP_I + fr), W / 2, H / 2 - 10, W)
    return grade(im, 1.18, .9, .03, (.97, 1.0, 1.05)) * (ease(t / .3) * .75 + .25)

PLAN = [("guns", lambda t, d, f: shot_open(t, f)), ("none", lambda t, d, f: shot_none(t, d)), ("map", lambda t, d, f: shot_map(t, d)),
        ("name", lambda t, d, f: shot_name(t, d)), ("blast", lambda t, d, f: shot_blast(t, d)), ("island", lambda t, d, f: shot_island(t, d)),
        ("dead", lambda t, d, f: shot_dead(t, d, f)), ("still", lambda t, d, f: shot_tonga(t, S("wave")["next"] - S("still")["t"] + 2)),
        ("instr", None), ("pass1", lambda t, d, f: shot_pass(0)(t, d)), ("pass2", lambda t, d, f: shot_pass(1)(t, d)),
        ("pass3", lambda t, d, f: shot_pass(2)(t, d)), ("seven", lambda t, d, f: shot_seven(t, d)), ("loop", lambda t, d, f: shot_loop(t, f))]
START = [0.0] + [S(k)["t"] - .04 for k, _ in PLAN[1:]]
but = next(w for w in S("instr")["words"] if w[2] == "but")[0] - .06      # cut on "but"
SHOTS = []
for i, (k, fn) in enumerate(PLAN):
    e = START[i + 1] if i + 1 < len(PLAN) else TOTAL
    if k == "instr":
        t0 = S("still")["t"] - .04; dd = but - t0
        SHOTS[-1] = (SHOTS[-1][0], but, lambda t, d, f: shot_tonga(t, d))
        SHOTS.append((but, e, lambda t, d, f: shot_baro(t, d)))
    else: SHOTS.append((START[i], e, fn))
SKIPCAP = {"none"}

# captions: up to 3 words, active word in lava
CH = []
for k, _, _ in LINES:
    cur = []
    for w in SEG[k]["words"]:
        cur.append(w); n = sum(len(x[2]) for x in cur)
        if len(cur) >= (2 if k == 'none' else 3) or n > 15 or w[2][-1] in ",.": CH.append((k, cur)); cur = []
    if cur: CH.append((k, cur))
def captions(im, t):
    for i, (k, ws) in enumerate(CH):
        end = CH[i + 1][1][0][0] if i + 1 < len(CH) else TOTAL - .05
        end = min(end, ws[-1][1] + .45)
        if ws[0][0] - .03 <= t < end:
            toks = [w[2].rstrip(".,").upper() for w in ws]
            if k == "none":
                big = "GUNS" in toks
                return text(im, " ".join(toks), (W / 2, 900), ("anton", 230 if big else 150), LAVA if big else (255, 255, 255), scale=1.08 - .08 * out3((t - ws[0][0]) / .2))
            if any("36" in x for x in toks): return im      # the big number already says it
            fo, sp = ("anton", 104), 26; ff = font(*fo); wd = [ff.getlength(x) for x in toks]; tot = sum(wd) + sp * (len(toks) - 1)
            sc = min(1, 940 / tot); x = W / 2 - tot * sc / 2; act = max([j for j, w in enumerate(ws) if w[0] - .03 <= t] or [0])
            pop = 1.06 - .06 * out3((t - ws[0][0] + .03) / .14)
            for j, tk in enumerate(toks):
                text(im, tk, (x + wd[j] * sc / 2, 1340), fo, LAVA if j == act else (255, 255, 255), scale=sc * pop, blur=12, shadow=.85); x += (wd[j] + sp) * sc
            return im
    return im

# ---------------------------------------------------------------- sound
def tone_env(n, a, r): t = np.arange(n) / SR; return np.minimum(1, t / a) * np.exp(-t / r)
def lp(x, fc):
    X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / SR); return np.fft.irfft(X / (1 + (f / fc) ** 4), len(x))
def hp(x, fc):
    X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / SR); return np.fft.irfft(X * (f / fc) ** 4 / (1 + (f / fc) ** 4), len(x))
def norm(x): return x / (np.abs(x).max() + 1e-9)
def boom(length=3.5, f0=62, dist=0.):
    n = int(length * SR); t = np.arange(n) / SR; r = np.random.default_rng(int(f0))
    b = np.sin(2 * np.pi * np.cumsum(f0 * np.exp(-t * 1.5) + 26) / SR) * np.exp(-t * 1.6)
    nz = norm(lp(r.standard_normal(n), 420 if not dist else 150)) * np.exp(-t * (2.2 if not dist else 3)); return norm(b + .8 * nz) * np.minimum(1, t / (.004 + dist))
def mixat(tr, x, t, g):
    i = int(t * SR); j = min(i + len(x), len(tr))
    if i >= 0 and j > i: tr[i:j] += x[:j - i] * g
def soundtrack():
    n = len(VO); t = np.arange(n) / SR; r = np.random.default_rng(2); fx = np.zeros(n)
    amb = norm(lp(hp(r.standard_normal(n), 120), 900)) * (.55 + .45 * np.sin(2 * np.pi * t * round(TOTAL / 6.5) / TOTAL))   # loops cleanly
    sea_on = np.full(n, .0); st = lambda k: S(k)["t"]
    def region(a, b, g, f=.15):
        w = np.clip((t - a) / f + 1, 0, 1) * np.clip((b - t) / f + 1, 0, 1); np.maximum(sea_on, g * w, out=sea_on)
    region(0, st("none") - .20, .16, .06); region(st("dead"), S("dead")["end"] + .5, .13, .5); region(st("loop"), TOTAL, .16, .3)
    fx += amb * sea_on
    dr = sum(np.sin(2 * np.pi * f * t + i) * (.6 + .4 * np.sin(2 * np.pi * (.05 + .02 * i) * t + i)) / (i + 1) for i, f in enumerate([49, 73.4, 98, 116.5, 147]))
    on = np.clip((t - st("map")) / .8, 0, 1) * (1 - np.clip((t - st("dead") + .35) / .35, 0, 1)) + np.clip((t - st("still")) / .8, 0, 1) * (1 - np.clip((t - st("loop") + .5) / 1.1, 0, 1))
    grow = 1 + .5 * np.clip((t - st("pass1")) / (st("loop") - st("pass1")), 0, 1)
    fx += norm(dr) * on * grow * .15
    g = S("guns")["words"]; hv = [w for w in g if w[2].startswith("heavy")][0][0]
    mixat(fx, boom(2.2, 48, .05), max(.55, 0), .42); mixat(fx, boom(2.2, 52, .05), hv - .05, .50); mixat(fx, boom(1.8, 46, .05), hv + .42, .42)
    cut = st("none") - .12; fx[int(cut * SR):int((st("map") - .02) * SR)] *= np.linspace(1, 0, int((st("map") - .02) * SR) - int(cut * SR)) ** 6
    a, b = st("map"), S("map")["end"]; m = int((b - a) * SR); tt = np.arange(m) / SR
    mixat(fx, norm(np.sin(2 * np.pi * np.cumsum(70 + 90 * (tt / tt[-1]) ** 2) / SR)) * (tt / tt[-1]) ** 2, a, .14)
    mixat(fx, boom(3.0, 58), st("name") - .02, .5)
    mixat(fx, boom(4.6, 70), S("blast")["words"][-1][0] - .15, .95); mixat(fx, boom(4.0, 60, .08), S("blast")["words"][-1][0] + .75, .4)
    mixat(fx, boom(3.0, 50, .03), S("island")["words"][4][0], .40)
    mixat(fx, boom(2.6, 44, .03), st("still"), .45)
    tick = norm(hp(np.random.default_rng(9).standard_normal(int(.05 * SR)), 1800)) * np.exp(-np.arange(int(.05 * SR)) / SR / .006)
    for k in ("pass1", "pass2", "pass3"): mixat(fx, tick, st(k) - .02, .30); mixat(fx, boom(1.4, 56), st(k) - .02, .42)
    s0, s1 = next(s for s in SHOTS if abs(s[0] - (st("seven") - .04)) < 1e-6)[:2]; d = s1 - s0
    for i, h in enumerate(HRS): mixat(fx, tick, s0 + .1 + h / 5 * d * .78, .24); mixat(fx, boom(1.0, 60 + 4 * i), s0 + .1 + h / 5 * d * .78, .26)
    v = VO.astype(np.float64); env = np.sqrt(np.maximum(lp(v ** 2, 6), 0)); duck = 1 - .45 * np.clip(env / .05, 0, 1)
    k = max(1, int(.02 * SR)); fx[-k:] *= np.linspace(1, 1, k)
    L = v * 1.0 + fx * duck; Rr = v * 1.0 + np.roll(fx, int(.011 * SR)) * duck
    st2 = np.stack([L, Rr], 1); st2 = np.tanh(st2 * 1.15) / np.tanh(1.15) if np.abs(st2).max() > 1 else st2
    w = wave.open(str(O / "mix.wav"), "wb"); w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes((np.clip(st2, -1, 1) * 32000).astype("<i2").tobytes()); w.close()

# ---------------------------------------------------------------- run
def frame(i):
    t = i / FPS; a, b, fn = next((s for s in SHOTS if s[0] <= t < s[1]), SHOTS[-1])
    im = fn(t - a, b - a, i - int(math.ceil(a * FPS - 1e-6))); im = np.ascontiguousarray(im, np.float32)
    im *= VIG
    dark = im.max() < 1
    if not dark: im *= LOW
    im = captions(im, t)
    return np.clip(im + (0 if dark else GRAIN[i % 6]), 0, 255).astype(np.uint8)

def cover():
    im = grade(window(LITHO, 1180, 1960, 1500), 1.16, 1.2, -.04); im = np.ascontiguousarray(im, np.float32) * VIG
    text(im, "THEY HEARD", (W / 2, 560), ("anton", 215), blur=34, shadow=.95); text(im, "GUNS.", (W / 2, 840), ("anton", 330), blur=34, shadow=.95)
    cv2.imwrite(str(O / "cover.jpg"), np.clip(im, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 93])

if __name__ == "__main__":
    if "--still" in sys.argv:
        ts = [float(x) for x in sys.argv[sys.argv.index("--still") + 1].split(",")]
        for x in ts: cv2.imwrite(str(O / f"s_{x:05.2f}.jpg"), frame(int(x * FPS)))
        cover(); raise SystemExit
    soundtrack(); cover()
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(O / "mix.wav"),
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000", "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-maxrate", "5000k", "-bufsize", "10M", "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{N / FPS:.4f}", str(O / "krakatoa.mp4")], stdin=subprocess.PIPE)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        for s in range(0, N, 32):
            for fr in ex.map(frame, range(s, min(s + 32, N))): p.stdin.write(fr.tobytes())
    p.stdin.close(); assert p.wait() == 0
    print("done", N, "frames")
