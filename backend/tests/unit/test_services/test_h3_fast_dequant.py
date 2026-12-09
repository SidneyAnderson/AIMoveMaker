"""install_fast_nvfp4_dequant: NVFP4 weights on the GPU go through ModelOpt's fast kernel; everything else takes the
stock path. ModelOpt is replaced by small fakes, so this runs without a GPU or modelopt."""
import sys
import types

import pytest
import torch

from backend.engines import h3_runtime


class _Data:
    def __init__(self, cuda):
        self.is_cuda = cuda


def _fake_modelopt(monkeypatch):
    calls = []

    class NVFP4QTensor:
        def __init__(self, cuda=True):
            self._quantized_data = _Data(cuda)

        def dequantize(self, **kw):
            calls.append(("fast" if kw.get("fast") else "plain", kw))
            return "fast-result"

    class TensorQuantizer:
        def __init__(self, scale_dtype=torch.float8_e4m3fn, double=1.0):
            self._scale = torch.zeros(2, dtype=scale_dtype)
            self._double_scale = double
            self.block_sizes = {-1: 16}

        def dequantize(self, inputs):
            calls.append(("stock", inputs))
            return "stock-result"

    class Wrapper:
        def __init__(self, qt):
            self.qt = qt

        def get_qtensor(self):
            return self.qt

    mods = {
        "modelopt": {}, "modelopt.torch": {}, "modelopt.torch.kernels": {}, "modelopt.torch.kernels.quantization": {},
        "modelopt.torch.kernels.quantization.gemm": {},
        "modelopt.torch.kernels.quantization.gemm.fp4_kernel": {"fp4_dequantize": lambda *a, **k: None},
        "modelopt.torch.quantization": {}, "modelopt.torch.quantization.nn": {},
        "modelopt.torch.quantization.nn.modules": {},
        "modelopt.torch.quantization.nn.modules.tensor_quantizer": {"TensorQuantizer": TensorQuantizer},
        "modelopt.torch.quantization.qtensor": {},
        "modelopt.torch.quantization.qtensor.nvfp4_tensor": {"NVFP4QTensor": NVFP4QTensor},
    }
    for name, attrs in mods.items():
        mod = types.ModuleType(name)
        mod.__path__ = []
        for k, v in attrs.items():
            setattr(mod, k, v)
        monkeypatch.setitem(sys.modules, name, mod)
    return TensorQuantizer, NVFP4QTensor, Wrapper, calls


def test_nvfp4_on_the_gpu_uses_the_fast_kernel(monkeypatch):
    TQ, QT, Wrapper, calls = _fake_modelopt(monkeypatch)
    monkeypatch.setattr(h3_runtime, "FAST_DEQUANT", True)
    assert h3_runtime.install_fast_nvfp4_dequant() is True
    assert h3_runtime.install_fast_nvfp4_dequant() is True  # idempotent: the stock method is kept once
    assert TQ._aimm_stock_dequantize.__name__ == "dequantize" and TQ._aimm_fast_dequant
    assert TQ().dequantize(Wrapper(QT(cuda=True))) == "fast-result"
    kind, kw = calls[-1]
    assert kind == "fast" and kw["block_sizes"] == {-1: 16} and kw["double_scale"] == 1.0


@pytest.mark.parametrize("make", [
    lambda TQ, QT, W: (TQ(), W(QT(cuda=False))),                              # weight on the CPU (streamed or mmap)
    lambda TQ, QT, W: (TQ(scale_dtype=torch.uint8), W(QT())),                 # TensorRT-LLM style scales
    lambda TQ, QT, W: (TQ(double=None), W(QT())),                             # no second-level scale
    lambda TQ, QT, W: (TQ(), W(object())),                                    # not an NVFP4 tensor
])
def test_anything_else_takes_the_stock_path(monkeypatch, make):
    TQ, QT, Wrapper, calls = _fake_modelopt(monkeypatch)
    monkeypatch.setattr(h3_runtime, "FAST_DEQUANT", True)
    h3_runtime.install_fast_nvfp4_dequant()
    quantizer, weight = make(TQ, QT, Wrapper)
    assert quantizer.dequantize(weight) == "stock-result" and calls[-1][0] == "stock"


def test_switched_off_or_without_modelopt(monkeypatch):
    TQ, *_ = _fake_modelopt(monkeypatch)
    monkeypatch.setattr(h3_runtime, "FAST_DEQUANT", False)
    assert h3_runtime.install_fast_nvfp4_dequant() is False and not hasattr(TQ, "_aimm_fast_dequant")
    monkeypatch.setattr(h3_runtime, "FAST_DEQUANT", True)
    monkeypatch.setitem(sys.modules, "modelopt.torch.kernels.quantization.gemm.fp4_kernel", None)  # no triton kernel
    assert h3_runtime.install_fast_nvfp4_dequant() is False and not hasattr(TQ, "_aimm_fast_dequant")
