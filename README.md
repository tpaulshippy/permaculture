# Permaculture

A 3D desert-garden strategy game. You shape a 2-acre Sonoran plot where **water
flows downhill** — place a house, a well, and plants, then advance month by
month, balancing water, money, and labor against the desert's rainfall year.

This is a rewrite of the original Godot 4 game (still on `main` and in git
history; its captures live under `docs/evidence/`) in
[Systole](https://github.com/gensprite-org/systole), a small 2D/3D game engine
written in [Blood](https://blood-lang.org/) and built for coding agents:
scenes are JSON, game code is ordinary Blood, and the whole game can be driven
and checked from the command line without a window.

> Systole is experimental and pre-alpha (Blood 0.0.23 / Systole 0.2.0 pinned in
> `package.blood`), so scenes and code may need touch-ups on engine updates.

## Demo

Gameplay, the LOCKED → UNLOCKED gate flip, and the over-planting warning are
shown in the video attached to the pull request that introduced this rewrite.
It was captured deterministically with `tools/demo.py` (real engine frames,
no mockups): house → well → ditch → mesquite go down, **Next** settles
January ($2965, 5911 gal, 107 mh — the Godot original's pinned numbers), then
extra mesquite outrun the well and trip the red irrigation-shortfall warning.

## How to play

1. **Install Systole** (puts `systole` in `~/.systole` and Blood 0.0.23 in
   `~/.blood`):
   ```sh
   curl -fsSL https://github.com/gensprite-org/systole/raw/main/install.sh | sh
   ```
2. **Run it:** `systole start . --window`, then `systole play` in another
   terminal (or `systole start .` for a paused, scriptable session).
3. **Pick a tool:** keys **1–4** (or HUD buttons) — `1` house, `2` well L1,
   `3` ditch-berm, `4` mesquite.
4. **Place it:** left-**click** the terrain. House likes dry/gentle ground,
   wells want moist low spots, ditches belong mid-slope off the flow channel,
   mesquite goes anywhere free. **Drag** to orbit, **wheel** to zoom
   (arrow keys orbit too, `E`/`Q` zoom).
5. **Unlock Next:** place a **house + well + one plant** before the **Next**
   button (or **N** key) will advance the month.
6. **Take turns:** each Next press = one month. The house pays 160 manhours/mo
   (minus upkeep), the well pumps 2500 gal/mo from the groundwater stock,
   ditches capture +12% of that month's rainfall back into the table, mesquite
   drinks 250 gal/mo and pays $12/mo from month 12. Rainfall follows the real
   Tucson typical year (monsoon Jul–Sep, dry Apr–Jun); wind is display-only.
7. **Read the bars:** money / water-table % / manhours update every month,
   plus a monthly summary line. Red banners warn but don't stop you — there
   is no game over. The warnings are `Money negative`, `Manhours negative`,
   `Irrigation shortfall … gal`, and `Water table depleted`.

## Repo map

- `src/game.blood` — placement rules, monthly economy, HUD state, camera rig
- `scenes/main.json` — the world: 400 terrain tiles (height/moisture/slope per
  cell), hint discs, prefabs for every marker, HUD interface (**generated** —
  do not hand-edit)
- `tools/gen_scene.py` — regenerates `scenes/main.json` from the terrain
  formulas (heightfield shaping, D8 flow, accumulation, moisture, slopes)
- `data/` — `tuning.json` (costs), `sonoran_rainfall.json`, `mesquite.json`,
  save schema + example (carried over from the Godot original)
- `tools/verify.py` — headless end-to-end check driving the real CLI:
  rejections, charges, Q13 gating, Godot-parity month math, warnings
- `tools/demo.py` — scripted demo capture (PNG frames → ffmpeg video)
- `docs/evidence/` — real captures from the Godot original (before pictures)

```sh
python3 tools/gen_scene.py          # only after changing terrain or HUD layout
systole check scenes/main.json     # builds the game, validates the scene
python3 tools/verify.py            # full gameplay verification
python3 tools/demo.py --out /tmp/perm-demo-frames
ffmpeg -y -framerate 12 -i /tmp/perm-demo-frames/frame%04d.png \
  -c:v libx264 -pix_fmt yuv420p -movflags +faststart demo.mp4
systole export .                   # self-contained app in dist/ (same OS)
```

## Port notes (Godot → Systole)

- **Same game math.** Costs, placement rules, the Q13 gate, the monthly sim
  formulas, warnings and rainfall are unchanged; `tools/verify.py` pins the
  Godot demo's end-of-January numbers ($2965 / 5911 gal / 107 mh) and the
  post-March shortfall warning (5070 gal at 25 trees).
- **Terrain is generated, not meshed.** Systole has no custom-mesh component,
  so each of the 400 cells is a cube column whose top sits at the cell height,
  tinted by height/moisture exactly as the Godot mesh was. Height shaping, D8
  flow, accumulation and moisture formulas are ported 1:1 in the generator.
- **One deliberate divergence:** the noise source. Godot's FastNoiseLite
  simplex isn't available in Python/Systole, so the generator uses a seeded
  value-noise fBm (same seed, octaves, gain and amplitude). Same landforms,
  same wash and bajada — a different-but-equivalent random map.
- **State lives on one entity** (`match.sim`), per Systole convention; the
  interface binds HUD text/sliders to it declaratively. The sliders are
  meters, not controls — the tick restores sim values if one is dragged.
- Saves/exports from the Godot era are dropped: Systole has its own
  `cmd.remember` persistence and `systole export` packaging.
