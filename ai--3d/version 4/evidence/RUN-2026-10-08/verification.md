# RUN-2026-10-08: the whole project run end to end with real keys and local AI

**Hat:** QA Engineer + Backend Engineer · **Meshy credits spent: 0** (balance 2,295 before and after)

## Setup

| What | Where / how |
|---|---|
| Meshy key | `aether-backend/.env` (git-ignored). Found in the *committed* `.env.example`, which would have published it on the next push; moved, template restored. Never printed |
| Gemini key | Same file. **Google refuses generation** for the project: `403 PERMISSION_DENIED "Your project has been denied access"`. The key is valid (lists 50 models) and its `AQ.` format is correct (2026 AI Studio Auth keys). Account-level flag; needs verification or billing on Google's side |
| Local AI | Ollama 0.34.4 on E:, `qwen2.5vl:3b` (the app's own default), on the RTX 3050 (4 GB) |
| Image model | Stable Diffusion 1.5 + IP-Adapter, CUDA PyTorch 2.14.1+cu126, all under `.tools/` on E: |
| Provider mode | `INTELLIGENCE_PROVIDER=ollama`, `PROVIDER_FALLBACK_TO_MOCK=false`: a failure shows as a failure, never as fake results |

## What ran, in the browser and through the API

| Step | Result |
|---|---|
| Sign in (UI) | ✅ |
| Create project (UI) | ✅ |
| Upload 2 sofa photos | ✅ (API; the in-app browser cannot drive a file picker) |
| Read the photos (Qwen) | ✅ on a later run in **79 s**: 1 room, 2 objects, confidence 0.90. The first run **looped for 15 min** and hit the 8,192-token cap (`OllamaTruncated`), a known weakness of a 3B model that the code's own comments describe |
| Picture each piece (SD + IP-Adapter) | ✅ 4 pieces in 386 s. Lamp: clean product shot. Rug and sofa: close-ups. **Coffee table: the image also contains a sofa and a stool** (the wrong-object risk of task P2-ASSET-006) |
| Approve pieces (UI: Build ×3, Skip ×1) | ✅ saved on the backend as `False/True/True/True` |
| Paint the room | ✅ 43 s. Teal sectional, round table, cream rug, patterned armchair |
| Plan the space | ✅ 63 s, then the Blender build ran automatically |
| Build in Blender | ✅ 0 errors, 0 warnings, Blender 5.2.1 |
| 360° tour | ✅ 93 s: two real 2048 × 1024 panoramas, served 200 to the signed-in page and decoded by the browser |
| File protection | ✅ every project file returns **401 with no cookie**, including photos, scene, `.blend` and logs. A browser test that seemed to show a leak was the browser cache; with the cache bypassed: anonymous 401, signed-in 200 |
| 3D viewer (Seed Apartment) | ✅ renders, Guided-tour mode starts. Camera motion **not confirmed**: the Claude window was minimized, so the page cannot draw frames (screenshots time out, `requestAnimationFrame` never fires) |
| Live provider smoke tests | Qwen ✅ Meshy ✅ (free balance call) Blender ✅ · Gemini ❌ (Google's 403) · Anthropic skipped (no key) |

## Found and fixed

1. **A small model's plan put a rug on a sofa and turned the sofa into a 2 m cube.** Qwen wrote `placement: on_surface` for the coffee table, floor lamp and rug (naming the sofa as their support) and `(2,2,2)` / `(1,1,1)` for the sofa and coffee table. The compiler found nothing to rest them on and **dropped all three from the room**; the sofa was built as a wall-high cube. Fix, in the places the data passes through:
   - `vocab.GROUND_BOUND` (27 floor-standing types) and `ObjectPlanItem` itself: a floor piece is on the floor however the item was built, and a bogus support is cleared. Pieces that really sit on surfaces (lamps, vases, pillows, books) are untouched.
   - `asset_decision._plausible_dims`: a filler cube (for a type that is not a cube) becomes the type's own size; a height outside 0.6–1.6× of typical is corrected; a genuinely large footprint (a sectional) is kept; types with no size of their own are left alone.
   - **Before/after:** sofa 2 × 2 × 2 → **2.1 × 0.85 × 0.9 m**, coffee table 1 × 1 × 1 → **1.1 × 0.42 × 0.6 m**. `build_after_plan_fix.png`.
   - **29 tests**, including the exact plan Qwen wrote, run through the real placement path. **9/9 mutations caught** (two were missed at first; the tests were strengthened).
2. **Image generation was 4× slower while Ollama held the GPU.** 242 s with Qwen resident, against 35–55 s clean. A first attempt that only *asked* Ollama to unload gave 180 s: memory allocated while the card is full stays in slow shared RAM. The fix **waits until Ollama has actually released**, and releases whatever `/api/ps` reports. **58 s** with Qwen loaded. 8 tests, **9/9 mutations caught**.
3. **The test suite read the developer's `.env`.** With a real `BLENDER_PATH` there, one "no Blender" test became a real build and failed. The suite now ignores `.env` (a test pins it; reintroducing the leak is caught).
4. **`test_room_prompt` was not a code failure.** I had reported it as "the known failing test" for the whole project; it needed the CLIP tokenizer (`transformers`), now in `requirements.txt`.
5. **Git rewrote the vendored Draco decoder's line endings** (`core.autocrlf=true` added 33 carriage returns), which the byte-for-byte test caught. `.gitattributes` now marks `public/draco/*` as never converted, and the originals are restored.
6. Settings that would have broken the run: provider set to the blocked Gemini, silent fallback to fake results on, Blender path and data directory wrong, and the Stable Diffusion model name pointing at a moved location (`runwayml/…` → `stable-diffusion-v1-5/…`).

## Not fixed, stated plainly

- **One intermittent native crash**: the backend died with a Windows access violation in `torch_cpu.dll` while loading Stable Diffusion (once). **Not reproducible**: the files verify intact, and loading works in isolation, on a worker thread, with the reference-photo adapter, and with Qwen resident (4 attempts). The app's crash recovery resumed the interrupted job by itself. Python's crash handler is now on (`PYTHONFAULTHANDLER=1`), so a recurrence will name the line.
- **The 3B model is the weak link.** Its photo reading was "unreadable" for both pieces, so the second plan fell back to the brief alone and chose a different set of pieces (sofa and coffee table) than the one approved (sofa, lamp and rug); the first plan had 4 items, the second 2. The app said so in its log and degraded gracefully. A stronger reading model (Gemini, once unblocked) is the real fix.
- **No Meshy generation was run.** A real mesh needs credits; see the question put to the user.

## Totals

Backend `class=MOCK passed=1610 failed=0` · `class=PRODUCTION-PATH passed=30 failed=0` (real Blender) · frontend vitest **146 passed**, `tsc` and lint clean · provider smoke 3 of 5 live.

## Second pass: everything tested live in the browser (window visible, 48 fps)

**3D viewer (demo apartment), all driven for real:** orbit by dragging, zoom, **Walk** (WASD moved the camera), **Guided tour** (the camera travelled living room → bedroom → bedside table, the label following), **click a piece** (the identity panel: name, size, material, kept or new, origin), **nudge a piece** (v0 → v1, Undo back to v0), **the engine's refusal** (nine nudges accepted, the tenth refused with the banner "sofa extends outside room 'Living Room'. sofa intersects a wall."), **AI design** (a plain-language request became a proposal, "+ floor lamp, ₹5,500", then Apply: 8 → 9 objects, Undo). The demo apartment was returned to v0 afterwards.

**Studio, on the project the pipeline built:** the 360° tour (auto-advancing between two panoramas, drag to look, node chips, mini-map, Pause), **Explore in 3D** (loads the project's own scene: 1 room, 2 objects), and the identity panel on a real piece (*Sofa · 2.10 × 0.85 × 0.90 m · Fabric linen · New, made for this design · Origin: chosen by the planner, not from your photos*).

### Four more defects, found only by using the app, each fixed

1. **Orbit stranded the camera inside the room.** After Walk or Guided tour, switching back to Orbit left the viewer inside the apartment looking up at the ceiling: the Canvas has one camera, the rigs move it, and OrbitControls took it where it lay. `resetToOverview` puts it back on entering Orbit, and the start position and orbit target are now one shared constant. **6 tests, 7/7 mutations caught.** Verified live on both paths.
2. **A page reload lost a finished tour.** The Studio only fetched the tour when the `preview` or `outputs` checkpoint was set, but those test for `previews/preview.mp4` and `outputs/manifest.json`, which the panorama tour never writes (it writes `outputs/web/tour.json`). A project with a finished, served tour read as "nothing rendered" and dropped back to *Generate*. New `tour` checkpoint plus `tourIsReady`. **4 backend + 6 frontend tests, 8/8 mutations caught.** Verified live: the reload now opens straight on the tour.
3. **The share link only worked for the owner.** The Save & share step showed `/w/<projectId>` with no token and promised "the link opens the 360° tour on any phone"; since P0-SEC-004 the project id authorises nothing, the frontend never minted a token, and anyone not signed in got **401**. New panel: create (choose how long it lasts), shown once with the server's note, list, and Turn off. **17 tests (checked in four timezones), 3 new calls registered in the API-contract test, 11/11 mutations caught.** Verified live, as a signed-out visitor, with the link the UI made: share page, tour and panoramas **200**; no token, the client's photo, the `.blend`, renaming the project, listing links, and a token with one character wrong all **401**; after Turn off the same link is **401** at once. A bug the tests caught on the way: "expires tomorrow" for a link with six hours left (it counted elapsed days, not calendar days).
4. **Every rebuild added another copy of the same output.** `add_output` always inserted, so three rebuilds left three build previews, three `.blend` files and three validation reports in the list. It now records each file once (newest meta and URL win, which is what every reader already took) and the list collapses rows stored before the fix. **7 tests, 8/8 mutations caught.**

### Observed, not fixed

- The sofa's colour is `#0000FF`: the colour word "blue" is mapped to the pure primary, not the teal-blue of the client's photo.
- Clicking the hotspot inside a panorama did not navigate in my test; the node chips below it do. Not investigated further.
- WebGL, screenshots and frame timing need the Claude window to be **visible**; while it is minimized the page cannot draw (this is why the 3D area was black at first).

### Totals after this pass

Backend `class=MOCK passed=1621 failed=0` · `class=PRODUCTION-PATH passed=30 failed=0` (real Blender) · frontend vitest **178 passed**, `tsc` and lint clean, generated API types current.
