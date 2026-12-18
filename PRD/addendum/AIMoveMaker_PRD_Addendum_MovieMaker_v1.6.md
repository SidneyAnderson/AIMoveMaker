PRODUCT REQUIREMENTS DOCUMENT ADDENDUM
AI Movie Maker
Movie Maker Layers: FLUX Character Stills, Identity Pass, and Resolution Whitelist

| Field | Value |
|---|---|
| Version | 1.6. Amends Addendum v1.5, which amends Addendum v1.4 and PRD v1.0 |
| Status | Approved by the owner December 6, 2026. Built and merged December 6 to 8, 2026 (pull requests #23 to #46). Amended December 8, 2026 (Section C17) and December 9, 2026 (Section C18) |
| Date | December 6, 2026 |
| Changelog | v1.6 (December 6, 2026): The owner approved FLUX.1 Dev as the text-to-image model for character stills, with H3 as the movie builder ("incorporate Flux as a text to image prompt while H3 as the movie maker builder"; "We are using flux loras to create the likeness for many characters"). He confirmed the FLUX license is fine for his use and asked for a Diffusers path for the Krea 2 identity edit that Producer used, and for a hard resolution limit per model ("a hard limit is resolution that the models can support as options in the app"). This amendment adds the `flux1_dev` row, a Character registry, per-job LoRA adapters, a face detail pass, per-model resolution whitelists, multi-character Ref2VA routing, and a GPU-process preflight. Later on December 6, 2026 the owner settled the four open build decisions (Section C13): drop the three-seed H3 preview; automatically migrate 1024x576 projects to 1344x768 and flag old renders for re-render without silently upscaling them; keep the current FL2VA default for multi-character shots until Ref2VA is measured at 1344x768; confirm the Krea 2 Community License fits and keep FLUX.1 Dev inpaint as the default face fix, with the V2 LoRA excluded. The same day he clarified Klein item edits (Section C14): FLUX 3 Image Klein adds and removes items on a character still after FLUX.1 Dev and the character LoRA have made it; Klein does not load those LoRAs; the face detail pass stays a separate operation; a protect-faces mask is on by default; a failed head-size or face-similarity check blocks auto-accept and keeps both versions; Klein stills use the C6 crop onto the project canvas. During the first real-GPU test run on MesaAI (December 6, 2026) the owner directed that FLUX.1 Dev is used only for stills of Characters with a FLUX LoRA and that other text-to-image work uses MiniMax-H3-Image when available, otherwise Z-Image Turbo (Section C15), and that GPU jobs stage their models and keep CPU-side use within 50% of available system RAM (Section C16). On December 7, 2026 the owner decided that multi-character Ref2VA must fit on the 5090 by streaming the transformer blocks that do not fit from system RAM, within the C16 budget, without dropping to 1024x768 and without Vast.ai (C16-07, with the lean encode C16-08 and row-chunked blocks C16-09 that made it fit), that TARA (`T4R4`) is Tara's keeper LoRA and TARA_BL is not, that the Klein license record stays, and that models stay on `A:` and are read through `/mnt/a`. With those changes every C6-07 case fits at 1344x768 (`PRD/results/v1.6_GPU_Test_Run_2026-12-07.md`), so 1344x768 is now `is_verified` for H3. December 8, 2026: Section C17 records the owner decisions of December 7 and 8 that the build carries but this text did not: Ref2VA is the default for multi-character shots (pull request #27 said it updated C7-03 and C13-03; those edits never landed), single-user local mode, the rule that every artifact is made in the app, the import of ComfyUI H3 sources (amends v1.4 IMPORT-09), and clone-relative default folders. December 9, 2026: Section C18 records the Hugging Face import (v1.4 IMPORT-02), built at the owner's direction. |
| Classification | Independent Project. Confidential |
| Intended Reader | AI Build Agent + Engineering Team |
| Base document | `PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.5.md` |
| Evidence | Producer's HH NaughtyList pipeline rundown (December 6, 2026) and the workflow review of the same day (outside the repo, on the owner's box); vendor model cards, Diffusers source, and reference code cited in each section |

---

# Section C0: How to Read This Amendment

This amendment is a delta on v1.5. Where a requirement below changes, removes, or adds to a v1.5 or v1.4 requirement, this amendment wins for that requirement only. Precedence: v1.6 > v1.5 > v1.4 > v1.3 > v1.2 > v1.1 > PRD v1.0, for the rows each one changes.

Conventions (MUST, MUST NOT, SHOULD, MAY, TBD, estimate) are unchanged from v1.4 Section A0.1. Items marked **Owner decision pending** are defaults chosen by the spec author; the build MUST keep them easy to change (one enum, one setting, or one seed row).

Nothing here adds ComfyUI to the app. Producer's ComfyUI graphs are evidence of settings that worked, not code to port.

---

# Section C1: FLUX.1 Dev Registry Row

C1-01. Add `flux1_dev` to the shipped image-model pack (amends v1.4 IMG-01, which listed it as optional one-click registration). Seed row: `machine_key=flux1_dev`, `display_name="FLUX.1 Dev"`, `image_role=t2i` (inpaint is used by the face pass, Section C5), `base_model="FLUX.1 Dev"`, `layout=standard_diffusers`, `hf_repo_id=black-forest-labs/FLUX.1-dev`, `license_spdx_or_name="FLUX.1 [dev] Non-Commercial License"`, `gate=acknowledge`. The row is inactive until its weights exist.

C1-02. Weights MUST be in Diffusers format (`model_index.json` with `transformer/`, `text_encoder/` (CLIP-L), `text_encoder_2/` (T5-XXL), `vae/`, tokenizers, scheduler). The Hugging Face repository is gated: the owner accepts the license with his own account and the download uses his own token from the environment. No mirrors, re-uploads, or shared tokens. The owner's hash-verified single-file copies on the A: drive (transformer, T5, CLIP-L, VAE) MAY be brought in through Import Model (v1.4 Section A6) and converted to the Diffusers layout. The converted folder MUST pass the A6 test-load before the row is active.

C1-03. Runtime: `FluxPipeline` for text-to-image and `FluxInpaintPipeline` for masked fixes, from the Diffusers release pinned for the image worker (v1.4 IMG-13, currently 0.43.0). The FLUX "guidance" is the distilled guidance embedding; true CFG stays off (Producer's ComfyUI `cfg 1.0` plus `FluxGuidance 3.5`). No negative prompt is sent.

C1-04. License gate. The Admin MUST record the FLUX.1 Dev license acknowledgement (v1.4 IMG-10 pattern) before the row can be used. The owner confirmed on December 6, 2026 that the license is acceptable for his use; that statement is recorded here, and the Admin acknowledgement in the app is still required per deployment.

C1-05. `flux1_dev` is **not** a global default. IMG-02 (`krea_2_turbo`), IMG-03 (`z_image_turbo`) and IMG-04 (`flux_3_image_klein`) are unchanged. A keyframe resolves to `flux1_dev` only when it names a Character whose keeper LoRA has `base_model="FLUX.1 Dev"` (Section C2), or when the Creative picks it explicitly (IMG-06).

C1-06. Phase 0 gate for `flux1_dev` before `fits_target_vram` can be true: load time, peak VRAM, and wall time at 1344x768, 28 steps, with zero and one LoRA. Producer's ComfyUI figures (about 16 s per still warm at 1344x768, 28 steps) are a comparison point, not a measurement of this app.

---

# Section C2: Character Registry

C2-01. New entity `Character` (project-level when `project_id` is set, library-level when it is null):

| Field | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `project_id` | uuid nullable | Null = library character, usable in any project of its owner |
| `owner_id` | uuid | |
| `name` | string | Display name, e.g. "Deb (captain)" |
| `description` | text | Wardrobe-free look text. It is the `<Subject i>` text H3 receives (Section C7) |
| `portrait_asset_id` | uuid nullable | Approved clean portrait. It is the `<Picture i>` reference H3 receives |
| `identity_notes` | text nullable | Eye tell, known issues, reveal notes |
| `created_at`, `updated_at` | timestamp | |

C2-02. New link `CharacterLoRA` (many per character):

| Field | Type | Notes |
|---|---|---|
| `character_id` | uuid | |
| `lora_id` | uuid | `LoRARegistry` row. Its `base_model` names the image model it runs on |
| `trigger` | string | Stored explicitly. File names are not triggers (Producer's SIERRA2 drew a mountain from the word "SIERRA"; the TARA file uses `T4R4`) |
| `strength` | float | Default 1.0 |
| `seed` | int nullable | The seed of the approved test render |
| `is_keeper` | bool | At most one keeper per character per `base_model` (unique partial index) |
| `verified_sample_asset_id` | uuid nullable | The approved test render |
| `known_issues` | text nullable | |

C2-03. A character with no LoRA is allowed. Its stills come from description only, and its identity in H3 comes from its portrait (Section C7).

C2-04. H3 mapping is assigned per shot, not stored on the character: the characters a shot names are numbered in order, `<Subject i>` gets the character's `description`, and `<Picture i>` gets its portrait (Section C7). The mapping used is saved in the shot's `route_trace`.

C2-05. Example seed rows (from Producer's NaughtyList records; the build MUST NOT ship these as data, they are test fixtures):

| Character | LoRA file | Trigger | Strength | Seed | Keeper |
|---|---|---|---|---|---|
| Sid | `SID` | `SID` | 1.0 | 202 (pick, iter 02) | yes |
| Deb | `DEB` | `DEB` | 1.0 | 1101 | yes |
| Lance | `LANCE` | `LANCE` | 1.0 | 1102 | yes, weak likeness |
| Kristen | `KRISTEN` | `KRISTEN` | 1.0 | 1103 | yes |
| Nick | `NICK`, `NICK2` | `NICK` | 1.0 | 1104 | `NICK2` |
| Sierra | `SIERRA`, `SIERRA2` | `SIERRA` | 1.0 | 1105 | `SIERRA` |
| Tara | `TARA` (trigger `T4R4`), `TARA_BL` (trigger `TARA`) | see file | 1.0 | 1106 | `TARA` (`T4R4`), owner decision December 7, 2026. `TARA_BL` renders a different, blonde woman and is not the keeper; both files are kept |

C2-06. API: `GET/POST /characters`, `GET/PATCH/DELETE /characters/{id}`, `POST /characters/{id}/loras`, `PATCH /characters/{id}/loras/{link_id}` (set keeper, strength, seed, trigger). Creative may create project characters; library characters follow the LoRA visibility rules of v1.4 Section A7.

C2-07. UI: a Characters panel lists each character with its portrait, description, LoRA links (keeper marked), and a "test render" action that runs one still with the stored trigger, strength, and seed.

---

# Section C3: Per-Job LoRA Adapters

C3-01. `ImagePipeline._load_loras` (`backend/pipelines/image.py`) MUST NOT call `fuse_lora` on a pipeline that is kept warm between jobs. Today it loads and fuses each LoRA and never unfuses or unloads, so a later job on the same pipeline inherits earlier characters.

C3-02. Each job MUST load its LoRAs as named adapters (`load_lora_weights(path, adapter_name=...)` with a name unique to the job), activate them with `set_adapters(names, adapter_weights=...)`, and remove them in a `finally` block (`delete_adapters` or `unload_lora_weights`) whether the job succeeds or fails.

C3-03. A LoRA that fails to load MUST fail the job with `lora_load_failed` and the LoRA's name. Today the failure is logged as a warning and the still is rendered without the LoRA, which for a character still is a wrong result that looks plausible.

C3-04. Acceptance: two jobs in a row on one warm pipeline (character A, then character B, same seed) MUST give the same B image as a cold pipeline running B alone (pixel-identical, or within a tolerance the test records), and the adapter list MUST be empty after each job.

---

# Section C4: One LoRA per Still

C4-01. A still uses at most one character LoRA by default. A shot that names two or more characters uses this order: (1) a still from the descriptions, with the lead character's LoRA at most; (2) the face detail pass (Section C5) for each other named character that has a keeper LoRA or a portrait; (3) an H3 clip from the approved still, following Section C7 (FL2VA first-frame by default; Ref2VA only when its multi-character gate has passed).

C4-02. Stacking two or more character LoRAs in one still is allowed only as an explicit Creative override, with the warning `lora_stack_unverified`, until a Phase 0 stacked-LoRA test (two and three FLUX LoRAs, same prompt, same seed) records whether faces blend. Producer never stacked LoRAs, so there is no evidence either way.

---

# Section C5: Face Detail Pass (Identity Edit)

C5-01. New keyframe operation `face_detail_pass`. Inputs: a keyframe, a face box (detected or drawn), and a Character. Steps: crop the face with a margin; resize the crop to a whitelisted size of the edit model (Section C6); edit; realign by facial landmarks; resize back; paste with a feathered mask; check the head size. A change of more than 5% in face height against the pre-edit face MUST block auto-accept and show both versions (Producer measured +7% to +32% head growth from tight identity crops). Producer's eye-only variant (crop the eyes, edit large, realign by iris landmarks, paste) is the same operation with an eye box.

C5-02. Route A: Krea 2 identity edit (preferred when its gate passes).

- What Producer used: Krea 2 Turbo (`krea2_turbo_bf16`), the Qwen3-VL-4B text encoder, the Qwen-Image VAE, and the community LoRA `krea2_identity_edit_v1_2.safetensors` at 1.0, through the `comfyui-krea2edit` nodes: 10 steps, euler, cfg 1.0, `ref_boost` 4.0, `grounding_px` 768, `ref_position` beside.
- What it is: Krea 2 is Krea's own model family (a 12B-class single-stream MMDiT, Qwen3-VL text encoder, Qwen-Image VAE). It is not FLUX Kontext and not FLUX.2. The identity edit is an unofficial LoRA by Lars Bouaraba ([conradlocke/krea2-identity-edit](https://huggingface.co/conradlocke/krea2-identity-edit)), trained on Krea 2 Raw and applied on Turbo. It needs dual conditioning: the reference image as clean VAE tokens next to the target, and the same image seen by the Qwen3-VL encoder with the prompt.
- Diffusers today: `Krea2Pipeline`, the Krea 2 modular pipelines, and `Krea2LoraLoaderMixin` are in Diffusers 0.43.0 (added by huggingface/diffusers PR #14045, merged June 22, 2026). Those are text-to-image only. The reference-image workflow the LoRA needs is in **huggingface/diffusers PR #14370** ("[Modular] Krea2 Img2Img, Inpaint and Reference Images modular pipeline", opened August 3, 2026, open and unreviewed as of December 6, 2026). Its own example loads `krea2_identity_edit_v1_2_r64.safetensors` with `load_lora_weights` and runs `reference_image=[...]`, `reference_attention_scale=4.0`, `reference_image_encoder_resolution=768`, `num_inference_steps=10`, which are Producer's settings.
- Placement: the PR places references aligned with the target (same token grid, its own frame index) and requires the reference and target to have the same token count. The LoRA card says the LoRAs were trained with `aligned` only; `beside` is a node-pack option. The app MUST use aligned placement, so the reference portrait is resized to the crop's whitelisted size.
- Build rule: the route MAY be built from PR #14370's blocks, either from a Diffusers release that contains them or vendored into the app from the PR head commit (`e67bd2caf337868c70259ad6e4edda5101af2864`, Apache-2.0, with the notice kept). It MUST stay disabled (`face_pass_krea_available=false`) until (1) the owner reviews a side-by-side against Producer's ComfyUI outputs for at least two characters and approves it, and (2) Phase 0 records its peak VRAM (Producer's ComfyUI Krea session peaked at 30,413 MiB).
- Licenses: Krea 2 Turbo is under the Krea 2 Community License (gated on Hugging Face; commercial use only below USD 1,000,000 trailing-twelve-month revenue, content moderation and AI disclosure duties). The identity-edit v1.2 LoRA stays under the Krea 2 Community License. The owner confirmed on December 6, 2026 that this license fits (yearly revenue is under USD 1,000,000 or the output is not commercial). Krea 2 remains an Admin-acknowledged option (v1.4 IMG-10). The V2 LoRAs (`krea2_identity_edit_v2*`) stay excluded; the app MUST NOT register them. The v1.4 IMG-10 Krea acknowledgement covers Turbo; the LoRA row records its own license name. Route B (FLUX.1 Dev inpaint, C5-03) stays the default face fix until huggingface/diffusers PR #14370 lands in a Diffusers release, or is vendored from it, and the owner reviews a side-by-side against Producer's ComfyUI outputs (the C5-02 build rule).

C5-03. Route B: FLUX inpaint (the default until Route A passes). `FluxInpaintPipeline` on `flux1_dev` with the character's keeper LoRA at its stored strength, a face mask on the crop, 28 steps, guidance 3.5, strength 0.45 to 0.8 (Producer's recorded range; default 0.6). The crop is resized to 1024x1024 (inside the FLUX whitelist). This needs a keeper FLUX LoRA; a character without one can use Route A (portrait reference) only.

C5-04. Not chosen for the face detail pass, with reasons: `FluxFillPipeline` (FLUX.1 Fill dev) is a separate checkpoint, and the owner's character LoRAs were trained on FLUX.1 Dev, so they are unverified on Fill. `FluxKontextPipeline` (FLUX.1 Kontext dev) is an instruction editor with the same LoRA question. `flux_3_image_klein` (IMG-04) is a different base and cannot load the FLUX.1 Dev LoRAs, so it is not a face fix. Fill and Kontext MAY be added later after a measured identity test. Klein's job is the item edit in C5-05.

C5-05. Item edit (owner clarification, December 6, 2026; signed in Section C14). `flux_3_image_klein` (IMG-04) adds and removes items in a character still after `flux1_dev` and the character LoRA have generated it: props, objects, wardrobe items, and background elements. The LoRA provides the likeness at generation time. A Klein edit MUST NOT load character LoRAs and does not need them. This operation and `face_detail_pass` (C5-01) are separate. The user runs each one on its own. Neither operation starts the other. C4-01 still lists the face detail pass as a later step the user may take; the app does not run it inside this edit.

When the still has Characters, each likeness stays intact:

- Offer a protect-faces mask. It is on by default and MAY be turned off. On, it excludes the detected face boxes from the editable region.
- After the edit, run the C5-01 head-size check and a face-similarity check against the pre-edit faces. If either check fails, block auto-accept and show both versions.

Klein renders at its own whitelist (C6-04). The still is mapped onto the project canvas by the C6-05 rule: center cover-crop, then LANCZOS downscale, never upscale. Example: a 1344x768 project uses Klein at 1360x768, then center-crops 8 pixels from each side. No resize is required after that crop.

---

# Section C6: Resolution Whitelist per Model (owner rule, December 6, 2026)

C6-01. Owner rule: each model is offered only at resolutions its vendor documents or trained it on. The app MUST NOT send a model a size outside its whitelist, and the UI MUST offer sizes only from a list (no free-form width and height).

C6-02. Data: new `ModelRegistry.allowed_resolutions` JSON (list of `{width, height, aspect, source}`) for image rows, seeded from the table in C6-04. For H3, `WorkflowProfile.legal_resolutions` for `h3_default` is replaced by the H3 list in C6-03.

C6-03. MiniMax H3 (FL2VA and Ref2VA, every base variant). Sources: the [MiniMax-H3 model card](https://huggingface.co/MiniMaxAI/MiniMax-H3) (768p base output, "the shorter side is set to 768 pixels by default", aspect ratios "including but not limited to 21:9, 16:9, 4:3, 1:1, 3:4, and 9:16", 24 fps, 4 to 15 s); the Diffusers MiniMax-H3 docs ("the trained 1344x768"); and `resolve_canvas_size` in `diffusers/modular_pipelines/minimax_h3/modular_pipeline.py` (short edge 768, area cap 768 x 1344, multiples of 32, aspect 1:4 to 4:1). MiniMax's turbo LoRA merged into `turbo4` is the `..._768p_...` file. Whitelist, from that function:

| Aspect | Canvas (W x H) |
|---|---|
| 16:9 | 1344x768 (project default) |
| 9:16 | 768x1344 |
| 4:3 | 1024x768 |
| 3:4 | 768x1024 |
| 1:1 | 768x768 |
| 21:9 | 1536x672 |

Frame rule (unchanged from v1.5 B3-03): 24 fps; `num_frames` of the form 17n+5; 124 to 345 frames (Diffusers enforces 5 to 15 s after rounding up). Legal counts: 124, 141, 158, 175, 192, 209, 226, 243, 260, 277, 294, 311, 328, 345. Producer's 121-frame requests are not of that form; Diffusers rounds 121 up to 124.

C6-04. Image models:

| Model | Whitelist | Source |
|---|---|---|
| `flux1_dev` | 1344x768, 768x1344, 1024x768, 768x1024, 768x768, 1024x1024. All within FLUX's documented range: width and height 256 to 1440, multiples of 32 | BFL API schema for FLUX.1 [dev] (`/v1/flux-dev`); BFL reference CLI default 1360x768 (`black-forest-labs/flux`, `src/flux/cli.py`); Producer's 1344x768 renders |
| `krea_2_turbo` | 1024x1024, 1536x864, 864x1536, 1344x1008, 1008x1344, 2048x1152, 1152x2048, 2048x2048, 1792x784 (21:9). Rule: area between 1024x1024 and 2048x2048, multiples of 16 | Krea's reference README ("from 1k ~ 2k resolution"; `--width/--height 1024 ~ 2048`, padded to multiples of 16); Diffusers `Krea2Pipeline` default 1024x1024 |
| `krea_2_raw` | Not a generator. Training only, at most 1024x1024 | Krea's README ("trained to generate up to 1k resolution") |
| `z_image_turbo` | The official Space list: 1024 tier (1024x1024, 1152x896, 896x1152, 1152x864, 864x1152, 1248x832, 832x1248, 1280x720, 720x1280, 1344x576, 576x1344), 1280 tier (1280x1280, 1440x1120, 1120x1440, 1472x1104, 1104x1472, 1536x1024, 1024x1536, 1536x864, 864x1536, 1680x720, 720x1680), 1536 tier (1536x1536, 1728x1344, 1344x1728, 1728x1296, 1296x1728, 1872x1248, 1248x1872, 2048x1152, 1152x2048, 2016x864, 864x2016) | `Tongyi-MAI/Z-Image-Turbo` Space `app.py` `RES_CHOICES`; Z-Image README (512x512 to 2048x2048 total area) |
| `flux_3_image_klein` (and `_base` for training) | 1024x1024, 1184x880, 880x1184, 1248x832, 832x1248, 1360x768, 768x1360 | BFL reference demo `scripts/app.py` `SIZES` ("~1 MP, multiples of 16"); README "up to 4K" (larger sizes TBD until measured) |
| `minimax_h3_image` | 4096x4096, 4736x3552, 3552x4736, 5024x3360, 3360x5024, 5472x3072, 3072x5472, 6272x2688 (working range about 4 to 20 MP) | MiniMax-H3-Image model card, Sizes table. Still license- and VRAM-gated (v1.4 A18.2) |
| `relayvsr_x2` (upscaler) | Input: any H3 canvas above. Output: exactly 2x per pass | `lightx2v/RelayVSR_X2` card ("native, fixed 2x"; "768 x 1344 can be upscaled by 2x to 1536 x 2688"); v1.5 B11 |

Phase 0 measured every image model at 1024x1024 only (`phase0/results/*.json`, `output_resolution`), and MiniMax-H3-Image at 1920x1088, which is below its documented working range. Other sizes in the table are allowed by the vendor but unmeasured: preflight warns `profile_unverified` for them until measured.

C6-05. Still-to-clip mapping (the only way an image size meets an H3 canvas):

- Exact match first. When the keyframe model's whitelist contains the project canvas, the keyframe is generated at that size. For `flux1_dev` this covers 16:9, 9:16, 4:3, 3:4 and 1:1.
- Otherwise, a documented crop-and-downscale step: take the smallest whitelisted size of the same aspect ratio (within 3%) that is at least the canvas in both dimensions, center cover-crop to the canvas aspect, then LANCZOS-downscale to the canvas. Example: `flux_3_image_klein` 1360x768 to 1344x768 is a center crop of 8 pixels a side with no resize; `z_image_turbo` uses 1536x864 for a 1344x768 project.
- Never upscale a still into an H3 canvas. If no whitelisted size qualifies, the UI MUST NOT offer that model for that project's keyframes. `flux1_dev` has no size of 1536 or more wide, so it is not offered for 21:9 projects.
- The step and the source size are recorded on the keyframe (`route_trace.resize`). The H3 pipeline then receives an image already at its canvas, so its own keyframe stretch does nothing.

C6-06. Changes to v1.5 sizes (owner decisions, December 6, 2026; Section C13):

- v1.5 B3-02 is replaced. 1024x576 is not an H3 trained canvas and MUST NOT be offered for new shots or new projects. Its Phase 0 numbers stay as history.
- The three-seed Stage-1 H3 preview is dropped. Remove `H3_PREVIEW_SIZE` (`768x448`). The UI MUST NOT offer a three-seed Stage-1 preview. New shots go straight to a production render at the project canvas. This amends v1.4 PREVIEW-01 for H3. Existing 768x448 preview assets, if any, are left on disk at their original size and MAY be flagged historical; they MUST NOT be silently upscaled.
- Stage-2 and exports are resize steps, not model sizes. RelayVSR takes the project canvas and doubles it per pass. The final resize to the export size is the documented resize step of v1.5 B11-04. The export list stays.
- Existing projects stored at 1024x576 MUST be migrated automatically to 1344x768. A data migration updates `Project.resolution_w` and `Project.resolution_h` to 1344 and 768. Every existing clip and still whose rendered size is 1024x576 (or the withdrawn 768x448 preview size) MUST be flagged `needs_rerender` (or an equivalent status the UI can show). The migration MUST NOT rewrite, crop, stretch, or upscale those files; they stay on disk at their original size until the Engineer re-renders them at 1344x768. Until then, export MAY scale them to the project canvas the way it does today, and the timeline SHOULD show a re-render badge. New shots in a migrated project use 1344x768.

C6-07. VRAM at 1344x768 is unmeasured in this app (v1.5 measured 1024x576 only; 1344x768 has 1.75 times the pixels). Before 1344x768 is `is_verified=true`, Phase 0 MUST measure FL2VA, Ref2VA with one, four and six reference images, a continuation with a 22-frame overlap, and Ref2VA with three user LoRAs, all at 124 frames on `turbo4`. A combination that does not fit under the 28.8 GB line is blocked locally with `insufficient_vram` and MAY be offered on the Vast.ai burst (v1.5 B12). Measured December 7, 2026 on MesaAI with C16-07 to C16-09: FL2VA 28.52 GB (December 6); Ref2VA with 1, 2, 4 and 6 references 27.05, 28.12, 28.50 and 28.18 GB; the 22-frame continuation 26.55 GB; Ref2VA with three LoRAs 27.76 GB; all within the RAM budget. 1344x768 is `is_verified` for H3; the other H3 sizes are not.

C6-08. API: an image job or video clip with a size outside the model's whitelist returns 422 `resolution_not_supported` with the allowed list. A project create or change with a size outside the profile list returns 422 `profile_limit_violation` (existing code). The UI MUST hide sizes that are not allowed.

---

# Section C7: Multi-Character Shots in H3

C7-01. (Superseded on December 7, 2026 by C17-01: Ref2VA is now the multi-character default.) A shot that names two or more Characters uses the same default as a single-character shot: FL2VA from the approved still as the first frame. The owner decided on December 6, 2026 (Section C13) not to default these shots to Ref2VA until VRAM and identity are measured at 1344x768.

C7-02. A shot with one named character keeps FL2VA from the approved still as its first frame (Producer's proven path).

C7-03. (The gate and the default changed on December 7, 2026; see C17-01. The picture order and `subject_definitions` below still apply.) Multi-character Ref2VA is a gated route, not the default. When `ref2va_multi_character_available` is true, a shot that names two or more Characters MAY route `keep_consistent` (Ref2VA): `<Picture 1>` is the approved keyframe for the shot (the scene); `<Picture 2>` onward are the named characters' portraits in order; `subject_definitions` lists `<Subject i>` with each character's `description`. At most 9 images (MiniMax-H3 card; `MAX_REFS` in `backend/engines/h3_worker.py`), so at most 8 characters per shot. The gate starts false. It MAY be set true only after Phase 0 at 1344x768 (C6-07) has measured Ref2VA VRAM with two, four and six portraits, and the owner has reviewed the identity test. Until then the UI MUST NOT offer this route as a default. An Engineer MAY still request it as an unverified override; preflight warns `profile_unverified` and the job is blocked with `insufficient_vram` if it does not fit.

C7-04. An exact first frame and reference images are not combined in one call; no route does that today, and MiniMax's hosted API forbids it. The fallback when Ref2VA is unavailable, over budget, or gated off is FL2VA from the approved still, with the warning `references_dropped` when references were requested and dropped.

---

# Section C8: GPU-Process Preflight

C8-01. Before a GPU job takes the Redis GPU mutex, the worker MUST list compute processes on the card (`nvidia-smi --query-compute-apps=pid,process_name,used_memory`). Processes that are not this app's workers and hold more than `GPU_FOREIGN_PROCESS_LIMIT_GB` (default 1.5) fail the job with `gpu_busy_external`, naming each process and its memory. An Ollama model left on the GPU forced Producer's FLUX run to stream from disk and crash WSL.

C8-02. The preflight SHOULD warn when a model's weights resolve to a rotational disk (Producer: FLUX streamed from the D: hard drive took 27 minutes and crashed WSL; from the A: NVMe it took 84 s). Under WSL the check MAY be a configured list of slow mount points.

---

# Section C9: Defaults for FLUX Character Stills

| Setting | Default | Range |
|---|---|---|
| Size | 1344x768 (16:9) | `flux1_dev` whitelist (C6-04) |
| Steps | 28 | 20 to 50 |
| Guidance (distilled embedding) | 3.5 | 1.5 to 5.0 (BFL API range) |
| LoRA strength | 1.0 | 0.0 to 2.0 (UI range; only 1.0 has been used) |
| Candidates per request | 4 | 4 to 8. Seeds `s`, `s+1`, … from the character's stored seed when set |
| Scheduler | Diffusers FLUX default (flow-match Euler) | Not exposed |
| Negative prompt | none | Not exposed for FLUX |

The prompt is the character's trigger, then pose, wardrobe and setting (Producer's pattern).

---

# Section C10: Acceptance Criteria Added

- GIVEN `flux1_dev` weights in Diffusers layout and the Admin acknowledgement WHEN an Engineer renders a still for a Character with a FLUX keeper LoRA THEN the job uses `FluxPipeline` at 1344x768, 28 steps, guidance 3.5, LoRA 1.0, four candidates AND `route_trace` names the LoRA, trigger and seeds.
- GIVEN two still jobs in a row for different characters on a warm pipeline THEN the second matches a cold run of it AND no adapter is left loaded (C3-04).
- GIVEN a LoRA file that fails to load WHEN a still job runs THEN the job fails with `lora_load_failed`.
- GIVEN an image job at 1360x768 on `flux1_dev` THEN the API returns 422 `resolution_not_supported` with the allowed list.
- GIVEN an H3 project WHEN an Admin creates it at 1024x576 THEN the API returns 422 `profile_limit_violation`.
- GIVEN an existing project stored at 1024x576 WHEN the v1.6 migration runs THEN `resolution_w` and `resolution_h` become 1344 and 768 AND every clip and still rendered at 1024x576 is flagged `needs_rerender` AND those files are unchanged on disk (not upscaled, cropped, or rewritten).
- GIVEN a `z_image_turbo` keyframe for a 1344x768 project THEN it is generated at 1536x864, cropped and downscaled to 1344x768 AND `route_trace.resize` records it.
- GIVEN a shot naming three Characters with portraits WHEN `ref2va_multi_character_available` is false (it is true by default since C17-01) THEN it routes FL2VA from the approved still.
- GIVEN the same shot WHEN the gate is true THEN it routes Ref2VA with four pictures AND `<Subject 1..3>` match the characters in order.
- GIVEN the Storyboard WHEN Stage-1 is opened THEN there is no three-seed H3 preview control.
- GIVEN a non-app process holding 6 GB of GPU memory WHEN a GPU job starts THEN it fails with `gpu_busy_external` naming the process.
- GIVEN `face_pass_krea_available=false` WHEN a Creative runs a face detail pass for a Character with a FLUX keeper LoRA THEN Route B runs AND a head-size change above 5% blocks auto-accept.
- GIVEN a character still made by FLUX.1 Dev and a character LoRA WHEN a Creative runs an item edit THEN the job uses `flux_3_image_klein` at a whitelisted size mapped by C6-05 (1360x768 center-cropped 8 pixels a side onto 1344x768) AND no character LoRA is loaded AND `face_detail_pass` is not started.
- GIVEN that item edit WHEN protect-faces is left at its default AND the still names characters THEN the edit mask excludes the detected face boxes.
- GIVEN the edit changes face height by more than 5% OR the face-similarity check fails THEN auto-accept is blocked AND both versions are kept.

---

# Section C11: Build Order

1. Phase 0 for `flux1_dev` (C1-06) and H3 at 1344x768 (C6-07). These decide `is_verified` and the budget lines.
2. Per-job adapters and `lora_load_failed` (C3), then the `flux1_dev` row and FLUX pipelines (C1).
3. Resolution whitelists in the registry, API and UI, the mapping step, the 1024x576-to-1344x768 migration with `needs_rerender` flags, and the removal of the three-seed Stage-1 preview (C6).
4. Character and CharacterLoRA, API and panel (C2), one-LoRA default (C4).
5. Face detail pass, Route B first, then Route A behind its gate (C5). Klein item edit is separate (C5-05): no character LoRAs, protect-faces on by default, likeness checks after the edit.
6. Multi-character Ref2VA as a gated route, plus the 1344x768 VRAM and identity measurements that open the gate (C7, C6-07).
7. GPU-process preflight (C8).

Estimate: 9 to 14 working days (estimate), excluding the owner's review time for C5-02 and the C7 identity test.

---

# Section C12: Open Items

| Item | Status |
|---|---|
| Three-seed Stage-1 H3 preview (C6-06, C13-01) | Decided December 6, 2026: dropped |
| Existing 1024x576 projects (C6-06, C13-02) | Decided December 6, 2026: auto-migrate to 1344x768; flag old renders for re-render; do not silently upscale |
| Multi-character Ref2VA as the default (C7, C13-03) | Decided December 6, 2026: keep FL2VA as the default until VRAM and identity are measured at 1344x768 |
| Krea 2 Community License and V2 LoRA (C5-02, C13-04) | Decided December 6, 2026: the Community License fits; Krea 2 stays Admin-acknowledged; V2 stays excluded |
| Krea Route A enablement (C5-02) | Still waiting: the unmerged Diffusers reference-image path (PR #14370) must land or be vendored, then compared with Producer's results. Route B stays the default until then |
| Training size of the owner's FLUX character LoRAs | Unknown (BasedLabs/fal files carry no metadata). 1344x768 worked for Producer |
| 1344x768 VRAM fit in this app (C6-07) | Measured. December 6, 2026: FL2VA fits (28.52 GB torch peak, 459 s); Ref2VA with two portraits did not. December 7, 2026, with transformer block streaming (C16-07), the lean encode (C16-08) and row-chunked blocks (C16-09): every C6-07 case fits under 28.8 GB within the RAM budget (`PRD/results/v1.6_GPU_Test_Run_2026-12-07.md`); Ref2VA takes 543 s with one reference up to 1,038 s with six. 1344x768 is `is_verified` for H3. The Ref2VA multi-character gate stays closed until the owner reviews identity (C7-03) |
| FLUX.1 Dev in this app (C1-06) | Measured December 6, 2026: 1344x768, 28 steps, guidance 3.5, one LoRA. 25.38 GiB torch peak; about 15 s per still; warm job of four candidates 64 s (resident mode) or about 227 s (staged mode); no LoRA bleed between characters |

# Section C13: Owner Decisions (December 6, 2026)

Recorded the same day as this amendment, after the four open questions in the first draft of v1.6. Each decision is already written into the requirement it changes (C5, C6-06, C7). This section is the signed record.

C13-01. Drop the three-seed H3 preview entirely. There is no Stage-1 three-seed preview in the app. New shots render once, at the project canvas. See C6-06.

C13-02. Automatically migrate existing 1024x576 projects to 1344x768. The migration updates the stored project resolution and flags existing clips and stills that were rendered at the old size for re-render. It MUST NOT silently upscale, crop, stretch, or rewrite those files. See C6-06.

C13-03. (Superseded on December 7, 2026 by C17-01, after the 1344x768 measurements of C6-07.) Do not default multi-character shots to Ref2VA until VRAM and identity are measured at 1344x768. Keep the current default (FL2VA from the approved still). Gate the Ref2VA multi-character route behind that measurement (`ref2va_multi_character_available`, starts false). See C7.

C13-04. The Krea 2 Community License fits: yearly revenue is under USD 1,000,000 or the output is not commercial. Krea 2 is allowed as an Admin-acknowledged option. Keep FLUX.1 Dev inpaint as the default face fix until the unmerged Diffusers reference-image path (huggingface/diffusers PR #14370) lands and is compared with Producer's results. The V2 non-commercial identity-edit LoRA stays excluded. See C5-02 and C5-03.

---

# Section C14: Owner Clarification, Klein Item Edits (December 6, 2026)

Recorded the same day, after C13. This is the signed record of C5-05.

C14-01. FLUX 3 Image Klein (`flux_3_image_klein`, IMG-04) is the tool for adding and removing items in a character still: props, objects, wardrobe items, and background elements. It runs after FLUX.1 Dev and the character LoRA have generated the still. The LoRA provides the likeness at generation time. Klein edits do not load character LoRAs and do not need them.

C14-02. The face detail pass (C5, FLUX.1 Dev inpaint by default) is a separate operation that the user runs on its own. It is not part of a Klein item edit, and neither one triggers the other.

C14-03. A Klein edit on a still that has Characters in it must keep each likeness intact. The protect-faces mask is optional and on by default. It excludes the detected face boxes from the editable region. After the edit, run the C5-01 head-size check and a face-similarity check against the pre-edit faces. If either check fails, block auto-accept and show both versions.

C14-04. Klein runs at its own whitelisted sizes. Map them to the project canvas with the C6 crop rule. A 1344x768 project uses 1360x768, center-cropped 8 pixels from each side.

---

# Section C15: Owner Direction, Text-to-Image Routing (December 6, 2026)

Recorded during the first real-GPU test run on MesaAI. The owner's words: "Flux is used because of the LoRAs not because it is a great image render. If we simply need text to image prompt, I prefer to use Z-Turbo or better MiniMax when possible."

C15-01. FLUX.1 Dev (`flux1_dev`) is used only for a keyframe that names a Character with a FLUX keeper LoRA (C2, C4). It is not the general text-to-image model.

C15-02. Every other text-to-image job (plates, establishing shots, props, any keyframe with no named Character) uses, in order: `minimax_h3_image` when it is installed, its license is acknowledged and its Phase 0 gates pass; otherwise `z_image_turbo`. The global default image model (`WorkflowProfile.default_image_model_key` for `h3_default`, and `GLOBAL_T2I_DEFAULT` in `backend/image_registry.py`) is `z_image_turbo`. Migration `b3f1c7e9d215` moves `h3_default` from `krea_2_turbo` to `z_image_turbo`.

C15-03. `krea_2_turbo` stays an optional, Admin-acknowledged model. An acknowledgement makes it selectable; it never makes it the default or a fallback.

C15-04. FLUX 3 Image Klein (`flux_3_image_klein`) stays the default for image edits (C14).

C15-05. MiniMax-H3-Image sizes come from its model card Sizes table (16 MP class): 4096x4096, 4736x3552, 3552x4736, 5024x3360, 3360x5024, 5472x3072, 3072x5472, 6272x2688 (working range about 4 to 20 MP). A 1344x768 project maps to 5472x3072 and is downscaled by the C6-05 rule. Status on MesaAI December 6, 2026: the weights are present, but Phase 0 recorded `fail_vram` (30.71 GB at 1920x1088, NVFP4) and the app has no runtime wired for it, so plates fall back to `z_image_turbo` and a direct request fails with `image_runtime_unavailable`.

---

# Section C16: Owner Direction, Staged Memory Management (December 6, 2026)

The owner's words: "You need to manage the memory in a node execution. We can't take all the system RAM because a VRAM model won't fit onto the 5090. Much like how ComfyUI does it, it needs to stage accordingly. Some system RAM, 50% of what is available, can be used."

C16-01. Staged execution. A GPU job runs as stages (for example FLUX: text encode, then transformer load, then denoise and decode). Each stage loads only the components it needs and frees them (release tensors, `gc.collect()`, `torch.cuda.empty_cache()`) before the next stage. One shared model manager per worker process (`backend/model_manager.py`) keeps at most one resident model group; loading another group releases the first. Large pipelines are never resident together, and the image pipeline is unloaded before H3 loads and the reverse.

C16-02. RAM budget. CPU-side staging and offload MUST stay within `MM_SYSTEM_RAM_BUDGET_FRACTION` of the RAM available at job start (`psutil.virtual_memory().available`, which under WSL 2 is the VM's own figure). Default and maximum 0.5; an Admin may raise it (up to 0.9) only by also setting `MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED`. On MesaAI the WSL VM has 50 GB with about 43 GB available, so the budget is about 21.5 GB.

C16-03. VRAM first. A stage whose components fit in free VRAM (less 2 GB headroom) is loaded straight onto the GPU from the memory-mapped safetensors (`device_map="cuda"`), never staged as a full copy in RAM. Only the components that do not fit are offloaded (layer-streamed from RAM), and only if they fit the RAM budget. A stage that fits neither fails before loading with `insufficient_memory`, naming the stage, the size, free VRAM and the budget. The app does not rely on swap.

C16-04. Workers start with `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` (set in `start.sh` and `backend/celery_app.py`). Without it a few MB left inside a large CUDA block (the cuBLAS workspace) kept 8.9 GiB of the freed T5 encoder reserved, and the FLUX transformer stage failed with `insufficient_memory` (measured on MesaAI, December 6, 2026).

C16-05. Preflight before each stage: the C8 foreign-process check, free VRAM, and the RAM budget. Each stage is recorded into the job's `route_trace.stages` with its placement, wall time, peak RAM used since job start, RAM delta in the stage, and peak reserved and allocated VRAM; a stage that went over the budget is flagged `ram_budget_exceeded`.

C16-06. Per model:
- FLUX.1 Dev, resident mode (used when the transformer and VAE fit on the card and only the text encoders spill within the budget, as on the 5090): transformer, VAE and CLIP-L stay on the GPU between jobs; T5-XXL (about 9.1 GB) stays in RAM and is layer-streamed to the card for each encode; the prompt is encoded once per job and the character LoRA is attached per job. Measured: a warm job of four candidates takes 64 s, about 10 GB of RAM.
- FLUX.1 Dev, staged mode (fallback when resident does not fit): CLIP-L and T5-XXL on the GPU, encode, free; then transformer and VAE (about 22.3 GB) on the GPU, attach the LoRA, denoise and decode each candidate. Measured: about 227 s per job, about 1.5 GB of RAM. Both modes give pixel-identical stills. Full-pipeline CPU offload (about 33 GB in RAM) is never used because it exceeds the budget.
- Component sizes are planned at the load dtype from the safetensors headers (an fp32 file loaded in bf16 counts at half its size).
- Z-Image Turbo, Krea 2 Turbo, Klein: whole pipeline on the GPU when it fits; otherwise only the excess components are group-offloaded within the budget.
- MiniMax-H3: the transformer is released, not parked in RAM, while the text encoder runs. The encoder runs lean (C16-08) and goes on the GPU when it fits with activation headroom (FL2VA 4 GB; Ref2VA 5 GB plus 2 GB per reference, measured December 7, 2026); otherwise only its last needed decoder layers are layer-streamed from RAM within the budget. After an out-of-memory error the encode is retried once with every decoder layer streamed, if that fits the budget. The transformer is then reloaded from its memory-mapped checkpoint, the LoRAs are attached, and it is placed by C16-07. An out-of-memory failure is reported as `insufficient_vram`.


C16-07. H3 transformer block streaming (owner direction, December 7, 2026: make Ref2VA multi-character fit on the 5090 by streaming the transformer blocks that do not fit from system RAM, with the same staged pattern as the text encoder, within the C16 budget, without dropping to 1024x768 and without Vast.ai). The transformer stage computes the VRAM it may use as the smaller of free VRAM and the 28.8 GB line less 0.2 GiB and what torch already holds, and subtracts the denoise activation headroom (FL2VA 8.5 GB; Ref2VA 6 GB plus 1.6 GB per reference with C16-09 row chunking, 9.5 GB plus 2.6 GB per reference without it; scaled by width x height x frames relative to 1344x768x124). The transformer size counts its buffers (NVFP4 scales) and any attached LoRA weights. Blocks are kept on the GPU from the front; only the last blocks that do not fit are streamed. Each streamed block is moved to the card whole, on the compute stream, just before its forward and dropped after it. The pinned part of the stream is one exact-size CPU buffer page-locked with `cudaHostRegister` (no caching-allocator rounding), limited to the RAM left in the budget less a 6 GB denoise reserve; any remainder is copied straight from the memory-mapped checkpoint pages (slower, no extra RAM). LoRAs are attached before placement so their weights stream with their blocks. If the stream would exceed the RAM budget the stage fails before loading with `insufficient_memory`. A denoise out-of-memory error is retried up to twice, streaming 6 GB more each time; after that the job fails `insufficient_vram`. The stage row records the placement (blocks and GB streamed, pinned and mmap parts), the activation headroom and any retries. Diffusers' own stream prefetch (`use_stream=True`) was measured and rejected: its side-stream pool pushed reserved VRAM to the line and its pinned copies took about 1.7 times the streamed size in RAM.

C16-08. Lean H3 prompt encode. The H3 conditioning is the hidden state after decoder layer 49 of the 64-layer Qwen3-VL encoder. The encode stops right after that layer (a forward hook raises once it has the output) instead of running all 64 layers and keeping all 65 hidden states. The output is identical to the stock encode (maximum absolute difference 0.0, measured on MesaAI). Layers 50 to 63 (about 3.2 GB) are never moved to the card. Measured encode activations at 1344x768: 3.2, 4.6, 8.3 and 12.4 GiB for 1, 2, 4 and 6 references (the stock encode needed about 5.4 GiB per reference). Set `MM_H3_LEAN_ENCODE=0` to use the stock encode.

C16-09. Row-chunked H3 transformer blocks. A Ref2VA reference at the 2048-pixel short edge adds about 14,000 tokens to the packed sequence (4 references at 1344x768x124: 95,249 tokens), and the stock block keeps about 14 hidden-size copies of the sequence alive in its feed-forward. The feed-forward and the q/k/v projections with their norms and rotary embedding run over 8,192-row slices and write into preallocated outputs; only the attention itself sees the whole sequence. Every op involved is row-wise, so results do not change (the 1- and 4-reference clips were byte-identical to the unchunked runs on MesaAI). `MM_H3_ROW_CHUNK=0` turns it off.


# Section C17: Owner Decisions, December 7 and 8, 2026 (as built)

Added December 8, 2026. Each decision below is in the code on `main`; this section brings the text in line with it.

C17-01. Ref2VA is the default for multi-character shots (owner, December 7, 2026: "Yes, turn it on", after C6-07 measured every Ref2VA case under 28.8 GB at 1344x768). `REF2VA_MULTI_CHARACTER_AVAILABLE` defaults to true. A shot that names two or more Characters routes `keep_consistent` on Ref2VA (`h3.ref2va.multi_character`): `<Picture 1>` is the approved still, `<Picture 2>` onward are the portraits in order. It supersedes C7-01, the "not the default" part of C7-03, and C13-03.

- FL2VA stays available per shot (job option `multi_character_route=fl2va`) or for everything (turn the setting off). The Engineer override `ref2va_multi_override` still works with the setting off.
- At most 6 pictures go to Ref2VA, the largest count measured in C6-07 (`MAX_MULTI_PICTURES`). A larger cast routes to FL2VA from a composed group still (the trailer large-group route, pull request #29). Without a group still the shot is refused, never rendered with characters missing.
- A multi-character Ref2VA job that fails `insufficient_memory` or `insufficient_vram` keeps its code and records `route_trace.suggested_route=fl2va`. It is never re-routed without the user.

C17-02. Single-user local mode is the default (owner, December 7, 2026). `MM_SINGLE_USER=true`: there is no login, and every request runs as one built-in local Admin who passes every persona check. `MM_SINGLE_USER=false` restores the multi-user login, the four personas and the phase rules of v1.5 Section B13 unchanged.

C17-03. Every artifact is made through the app (owner hard rule, December 7, 2026). Stills, edits, shots, audio, music, titles and exports come from app jobs or routes, so each one can be opened, changed and re-rendered in the app. When the app lacks a capability, it is added to the app first.

C17-04. Import of ComfyUI H3 sources (owner, December 7, 2026: the importer must convert ComfyUI-format H3 files, and fail only when conversion is truly impossible, with a specific reason). This amends v1.4 IMPORT-09, which required rejecting them with `unsupported_comfy_quant`; that code is no longer raised (pull request #40).

- int8 ConvRot and fp8 checkpoints are dequantized, un-rotated and renamed into a BF16 Diffusers component, then quantized to NVFP4 by the normal import path. The BF16 intermediate is deleted afterwards.
- LoRAs in every H3 layout (musubi-tuner, ComfyUI, Diffusers) are written as Diffusers LoRAs. A plain float LoRA converts without loss.
- Pruned checkpoints (`adaln_t_table`) fail with `conversion_failed`, because the AdaLN expansion is not verified. LyCORIS and DoRA terms fail with `lora_conversion_failed`, naming the tensor.
- A file counts as quantized only from its tensors, never from its metadata. The conversion steps are recorded in `source_metadata.provenance`, and the original file is always kept.

C17-05. Default folders inside the clone (owner, December 8, 2026; pull request #41). A fresh install keeps models, the library and storage in folders inside the clone (`models/...`, `storage/...`). A relative path in `.env` resolves against the clone root; an absolute path is used as written, so an existing install keeps its own folders.

C17-06. turbo8 is the default H3 base (owner, December 17, 2026: "Make turbo8 the baseline for voice-over shots and use it over turbo 4 in general"). New projects, clones without a base and any request without one use `turbo8` (8 steps, 7 transformer passes). This amends the `turbo4` default of v1.5 B2-02 and its table in B5-03; `turbo4` stays a choice for speed, and an existing project keeps the base it has. Measured the same day on the RTX 5090: Ref2VA shots synced to a 5.85 s voice-over (`latent_lock`, 141 frames at 1344x768, seeds 4242 and 90517) took 6.1 to 7.0 min on turbo8, about 6 on turbo4 and 13.8 to 14.4 on quality. The mouth moved almost as it did on the quality base (frame-by-frame similarity 0.89 and 0.97) and the picture came close to it, while turbo4 looked harder and glossier. The fit of the mouth to the voice was the same on all three bases. For voice-over shots the baseline is `latent_lock` with no spoken words in the prompt, on turbo8.

Acceptance criteria:

- GIVEN a shot naming three Characters with portraits and the default settings WHEN it is rendered THEN it routes Ref2VA with four pictures.
- GIVEN the same shot with `multi_character_route=fl2va` THEN it routes FL2VA from the approved still.
- GIVEN a shot naming seven Characters and a group still WHEN it is rendered THEN it routes FL2VA from the group still AND every character is listed in `route_trace`.
- GIVEN a ComfyUI int8 ConvRot H3 LoRA WHEN it is imported THEN it is converted, passes the safety gate and is registered, AND the original file is kept.
- GIVEN a pruned ComfyUI H3 checkpoint WHEN it is imported THEN the import fails with `conversion_failed` and a reason.
- GIVEN a new project created without a base variant WHEN it is saved THEN `h3_base_variant` is `turbo8` AND its shots render with 8 steps.

# Section C18: Hugging Face Import (as built December 9, 2026)

Added December 9, 2026 (pull request #50). v1.4 IMPORT-02 kept the v1 Hugging Face intake as a SHOULD and A6.4 lists `huggingface` as an import source; until now the importer accepted only `civitai` and `local`. Owner direction, December 9, 2026: build the Hugging Face import.

C18-01. Intake. `POST /api/models/imports` with `source: "huggingface"` and `hf_url`: a file link (`huggingface.co/<owner>/<repo>/blob/<rev>/<file>.safetensors`, or `/resolve/`), a folder link (`/tree/<rev>/<folder>`) for a Diffusers component folder with its `config.json`, a repository link, or a bare `<owner>/<repo>` (with optional `hf_filename` and `hf_revision`). Model repositories only. The import then runs the same pipeline as a Civitai or local import: detection, conversion, NVFP4 for checkpoints, the GPU safety gate, registration and disposition of the original.

C18-02. File choice. The worker reads the repository's full file list at the requested revision before anything is downloaded and pins that commit. A repository link is accepted only when the repository holds exactly one `.safetensors` file; otherwise the import fails with `hf_choose_file` and lists the files with their sizes. Only the chosen file, or the files under the chosen folder, are fetched. Free space in staging is checked against their total first (`insufficient_storage`).

C18-03. Download. Files go to the import staging folder through `.part` files, with live progress (gigabytes so far of the total) on the import's job. Each file's SHA-256 is checked against the one Hugging Face lists. The staged download is the original that the disposition step keeps or deletes.

C18-04. Token and gated repositories. `HF_TOKEN` comes from the secrets store, is sent only as an `Authorization: Bearer` header to huggingface.co (not to the file CDN the download is redirected to), and is never logged or returned. A gated repository whose license the token's account has not accepted fails with `hf_gated` and says to accept the license on huggingface.co; there is no workaround.

C18-05. Library row. The name comes from the repository when the file name is a generic default (`pytorch_lora_weights`, `diffusion_pytorch_model` and similar) or the import is a folder. Trigger words come from the card's `instance_prompt` (or `trigger_words`). The description is summarised from the model card. The content rating is left unrated ("Needs rating"), because the Civitai rating rules do not apply.

Error codes: `hf_not_found` (bad link, no such repository, revision or file, a private repository without a token, or a file that is not `.safetensors`), `hf_choose_file`, `hf_gated`, `hf_unavailable` (other Hugging Face errors, or a checksum mismatch).

Acceptance criteria:

- GIVEN a link to one H3 LoRA file on Hugging Face WHEN it is imported THEN it is downloaded into staging, converted, passes the safety gate and is registered with the repository name, its trigger words and a description from the card.
- GIVEN a repository link to a repository with several `.safetensors` files THEN the import fails with `hf_choose_file`, lists them, and downloads nothing.
- GIVEN a gated repository whose license is not accepted THEN the import fails with `hf_gated` and leaves no partial file.
- GIVEN any Hugging Face import THEN the token is never sent to the file CDN, logged or returned.

---

End of Amendment

AI Movie Maker PRD Addendum v1.6. FLUX Character Stills, Identity Pass, and Resolution Whitelist. December 6, 2026

This amendment changes Addendum v1.5 only where stated. All other v1.5, v1.4 and PRD v1.0 requirements remain in force.
