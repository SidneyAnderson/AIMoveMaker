# H3 render time: where a Ref2VA render spends its time (December 9, 2026)

Measured on MesaAI (RTX 5090 32 GB, WSL 2) with the app's `H3Runtime`, outside the app, holding the app's GPU mutex. No app job was queued or running. ComfyUI was left running and held about 1 GB.

## Case

Ref2VA, turbo4, 1344x768, 124 frames, 4 steps, seed 42, two image references (two 1344x768 stills from the December 7 test project), `MM_SYSTEM_RAM_BUDGET_FRACTION=0.5`, `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`. Placement was the same in both runs: transformer split with 3 blocks streamed (0.7 GB pinned, 0.2 GB mmap), all 50 blocks row-chunked, text encoder split with 13 layers unused past the conditioning layer.

## Result

| Stage | ModelOpt default dequantize | Fast dequantize (this change) |
|---|---|---|
| Text encoder load | 103.1 s | 92.5 s |
| Transformer load | 104.9 s | 114.5 s |
| Transformer forwards (3) | 149.1 s (51.0, 49.0, 49.1) | 134.5 s (47.0, 43.6, 43.9) |
| Video VAE decode | 148.1 s | 139.0 s |
| Render wall | 576.7 s | 565.6 s |
| Peak reserved / allocated | 28.08 / 26.00 GB | 27.99 / 25.46 GB |

The turbo4 schedule ran 3 transformer forwards for 4 steps.

## Fast NVFP4 dequantize

The checkpoints are ModelOpt W4A16 NVFP4. There is no 4-bit GEMM on this path, so every linear call first dequantizes its weight to bf16. ModelOpt's default does that in PyTorch ops with an int64 lookup index; its own Triton kernel (`fast=True`) does the same job.

* One Ref2VA block (7 NVFP4 linears): 21.3 ms and up to 3.77 GB transient on the default path, 1.3 ms and 0.52 GB with the kernel.
* Output: 1,176 NVFP4 linears compared across the FL2VA and Ref2VA transformers and the text encoder. 1,159 are bit-identical. In the other 17, 0.7 to 5% of the weights differ by one bf16 rounding step (values on a rounding midpoint; the two paths multiply the scales in a different order). No NaN or inf on either path. The two clips show the same scene, framing and motion.
* Effect on a render: transformer forwards 10% faster, peak allocation 0.5 GB lower. The render wall moves 2% because the forwards are a quarter of it.

`install_fast_nvfp4_dequant()` in `backend/engines/h3_runtime.py` turns it on; `MM_H3_FAST_DEQUANT=0` turns it off.

## Where the rest goes: reading weights over 9p

About 200 s of each render above is loading the text encoder (21.9 GB) and the transformer (18.8 GB) from `/mnt/a`, a Windows drive that WSL mounts over 9p (roughly 170 to 230 MB/s). With the owner's approval the files this render reads (the official layout without its unused bf16 weights, the NVFP4 text encoder and the turbo4 Ref2VA transformer, 50 GB) were copied to the WSL ext4 disk at `/home/sid/aimm-models`, and the same render was run from each location. Both runs used the fast dequantize. Before each run the weight files were dropped from the Linux page cache (`posix_fadvise DONTNEED`), so both loads were cold.

| Stage | `/mnt/a` (9p) | `/home/sid/aimm-models` (ext4) |
|---|---|---|
| Pipeline load (VAEs, configs) | 32.4 s | 13.2 s |
| Text encoder load | 139.7 s | 24.7 s |
| Transformer load | 114.8 s | 33.4 s |
| Transformer forwards (3) | 134.1 s | 131.4 s |
| Video VAE decode | 142.6 s | 129.6 s |
| Render wall | 624.4 s | 398.4 s |
| Run wall | 659.7 s | 415.3 s |

The frames were byte-identical (same SHA-256) between the two locations and the fast dequantize run above. The `/mnt/a` run started with 0.4 GB of free RAM (the page cache still held the copy), which may have slowed its text encoder load; the two earlier `/mnt/a` runs loaded it in 92.5 and 103.1 s. Against those runs the ext4 render is still about 170 s (30%) shorter.

Copying took 111 s for the layout and 394 s for the two checkpoints (about 100 MB/s from `/mnt/a`).

A run without `expandable_segments` (the harness imported torch before the app set it) reached 32.2 and 35.2 GB reserved on the 32 GB card and spilled into shared system memory, which made the forwards 5 to 20 times slower. Workers set it in `start.sh` and `backend/celery_app.py` (C16-04), so app jobs are not affected.
