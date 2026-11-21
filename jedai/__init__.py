"""JedAI: an SWGEmu agent that plays from the screen, like a human."""

__version__ = "0.21.0"

# Vision models go on the GPU the local LLM isn't using (harness.cuda_visible_devices,
# "0" = the 3060 in PCI order). This used to live only in scripts/_bootstrap.py, so any
# code that imported jedai without going through a script (python -c, a quick probe,
# an agent's test snippet) put torch on CUDA's default device 0 = the 5070 Ti, which
# llama-server fills -> "CUDA out of memory" (7 Nov, and the 21 Nov 04:06 vram_too_tight
# escalation). Doing it here covers every import. Must run before torch is imported;
# an explicit CUDA_VISIBLE_DEVICES in the environment still wins.
import os as _os

if "CUDA_VISIBLE_DEVICES" not in _os.environ:
    try:
        from pathlib import Path as _Path

        import yaml as _yaml

        _cfg = _Path(__file__).resolve().parent.parent / "config" / "settings.yaml"
        _cuda = str((_yaml.safe_load(open(_cfg)) or {})
                    .get("harness", {}).get("cuda_visible_devices", "") or "")
        if _cuda:
            _os.environ["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
            _os.environ["CUDA_VISIBLE_DEVICES"] = _cuda
    except Exception:  # noqa: BLE001 - never stop an import over this
        pass
