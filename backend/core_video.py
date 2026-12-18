"""Core video family constants (PRD addendum v1.4 Sections A5 and A19, amended by v1.5).

v1.5 (December 2, 2026): MiniMax H3 is the only core video family. The tuples below are the single place the
allowed values live, so adding a family later is an amendment plus one edit here (v1.5 B1-02).
"""

# v1.5 B1-01: one family.
CORE_VIDEO_MODELS: tuple[str, ...] = ("minimax_h3",)

# v1.5 B2-02 / B5-03: converted base checkpoint pair a project uses (turbo LoRA merged before quantizing).
H3_BASE_VARIANTS: tuple[str, ...] = ("turbo4", "turbo8", "quality")
# turbo8 is the default (owner, December 17, 2026, v1.6 C17-06): in same-seed Ref2VA voice-over renders its picture and
# mouth motion came close to the quality base (mouth motion 0.89 and 0.97 alike) at under half the time (6 to 7 min
# against 14 for 141 frames at 1344x768), while turbo4 looked harder and glossier. turbo4 stays a choice for speed.
H3_DEFAULT_BASE_VARIANT = "turbo8"
# num_inference_steps per base. MiniMaxH3Scheduler.set_timesteps(n) builds n sigma points including the terminal 0, so
# a render makes n - 1 transformer passes. turbo4 runs 5 (4 passes): the owner picked it on December 13, 2026 after a
# same-seed A/B against 4 (3 passes), where 3 passes doubled a bottle in FL2VA and let Ref2VA faces drift; it costs
# about 0.2 GB more peak VRAM. turbo8 and quality are unchanged (7 and 19 passes).
H3_VARIANT_DEFAULT_STEPS = {"turbo4": 5, "turbo8": 8, "quality": 20}

# H3 transformer partitions (v1.4 A5.2): FL2VA on transformer/, Ref2VA on transformer_ref/.
H3_PARTITIONS: tuple[str, ...] = ("fl2va", "ref2va")

# v1.4 A19.1 CORE-01: the only user-facing video operations.
CORE_OPERATIONS: tuple[str, ...] = (
    "generate_shot",
    "continue_shot",
    "edit_shot",
    "keep_consistent",
    "restore_refine",
)

# Internal routes (VideoClip.mode). Set by the adapter, never accepted from a client as an operation.
# v1 values t2v/i2v/v2v stay for existing rows; r2v/rv2v were Bernini routes and are not added (v1.5 B1-05).
VIDEO_MODES: tuple[str, ...] = ("t2v", "i2v", "v2v", "t2va", "fl2va", "ref2va")
INTERNAL_ROUTE_NAMES: frozenset[str] = frozenset(
    {"t2va", "fl2va", "ref2va", "t2v", "i2v", "v2v", "r2v", "rv2v"}
)

# v1.4 A4.3 QUEUE-01 as amended by v1.5 B7-01.
ENGINE_QUEUES: tuple[str, ...] = ("gpu_h3", "gpu_audio", "import_cpu")
FAMILY_QUEUE = {"minimax_h3": "gpu_h3"}

# v1.4 A11.2 Job.type additions.
JOB_TYPES: tuple[str, ...] = (
    "image_generation", "video_generation", "audio_generation", "interpolation", "inpaint", "outpaint",
    "render", "export",
    "model_import", "model_scan", "sample_render", "video_preview", "latent_upscale", "video_upscale",
    "video_continuation", "dialogue_generation", "seam_grade",
    "transcription", "segmentation",  # Phase 4 Note N5, N7
)

VISIBILITY: tuple[str, ...] = ("global", "user")

# v1.5 B6-03: user LoRAs attached at run time on an H3 base.
H3_MAX_USER_LORAS = 3

# VRAM pass line used by Phase 0 and the profiler: 32 GB * 0.9 (v1.4 A14.1, 10% margin).
VRAM_PASS_LINE_GB = 28.8
