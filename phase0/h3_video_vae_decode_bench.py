"""Times the MiniMax-H3 video VAE decode alone with random latents (December 16, 2026).
Usage, in .venvs/h3 from the clone: python phase0/h3_video_vae_decode_bench.py {resident|pinned|stream} W H FRAMES
  resident: the VAE on the card; pinned: leaf-level offload from pinned RAM; stream: leaf-level offload with
  low_cpu_mem_usage=True (the runtime's setting before December 16). Prints one JSON line."""
import sys, time, json, torch
from diffusers import ModularPipeline
from diffusers.hooks import apply_group_offloading
mode, W, H, F = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
pipe = ModularPipeline.from_pretrained("/home/sid/aimm-models/MiniMax-H3")
pipe.load_components(names=["vae"], dtype=torch.bfloat16)
vae = pipe.vae
nbytes = sum(p.numel() * p.element_size() for p in vae.parameters())
kw = dict(onload_device=torch.device("cuda"), offload_device=torch.device("cpu"), offload_type="leaf_level", use_stream=True)
if mode == "stream":
    apply_group_offloading(vae, low_cpu_mem_usage=True, **kw)
elif mode == "pinned":
    apply_group_offloading(vae, low_cpu_mem_usage=False, **kw)
else:
    vae.to("cuda")
c, tr, sr = vae.config.latent_channels, vae.temporal_compression_ratio, vae.spatial_compression_ratio
T = (F - 1) // tr + 1
g = torch.Generator("cpu").manual_seed(0)
lat = torch.randn(1, c, T, H // sr, W // sr, generator=g).to("cuda", torch.bfloat16)
torch.cuda.synchronize(); torch.cuda.reset_peak_memory_stats()
t = time.time()
with torch.no_grad():
    out = vae.decode(lat, return_dict=False)[0]
torch.cuda.synchronize()
print(json.dumps({"mode": mode, "size": [W, H], "frames": F, "latent_frames": T, "vae_gb": round(nbytes / 1e9, 2),
                  "decode_s": round(time.time() - t, 1), "peak_alloc_gb": round(torch.cuda.max_memory_allocated() / 1e9, 2),
                  "out": list(out.shape)}), flush=True)
