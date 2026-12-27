#!/usr/bin/env python3
"""Headless end-to-end verification of the Systole Permaculture game.

Drives the real engine CLI (systole start/input/point/act/step/expect/shot):
rejections by terrain rules, placement + charges, Q13 Next gating, one
simulated month against the Godot original's pinned numbers ($2965, 107 mh,
~5911 gal after Jan with house+well+ditch+mesquite), the slider guard, and
the over-planting irrigation-shortfall warning.

Usage: python3 tools/verify.py [--session NAME] [--shots DIR] [--keep]
Exits non-zero on the first failed expectation.
"""
import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILURES = []


def systole(*args, session):
    cmd = ["systole", *args]
    if session:
        cmd += ["--session", session]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        print("BAD OUTPUT", args, r.stdout, r.stderr)
        raise
    if not out.get("ok"):
        print("FAIL cmd", args, json.dumps(out)[:400])
        raise SystemExit(1)
    return out.get("data")


def expect(cond, session, label):
    r = subprocess.run(["systole", "expect", cond, "--session", session],
                       cwd=ROOT, capture_output=True, text=True)
    status = "PASS" if r.returncode == 0 else "FAIL"
    print(f"{status} {label}  [{cond}] {r.stdout.strip()[:160]}")
    if r.returncode != 0:
        FAILURES.append(label)
        raise SystemExit(1)


def require(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        raise SystemExit(1)


def get(path, session):
    return systole("get", path, session=session)


def tiles():
    with open(os.path.join(ROOT, "scenes", "main.json")) as f:
        scene = json.load(f)
    return {e["tile"]["cell"]: e["tile"] for e in scene["entities"] if "tile" in e}


def nearest(tmap, pred, exclude=()):
    cand = [t for t in tmap.values() if pred(t) and t["cell"] not in exclude]
    cand.sort(key=lambda t: ((t["col"] - 9.5) ** 2 + (t["row"] - 9.5) ** 2, t["cell"]))
    return cand[0]["cell"]


def click_cell(cell, session, fx=0.5, fy=0.5):
    frame = systole("frame", "--limit", "600", session=session)
    for item in frame["items"]:
        if item["id"] == f"tile-{cell}":
            b = item["box"]
            x, y = int(b["x"] + b["width"] * fx), int(b["y"] + b["height"] * fy)
            break
    else:
        raise SystemExit(f"tile-{cell} not in frame")
    systole("point", f"{x},{y}", "--click", session=session)
    systole("step", "1", session=session)


def plant_mesquite(cell, session):
    """Click a cell until the plant count rises (front tiles can shadow the
    centre of a back tile's box, so try other points in the box)."""
    before = get("match.sim.plants", session)
    for fx, fy in [(0.5, 0.5), (0.3, 0.35), (0.7, 0.35), (0.5, 0.75), (0.25, 0.6), (0.75, 0.6)]:
        click_cell(cell, session, fx, fy)
        if get("match.sim.plants", session) > before:
            return
    raise SystemExit(f"could not plant mesquite on tile-{cell}")


def place_structure(cell, structure_id, session):
    """Click a cell until its structure slot holds the expected item. Points
    near the top of the tile's frame box aim at its top face (a front tile can
    shadow the box centre). Fail fast if the counter rises without the target
    cell filling - the item landed on a neighbour and this session can no
    longer prove the requested cell's rules."""
    counter = {"house": "match.sim.houses", "well_l1": "match.sim.wells",
               "ditch_berm": "match.sim.ditches"}[structure_id]
    before = get(counter, session)
    for fx, fy in [(0.5, 0.18), (0.35, 0.25), (0.65, 0.25), (0.5, 0.5), (0.3, 0.4), (0.7, 0.4)]:
        click_cell(cell, session, fx, fy)
        if get(f"tile-{cell}.tile.structure", session) == structure_id:
            return
        if get(counter, session) > before:
            raise SystemExit(f"{structure_id} landed on a neighbour of tile-{cell}, not the target cell")
    raise SystemExit(f"could not place {structure_id} on tile-{cell}")


def tool(action, session):
    systole("input", action, session=session)
    systole("step", "1", session=session)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default="verify")
    ap.add_argument("--shots", default="")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    if args.shots:
        args.shots = os.path.abspath(args.shots)
    s = args.session
    subprocess.run(["systole", "stop", "--session", s], cwd=ROOT,
                   capture_output=True, text=True)
    systole("start", ".", session=s)
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    try:
        systole("step", "2", session=s)
        tmap = tiles()
        expect("match.sim.month_index == 0", s, "fresh month_index")
        expect("match.sim.money == 10000", s, "fresh money $10000")
        expect("match.sim.can_next == false", s, "Next starts locked")

        # Locked Next does nothing but explain itself.
        systole("act", "next", session=s)
        systole("step", "1", session=s)
        expect("match.sim.month_index == 0", s, "locked Next does not advance")

        # HUD sliders are meters: dragging one must not change the sim.
        systole("act", "match.sim.money", "0", session=s)
        systole("step", "1", session=s)
        expect("match.sim.money == 10000", s, "money slider is read-only in effect")

        # Placement rejections follow the terrain rules.
        dry = nearest(tmap, lambda t: t["moisture"] < 0.45)
        tool("tool2", s)  # well
        click_cell(dry, s)
        expect("match.sim.wells == 0", s, "well rejected on dry cell")
        status = get("match.sim.status_str", s)
        print("  status:", status)
        require("Cannot place" in status, "rejection status explains itself")

        wet = nearest(tmap, lambda t: t["moisture"] > 0.75)
        tool("tool1", s)  # house
        click_cell(wet, s)
        expect("match.sim.houses == 0", s, "house rejected in wash core")

        # Valid placements near the centre, house -> well -> ditch -> mesquite.
        house = nearest(tmap, lambda t: t["slope"] <= 0.9 and t["moisture"] <= 0.75)
        place_structure(house, "house", s)
        expect("match.sim.houses == 1", s, "house placed")
        expect("match.sim.money == 6000", s, "house charged $4000")
        expect("match.sim.mh == 0", s, "house charged 40 mh")

        systole("act", "next", session=s)
        systole("step", "1", session=s)
        expect("match.sim.month_index == 0", s, "house alone does not unlock Next")

        used = {house}
        well = nearest(tmap, lambda t: t["moisture"] >= 0.45, used)
        tool("tool2", s)
        place_structure(well, "well_l1", s)
        expect("match.sim.wells == 1", s, "well placed")

        ditch = nearest(tmap, lambda t: 0.15 <= t["slope"] <= 1.2 and t["moisture"] <= 0.6,
                        used | {well})
        tool("tool3", s)
        place_structure(ditch, "ditch_berm", s)
        expect("match.sim.ditches == 1", s, "ditch placed")

        mesq = nearest(tmap, lambda t: True, used | {well, ditch})
        systole("act", "tool-mesquite", session=s)  # HUD button path
        systole("step", "1", session=s)
        click_cell(mesq, s)
        expect("match.sim.plants == 1", s, "mesquite placed (HUD button tool)")
        expect("match.sim.can_next == true", s, "Q13 gate unlocked")
        expect("match.sim.money == 3060", s, "all four items charged ($3060 left)")
        expect("match.sim.mh == -38", s, "build manhours charged (-38 mh)")
        if args.shots:
            systole("shot", os.path.join(args.shots, "unlocked.png"), session=s)

        # One month: the Godot original's pinned end-of-January numbers.
        systole("act", "next", session=s)
        systole("step", "1", session=s)
        expect("match.sim.month_index == 1", s, "Next advanced to Month 2")
        expect("match.sim.money == 2965", s, "Jan money $2965 (Godot parity)")
        expect("match.sim.mh == 107", s, "Jan manhours 107 (Godot parity)")
        water = get("match.sim.water", s)
        print(f"  water after Jan: {water} gal (Godot parity ~= 5911)")
        require(5909 < water < 5913, f"water after Jan ~= 5911 gal (got {water})")
        summary = get("match.sim.summary_str", s)
        print("  summary:", summary)
        require(summary.startswith("Month 1: rain 21.3 mm, upkeep $95"),
                "summary line describes January")
        if args.shots:
            systole("shot", os.path.join(args.shots, "after_month1.png"), session=s)

        # Over-plant like the Godot demo: 24 more mesquite outruns the well.
        planted = {mesq}
        for _ in range(24):
            cell = nearest(tmap, lambda t: True, planted)
            planted.add(cell)
            plant_mesquite(cell, s)
        expect("match.sim.plants == 25", s, "24 extra mesquite planted")

        systole("act", "next", session=s)
        systole("step", "1", session=s)
        systole("act", "next", session=s)
        systole("step", "1", session=s)
        expect("match.sim.month_index == 3", s, "advanced through Feb and Mar")
        warning = get("match.sim.warning_str", s)
        print("  warning:", warning)
        require("Irrigation shortfall" in warning and "no game over" in warning,
                "over-planting trips the advisory warning, game continues")
        if args.shots:
            systole("shot", os.path.join(args.shots, "warned.png"), session=s)
    finally:
        if not args.keep:
            systole("stop", session=s)
    if FAILURES:
        print("FAILURES:", FAILURES)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
