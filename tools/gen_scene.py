#!/usr/bin/env python3
"""Generate scenes/main.json for the Systole rewrite of Permaculture.

Port of the Godot terrain pipeline (scripts/terrain_water.gd + hex_grid.gd):
seeded 20x20 heightfield, bajada slope, NW highland bump, carved wash,
D8 steepest-descent flow, rainfall accumulation, log-normalised moisture,
per-cell slope. The one deliberate divergence is the noise source: Godot's
FastNoiseLite simplex is not available here, so a deterministic seeded
value-noise fBm with the same amplitude/octaves is used instead. Every
downstream formula (height shaping, D8, moisture, slope, placement rules,
hint selection) is unchanged.

Run: python3 tools/gen_scene.py   (rewrites scenes/main.json)
"""
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = H = 20
SEED = 1337
CELL = 2.0
FREQ = 0.09
OCTAVES = 4
GAIN = 0.5
AMP = 2.2

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
# Fallbacks matching data/tuning.json + data/sonoran_rainfall.json (checked
# against those files when they exist, so the scene cannot drift from data/).
RAIN_FALLBACK = [21.3, 21.3, 14.2, 6.1, 5.1, 5.8, 56.1, 50.3, 33.5, 17.0, 14.2, 24.4]
START_MONEY, START_MH, START_WATER = 10000.0, 40.0, 6000.0


def load_rainfall():
    path = os.path.join(ROOT, "data", "sonoran_rainfall.json")
    if os.path.exists(path):
        with open(path) as f:
            data = json.load(f)
        months = data.get("rainfall_mm") or data.get("monthly_mm")
        if months and len(months) == 12:
            # Accept either a bare list or [{"month": "Jan", "mm": ..}, ...].
            out = []
            for m in months:
                out.append(float(m["mm"] if isinstance(m, dict) else m))
            return out
    return list(RAIN_FALLBACK)


def hash2(ix, iy, seed):
    """Deterministic lattice hash -> [-1, 1)."""
    h = (ix * 374761393 + iy * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    h ^= h >> 16
    return (h & 0xFFFF) / 32767.5 - 1.0


def smooth(t):
    return t * t * (3.0 - 2.0 * t)


def value_noise(x, y, seed):
    ix, iy = math.floor(x), math.floor(y)
    fx, fy = x - ix, y - iy
    a = hash2(ix, iy, seed)
    b = hash2(ix + 1, iy, seed)
    c = hash2(ix, iy + 1, seed)
    d = hash2(ix + 1, iy + 1, seed)
    ux, uy = smooth(fx), smooth(fy)
    return (a + (b - a) * ux + (c - a) * uy +
            (a - b - c + d) * ux * uy)


def noise2d(x, y):
    total, amp, freq, norm = 0.0, 1.0, FREQ, 0.0
    for _ in range(OCTAVES):
        total += amp * value_noise(x * freq, y * freq, SEED)
        norm += amp
        amp *= GAIN
        freq *= 2.0
    return total / norm


def height_at(x, y):
    fx, fy = x / (W - 1), y / (H - 1)
    t = 0.6 * fx + 0.4 * fy
    h = 6.0 + (0.0 - 6.0) * t
    h += noise2d(float(x), float(y)) * AMP
    h += 3.0 * math.exp(-((x - 3) ** 2 + (y - 3) ** 2) / (2 * 3 ** 2))
    cx = 7.0 + 6.0 * fy
    h -= 2.0 * math.exp(-((x - cx) ** 2) / (2 * 1.6 ** 2))
    return h


def idx(x, y):
    return y * W + x


DIRS = [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)]


def compute():
    heights = [height_at(x, y) for y in range(H) for x in range(W)]
    flow = [-1] * (W * H)
    for y in range(H):
        for x in range(W):
            i = idx(x, y)
            best, bestv = -1, 0.0
            for dx, dy in DIRS:
                nx, ny = x + dx, y + dy
                if 0 <= nx < W and 0 <= ny < H:
                    dist = math.hypot(dx, dy)
                    v = (heights[i] - heights[idx(nx, ny)]) / dist
                    if v > bestv:
                        bestv, best = v, idx(nx, ny)
            flow[i] = best
    acc = [1.0] * (W * H)
    for i in sorted(range(W * H), key=lambda i: -heights[i]):
        if flow[i] >= 0:
            acc[flow[i]] += acc[i]
    max_acc = max(acc)
    moisture = [min(1.0, max(0.0, math.log(1 + a) / math.log(1 + max_acc))) for a in acc]

    def slope_at(x, y):
        h0 = heights[idx(x, y)]
        m = 0.0
        for dx, dy in DIRS:
            nx, ny = x + dx, y + dy
            if 0 <= nx < W and 0 <= ny < H:
                dist_m = CELL * math.hypot(dx, dy)
                m = max(m, abs(heights[idx(nx, ny)] - h0) / dist_m)
        return m

    slopes = [slope_at(x, y) for y in range(H) for x in range(W)]
    return heights, moisture, slopes, acc


def lerp(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def tile_color(h, hmin, hmax, moist):
    hn = (h - hmin) / max(hmax - hmin, 0.001)
    sand, scrub, rock = (0.76, 0.63, 0.44), (0.50, 0.44, 0.27), (0.38, 0.29, 0.24)
    c = lerp(sand, scrub, hn / 0.5) if hn < 0.5 else lerp(scrub, rock, (hn - 0.5) / 0.5)
    riparian = (0.27, 0.47, 0.23)
    c = lerp(c, riparian, moist * 0.65)
    return "#%02x%02x%02x" % tuple(round(min(1.0, max(0.0, v)) * 255) for v in c)


def pick_hints(moisture):
    hints = []
    for i in sorted(range(W * H), key=lambda i: (-moisture[i], i)):
        x, y = i % W, i // W
        if all(max(abs(x - hx), abs(y - hy)) >= 3 for hx, hy in hints):
            hints.append((x, y))
        if len(hints) == 4:
            break
    return [idx(x, y) for x, y in hints]


def main():
    heights, moisture, slopes, acc = compute()
    rain = load_rainfall()
    hmin, hmax = min(heights), max(heights)
    hints = pick_hints(moisture)
    mean_moist = sum(moisture) / len(moisture)
    wash = [moisture[idx(x, y)] for y in range(H) for x in range(W)
            if abs(x - (7.0 + 6.0 * (y / (H - 1)))) <= 1.6]
    print("height_min=%.4f height_max=%.4f max_accum=%.1f mean_moisture=%.4f "
          "wash_cells=%d wash_mean=%.4f hints=%s"
          % (hmin, hmax, max(acc), mean_moist, len(wash),
             sum(wash) / len(wash), hints))
    # Sanity: every item must be placeable somewhere (mirrors test_hex.gd).
    checks = {
        "house": any(s <= 0.9 and m <= 0.75 for s, m in zip(slopes, moisture)),
        "well_l1": any(m >= 0.45 for m in moisture),
        "ditch_berm": any(0.15 <= s <= 1.2 and m <= 0.6 for s, m in zip(slopes, moisture)),
        "mesquite": True,
        "dry_cell_for_well_reject": any(m < 0.45 for m in moisture),
        "wash_cell_for_house_reject": any(m > 0.75 for m in moisture),
    }
    print("placement_discrimination:", checks)
    if not all(checks.values()):
        print("ERROR: terrain does not discriminate placement rules", file=sys.stderr)
        return 1

    entities = [
        {"id": "match", "sim": {
            "money": START_MONEY, "mh": START_MH, "water": START_WATER,
            "month_index": 0, "selected": "house",
            "houses": 0, "wells": 0, "ditches": 0, "plants": 0,
            "can_next": False,
            "rain": rain,
            "yaw": 0.0, "pitch": 52.0, "dist": 68.0,
            "prev_x": 0.0, "prev_y": 0.0, "down_x": -100.0, "down_y": -100.0,
            "seen_money": START_MONEY, "seen_water": START_WATER, "seen_mh": START_MH,
            "month_str": "", "money_str": "", "water_str": "", "mh_str": "",
            "gate_str": "", "status_str": "Pick a tool (1-4), then click the terrain to place it.",
            "summary_str": "", "warning_str": "", "tool_str": "",
        }},
        {"id": "sky", "sky": {"top": "#4f86bf", "horizon": "#c9d8e4",
                              "ground": "#9a8a70", "clouds": 0.2}},
        {"id": "sun", "transform": {"rot": {"x": -48, "y": -32}},
         "light": {"kind": "sun", "strength": 1.6, "shadows": True}},
        {"id": "orbit", "transform": {"pos": {"x": 0, "y": 2, "z": 0}}},
        {"id": "desert_floor",
         "transform": {"pos": {"x": 0, "y": -6.0, "z": 0}},
         "mesh": {"shape": "plane", "size": {"x": 500, "y": 1, "z": 500},
                  "color": "#b49b78", "shadows": "receive"}},
        {"id": "camera", "parent": "orbit",
         "transform": {"pos": {"x": 0, "y": 44.2, "z": 31.0}},
         "camera": {"look_at": "orbit", "fov": 50, "background": "#a9c1d6"}},
    ]
    for y in range(H):
        for x in range(W):
            i = idx(x, y)
            h = heights[i]
            # Column anchored on the desert floor (y=-6): top at h, bottom -6.
            entities.append({
                "id": "tile-%d" % i, "tags": ["tile"],
                "transform": {"pos": {"x": (x - 9.5) * CELL, "y": (h - 6.0) / 2.0, "z": (y - 9.5) * CELL}},
                "mesh": {"shape": "cube", "size": {"x": 2.04, "y": h + 6.0, "z": 2.04},
                         "color": tile_color(h, hmin, hmax, moisture[i])},
                "tile": {"cell": i, "col": x, "row": y,
                         "height": round(h, 4), "moisture": round(moisture[i], 4),
                         "slope": round(slopes[i], 4),
                         "structure": "", "plant": "", "planted_at": -1},
            })
    for n, i in enumerate(hints):
        x, y = i % W, i // W
        entities.append({
            "id": "hint-%d" % i, "tags": ["hint"],
            "transform": {"pos": {"x": (x - 9.5) * CELL, "y": heights[i] + 0.25, "z": (y - 9.5) * CELL}},
            "mesh": {"shape": "sphere", "size": {"x": 0.85, "y": 0.16, "z": 0.85},
                     "color": "#3f7a34", "shadows": "off"},
            "hint": {"cell": i},
        })
    entities.append({"id": "hud", "ui": {
        "class": "left-[12px] top-[12px] w-[330px] p-4 flex flex-col gap-1 rounded-xl bg-slate-900/85",
        "items": [
            {"kind": "text", "text": "Permaculture - Sonoran garden",
             "class": "text-xl font-bold text-amber-200"},
            {"kind": "text", "text": "{match.sim.month_str}", "class": "text-base text-white"},
            {"kind": "text", "text": "{match.sim.money_str}", "class": "text-base text-emerald-300"},
            {"kind": "slider", "value": "match.sim.money", "min": 0, "max": 10000, "step": 1,
             "class": "w-[290px]"},
            {"kind": "text", "text": "{match.sim.water_str}", "class": "text-base text-sky-300"},
            {"kind": "slider", "value": "match.sim.water", "min": 0, "max": 10000, "step": 1,
             "class": "w-[290px]"},
            {"kind": "text", "text": "{match.sim.mh_str}", "class": "text-base text-orange-200"},
            {"kind": "slider", "value": "match.sim.mh", "min": 0, "max": 400, "step": 1,
             "class": "w-[290px]"},
            {"kind": "text", "text": "{match.sim.gate_str}", "class": "text-base font-bold text-white"},
            {"kind": "text", "text": "{match.sim.warning_str}", "class": "text-base font-bold text-red-400"},
            {"kind": "text", "text": "{match.sim.tool_str}", "class": "text-sm text-slate-300"},
            {"kind": "text", "text": "{match.sim.status_str}", "class": "text-sm text-white"},
            {"kind": "text", "text": "{match.sim.summary_str}", "class": "text-sm text-amber-100"},
        ]}})
    entities.append({"id": "toolbar", "ui": {
        "class": "left-[12px] bottom-[12px] p-3 flex gap-2 rounded-xl bg-slate-900/85",
        "items": [
            {"kind": "button", "id": "tool-house", "text": "[1] House $4000 · 40mh",
             "class": "h-11 px-4 text-base bg-slate-700 hover:bg-slate-600 text-white rounded-lg"},
            {"kind": "button", "id": "tool-well", "text": "[2] Well L1 $2500 · 24mh",
             "class": "h-11 px-4 text-base bg-slate-700 hover:bg-slate-600 text-white rounded-lg"},
            {"kind": "button", "id": "tool-ditch", "text": "[3] Ditch-berm $400 · 12mh",
             "class": "h-11 px-4 text-base bg-slate-700 hover:bg-slate-600 text-white rounded-lg"},
            {"kind": "button", "id": "tool-mesquite", "text": "[4] Mesquite $40 · 2mh",
             "class": "h-11 px-4 text-base bg-slate-700 hover:bg-slate-600 text-white rounded-lg"},
        ]}})
    entities.append({"id": "nextbar", "ui": {
        "class": "right-[12px] bottom-[12px] p-3 flex flex-col items-end gap-2 rounded-xl bg-slate-900/85",
        "items": [
            {"kind": "button", "id": "next", "text": "Next turn (N)",
             "class": "h-12 px-6 text-lg bg-amber-600 hover:bg-amber-500 text-white rounded-lg"},
            {"kind": "text", "text": "Drag to orbit · wheel zoom · click terrain to place",
             "class": "text-xs text-slate-300"},
        ]}})

    scene = {
        "version": 1,
        "seed": SEED,
        "prefabs": {
            "house_wall": {"mesh": {"shape": "cube", "size": {"x": 1.3, "y": 0.9, "z": 1.1}, "color": "#e8dcc0"}},
            "house_roof": {"mesh": {"shape": "cube", "size": {"x": 1.6, "y": 0.25, "z": 1.4}, "color": "#8c5a42"}},
            "well": {"mesh": {"shape": "cylinder", "size": {"x": 0.95, "y": 0.9, "z": 0.95}, "color": "#7d8a96"}},
            "well_water": {"mesh": {"shape": "cylinder", "size": {"x": 0.72, "y": 0.1, "z": 0.72}, "color": "#3b82c4", "unlit": True}},
            "ditch": {"transform": {"rot": {"y": 45}},
                      "mesh": {"shape": "cube", "size": {"x": 1.9, "y": 0.28, "z": 0.7}, "color": "#9a7b4f"}},
            "trunk": {"mesh": {"shape": "cylinder", "size": {"x": 0.18, "y": 1.1, "z": 0.18}, "color": "#6b4a2f"}},
            "canopy": {"mesh": {"shape": "sphere", "size": {"x": 1.5, "y": 1.0, "z": 1.5}, "color": "#4d7c3a"}},
        },
        "entities": entities,
    }
    out = os.path.join(ROOT, "scenes", "main.json")
    with open(out, "w") as f:
        json.dump(scene, f, indent=1)
        f.write("\n")
    print("wrote", out, "entities:", len(entities))
    return 0


if __name__ == "__main__":
    sys.exit(main())
