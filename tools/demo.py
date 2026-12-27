#!/usr/bin/env python3
"""Capture a scripted Systole demo as a PNG sequence (then ffmpeg -> mp4).

Mirrors the Godot `--demo` evidence flow: orbit in, place house -> well ->
ditch -> mesquite (gate flips LOCKED -> UNLOCKED), press Next and watch the
bars move, over-plant mesquite and push two more months until the red
irrigation-shortfall warning trips, then zoom back out.

Usage: python3 tools/demo.py [--out DIR] [--session NAME]
Then:  ffmpeg -y -framerate 12 -i DIR/frame%04d.png -c:v libx264 \
           -pix_fmt yuv420p -movflags +faststart demo.mp4
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify import systole, tiles, nearest, click_cell, plant_mesquite, get  # noqa: E402

COUNT = 0


def shot(out):
    global COUNT
    COUNT += 1
    systole("shot", os.path.join(out, "frame%04d.png" % COUNT), session=SESSION)


def run(out, ticks, every=4):
    left = ticks
    while left > 0:
        n = min(every, left)
        systole("step", str(n), session=SESSION)
        shot(out)
        left -= n


def hold(action, ticks):
    systole("input", action, "--ticks", str(ticks), session=SESSION)


def main():
    global SESSION
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/permaculture-demo")
    ap.add_argument("--session", default="demo")
    args = ap.parse_args()
    SESSION = args.session
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    import subprocess
    subprocess.run(["systole", "stop", "--session", SESSION], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), capture_output=True)
    systole("start", ".", session=SESSION)
    shot(out)  # frame 1: opening overview at tick 0

    tmap = tiles()
    used = set()

    # Slow orbit in, then zoom toward the garden centre.
    hold("orb_r", 50)
    run(out, 50, every=5)
    hold("zoom_in", 36)
    hold("orb_r", 36)
    run(out, 36, every=3)

    counter = {"house": "match.sim.houses", "well_l1": "match.sim.wells",
               "ditch_berm": "match.sim.ditches"}

    def place(action, pred, label):
        cell = nearest(tmap, pred, used)
        used.add(cell)
        systole("input", action, session=SESSION)
        systole("step", "1", session=SESSION)
        before = get(counter[label], SESSION)
        for fx, fy in [(0.5, 0.5), (0.3, 0.3), (0.7, 0.3), (0.5, 0.2), (0.3, 0.6), (0.7, 0.6)]:
            click_cell(cell, SESSION, fx, fy)
            if get(counter[label], SESSION) > before:
                break
        else:
            raise SystemExit(f"could not place {label} on tile-{cell}")
        print(f"placed {label} on tile-{cell}")
        hold("orb_l", 20)
        run(out, 20, every=4)

    place("tool1", lambda t: t["slope"] <= 0.9 and t["moisture"] <= 0.75, "house")
    place("tool2", lambda t: t["moisture"] >= 0.45, "well_l1")
    place("tool3", lambda t: 0.15 <= t["slope"] <= 1.2 and t["moisture"] <= 0.6, "ditch_berm")
    systole("act", "tool-mesquite", session=SESSION)
    systole("step", "1", session=SESSION)
    mesq = nearest(tmap, lambda t: True, used)
    used.add(mesq)
    plant_mesquite(mesq, SESSION)
    print(f"placed mesquite on tile-{mesq} (gate should be UNLOCKED)")
    hold("orb_l", 24)
    run(out, 24, every=4)

    # Next: January settles (money $2965, water ~5911 gal, 107 mh).
    systole("act", "next", session=SESSION)
    run(out, 28, every=4)

    # Over-plant 12 mesquite around the centre, outrunning the well.
    systole("input", "tool4", session=SESSION)
    systole("step", "1", session=SESSION)
    for _ in range(12):
        cell = nearest(tmap, lambda t: True, used)
        used.add(cell)
        plant_mesquite(cell, SESSION)
        shot(out)
    print("over-planted; pushing Feb and Mar")

    systole("act", "next", session=SESSION)
    run(out, 20, every=4)
    systole("act", "next", session=SESSION)
    run(out, 28, every=4)

    # Zoom back out to the full plot for the closing frame.
    hold("zoom_out", 40)
    hold("orb_r", 40)
    run(out, 40, every=4)
    run(out, 24, every=6)

    systole("stop", session=SESSION)
    print(f"captured {COUNT} frames in {out}")


SESSION = "demo"
if __name__ == "__main__":
    main()
