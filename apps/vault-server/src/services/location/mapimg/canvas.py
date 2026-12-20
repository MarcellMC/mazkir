"""The map canvas: themes, the base map, street names and the furniture around a route.

Ported from the prototype's viz.py. Cairo draws the geometry, Pillow the text. Boxes are
Mercator boxes in unit-sphere radians (see roads.merc). Nothing here logs a position.
"""

from __future__ import annotations

import io
import logging
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import cairo
from PIL import Image, ImageDraw

from .fonts import font, has_hebrew
from .roads import MAJOR, ROADS, box_metres, inv_merc, kind, merc

log = logging.getLogger(__name__)

LIGHT = dict(bg=(242, 239, 233), park=(205, 230, 190), water=(170, 211, 223), building=(224, 219, 211),
             casing=(208, 201, 191), road=(255, 255, 255), major=(255, 240, 200), path=(200, 190, 180),
             rail=(175, 175, 175), text=(105, 100, 95), halo=(255, 255, 255))
DARK = dict(bg=(24, 27, 33), park=(30, 44, 36), water=(26, 40, 56), building=(34, 38, 46),
            casing=(24, 27, 33), road=(52, 57, 68), major=(70, 74, 86), path=(44, 48, 58),
            rail=(60, 60, 66), text=(140, 145, 155), halo=(24, 27, 33))
THEMES = {"light": LIGHT, "dark": DARK}


def haversine(a0, b0, a1, b1):
    R = 6371000
    p0, p1 = math.radians(a0), math.radians(a1)
    dp, dl = p1 - p0, math.radians(b1 - b0)
    return 2 * R * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p0) * math.cos(p1) * math.sin(dl / 2) ** 2))


def moving(pts, stops):
    """Points while stopped collapse into the stop: no GPS scribble at a stop."""
    win = [(datetime.fromisoformat(s["start"]), datetime.fromisoformat(s["end"]), s) for s in stops]
    out, done = [], set()
    for t, la, ln, acc in pts:
        hit = next((w for w in win if w[0] <= t <= w[1]), None)
        if hit:
            if hit[2]["id"] not in done:
                done.add(hit[2]["id"]); out.append((t, hit[2]["lat"], hit[2]["lng"], 5))
            continue
        out.append((t, la, ln, acc))
    return out


def box_for(coords, pad=0.15, min_m=300):
    xs, ys = zip(*(merc(a, b) for a, b in coords))
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    lat_c = inv_merc(cx, cy)[0]
    min_h = min_m / 2 / (6378137 * math.cos(math.radians(lat_c)))
    h = max(max(xs) - min(xs), max(ys) - min(ys), 2 * min_h) / 2 * (1 + 2 * pad)
    return (cx - h, cy - h, cx + h, cy + h)


class Canvas:
    def __init__(self, box, size=1280, theme=LIGHT, tz="UTC"):
        self.box, self.size, self.T = box, size, theme
        self.k = size / (box[2] - box[0])
        self.surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        self.cr = cairo.Context(self.surf)
        self.cr.set_line_join(cairo.LINE_JOIN_ROUND); self.cr.set_line_cap(cairo.LINE_CAP_ROUND)
        self.zoom = max(0.45, min(1.6, 1400 / box_metres(box)))  # road width scale by map size
        self.ticks = []          # (x, y, datetime): clock ticks along the route
        self.route = ()
        self.tz = tz
        self.n_labels = 0
        self.label_boxes = []    # boxes of the street names placed
        self.furniture = {}      # named boxes labels must avoid (legend, title, ...)

    def px(self, lat, lng):
        x, y = merc(lat, lng)
        return (x - self.box[0]) * self.k, (self.box[3] - y) * self.k

    def rgb(self, c, a=1.0):
        self.cr.set_source_rgba(c[0] / 255, c[1] / 255, c[2] / 255, a)

    def path(self, pts, close=False):
        cr = self.cr; cr.new_path()
        for i, (a, b) in enumerate(pts):
            x, y = self.px(a, b)
            (cr.move_to if i == 0 else cr.line_to)(x, y)
        if close: cr.close_path()

    def base(self, feats):
        T, cr = self.T, self.cr
        self.rgb(T["bg"]); cr.paint()
        groups = {"park": [], "water": [], "building": [], "road": [], "rail": []}
        for t, p, closed in feats:
            k = kind(t, closed)
            if k: groups[k].append((t, p, closed))
        for t, p, c in groups["park"]:
            self.path(p, True); self.rgb(T["park"]); cr.fill()
        for t, p, c in groups["water"]:
            self.path(p, c)
            if c: self.rgb(T["water"]); cr.fill()
            else: self.rgb(T["water"]); cr.set_line_width(4 * self.zoom); cr.stroke()
        for t, p, c in groups["building"]:
            self.path(p, True); self.rgb(T["building"]); cr.fill()
        for t, p, c in groups["rail"]:
            self.path(p); self.rgb(T["rail"]); cr.set_line_width(1.6 * self.zoom); cr.stroke()
        roads = sorted(groups["road"], key=lambda r: ROADS[r[0]["highway"]])
        for t, p, c in roads:
            w = ROADS[t["highway"]]
            if w >= 4:
                self.path(p); self.rgb(T["casing"]); cr.set_line_width((w + 1.5) * self.zoom); cr.stroke()
        for t, p, c in roads:
            hw = t["highway"]; w = ROADS[hw]
            col = T["major"] if hw in MAJOR else T["path"] if w < 2 else T["road"]
            self.path(p); self.rgb(col); cr.set_line_width(max(0.8, w * self.zoom)); cr.stroke()

    # ---- text (Pillow) ----
    def _street_names(self, img, feats, avoid=(), route=(), limit=None):
        """One label per street name, on a straight-enough run of the street that is fully inside the map
        and clear of other labels and of the map's own furniture (legend, title, stops, scale bar).
        Pieces of one street (OSM splits them) are chained first, so a run can cross a join.
        Streets the route follows go first, then the bigger roads, then the longer ones."""
        S, M = self.size, 18
        fs = max(13, round(S / 56))                       # ~23 px on a 1280 px map: readable on a phone
        placed = [tuple(b) for b in avoid]
        cells = {(int(x // 24), int(y // 24)) for x, y in (self.px(a, b) for a, b in route)}
        def on_route(q): return any((int(x // 24) + dx, int(y // 24) + dy) in cells
                                    for x, y in q[::2] for dx in (-1, 0, 1) for dy in (-1, 0, 1))
        by_name = {}
        for t, p, c in feats:
            hw = t.get("highway"); nm = t.get("name:en") or t.get("name")
            if not nm or hw not in ROADS or ROADS[hw] < 4 or len(p) < 2:
                continue
            g = by_name.setdefault(nm, {"rank": 0, "lines": []})
            g["rank"] = max(g["rank"], ROADS[hw]); g["lines"].append([tuple(x) for x in p])
        def chain(lines):                                 # join pieces that meet end to end
            lines = [l[:] for l in lines]; out = []
            while lines:
                cur = lines.pop(); grown = True
                while grown:
                    grown = False
                    for i, l in enumerate(lines):
                        if l[0] == cur[-1]: cur += l[1:]
                        elif l[-1] == cur[-1]: cur += l[-2::-1]
                        elif l[-1] == cur[0]: cur = l[:-1] + cur
                        elif l[0] == cur[0]: cur = l[:0:-1] + cur
                        else: continue
                        lines.pop(i); grown = True; break
                out.append(cur)
            return out
        def inside(x, y): return M < x < S - M and M < y < S - M
        def thin(q):                                      # drop points closer than 6 px: dense ways stay cheap
            out = [q[0]]
            for pt in q[1:-1]:
                if math.dist(pt, out[-1]) >= 6: out.append(pt)
            return out + [q[-1]] if len(q) > 1 else out
        def runs(q):                                      # (chord length, a, b) for each straight-enough run
            out = []
            for i in range(len(q) - 1):
                if not inside(*q[i]): continue
                for j in range(i + 1, min(len(q), i + 60)):   # bounded, so a long street stays fast
                    if not inside(*q[j]): break
                    (x0, y0), (x1, y1) = q[i], q[j]; L = math.dist(q[i], q[j])
                    if L < 1: continue
                    dev = max((abs((x1 - x0) * (y0 - y) - (x0 - x) * (y1 - y0)) / L for x, y in q[i + 1:j]), default=0)
                    if dev > max(6, fs * 0.35): break
                    out.append((L, q[i], q[j]))
            return out
        def clash(b): return any(b[0] < o[2] and o[0] < b[2] and b[1] < o[3] and o[1] < b[3] for o in placed)
        order = []
        for nm, g in by_name.items():
            qs = [thin([self.px(a, b) for a, b in l]) for l in chain(g["lines"])]
            vis = sum(math.dist(q[i], q[i + 1]) for q in qs for i in range(len(q) - 1) if inside(*q[i]))
            order.append((-(any(on_route(q) for q in qs) if cells else 0), -g["rank"], -vis, nm, qs))
        order.sort(key=lambda r: r[:3])
        n = 0
        for *_, nm, qs in order:
            if limit and n >= limit: break
            fnt = font(fs, bold=False, text=nm) if has_hebrew(nm) else font(fs, bold=False)
            dd = ImageDraw.Draw(img); tw = dd.textlength(nm, font=fnt) + 10
            cands = sorted((r for q in qs for r in runs(q) if r[0] >= tw + 8), key=lambda r: -r[0])
            for L, (x0, y0), (x1, y1) in cands:
                mx, my = (x0 + x1) / 2, (y0 + y1) / 2
                ang = math.degrees(math.atan2(-(y1 - y0), x1 - x0))
                ang = ang - 180 if ang > 90 else ang + 180 if ang < -90 else ang
                a = math.radians(ang); h = fs + 8
                hw_, hh = (abs(math.cos(a)) * tw + abs(math.sin(a)) * h) / 2, (abs(math.sin(a)) * tw + abs(math.cos(a)) * h) / 2
                box = (mx - hw_, my - hh, mx + hw_, my + hh)
                if clash(box): continue
                lab = Image.new("RGBA", (int(tw), h + 4), (0, 0, 0, 0))
                ImageDraw.Draw(lab).text((tw / 2, (h + 4) / 2), nm, font=fnt, fill=self.T["text"], anchor="mm",
                                         stroke_width=3, stroke_fill=self.T["bg"] if self.T is DARK else (255, 255, 255))
                lab = lab.rotate(ang, expand=True, resample=Image.BICUBIC)
                img.paste(lab, (int(mx - lab.width / 2), int(my - lab.height / 2)), lab)
                placed.append(box); self.label_boxes.append(box); n += 1
                break
        self.n_labels = n

    def to_pil(self):
        self.surf.flush()
        return Image.frombuffer("RGBA", (self.size, self.size), bytes(self.surf.get_data()), "raw", "BGRA",
                                self.surf.get_stride(), 1).convert("RGB")

    def finish(self, stops=(), legend=None, title=None, focus=None, pins=(), feats=None) -> bytes:
        img = self.to_pil(); d = ImageDraw.Draw(img)
        if feats is not None:
            S = self.size
            self.furniture = {"scale": (0, S - 80, 320, S), "credit": (S - 140, S - 28, S, S)}
            if legend: self.furniture["legend"] = (0, 0, 266, 46 + 24 * len(legend))
            if title:
                self.furniture["title"] = (S - 40 - d.textlength(title, font=font(22, text=title)) - 16, 0, S, 72)
            for i, st in enumerate(stops):
                x, y = self.px(st["lat"], st["lng"]); self.furniture[f"stop{i}"] = (x - 34, y - 26, x + 34, y + 44)
            for i, (letter, name, lat, lng) in enumerate(pins):
                x, y = self.px(lat, lng); self.furniture[f"pin{i}"] = (x - 16, y - 16, x + 24 + 9 * len(name), y + 16)
            try:
                self._street_names(img, feats, list(self.furniture.values()), self.route, 14 if legend else None)
            except Exception as e:                      # a map without street names beats no map
                log.warning("street names skipped: %s", type(e).__name__)
                self.n_labels = 0
            d = ImageDraw.Draw(img)
        for letter, name, lat, lng in pins:  # lettered places on a stop view
            x, y = self.px(lat, lng)
            d.ellipse([x - 12, y - 12, x + 12, y + 12], fill=(20, 110, 120), outline="white", width=2)
            d.text((x, y + 1), letter, font=font(15), fill="white", anchor="mm")
            d.text((x + 17, y), name, font=font(15, text=name), fill=(20, 110, 120), anchor="lm",
                   stroke_width=4, stroke_fill="white")
        if self.ticks:  # clock ticks: a tiny dot and the time, quiet grey
            try:
                zone = ZoneInfo(self.tz)
            except Exception:
                zone = ZoneInfo("UTC")
            ft = font(12, bold=False); tc = (120, 125, 135) if self.T is DARK else (110, 105, 100)
            hal = self.T["bg"] if self.T is DARK else (255, 255, 255)
            for x, y, t in self.ticks:
                d.ellipse([x - 2.5, y - 2.5, x + 2.5, y + 2.5], fill=tc)
                d.text((x + 6, y - 6), t.astimezone(zone).strftime("%H:%M"), font=ft,
                       fill=tc, anchor="lm", stroke_width=3, stroke_fill=hal)
        # clustering on scale: stops closer than ~40 px on THIS map share one marker
        groups = []
        for s in stops:
            x, y = self.px(s["lat"], s["lng"])
            hit = [g for g in groups if any(math.hypot(px_ - x, py_ - y) < 40 for px_, py_ in g["xy"])]
            if hit:
                g = hit[0]
                for o in hit[1:]:
                    g["xy"] += o["xy"]; g["ns"] += o["ns"]; g["ids"] += o["ids"]; groups.remove(o)
                g["xy"].append((x, y)); g["ns"].append(s["n"]); g["ids"].append(s["id"])
            else:
                groups.append({"xy": [(x, y)], "ns": [s["n"]], "ids": [s["id"]]})
        groups.sort(key=lambda g: focus in g["ids"])
        red, grey = (230, 70, 50), (150, 150, 150)
        for g in groups:
            if focus in g["ids"]:  # the focused stop stands alone, wherever it is
                x, y = next(xy for xy, i in zip(g["xy"], g["ids"]) if i == focus)
            else:
                x = sum(a for a, _ in g["xy"]) / len(g["xy"]); y = sum(b for _, b in g["xy"]) / len(g["xy"])
            ns = sorted(g["ns"]); on = focus is None or focus in g["ids"]; big = focus is not None and on
            col = red if on else grey
            if len(ns) >= 3 and not big:  # a cluster: count in a bubble, range underneath
                r = 17 + 3 * math.sqrt(len(ns))
                d.ellipse([x - r - 5, y - r - 5, x + r + 5, y + r + 5], fill=None, outline=col, width=3)
                d.ellipse([x - r, y - r, x + r, y + r], fill=col, outline="white", width=3)
                d.text((x, y + 1), str(len(ns)), font=font(int(r)), fill="white", anchor="mm")
                rng = f"{ns[0]}–{ns[-1]}" if ns == list(range(ns[0], ns[-1] + 1)) else ",".join(map(str, ns))
                fs = font(13)
                tw = d.textlength(rng, font=fs)
                d.rounded_rectangle([x - tw / 2 - 6, y + r + 6, x + tw / 2 + 6, y + r + 24], radius=8, fill="white")
                d.text((x, y + r + 15), rng, font=fs, fill=col, anchor="mm")
                continue
            lab = "·".join(map(str, ns))
            fnt = font(18 if big else 14); r = 16 if big else 12
            half = max(r, d.textlength(lab, font=fnt) / 2 + 7)
            d.rounded_rectangle([x - half, y - r, x + half, y + r], radius=r, fill=col, outline="white", width=2)
            d.text((x, y + 1), lab, font=fnt, fill="white", anchor="mm")
            mins = sum(int((datetime.fromisoformat(st["end"]) - datetime.fromisoformat(st["start"])).total_seconds() // 60)
                       for st in stops if st["id"] in g["ids"] and "start" in st)
            if mins:
                txt = f"{mins // 60}h {mins % 60:02d}m" if mins >= 60 else f"{mins} min"
                d.text((x, y + r + 9), txt, font=font(12), fill=col, anchor="mm", stroke_width=3,
                       stroke_fill=self.T["bg"] if self.T is DARK else (255, 255, 255))
        if legend:
            fl = font(15, bold=False)
            h = 14 + 24 * len(legend); y0 = 16
            d.rounded_rectangle([16, y0, 250, y0 + h], radius=10, fill=(255, 255, 255))
            for i, item in enumerate(legend):
                col, txt = item[0], item[1]; w = item[2] if len(item) > 2 else 6; dashed = len(item) > 3 and item[3]
                yy = y0 + 18 + 24 * i
                if dashed:
                    for xx in range(30, 61, 8): d.ellipse([xx - 2, yy - 2, xx + 2, yy + 2], fill=col)
                else:
                    d.line([(30, yy), (60, yy)], fill=col, width=int(w))
                d.text((72, yy), txt, font=fl, fill=(50, 50, 50), anchor="lm")
        if title:
            ft = font(22, text=title)
            tw = d.textlength(title, font=ft)
            d.rounded_rectangle([self.size - tw - 40, 16, self.size - 16, 56], radius=10, fill=(255, 255, 255))
            d.text((self.size - 28, 36), title, font=ft, fill=(40, 40, 40), anchor="rm")
        m = box_metres(self.box) / self.size
        target = next(v for v in (50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000) if v / m > 120)
        bar = target / m; x0, y0 = 30, self.size - 36
        d.rectangle([x0 - 8, y0 - 26, x0 + bar + 8, y0 + 12], fill=(255, 255, 255))
        d.line([(x0, y0), (x0 + bar, y0)], fill=(60, 60, 60), width=3)
        d.text((x0, y0 - 6), f"{target // 1000} km" if target >= 1000 else f"{target} m",
               font=font(13), fill=(60, 60, 60), anchor="ls")
        d.text((self.size - 10, self.size - 8), "© OpenStreetMap", font=font(11, bold=False),
               fill=(120, 120, 120), anchor="rs")
        buf = io.BytesIO(); img.save(buf, "PNG", optimize=True)
        return buf.getvalue()
