"""ComfyUI H3 sources convert instead of being rejected (Dec 7, 2026): detection, LoRA rename, int8 ConvRot
dequantization for LoRAs and checkpoints. Small synthetic tensors only."""
import json

import pytest

torch = pytest.importorskip("torch")
from safetensors import safe_open  # noqa: E402
from safetensors.torch import save_file  # noqa: E402

from backend.importer.comfy_quant import (build_hadamard, convert_checkpoint, convert_lora,  # noqa: E402
                                          rotate_input_groups)
from backend.importer.convert import ImportStepError  # noqa: E402
from backend.importer.detect import detect  # noqa: E402
from backend.library_scan import classify_header, read_safetensors_header  # noqa: E402

G = torch.Generator().manual_seed(1)


def rnd(*shape):
    return torch.randn(*shape, generator=G)


def convrot_int8(w, group):
    """comfy-kitchen int8_tensorwise + ConvRot: rotate the input groups, per-row absmax scale, round."""
    out_f, in_f = w.shape
    h = build_hadamard(group)
    wr = (w.reshape(out_f, in_f // group, group) @ h.T).reshape(out_f, in_f)
    scale = (wr.abs().amax(dim=-1, keepdim=True) / 127.0).clamp(min=1e-30)
    return (wr / scale).round().clamp(-128, 127).to(torch.int8), scale.float()


def marker(group):
    return torch.tensor(list(json.dumps({"format": "int8_tensorwise", "convrot": True,
                                         "convrot_groupsize": group}).encode()), dtype=torch.uint8)


def load(path):
    with safe_open(str(path), "pt") as f:
        return {k: f.get_tensor(k) for k in f.keys()}, f.metadata()


def test_hadamard_is_orthogonal_and_rotation_inverts():
    for n in (4, 16, 64, 256):
        h = build_hadamard(n)
        assert torch.allclose(h @ h.T, torch.eye(n), atol=1e-5) and torch.allclose(h, h.T)
    w = rnd(8, 32)
    rotated = (w.reshape(8, 2, 16) @ build_hadamard(16).T).reshape(8, 32)
    assert torch.allclose(rotate_input_groups(rotated, 16), w, atol=1e-5)


def test_plain_lora_trained_on_convrot_base_is_not_flagged(tmp_path):
    """(a) The Civitai retro-fantasy file: F32 musubi LoRA whose metadata names the int8 ConvRot training base."""
    meta = {"ss_sd_model_name": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
            "ss_minimax_h3_convrot_int8": "True", "ss_network_module": "networks.lora_minimax_h3"}
    down, up = rnd(4, 64), rnd(192, 4)
    fdown, fup = rnd(4, 64), rnd(256, 4)
    src = tmp_path / "retro.safetensors"
    save_file({"lora_unet_blocks_0_attn_qkv_proj.lora_down.weight": down,
               "lora_unet_blocks_0_attn_qkv_proj.lora_up.weight": up,
               "lora_unet_blocks_0_attn_qkv_proj.alpha": torch.tensor(2.0),
               "lora_unet_blocks_0_mlp_fc1.lora_down.weight": fdown,
               "lora_unet_blocks_0_mlp_fc1.lora_up.weight": fup}, str(src), metadata=meta)
    tensors, metadata = read_safetensors_header(str(src))
    assert classify_header(tensors, metadata)["detected_layout"] == "lora"
    det = detect(str(src))
    assert det["layout"] == "lora" and det["lora"]["comfy_quant"] is False and det["lora"]["family_hint"] == "minimax_h3"

    dst = tmp_path / "retro.diffusers.safetensors"
    prov = convert_lora(str(src), str(dst))
    assert prov["lossy"] is False and prov["source_format"] == "musubi_kohya" and "split_qkv" in prov["conversion"]
    out, _ = load(dst)
    p = "transformer.transformer_blocks.0"
    q_up, k_up, v_up = up.chunk(3, 0)
    assert torch.equal(out[f"{p}.attn.to_q.lora_A.weight"], down)
    assert torch.allclose(out[f"{p}.attn.to_k.lora_B.weight"], k_up * 0.5)  # alpha 2 / rank 4 folded in
    assert torch.allclose(out[f"{p}.attn.to_v.lora_B.weight"], v_up * 0.5)
    gate, value = fup.chunk(2, 0)
    assert torch.equal(out[f"{p}.ff.net.0.proj.lora_B.weight"], torch.cat([value, gate]))
    assert torch.equal(out[f"{p}.ff.net.0.proj.lora_A.weight"], fdown)
    assert len(out) == 8 and out[f"{p}.attn.to_q.lora_A.weight"].dtype == torch.float32


def test_comfyui_named_lora_renames(tmp_path):
    src = tmp_path / "c.safetensors"
    save_file({"diffusion_model.blocks.3.attn.out_proj.lora_A.weight": rnd(2, 32),
               "diffusion_model.blocks.3.attn.out_proj.lora_B.weight": rnd(16, 2),
               "diffusion_model.final_layer.adaln_proj.linear.lora_A.weight": rnd(2, 8),
               "diffusion_model.final_layer.adaln_proj.linear.lora_B.weight": rnd(4, 2)}, str(src))
    dst = tmp_path / "c.out.safetensors"
    convert_lora(str(src), str(dst))
    out, _ = load(dst)
    assert set(out) == {"transformer.transformer_blocks.3.attn.to_out.0.lora_A.weight",
                        "transformer.transformer_blocks.3.attn.to_out.0.lora_B.weight",
                        "transformer.norm_out.linear.lora_A.weight", "transformer.norm_out.linear.lora_B.weight"}


def test_int8_convrot_lora_dequantizes(tmp_path):
    """(b) on a LoRA: the down matrix stored as int8 ConvRot is dequantized and rotated back, then renamed."""
    down, up = rnd(4, 64), rnd(48, 4)
    q, scale = convrot_int8(down, 16)
    src = tmp_path / "q.safetensors"
    save_file({"diffusion_model.blocks.0.mlp.fc2.lora_down.weight": q,
               "diffusion_model.blocks.0.mlp.fc2.lora_down.weight_scale": scale,
               "diffusion_model.blocks.0.mlp.fc2.lora_down.comfy_quant": marker(16),
               "diffusion_model.blocks.0.mlp.fc2.lora_up.weight": up}, str(src))
    tensors, _ = read_safetensors_header(str(src))
    assert classify_header(tensors, {})["detected_layout"] == "lora"
    det = detect(str(src))
    assert det["lora"]["comfy_quant"] is True
    dst = tmp_path / "q.out.safetensors"
    prov = convert_lora(str(src), str(dst))
    assert prov["lossy"] is True and prov["dequantized_layers"] == 1 and "dequantize_comfy_quant" in prov["conversion"]
    out, meta = load(dst)
    got = out["transformer.transformer_blocks.0.ff.net.2.lora_A.weight"].float()
    assert out["transformer.transformer_blocks.0.ff.net.2.lora_A.weight"].dtype == torch.bfloat16
    assert (got - down).abs().max() < 0.05 and json.loads(meta["aimm_conversion"])["lossy"] is True


def _comfy_checkpoint(path, d=16, ffn=32, pruned=False):
    """A tiny ComfyUI-layout H3 transformer, block linears int8 ConvRot like Comfy-Org's *_int8_convrot files."""
    dense = {"blocks.0.attn.qkv_proj.weight": rnd(3 * d, d), "blocks.0.attn.out_proj.weight": rnd(d, d),
             "blocks.0.mlp.fc1.weight": rnd(2 * ffn, d), "blocks.0.mlp.fc2.weight": rnd(d, ffn)}
    sd = {}
    for k, w in dense.items():
        layer = k[: -len(".weight")]
        sd[k], sd[layer + ".weight_scale"] = convrot_int8(w, 16)
        sd[layer + ".comfy_quant"] = marker(16)
    sd.update({"blocks.0.norm1.weight": torch.ones(d, dtype=torch.bfloat16),
               "blocks.0.attn.q_norm.weight": torch.ones(4, dtype=torch.bfloat16),
               "token_refiner.blocks.0.attn.qkv_proj.weight": rnd(3 * d, d).bfloat16(),
               "final_layer.adaln_proj.linear.weight": rnd(2 * d, 8).bfloat16(),
               "final_layer.video_out.weight": rnd(8, d), "video_patch_proj.weight": rnd(d, 8),
               "rope.inv_freq": rnd(4)})
    if pruned:
        sd["adaln_t_table"] = rnd(1025, 8)
    save_file(sd, str(path))
    return dense, sd


def test_int8_convrot_checkpoint_converts(tmp_path):
    """(b) on a checkpoint: dequantize, undo ConvRot, rename, split qkv, swap fc1, shard, index, config."""
    src = tmp_path / "minimax_h3_fl2va_int8_convrot.safetensors"
    dense, sd = _comfy_checkpoint(src)
    tensors, _ = read_safetensors_header(str(src))
    assert classify_header(tensors, {})["detected_layout"] == "comfyui_quant"
    cfg = tmp_path / "config.json"
    cfg.write_text('{"_class_name": "MiniMaxH3Transformer3DModel"}')
    out_dir = tmp_path / "transformer"
    prov = convert_checkpoint(str(src), out_dir, cfg, shard_bytes=2000)
    assert prov["lossy"] is True and prov["dequantized_layers"] == 4 and prov["shards"] > 1
    index = json.loads((out_dir / "diffusion_pytorch_model.safetensors.index.json").read_text())["weight_map"]
    assert (out_dir / "config.json").exists() and "rope.inv_freq" not in str(index)
    got = {}
    for k, shard in index.items():
        with safe_open(str(out_dir / shard), "pt") as f:
            got[k] = f.get_tensor(k)
    q, k_, v = dense["blocks.0.attn.qkv_proj.weight"].chunk(3, 0)
    for name, ref in (("to_q", q), ("to_k", k_), ("to_v", v)):
        t = got[f"transformer_blocks.0.attn.{name}.weight"]
        assert t.dtype == torch.bfloat16 and (t.float() - ref).abs().max() < 0.06
    gate, value = dense["blocks.0.mlp.fc1.weight"].chunk(2, 0)
    assert (got["transformer_blocks.0.ff.net.0.proj.weight"].float() - torch.cat([value, gate])).abs().max() < 0.06
    assert (got["transformer_blocks.0.attn.to_out.0.weight"].float() - dense["blocks.0.attn.out_proj.weight"]
            ).abs().max() < 0.06
    assert {"transformer_blocks.0.norm1.weight", "transformer_blocks.0.attn.norm_q.weight", "norm_out.linear.weight",
            "proj_out.weight", "proj_in.weight", "token_refiner.refiner_blocks.0.attn.to_q.weight"} <= set(got)
    # Non-quantized tensors are copied bit for bit.
    assert torch.equal(got["proj_in.weight"], sd["video_patch_proj.weight"])


def test_pruned_checkpoint_fails_with_reason(tmp_path):
    src = tmp_path / "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
    _comfy_checkpoint(src, pruned=True)
    with pytest.raises(ImportStepError) as exc:
        convert_checkpoint(str(src), tmp_path / "out", None)
    assert exc.value.error_code == "conversion_failed" and "pruned" in exc.value.message
    assert src.exists()


def test_lycoris_lora_fails_with_reason(tmp_path):
    src = tmp_path / "l.safetensors"
    save_file({"lora_unet_blocks_0_mlp_fc2.lora_down.weight": rnd(2, 8),
               "lora_unet_blocks_0_mlp_fc2.lora_up.weight": rnd(8, 2),
               "lora_unet_blocks_0_mlp_fc2.dora_scale": rnd(1, 8)}, str(src))
    with pytest.raises(ImportStepError) as exc:
        convert_lora(str(src), str(tmp_path / "o.safetensors"))
    assert exc.value.error_code == "lora_conversion_failed" and "DoRA" in exc.value.message
