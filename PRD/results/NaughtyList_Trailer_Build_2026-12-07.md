# HH NaughtyList trailer: end-to-end build in Movie Maker, 2026-12-07

Built entirely with the app's own features on MesaAI (RTX 5090), API at `127.0.0.1:8000`, standalone deploy
`/home/sid/aimm-worktrees/nl-trailer` (never `D:\AI_Projects\AIMoveMaker`). No ComfyUI, no out-of-app image, video or audio
steps: every still, edit, shot, VO line, mix setting, title and the export came from an app job or route, so any segment
can be opened, changed and re-rendered in the app. Times are MST (UTC-7).

## Deliverables
| What | Where |
|---|---|
| Project | `HH NaughtyList Trailer`, id `df50d4d0-35d9-455b-aafb-9fbfad4632d8` (`/projects/df50d4d0-35d9-455b-aafb-9fbfad4632d8/files`, timeline, storyboard) |
| Final MP4 (Timeline Export, 1344x768 "H3 native", 24 fps) | `A:\MovieMakerProjects\NaughtyList\HH_NaughtyList_Trailer_1344x768.mp4` — 70.167 s, H.264 + AAC 48 kHz, 56,016,894 bytes; render job `cbdc3064`, export asset `0269559f` |
| Project bundle (Project Files → Export Project) | `A:\MovieMakerProjects\NaughtyList\HH_NaughtyList_Trailer.aimm.zip` — 264,427,161 bytes, 147 asset files, 0 missing; 14 shots, 14 audio clips, 23 keyframes, 12 characters, 9 LoRA links, 1 title, mix settings, export included |
| Deployed code | `main` at `d344655` (PRs #31–#37) |

Loudness of the export: mean −15.4 dB, peak −0.1 dBFS; RMS per 2.5 s window −12 to −21 dB, tail fades to −47 dB.

## App features used (what produced each artifact)
| Artifact | App feature (route / job) |
|---|---|
| Project, 12 characters, LoRA links + keeper | Projects, Characters (`PATCH /characters/{id}/loras/{link}` is_keeper) |
| 14 shots, 23 keyframes, 11 VO lines, title card | Trailer tools → Script importer (`script/preview`, `script/import`), sources six_beats + VO script + `exterior_dive_sequence.md` as Beat 0 |
| Character stills (FLUX.1 Dev + keeper LoRA, 28 steps, cfg 3.5, 4 candidates) | Storyboard → Generate still (`image_generation`, still routing) |
| Plates B0A, B0B, B5B, B6A | Generate still with Z-Image Turbo (H3-Image not wired, bug 3) |
| Approved existing stills (GROUP_LJCD v4, SID_eyes_krea_v2) | Project Files → Upload (`POST /projects/{id}/assets/`) then **Use as keyframe still** (`asset-library/{id}/use`) |
| Picks | Asset library **Use as keyframe still** / keyframe candidate carousel |
| Portraits for Ref2VA | Character portrait (`PATCH /characters/{id}` portrait_asset_id) from portrait keyframes P_* |
| B3A jellyfish-clip removal, B4A gills | Storyboard → Inpaint (mask upload + `image_generation` mode inpaint) |
| B6A faces | Storyboard → **Face pass** (new, PR #34) |
| B6A re-frame | Storyboard prompt edit + Generate still |
| Shots | Shot inspector seed/prompt/route + Render (`POST /jobs` video_generation, `gpu_h3`, H3 turbo4, 124 frames, 1344x768) |
| VO | Trailer tools → VO generate, Kokoro-82M (Apache-2.0), voice `bm_george`, speed 0.92; re-timed with `PATCH audio/{id}` |
| Music | Trailer tools → Audio upload (pack stems: `music_pomp_raw.wav` 0–50 s and 60–70.7 s, `music_club.wav` 50–60 s for Bonefish) |
| Mix | Trailer tools → Mix: music duck 7 dB under VO, shot audio 0 dB |
| Title | Trailer tools → Overlays: "THE NAUGHTYLIST GALA" 64.3 s + 6.2 s |
| MP4 | Timeline → Export 1344x768 (`POST /projects/{id}/render`, `finishing.render_timeline`) |
| Bundle | Project Files → Export Project (`GET /projects/{id}/bundle`) |

The driver scripts on MesaAI (`C:\Users\sid\mmtest\nl1207\nl_*.py`) only call these API routes, the same ones the UI calls.
ffmpeg was used only to pull review frames from rendered files, never to make or change an artifact.

## Per-beat summary (accepted takes)
| Shot | Time | Cast | Route | Still | Seed | Take (asset) | Notes |
|---|---|---|---|---|---|---|---|
| B0A | 0–5 s | — | FL2VA | Z-Image `9d060e4d` | 7001 | `207a816d` | sub at the dock |
| B0B | 5–10 s | — | FL2VA | Z-Image `7129ea92` | 7002 | `5af7f305` | dive, manta outside the hull (exterior, as scripted) |
| B1A | 10–15 s | Tara (TARA, T4R4) | FL2VA | `1bdfc18e` | 7101 | `373fdb0c` | Tara at the hatch facing camera |
| B1B | 15–20 s | Deb | FL2VA | `61491733` | 7112 | `d67c3b0e` | take 1 (7102) rejected: jellyfish floated in |
| B2A | 20–25 s | Lance | FL2VA | `c44e31cc` | 7201 | `9232adc6` | shell staircase, arms open |
| B2B | 25–30 s | Deb + Lance | Ref2VA multi | `67eb3129` + portraits | 7202 | `2b16d30e` | meet at the stair foot |
| B3A | 30–35 s | Len, Jen, Craig, Davery (text only) | FL2VA (route set in inspector) | group v4 upload, inpainted `c9f8f39d` | 8823 | `c707e8c6` | lionfish ruff + reveals; small deviations: faint scales on the blonde's arm, teeth briefly at the end |
| B3B | 35–40 s | Kristen + Nick (NICK2) | Ref2VA multi | `bd600c91` + portraits | 7322 | `47cc12fb` | 7302 and 7312 rejected (jellyfish/fish in the corridor) |
| B4A | 40–45 s | Sid (shark eyes, teeth, gills) | FL2VA | SID_eyes_v2 upload → inpaints → `772cf229` | 7401 | `19309c07` | grin early-mid clip, gill slits on the neck |
| B4B | 45–50 s | Sierra | FL2VA | `6ba6b50c` | 7402 | `bed076e9` | pouring at the bar |
| B5A | 50–55 s | DJ Bonefish (T-WHITEY) | FL2VA | `1e1406f8` | 7512 | `ec93bdaa` | 7501 rejected (jellyfish, costume morph); club music |
| B5B | 55–60 s | — | FL2VA | Z-Image `05d40803` | 7502 | `b09e3bf0` | ballroom dance floor |
| B6A | 60–65 s | 9-person finale | FL2VA large_group | Z-Image re-framed, 6 face passes → `7043550b` | 7601 | `e1387aed` | |
| B6B | 65–70 s | Lance (wink, eye glint) | FL2VA | `ca517663` | 7612 | `e8bc15e4` | 7602 rejected (jellyfish over the bar); title lands here |

Picks were made from the script (t87u). Rejected takes stay in the asset library (19 shot renders, 14 used).

## Characters and LoRAs
- Keeper LoRAs: SID, TARA (T4R4), DEB, LANCE, KRISTEN, NICK2, SIERRA, T-WHITEY. Portraits: P_SID `3ba73643`, P_NICK2 `3301effd`,
  P_KRISTEN `0b3b05b9`, P_DEB `9e7899a2`, P_LANCE `28a1e30e`, P_TARA `ffbee0e7`, P_SIERRA `ffaf6c60`, Bonefish `1e1406f8`.
- **NICK vs NICK2:** NICK2 chosen — natural framing, less wide-angle distortion, the same face across all 4 seeds.
- **T-WHITEY trigger test:** B5A with trigger `T-WHITEY` vs `P_BONEFISH_NOTRIG` (same seeds, no trigger) came out near-identical,
  so the LoRA carries the look and the trigger has almost no effect. `T-WHITEY` is kept as the trigger.
- Len, Jen (no glasses), Craig, Davery are text-only (no LoRA, no portrait); B3A uses FL2VA from the approved group still.

## B4A (Sid) edit chain
`e3079f27` (SID_eyes_krea_v2 upload) → FLUX+SID inpaint `cf3e4c1f` → `9c5944c5` → FLUX+SID gill inpaint `a936c837`
(drew no gills in 3 takes) → Z-Image inpaint `ad345138`, mask outside the face → `f45a731b` (3 clean slits right side, white
artifact left) → Z-Image cleanup `9afc24e8` → `772cf229` (final first frame).

## B6A finale face passes (sequential, strength 0.7, each on the previous result)
Tara `fe429523` (TARA, seed 1106) → Sid `f3fd7812` (SID, 202) → Deb `d991311a` (DEB, 1101) → Lance `d561bf81` (LANCE, 1102) →
Kristen `4fdf3763` (KRISTEN, 1103) → Nick `38b048c9` (NICK2, 3101) → Sierra `38d70e44` (SIERRA, 1105) → `7043550b`.
The plate was first re-framed (`e896cdc0`: "Medium-wide … framed from the knees up, every face large") so faces were big enough.

## Audio timing (after re-time; Kokoro stems run longer than the preview stems)
b1a 10.4–15.5 s, b1b 15.6–23.5, b2a 23.7–27.8, b2b 28.0–30.9, b3a 31.5–34.9, b3b 34.95–40.05, b4a 41.5–44.1, b4b 45.0–47.1,
b6a 60.5–63.5, b6b 64.3–66.6, b6c 67.2–70.5. Importer warning: b1b used the VO-script line ("And at the helm… Captain Cordelia
Nemo Dakkar.") over the six-beats wording.

## Timings
- FLUX still ≈ 65 s/job after a ≈ 4 min first load; Z-Image plates faster.
- Face pass ≈ 10 min each (FLUX + LoRA load per pass), 7 passes ≈ 62 min.
- H3 turbo4, 124 frames, 1344x768: 8–17 min per shot (Ref2VA multi at the top end); 19 renders.
- Timeline export: 1 min 43 s (CPU). Bundle export: 2 s.
- Last GPU job (B3B, `acfbbced`) finished 16:54; **GPU work finished** after that.

## Bugs found and fixed (all merged to main, CI green)
| # | Bug | PR |
|---|---|---|
| 1 | `tts-kokoro.txt --no-deps` left misaki/kokoro runtime deps out | #31 |
| 2 | Switching keeper LoRA → 500 (autoflush IntegrityError) | #31 |
| 3 | MiniMax-H3-Image offered but not wired → failed jobs | #31 |
| 4 | Importer keyframes had no model → still dispatched without a model | #31 |
| 5 | Image jobs never attached stills to the keyframe carousel | #32 |
| 6 | Inpaint rendered 1024x1024 (squashed 16:9) and repainted unmasked pixels | #33 |
| 7 | Feature gap: face detail pass not wired (API, worker, UI added) | #34 |
| 8 | Shots imported before their still rendered text-to-video | #35 |
| 9 | Feature gap: export could not target 1344x768 | #36 |
| 10 | A video job cancelled while queued still ran | #37 |
| 11 | Observation: naming creatures in an H3 prompt (no negative prompt) summons them; use positive wording | prompt practice |

PR links: https://github.com/SidneyAnderson/AIMoveMaker/pull/31 … /pull/37.

## Shortfalls / follow-ups
- B3A small deviations (faint scales on one arm, teeth briefly visible at the end) were accepted rather than spend another 15 min render.
- Accepted shots carry two prompt wordings: B1A, B1B, B2A, B2B, B4A, B4B, B5B, B6A keep the original clause they were rendered with; B3B,
  B5A, B6B have the clean clause ("All décor is fixed and the air inside the room is clear and still."). Re-rendering any older shot
  should switch it to the clean clause first.
- B6B jacket is black, as in the picked still.
- Ducking is a gain step under VO windows, not sidechain compression (known trailer-tools limit).
- Bundle export is synchronous; RelayVSR is not part of incremental re-render (known limits from PR #30). No upscale was used.
