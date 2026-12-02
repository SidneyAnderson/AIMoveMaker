"""In-place LoRA add for PEFT Linear layers (PRD addendum v1.5 B6-02; from phase0/vram_fit.py --lora-inplace).

PEFT 0.22 computes `result + lora_B(lora_A(x)) * scaling`, which allocates full-size temporaries per layer (about
3 GB on H3 feed-forward layers at 1024x576x124) and pushed Ref2VA with two LoRAs to 31.11 GB. This accumulates the
low-rank product straight into the base output with addmm_, so only the rank-r tensor is new. Variant adapters
(DoRA and others), merged layers and mixed-batch calls fall back to PEFT's own forward. Measured on 2026-12-01:
outputs match PEFT's to bf16 rounding (31 to 34 dB PSNR on rendered clips).
"""


def install_inplace_lora() -> None:
    from peft.tuners.lora import layer as lora_layer

    cls = lora_layer.Linear
    if getattr(cls, "_aimm_inplace", False):
        return
    original = cls.forward
    variant_keys = getattr(lora_layer, "VARIANT_KWARG_KEYS", ())

    def forward(self, x, *args, **kwargs):
        if (self.disable_adapters or self.merged or kwargs.get("adapter_names") is not None
                or any(a in self.lora_variant for a in self.active_adapters)):
            return original(self, x, *args, **kwargs)
        self._check_forward_args(x, *args, **kwargs)
        for k in variant_keys:
            kwargs.pop(k, None)
        result = self.base_layer(x, *args, **kwargs)
        if not result.is_contiguous():
            result = result.contiguous()
        out2d = result.view(-1, result.shape[-1])
        for name in self.active_adapters:
            if name not in self.lora_A:
                continue
            a, b = self.lora_A[name], self.lora_B[name]
            h = a(self.lora_dropout[name](self._cast_input_dtype(x, a.weight.dtype)))
            scale = self.scaling[name]
            out2d.addmm_(h.reshape(-1, h.shape[-1]).to(result.dtype), b.weight.to(result.dtype).t(), alpha=scale)
            if getattr(b, "bias", None) is not None:
                out2d.add_(b.bias.to(result.dtype), alpha=scale)
        return result

    cls.forward = forward
    cls._aimm_inplace = True
