"""Header-only classification and recursive scan (v1.4 LIB-02, LIB-03, IMPORT-05)."""
import json
import struct
import time

from backend.library_scan import classify_header, scan_root


def write_safetensors(path, tensors: dict, metadata: dict | None = None):
    header = dict(tensors)
    if metadata:
        header["__metadata__"] = metadata
    raw = json.dumps(header).encode()
    path.write_bytes(struct.pack("<Q", len(raw)) + raw)


def T(shape, dtype="BF16"):
    return {"dtype": dtype, "shape": shape, "data_offsets": [0, 0]}


def test_classify_h3_layouts():
    packed = {"blocks.0.attn.qkv_proj.weight": T([21504, 5376]), "adaln_basis": T([8, 2688])}
    assert classify_header(packed, {"converted_from": "diffusers MiniMax-H3 transformer"})["detected_layout"] == \
        "comfyui_packed"
    quant = {"blocks.0.attn.qkv_proj.weight": T([1, 1], "I8"), "blocks.0.attn.qkv_proj.comfy_quant": T([1])}
    assert classify_header(quant, {})["detected_layout"] == "comfyui_quant"
    # Metadata alone never makes a file "quantized": a LoRA trained on the int8 ConvRot base is plain float.
    assert classify_header({"w": T([1])}, {"h3_native_hq.topology": "bf16_edges_int8_interiors"})[
        "detected_layout"] == "unknown"
    kohya_on_convrot = {"lora_unet_blocks_0_attn_qkv_proj.lora_down.weight": T([32, 5376], "F32"),
                        "lora_unet_blocks_0_attn_qkv_proj.lora_up.weight": T([21504, 32], "F32")}
    assert classify_header(kohya_on_convrot, {"ss_sd_model_name": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
                                              "ss_minimax_h3_convrot_int8": "True"})["detected_layout"] == "lora"
    kohya = {"lora_unet_blocks_0_attn_qkv_proj.lora_down.weight": T([16, 5376]),
             "lora_unet_blocks_0_attn_qkv_proj.lora_up.weight": T([21504, 16])}
    res = classify_header(kohya, {})
    assert res["detected_layout"] == "lora" and "kohya" in res["notes"] and "[16]" in res["notes"]
    std = {"transformer_blocks.0.attn.to_q.weight": T([5376, 5376])}
    assert classify_header(std, {})["detected_layout"] == "standard_diffusers"
    assert classify_header({"foo": T([1])}, {})["detected_layout"] == "unknown"


def test_scan_root_walks_and_skips(tmp_path):
    old = time.time() - 3600
    conv = tmp_path / "converted" / "transformer_ref-modelopt-nvfp4-turbo4"
    conv.mkdir(parents=True)
    (conv / "manifest.json").write_text(json.dumps({"subfolder": "transformer_ref",
                                                    "class": "MiniMaxH3Transformer3DModel",
                                                    "merged_lora": "minimax_h3_ref2v_turbo_4step.safetensors"}))
    (conv / "modelopt_nvfp4.pth").write_bytes(b"0" * 10)
    vae = tmp_path / "MiniMax-H3" / "vae"
    vae.mkdir(parents=True)
    (vae / "config.json").write_text("{}")
    (vae / "diffusion_pytorch_model.safetensors").write_bytes(b"x")
    (tmp_path / "MiniMax-H3" / "model_index.json").write_text("{}")
    loras = tmp_path / "loras"
    loras.mkdir()
    write_safetensors(loras / "insta.safetensors", {"lora_unet_blocks_0_mlp_fc1.lora_down.weight": T([16, 5376])})
    write_safetensors(loras / "fresh.safetensors", {"x.lora_A.weight": T([4, 4])})
    (loras / "partial.safetensors.part").write_bytes(b"x")
    (loras / "dl.crdownload").write_bytes(b"x")
    import os

    for p in tmp_path.rglob("*"):
        if p.name != "fresh.safetensors":
            os.utime(p, (old, old))

    found = {f["relative_path"]: f for f in scan_root(str(tmp_path), quiet_s=30)}
    conv_f = found["converted/transformer_ref-modelopt-nvfp4-turbo4"]
    assert (conv_f["detected_layout"], conv_f["role"], conv_f["quant_format"]) == ("standard_diffusers",
                                                                                    "generator", "nvfp4")
    assert "merged LoRA" in conv_f["notes"]
    assert found["MiniMax-H3"]["role"] == "pipeline"
    assert (found["MiniMax-H3/vae"]["detected_layout"], found["MiniMax-H3/vae"]["role"]) == ("companion", "video_vae")
    assert found["loras/insta.safetensors"]["detected_layout"] == "lora"
    assert "loras/fresh.safetensors" not in found  # inside the quiet period (LIB-02)
    assert not any(k.endswith((".part", ".crdownload")) for k in found)
