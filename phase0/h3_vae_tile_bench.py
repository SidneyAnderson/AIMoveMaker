"""Decodes captured latents with either H3 VAE at several tile sizes, streamed from pinned RAM and resident, and
compares each with the vendor's 256-pixel tiles (December 16, 2026). Usage, in .venvs/h3:
  python phase0/h3_vae_tile_bench.py {image|video} LATENTS.pt OUTDIR 256,512,whole
Result: tiles above 256 px decode much faster but print a grid pattern over the picture (both VAEs), so the tile
size stays at 256. See phase0/results/precision/vae_decode/tiles_*.json."""
