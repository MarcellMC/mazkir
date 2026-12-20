"""The route drawn as raw GPS dots with data layered gently on top, and the two public renderers.

Ported from the prototype's fine.py. Speed: dots spread out as you go faster, and the line thickens
slightly (1.1-3.5 px). Accuracy: one faint union of the accuracy circles. Direction: small chevrons.
Time: clock ticks. Legs: light -> dark along the trip. Gaps: routed along real streets, dotted.
Curves: Chaikin smoothing. Local data only: no network, no coordinate in a log line.
"""

from __future__ import annotations

import heapq
import math
from datetime import datetime, timedelta
from pathlib import Path

import cairo

from ....config import settings
from . import roads
from .canvas import DARK, LIGHT, THEMES, Canvas, box_for, haversine, moving
from .roads import ROADS

GAP_S, GAP_M = 180, 60


def _leg_colors(dark):
    return ((150, 230, 255), (175, 80, 255)) if dark else ((120, 175, 245), (20, 45, 140))


def legend(theme):
    c0, c1 = _leg_colors(theme is DARK); mid = tuple((a + b) // 2 for a, b in zip(c0, c1))
    return [(c0, "first leg", 2), (c1, "last leg", 2), (mid, "faster = thicker", 3.5), (mid, "no data", 2, True)]


def _lerp(c0, c1, f): return tuple(int(c0[j] + (c1[j] - c0[j]) * f) for j in range(3))


def chaikin(seq, it=2):
    """seq: list of tuples (x, y, *attrs) — attrs interpolated linearly. Endpoints kept."""
    for _ in range(it):
        if len(seq) < 3:
            return seq
        out = [seq[0]]
        for a, b in zip(seq, seq[1:]):
            q = tuple(a[i] * .75 + b[i] * .25 for i in range(len(a)))
            r = tuple(a[i] * .25 + b[i] * .75 for i in range(len(a)))
            out += [q, r]
        out.append(seq[-1]); seq = out
    return seq


class Router:
    """Shortest path over the drawn streets, for stretches with no GPS points."""
    def __init__(self, feats):
        self.adj = {}
        for t, p, _ in feats:
            hw = t.get("highway")
            if hw not in ROADS or t.get("area") == "yes":
                continue
            for a, b in zip(p, p[1:]):
                d = haversine(a[0], a[1], b[0], b[1])
                self.adj.setdefault(a, []).append((b, d)); self.adj.setdefault(b, []).append((a, d))
        self.nodes = list(self.adj)

    def snap(self, lat, lng, max_m=80):
        best = min(self.nodes, key=lambda n: (n[0] - lat) ** 2 + ((n[1] - lng) * 0.85) ** 2, default=None)
        return best if best and haversine(lat, lng, *best) <= max_m else None

    def route(self, a, b):
        if not self.nodes: return None
        s, g = self.snap(*a), self.snap(*b)
        if not s or not g: return None
        straight = haversine(*a, *b)
        dist = {s: 0}; prev = {}; pq = [(0, s)]; seen = 0
        while pq and seen < 80000:
            f, u = heapq.heappop(pq); seen += 1
            if u == g: break
            du = dist[u]
            for v, w in self.adj[u]:
                nd = du + w
                if nd < dist.get(v, 1e18):
                    dist[v] = nd; prev[v] = u
                    heapq.heappush(pq, (nd + haversine(*v, *g), v))
        if g not in dist or dist[g] > 2.5 * straight + 150: return None
        path = [g]
        while path[-1] != s: path.append(prev[path[-1]])
        return [a] + path[::-1] + [b]


def draw_fine(cv, raw, stops, feats=None, ticks=True):
    """cv: Canvas. raw: [(t, lat, lng, acc)] all points of the trip. stops: trip stops."""
    cr = cv.cr; dark = cv.T is DARK
    c0, c1 = _leg_colors(dark)
    wins = [(datetime.fromisoformat(s["start"]), datetime.fromisoformat(s["end"]), s) for s in stops]
    starts = sorted(w[0] for w in wins); nlegs = len(starts) + 1
    t_first, t_last = raw[0][0], raw[-1][0]

    def legc(t): return _lerp(c0, c1, sum(1 for st in starts if st <= t) / max(1, nlegs - 1))

    # points while moving, plus one anchor per stop
    P, done = [], set()
    for t, a, b, acc in raw:
        w = next((w for w in wins if w[0] <= t <= w[1]), None)
        if w:
            if w[2]["id"] not in done:
                done.add(w[2]["id"]); P.append({"t": w[0], "lat": w[2]["lat"], "lng": w[2]["lng"], "acc": 0, "stop": True})
                P.append({"t": w[1], "lat": w[2]["lat"], "lng": w[2]["lng"], "acc": 0, "stop": True})
            continue
        P.append({"t": t, "lat": a, "lng": b, "acc": acc, "stop": False})
    if len(P) < 2:
        return

    # speed at each point (km/h over a +-2 window, ignoring gaps)
    for i in range(len(P)):
        win = P[max(0, i - 2):i + 3]
        dm = sum(haversine(x["lat"], x["lng"], y["lat"], y["lng"]) for x, y in zip(win, win[1:]))
        dt = max(1, (win[-1]["t"] - win[0]["t"]).total_seconds())
        P[i]["kmh"] = min(80, dm / dt * 3.6)

    # split into runs at gaps
    runs, gaps, cur = [], [], [P[0]]
    for a, b in zip(P, P[1:]):
        gap = (b["t"] - a["t"]).total_seconds() > GAP_S and haversine(a["lat"], a["lng"], b["lat"], b["lng"]) > GAP_M
        if gap:
            runs.append(cur); gaps.append((a, b)); cur = [b]
        else:
            cur.append(b)
    runs.append(cur)

    def fx(t): return (t - t_first).total_seconds()

    # 1. accuracy: one faint union, never a dark blob
    cr.push_group(); cr.set_operator(cairo.OPERATOR_SOURCE)
    for p in P:
        if p["stop"] or not p["acc"]: continue
        x, y = cv.px(p["lat"], p["lng"]); r = p["acc"] * cv.k / (6378137 * math.cos(math.radians(p["lat"])))
        if r < 2: continue
        cr.arc(x, y, r, 0, 2 * math.pi); cv.rgb(legc(p["t"])); cr.fill()
    cr.set_operator(cairo.OPERATOR_OVER); cr.pop_group_to_source(); cr.paint_with_alpha(0.10 if dark else 0.09)

    # 2. gaps: routed along streets when the map has a plausible way, dotted either way
    router = Router(feats) if feats else None
    for a, b in gaps:
        path = router.route((a["lat"], a["lng"]), (b["lat"], b["lng"])) if router else None
        path = path or [(a["lat"], a["lng"]), (b["lat"], b["lng"])]
        seq = chaikin([cv.px(la, ln) for la, ln in path], 2)
        cr.new_path(); cr.move_to(*seq[0][:2])
        for q in seq[1:]: cr.line_to(*q[:2])
        cv.rgb(legc(a["t"]), 0.85); cr.set_line_width(1.6); cr.set_dash([0.1, 5]); cr.stroke(); cr.set_dash([])

    # 3. runs: smoothed, thin, width from speed, colour from leg
    halo = cv.T["bg"] if dark else (255, 255, 255)
    smooth_runs = []
    for run in runs:
        seq = [(*cv.px(p["lat"], p["lng"]), fx(p["t"]), p["kmh"]) for p in run]
        seq = chaikin(seq, 3); smooth_runs.append(seq)
        for pass_ in ("halo", "line"):
            for a, b in zip(seq, seq[1:]):
                w = 1.1 + min(a[3], 45) / 45 * 2.4
                t = t_first + timedelta(seconds=a[2])
                cr.move_to(a[0], a[1]); cr.line_to(b[0], b[1])
                if pass_ == "halo": cv.rgb(halo, 0.7); cr.set_line_width(w + 2.2)
                else: cv.rgb(legc(t)); cr.set_line_width(w)
                cr.stroke()

    # 4. raw points: small dots (their spacing is the speed), skip ones closer than 3 px
    last = None
    for p in P:
        if p["stop"]: continue
        x, y = cv.px(p["lat"], p["lng"])
        if last and math.hypot(x - last[0], y - last[1]) < 3: continue
        last = (x, y)
        cr.arc(x, y, 1.9, 0, 2 * math.pi); cv.rgb(halo); cr.fill_preserve()
        cv.rgb(legc(p["t"])); cr.set_line_width(0.9); cr.stroke()

    # 5. direction: small open chevrons every ~110 px along each run
    for seq in smooth_runs:
        acc_len = 55
        for a, b in zip(seq, seq[1:]):
            seg = math.hypot(b[0] - a[0], b[1] - a[1]); acc_len += seg
            if acc_len >= 110 and seg > 0.5:
                acc_len = 0; ang = math.atan2(b[1] - a[1], b[0] - a[0])
                cr.save(); cr.translate(a[0], a[1]); cr.rotate(ang)
                cr.move_to(-3.5, -3.5); cr.line_to(1.5, 0); cr.line_to(-3.5, 3.5)
                cv.rgb(halo, 0.9); cr.set_line_width(3.2); cr.stroke_preserve()
                cv.rgb(legc(t_first + timedelta(seconds=a[2]))); cr.set_line_width(1.4); cr.stroke()
                cr.restore()

    # 6. clock ticks along the way (drawn as text by finish())
    if ticks:
        span = (t_last - t_first).total_seconds()
        step = 15 if span < 2 * 3600 else 30 if span < 5 * 3600 else 60
        t = t_first.replace(second=0, microsecond=0)
        t += timedelta(minutes=(step - t.minute % step) % step or step)
        allpts = [(t_first + timedelta(seconds=q[2]), q[0], q[1]) for seq in smooth_runs for q in seq]
        placed = []
        while t < t_last:
            near = min(allpts, key=lambda q: abs((q[0] - t).total_seconds()), default=None)
            if near and abs((near[0] - t).total_seconds()) < 240 and all(math.hypot(near[1] - a, near[2] - b) > 60 for a, b in placed):
                placed.append((near[1], near[2])); cv.ticks.append((near[1], near[2], t))
            t += timedelta(minutes=step)


# ---------- public renderers ----------
def _norm(points):
    """(t, lat, lng) or (t, lat, lng, accuracy_m) -> (t, lat, lng, accuracy_m), time-ordered."""
    out = [(p[0], p[1], p[2], p[3] if len(p) > 3 and p[3] else 10) for p in points]
    out.sort(key=lambda p: p[0])
    return out


def _info(info, cv):
    if info is not None:
        info["labels"] = cv.n_labels
        info["boxes"] = list(cv.label_boxes)
        info["furniture"] = dict(cv.furniture)


def render_trip(db: Path, points, stops, *, title: str, theme: str = "light", tz: str | None = None,
                info: dict | None = None) -> bytes:
    th = THEMES.get(theme, LIGHT)
    raw = _norm(points)
    if not raw:
        raise ValueError("no points")
    box = box_for([p[1:3] for p in moving(raw, stops)] or [p[1:3] for p in raw], pad=0.12)
    cv = Canvas(box, theme=th, tz=tz or settings.vault_timezone); feats = roads.query(db, box); cv.base(feats)
    draw_fine(cv, raw, stops, feats)
    cv.route = [p[1:3] for p in raw]
    png = cv.finish(stops, legend(th), title or "Trip", feats=feats)
    _info(info, cv)
    return png


def render_stop(db: Path, points, stops, stop_id: str, pins, *, theme: str = "light", tz: str | None = None,
                info: dict | None = None) -> bytes:
    th = THEMES.get(theme, LIGHT)
    s = next(x for x in stops if x["id"] == stop_id)
    box = box_for([(s["lat"], s["lng"])], pad=0, min_m=330)
    cv = Canvas(box, theme=th, tz=tz or settings.vault_timezone); feats = roads.query(db, box); cv.base(feats)
    raw = _norm(points)
    if len(raw) >= 1:
        draw_fine(cv, raw, stops, feats)
    png = cv.finish(stops, None, None, focus=stop_id, pins=pins, feats=feats)
    _info(info, cv)
    return png
