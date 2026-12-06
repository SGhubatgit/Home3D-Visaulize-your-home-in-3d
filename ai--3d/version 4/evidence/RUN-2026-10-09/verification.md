# RUN-2026-10-09: every issue from the 3D-generation run, one by one

**Hat:** QA Engineer + Backend Engineer · **Meshy credits spent: 0**

Source of the list: the 2026-10-08 run's job logs, `planning/object_plan.json`, `spatial_check.json`,
`visual_intent_fidelity.json` (project `proj_17fb146714`), and the photos themselves. The two photos show
**one blue sofa in a workshop**; everything else the run "saw" was invented by the 3B model.

## Issues and what was done

| # | Issue (evidence) | Root cause | Fix | Status |
|---|---|---|---|---|
| 1 | Every element read `unreadable`; "2 of 2 references produced no design intent"; plan "left as the brief wrote it", ignoring the approved pieces | `OllamaProvider` had no `check_element_crop`, `classify_reference`, `estimate_element_dimensions` (Gemini only). `check_element_crops` reads an empty answer as "could not look" | Added all three to the local provider, same prompts and schemas as Gemini | Fixed. Live: all three answer on qwen2.5vl:3b (4–15 s each) |
| 2 | Photo reading ran 15 min to the 8,192-token cap, twice, and failed with nothing kept (`OllamaTruncated`, ~1,400 lines) | A loop of short list items: invisible to the repeated-object guard and the long-string guard | `MAX_ARRAY_ITEMS = 64` guard stops it in seconds; `repair_truncated_json` keeps the complete rooms and pieces read before the loop | Fixed |
| 3 | Sofa built `#0000FF`, wood-and-glass table `#000000` | The model writes a colour WORD as a pure primary | `vocab.PLACEHOLDER_HEXES`; the plan and the reference reader drop them; `write_crops` measures the colour from the centre of the photo crop (sofa: **#23435F**, a deep teal-blue) | Fixed. Live: `classify_reference` again answered `#0000FF`, now dropped |
| 4 | Coffee-table picture contained a sofa | The coffee table does not exist: its box is the bottom of the sofa | Second look at each crop (`confirm_spotted_crops`), **advisory only**: it warns on the review screen | Partly fixed; see below |
| 5 | Sofa "facing" itself; spatial check "unknown" | Model put its own key as the relation target | Self-relations become `against_wall`, with a warning | Fixed |
| 6 | Rug painted as a fabric close-up | `ELEMENT_NEGATIVE` contains "rug", so the rug was painted while told not to paint a rug; no piece's negative named the other pieces | `element_negative()`: drops the piece's own words, adds up to 6 other planned pieces; `RECIPE_VERSION` p20.2 so old pictures are repainted | Fixed |
| 7 | Clicking the hotspot inside a panorama did nothing | The drag area called `setPointerCapture` on every press, so the hotspot button never got its click | `startsLookDrag()`: a press on a control is left to the control | Fixed. **Live: one real click moved "living room" → "living room · 2"** (`hotspot_*_click.jpg`) |
| 8 | `npm run lint` reported 11,254 problems | Lint walked an old build folder `.next-p16` (24 Sept) and the vendored Draco decoder | Both ignored in `eslint.config.mjs`; `src` was already clean | Fixed |

| 9 | **Floor and table top tiled with photos of a furnished room** (reported by the user, `floor_before_fix_user.png`) | The 3D viewer's "local photo fallback" for oak, walnut, brass, terrazzo, linen and marble pointed at files in `public/images/materials/` that are **byte-identical copies of the gallery's room photos** (sha1: oak = walnut = brass = terrazzo = `gallery-5.avif`; linen = `gallery-1`; marble = `gallery-2`), added 2026-09-13 in `54b83ac` | The fallback is removed: a material without real maps shows its registry colour and finish (oak `#c9a578`, satin). New `material-textures.test.ts` fails if any image the viewer references is a copy of a gallery photo; 2/2 mutations caught | Fixed. Live: `floor_after_fix.jpg` |

**Real textures, with the user's go-ahead:** `scripts/source_cc0.py --run --only materials` (the project's existing Poly Haven sourcing, CC0 1.0) downloaded **16 PBR sets, 93.2 MB, 65 files** (colour, normal, roughness and AO each) into `.tools/dev-data/materials/` and registered them: oak, herringbone, walnut and dark plank floors; ivory tile; granite; white, lime and patterned plaster; oak and walnut veneer; linen, velvet and bouclé; tan and white leather (`cc0_textures_download.txt`). The previews were checked by eye: real plank and veneer textures this time. Live after a backend restart: the viewer requests `/files/materials/wood_oak/*` and `veneer_walnut/*`, all **200**, and the floor and table render as wood (`textures_live_walk.jpg`). **Marble, terrazzo and brass (user asked, same day):** Poly Haven has no brass, and its `marble_01` and `terrazzo_tiles` were downloaded, looked at, and **rejected**: beige limestone tiles and brown speckle, not "Ivory Marble" `#e9e4dc` or a light terrazzo (`marble_terrazzo_polyhaven_rejected.png`). A new adapter, `app/providers/ambientcg.py` (CC0; only the four image maps leave the zip, by exact name, under fixed names of ours; NormalGL, not DX), plus `"provider": "ambientcg"` entries in `sourcing/cc0_materials.json`. Chosen by eye from contact sheets (`candidates_*.png`): **Marble014** (ivory, soft veins), **Terrazzo011** (cream with mixed chips), **Metal042A** for brass (clean soft gold; Metal034 too saturated, Metal048C pitted). `AssetSource.provider` gains `ambientcg` (contract and frontend types regenerated). 14 tests, **6/6 mutations caught**. Live: `/api/materials/{marble,terrazzo,metal_brass}` report `ambientcg/<id>`, CC0-1.0, and every map serves 200. No current scene uses them, so they appear when a design picks marble, terrazzo or brass. Backend 1,660 passed, 0 failed; frontend 188. Still flat colour, by design or for lack of a set: the paints, black steel, glass. The files live in the git-ignored data dir, so another machine re-runs the same script.

## Issue 4: why the second look only warns (measured)

With the real qwen2.5vl:3b (`live_confirm.py`, `live_choice.py`):

- Open question ("what is this?"): the clear sofa crop read as **"a corner of a bed", certain**; the
  invented coffee table read as "bare floorboards".
- Closed choice (sofa / coffee table / none), 3 runs each, both choice orders: the invented coffee table
  → "sofa" 6/6 (right). But a **real** coffee table in front of a sofa (from the room render) → "sofa" 6/6,
  and the same crop's centre → "none" 3/3 (both wrong).

Acting on these answers would strip the client's real sofa of its photo and delete real tables, so the check
only puts the doubt in front of the client, who approves or skips every piece before anything is built. The
real fix for invented pieces is a stronger reading model (Gemini, once Google lifts the 403).

## Not fixable in code here

- The intermittent `torch_cpu.dll` crash (once, not reproducible; fault handler on, the job auto-resumed).
- Gemini 403 (Google account flag) and Meshy generation (needs the user's go-ahead and a credit cap).

## Checks

| Check | Result |
|---|---|
| New tests `tests/test_generation_fixes_2026_10_09.py` | 28 passed |
| New frontend tests `src/features/tour/look-drag.test.ts` | 6 passed |
| Mutations (`mutate_gen_fixes.py`, byte-level, sha1-verified restore) | **22/22 caught** |
| Backend `class=MOCK` | **1,649 passed, 0 failed** |
| Backend `class=PRODUCTION-PATH` (real Blender) | **30 passed** |
| Frontend vitest | **184 passed**; `tsc` clean; `npm run lint` clean (whole project) |
| Live, browser | hotspot click navigates; Ollama capabilities answer on the real model |
