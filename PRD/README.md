# AI Movie Maker — Product Requirements Documentation

This folder contains the Product Requirements Documents (PRDs) for the AI Movie Maker end-to-end AI film production platform.

> **For coding agents:** Start with [`/AGENTS.md`](../AGENTS.md) for implementation instructions, hard rules, and the Phase 0 GPU test handoff. The owner's RTX 5090 test kit is in [`/phase0/`](../phase0/).

---

## Core Documentation

### **prd_text.txt**
**Version:** 1.0 (Initial Release)  
**Status:** Implemented v1 — Regression verified  
**Date:** March 13, 2026; updated May 31, 2026  

The baseline PRD defining the core AI Movie Maker v1 platform. This document establishes the multi-user foundation (Redis, Celery, RBAC, JWT/OAuth), Creative/Engineer workflow, storyboard/timeline architecture, and the FastAPI + React application structure.

### **ai_movie_maker_prd_v1.docx**
Word format version of the baseline PRD v1.0.

---

## Movie Maker Addendum

### **addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md**
**Version:** 1.4 — Addendum to PRD v1.0  
**Status:** Implemented as amended by v1.5. All phases are built and merged (December 2, 2026)  
**Date:** November 27, 2026  
**Changelog:** Amended November 27, 2026: Windows hosts run the application inside WSL 2 only, and the native Windows installer and Memurai are removed. v1.4 defines one core-operation set for every video family (generate, continue, edit, keep consistent, restore/refine). Family tools are internal routing (Section A19). Delivery estimate is 49–67 days (estimate), superseding 41–58. [Bernini-R](https://huggingface.co/ByteDance/Bernini-R-Diffusers) is the internal Wan edit/reference route, in its own virtualenv because upstream pins `diffusers==0.35.2`. Bernini-R-S2V stays out of scope. v1.3 adds Section A18 keyframe image-model defaults: shipped T2I default Krea 2 Turbo (`krea_2_turbo`), automatic fallback Z-Image-Turbo (`z_image_turbo`), shipped edit/consistency default FLUX 3 Image Klein (`flux_3_image_klein`), MiniMax-H3-Image becomes H3-profile default only after license authorization + 32GB VRAM fit gates; per-profile `default_image_model_key` / `default_image_edit_model_key`; Import Model applies to image models. v1.2 moves LTX core to LTX-2.5, pins Diffusers ≥ 0.40, adds Wan Animate 2 pipeline support.

The build-contract addendum extending AI Movie Maker v1 with the Movie Maker layers: MiniMax H3 runtime-agnostic engine, Import Model converter pipeline with safety gates, project-level core model lock, multi-user model library, Seed Hunter v3 workflow (6-field structured prompts, RefMods, 3-seed Stage-1 previews, 3D latent upscale Stage-2, dialogue cloner, 17n+5 seamless continuation), keyframe image model defaults (Krea 2 Turbo, FLUX 3 Image Klein, MiniMax-H3-Image with gates), LTX-2.5 & Wan Animate 2 support, NLE seam finishing tools, and a native Redis install on Ubuntu, including WSL 2 on Windows hosts (no Docker).

**Key Features:**
- Immutable per-project core video model ([`minimax_h3`](https://huggingface.co/MiniMaxAI/MiniMax-H3), [`ltx_2_5`](https://huggingface.co/Lightricks/LTX-2.5), or [`wan_bernini`](https://huggingface.co/Wan-AI/Wan2.2-I2V-A14B))
- Keyframe image model defaults (v1.3): [Krea 2 Turbo](https://huggingface.co/krea/Krea-2-Turbo) T2I default with [Z-Image-Turbo](https://huggingface.co/Tongyi-MAI/Z-Image-Turbo) fallback; [FLUX 3 Image Klein](https://huggingface.co/black-forest-labs/flux-3-image-klein) edit/consistency default; [MiniMax-H3-Image](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image) H3-profile default gated by license + VRAM fit
- Import Model: Civitai/local intake → header detection → ComfyUI-to-Diffusers conversion → FP8/NVFP4 quantization → test render safety gate → RBAC-guarded cleanup (applies to video and image models)
- Multi-user model/LoRA library with `global`/`user` visibility, `owner_id`, and shared-folder reference checks
- H3 Seed Hunter v3 integration: structured `Singularity` prompts, RefMods, multi-seed previews, voice cloner, continuation with quality resets
- Runtime-agnostic: standard Diffusers/SGLang only; ComfyUI compatibility explicitly dropped
- Admin `.env` secrets vs optional per-user credential overrides
- Celery per-engine GPU queue routing (`.venvs/h3`, `.venvs/ltx`, `.venvs/audio`)
- Effort estimate: 49–67 days (estimate) across Phases 0–5. The earlier 41–58 day figure did not include the core-operation routing layer.

### **addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.5.md**
**Version:** 1.5. Amends Addendum v1.4  
**Status:** In force. Phases 0 to 5 are built and merged (December 2, 2026). Amended by v1.6 for the rows it names  
**Date:** December 2, 2026; amended December 4 and December 8, 2026  
**Changelog:** The owner dropped LTX-2.5 and Wan / Wan Animate 2 / Bernini-R. MiniMax H3 is the only core video family. Records the Phase 0 results: Diffusers ModularPipeline with ModelOpt NVFP4 checkpoints as the H3 runtime, the Ref2VA gate pass, three H3 base variants per project (`turbo4`, `turbo8`, `quality`), and the run-time LoRA budget (3 user LoRAs with an in-place add). Removes the `gpu_ltx` / `gpu_wan` queues and the LTX, Wan, and Bernini venvs. Section B9 (December 6, 2026) keeps the v1.4 and v1.5 estimates as history, records each phase as done with its merge date and pull request, and states that no phases remain. Section B11 (added December 2, 2026) makes RelayVSR X2 the registered spatial upscaler, run through LightX2V in `.venvs/upscale` (no ComfyUI), with the measured 2K, 4K, and tiled 8K results, and offers it at timeline export (B11-09). Section B12 (added December 2, 2026) sets the owner's rule for paid cloud connections (visible, terminable, never left behind), how Vast.ai bills, and the record of the live runs up to the first completed render. The owner confirmed B2-04: projects created before the model lock are not assigned a model automatically. B7-05 (start script) and Section B13 (Admin access and account protection, as built on December 4) were added on December 8, 2026.

v1.5 is a delta: it wins over v1.4 for every requirement it names, and v1.4 stays the base contract for everything else.

### **addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.6.md**
**Version:** 1.6. Amends Addendum v1.5  
**Status:** Approved by the owner December 6, 2026. Built and merged December 6 to 8, 2026 (pull requests #23 to #46)  
**Date:** December 6, 2026; amended December 8, 2026 (Section C17)  
**Changelog:** FLUX.1 Dev (`flux1_dev`, Diffusers format, Admin-acknowledged, not a default) renders character stills with the owner's FLUX LoRAs while H3 builds the movie. Adds a Character registry (trigger, LoRA, strength, seed, keeper, portrait, description, H3 Subject/Picture mapping), per-job named LoRA adapters (fixes the never-unfused LoRAs in `ImagePipeline._load_loras`), one LoRA per still by default, a face detail pass (FLUX.1 Dev inpaint as the default; Krea 2 identity edit behind a gate once the unmerged Diffusers path is compared with Producer's results), per-model resolution whitelists enforced in the API and UI (H3: the 768-short-edge canvases, 1344x768 for 16:9), automatic migration of 1024x576 projects to 1344x768 with old renders flagged for re-render (never silently upscaled), the three-seed Stage-1 H3 preview dropped, a gated Ref2VA route for multi-character shots (FL2VA remains the default until 1344x768 VRAM and identity are measured), and a GPU-process preflight. Owner decisions of December 6, 2026 are in Section C13. Section C17 (December 8, 2026) records the owner decisions of December 7 and 8 that the build carries: Ref2VA is the default for multi-character shots (superseding C7-01 and C13-03), single-user local mode, every artifact made in the app, the import of ComfyUI H3 sources (amending v1.4 IMPORT-09), and default folders inside the clone.

v1.6 is a delta: it wins over v1.5 and v1.4 for every requirement it names.

### **addendum/AIMoveMaker_PRD_Phase4_Note_v1.0.md**
**Version:** 1.0. Follow-on note to v1.4 and v1.5 for Phase 4  
**Status:** Implemented  
**Date:** December 2, 2026

Pins down what v1.4 left open for Phase 4: the structured H3 prompt and RefMods, scene-plan expansion through an OpenAI-compatible endpoint, LoRA slots and compatibility warnings, captions (Whisper or Qwen3-ASR with forced alignment), narration and dialogue takes (VoxCPM2), and SAM 3.1 masks, with the real-model results measured on the RTX 5090.

### **addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.docx**
Word format version of the v1.4 addendum.

### **addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.5.docx**
Word format version of the v1.5 amendment, as of December 6, 2026. It does not have the December 8 additions (B7-05, B13); the `.md` is current.

### **addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.6.docx**
Word format version of the v1.6 amendment, as of December 7, 2026. It does not have Section C17 or the December 8 status; the `.md` is current.

### **results/**
Build and test logs: the v1.6 GPU test runs (December 6 and 7, 2026), the HH NaughtyList trailer build, the trailer features, and save and load (December 7, 2026).

---

## Planning & Analysis Documents

### **MovieMaker_Plan.md**
**Title:** Bringing Long-Video-Creator into AIMoveMaker  
**Version:** Updated 2026-11-26  
**Estimate:** 41–58 days on this page. Delivery estimate in addendum v1.4 is **49–67 days (estimate)**.

Comprehensive gap analysis and phased implementation plan. Code-verified audit of 24 feature areas comparing Long-Video-Creator/Seed Hunter v3 specifications against the implemented AI Movie Maker v1 codebase. Documents the multi-user architecture decision (keeping Redis/Celery/RBAC), runtime-agnostic standard weights policy, Import Model pipeline design, and six-phase delivery roadmap.

**Contents:**
- Summary verdict & key metrics (0 Has / 10 Partial / 14 Missing)
- Project-level core model design
- Import Model & model library architecture
- MiniMax H3 + LoRA: runtimes, quantization, training ecosystem, unknowns
- Seed Hunter v3 workflow mapping (8 pipeline stages)
- Feature gap matrix (24 areas with effort estimates)
- Design conflicts resolution
- Key risks and unknowns
- Phase 0–5 build order with acceptance criteria

### **MovieMaker_Integration_Map.md**
**Title:** Integration Plan: Movie Maker into AIMoveMaker  
**Version:** Updated 2026-11-26  
**Estimate:** 41–58 days on this page. Delivery estimate in addendum v1.4 is **49–67 days (estimate)**.

File-by-file integration blueprint mapping the phased plan onto the AIMoveMaker codebase. Inventories 46 component groups (backend core, models/schemas, routers/services, pipelines/tasks, frontend, scripts) with disposition (Reuse as-is / Refactor / Replace / Remove) and phase assignments. Documents 8 critical integration seams with options and recommendations.

**Contents:**
- Integration overview (13 reuse / 31 refactor / 2 replace)
- Component inventory by layer with integration rationale
- Seams and conflicts (Celery GPU routing, WebSocket progress, RBAC extensions, model library visibility, admin `.env` vs user secrets, RuntimeAdapters, schema migrations, native Redis installers)
- Phase-by-phase integration sequence (exact files, migrations, endpoints, UI changes, acceptance checks)
- Integration risks and estimate reconciliation

---

## Implementation Guides (Agent-Ready)

### **BUILD_GUIDE.md**
**Title:** Movie Maker Build Guide  
**Version:** 1.0  
**Date:** 26 November 2026  
**Target:** Coding agents building Movie Maker features on AIMoveMaker v1 codebase

The build it describes is complete. A status note at the top of the guide (December 2, 2026) lists what was built beyond it.

Agent-ready technical implementation guide grounded in the actual AIMoveMaker code. The guide writes the repository root as `/workspace`, the path in use when it was drafted; read that as the root of this repo. Provides complete repository map, naming conventions, existing patterns to copy, and hard rules (multi-user RBAC, immutable project core model, runtime-agnostic Diffusers/SGLang only, no Docker, never commit secrets). Breaks each phase (P0–P5) into small work packages with exact files to modify, function signatures, data model changes, Alembic migrations, API endpoints, Celery queue assignments, test expectations, acceptance criteria, and definition of done.

**Contents:**
- Repository map & directory structure
- Code patterns with examples: Models (SQLAlchemy), Schemas (Pydantic), Services (async), Routers (FastAPI), Celery tasks, Migrations (Alembic), Frontend (React/Zustand/TypeScript)
- Hard rules (6 non-negotiable requirements)
- Phase-by-phase work packages: P0 (H3 spike), P1 (project lock + library), P2 (Import Model), P3 (H3 workers + Seed Hunter), P4 (Prompt IDE + ASR), P5 (NLE seam + native Redis)
- Testing strategy, common pitfalls, development workflow

### **UI_UX_SPEC.md**
**Title:** Movie Maker UI/UX Specification  
**Version:** 1.0  
**Date:** 26 November 2026  
**Target:** Coding agents building Movie Maker UI on AIMoveMaker v1 React/Vite frontend

Amended December 2, 2026 with the screens and controls added during the build (shot panel, Prompt IDE, LoRA slots, seam panel, cloud render, upscaling, export controls, paid-connection banner).

Complete UI/UX design specification grounded in the actual React/Vite frontend code in `frontend/src` (written as `/workspace/frontend/src` inside the spec). Covers information architecture (navigation by role), design system (blue-green theme, Shadcn/ui components), and detailed screen-by-screen specifications with layouts, states (empty/loading/error/progress), role permissions, and WebSocket real-time features. Includes ASCII wireframes and Mermaid flow diagrams.

**Contents:**
- Information architecture & route structure
- Design system: color palette (#081A24, #36A9E8, #2DD4BF), component library (Shadcn/ui), reusable patterns (list views, empty/loading/error states)
- Screen specifications: ProjectsView (core model picker), ModelsView (Import Model 5-step wizard), StoryboardView (6-field H3 Prompt IDE, RefMods, 3-seed Stage-1 previews, Stage-2 upscale), TimelineView (17n+5 continuation, drift counter, seam color grading, voice cloner, render queue), AdminView, SettingsView
- WebSocket progress patterns: job progress, import progress, project presence
- Responsive behavior & accessibility (keyboard nav, ARIA labels, WCAG AA contrast)
- ASCII wireframes & Mermaid flow diagrams

---

## Historical Versions

### **history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.1.md**
**Version:** 1.1 — Addendum to PRD v1.0  
**Date:** November 25, 2026  

Previous version of the Movie Maker addendum. Retained for historical reference and change tracking.

### **history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.2.md**
**Version:** 1.2 — Addendum to PRD v1.0  
**Date:** November 26, 2026  

Previous version (superseded by v1.3). Retained for historical reference and change tracking.

### **history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.3.md**
**Version:** 1.3 — Addendum to PRD v1.0  
**Date:** November 26, 2026  

Previous version (superseded by v1.4). Retained for historical reference and change tracking.

---

## Document Relationships

```
prd_text.txt (v1.0 baseline)
    ↓ extends
addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md (build contract)
    ↓ analyzed by
MovieMaker_Plan.md (gap analysis & phased roadmap)
    ↓ mapped to codebase by
MovieMaker_Integration_Map.md (file-by-file integration plan)
    ↓ turned into work packages by
BUILD_GUIDE.md and UI_UX_SPEC.md (agent-ready implementation guides)
```

**Previous Versions:**
- history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.3.md (superseded by v1.4)
- history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.2.md (superseded by v1.3)
- history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.1.md (superseded by v1.2)

---

## Conventions

All PRD documents follow the build-contract convention system:

| Convention | Meaning |
|------------|---------|
| **MUST** | Non-negotiable. Build exactly as specified. |
| **MUST NOT** | Explicitly prohibited. |
| **SHOULD** | Strong recommendation. Deviate only with documented justification. |
| **MAY** | Optional. |
| **TBD** | Deferred or not yet verified. Do not implement guessed behavior. |
| **estimate** | Effort/duration figure that is an engineering estimate, not a commitment. |

---

## Key Architectural Decisions (as of 2026-11-27)

1. **Multi-user foundation preserved:** Redis 7, Celery 5, JWT/OAuth, Creative/Engineer RBAC, and Redis pub/sub WebSockets remain as core platform infrastructure.

2. **Project-level core model lock:** Every project is immutable to one core video model family for the whole video pipeline. Since v1.5 (December 2, 2026) the only family is `minimax_h3`, with a per-project base variant (`turbo4`, `turbo8`, `quality`). Image keyframe models are a separate layer, not a second video family. Migration requires cloning into a new project.

2a. **One operation set:** Generate shot, continue, edit part of a shot, keep consistent, and restore/upscale/refine. The same five appear on every family. FL2VA, Ref2VA, IC-LoRA, Wan Animate 2, and Bernini-R are internal routes. See addendum Section A19.

3. **Runtime-agnostic policy:** Standard Diffusers (≥ 0.40) or SGLang (≥ 0.5.17) only. ComfyUI compatibility is explicitly not a goal. ComfyUI-packed models and LoRAs are converted once at import.

4. **Import Model with safety gate:** Civitai/local intake → header detect → convert → quantize (FP8/NVFP4) → test-load + sample render → RBAC-guarded cleanup.

5. **Multi-user model library:** `global`/`user` visibility, `owner_id`, Import restricted to Admin/Engineer, deletion requires Admin or owner + zero active references.

6. **Admin secrets in `.env`:** Server secrets (`VASTAI_API_KEY`, `HF_TOKEN`, `CIVITAI_API_KEY`, `SMTP_*`) move to admin-only atomic `.env` (mode `0600`). Optional per-user overrides permitted.

7. **Ubuntu and WSL 2 only:** Native `redis-server` on Ubuntu 22.04+. A Windows host runs the application inside WSL 2. There is no native Windows installer and no Memurai. Docker is explicitly not used.

8. **Celery GPU routing:** Per-engine queues (`gpu_h3`, `gpu_audio`, `import_cpu`; `gpu_ltx` and `gpu_wan` removed in v1.5) with workers in isolated `.venvs/<engine>`.

9. **Spatial upscaler (v1.5 B11, December 2, 2026):** RelayVSR X2 through LightX2V's own PyTorch runner in `.venvs/upscale`, as a subprocess of the `gpu_h3` worker. It serves shot upscales, Stage-2, and the timeline export. Without the weights the app uses a labeled plain resize.

10. **Paid cloud connections (v1.5 B12, December 2, 2026):** Every paid connection is shown in the app while it exists, can be terminated from the app, and is destroyed when its job ends. Vast.ai is the only paid service.

11. **Redis 7.4:** The installer pins apt to the Redis 7.4 line; the official source also carries Redis 8, which the pinned client libraries were not tested against.

---

## Effort Estimate Summary

These were the planning estimates. The build itself is complete: Phases 0 to 5 were merged December 1 to December 2, 2026 (pull requests #3 to #9), and follow-on work through pull request #20 was merged by December 4, 2026.

| Phase | Estimate | Focus |
|-------|----------|-------|
| Phase 0 | 6–9 days | H3 converter proof plus Ref2VA, IC-LoRA, and Bernini-R gates on the RTX 5090 |
| Phase 1 | 6–8 days | Project lock, core-operation interface, Celery queues, library |
| Phase 2 | 7–10 days | Import Model, converter, quantizer, RBAC safety gate |
| Phase 3 | 14–18 days | All five core operations on each family, then Seed Hunter extras |
| Phase 4 | 6–9 days | Prompt IDE, LoRA governance, ASR/SAM |
| Phase 5 | 10–13 days | NLE seams, Vast.ai, native Redis, Bernini virtualenv |
| **Total** | **49–67 days (estimate)** | Supersedes 41–58 |

---

## Intended Readers

- **Primary:** AI build agent (all requirements stated as fact, no inference required)
- **Secondary:** Human engineering team
- **Tertiary:** Product stakeholders and technical reviewers

---

**Classification:** Independent Project — Confidential  
**Repository:** SidneyAnderson/AIMoveMaker  
**Authoritative Baseline:** `PRD/prd_text.txt`

---

*Last Updated: December 8, 2026*
