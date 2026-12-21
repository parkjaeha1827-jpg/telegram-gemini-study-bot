"""
pc_agent/test_mic.py - Direct Microphone, Audio DSP, Gemini STT & App Catalog Tester
====================================================================================
Usage:
  .venv\\Scripts\\python.exe pc_agent\\test_mic.py              # List mics, record 5s, test Gemini STT & app match
  .venv\\Scripts\\python.exe pc_agent\\test_mic.py --list-only  # List mics & scan installed Windows apps only
  .venv\\Scripts\\python.exe pc_agent\\test_mic.py --device 1   # Test specific microphone index
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


AGENT_DIR = str(Path(__file__).resolve().parent)
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)

import app_catalog as _ac  # noqa: E402
import desktop_agent as _da  # noqa: E402
import pc_agent as _pa  # noqa: E402
import voice_listener as _vl  # noqa: E402


def print_microphones() -> List[Dict[str, Any]]:
    mics = _vl.list_input_microphones()
    print("=== Microphones on This PC ===")
    if not mics:
        print("  (No input microphones detected!)")
        return []
    for m in mics:
        flags = []
        if m.get("is_default"):
            flags.append("DEFAULT")
        if m.get("is_bluetooth_hfp"):
            flags.append("WARNING: Bluetooth Hands-Free / Low Rate")
        flag_str = f" [{' | '.join(flags)}]" if flags else ""
        print(
            f"  [{m['index']}] {m['name']} | ch={m['channels']} | rate={m['sample_rate']}Hz{flag_str}"
        )
    return mics


def assess_audio_levels(pcm_bytes: bytes) -> Dict[str, Any]:
    import array

    rms = _vl.compute_pcm16_rms(pcm_bytes)
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    peak = 0
    if usable >= 2:
        arr = array.array("h")
        arr.frombytes(pcm_bytes[:usable])
        peak = max((abs(int(v)) for v in arr), default=0)

    if rms < 80.0 or peak < 300:
        verdict = "សំឡេងខ្សោយពេក (Too Quiet — សូមខិតជិត Mic ឬបង្កើន Mic Boost)"
    elif peak >= 31500:
        verdict = "សំឡេងឮខ្លាំងបែក (Clipping — សូមបន្ថយ Gain បន្តិច)"
    else:
        verdict = "កម្រិតសំឡេងល្អច្បាស់ (Good Signal)"
    return {"rms": round(rms, 1), "peak": int(peak), "verdict": verdict}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Test Microphone, Gemini Khmer STT & Windows App Catalog")
    parser.add_argument("--seconds", type=float, default=5.0, help="Recording duration in seconds (default 5.0)")
    parser.add_argument("--device", type=str, default=None, help="Mic index or substring override")
    parser.add_argument("--list-only", action="store_true", help="List microphones and scan installed apps without recording")
    args = parser.parse_args(argv)

    _pa.load_local_env()
    print(f"Gemini Keys: {_da.describe_loaded_gemini_keys()}")

    cat = _ac.scan_installed_apps(include_system_scans=True)
    print(f"App Catalog: Indexed {cat.get('count', 0)} installed Windows apps -> {_ac.DEFAULT_CATALOG_PATH}")
    print("Sample Apps:", ", ".join(_ac.get_installed_apps_summary(max_apps=20)))

    mics = print_microphones()
    if args.list_only or not mics:
        return 0 if mics else 1

    dev_spec = args.device if args.device is not None else (os.environ.get("PC_MIC_DEVICE") or "")
    dev_idx, dev_name, is_bt = _vl.resolve_mic_device(dev_spec)
    print(f"\nSelected Mic: index={dev_idx} name='{dev_name}' bt_hfp={is_bt}")
    if is_bt:
        print("⚠️ WARNING: Selected mic looks like Bluetooth Hands-Free (8kHz). Consider PC_MIC_DEVICE=<built-in/USB mic>.")

    dur = max(1.0, min(15.0, float(args.seconds)))
    print(f"Recording {dur:.1f}s @ 16000Hz mono... សូមនិយាយឥឡូវនេះ (ឧ. 'បើក Telegram' ឬ 'បើក Word')!")
    import sounddevice as sd  # type: ignore

    frames = int(round(16000 * dur))
    kw: Dict[str, Any] = {"samplerate": 16000, "channels": 1, "dtype": "int16"}
    if dev_idx is not None:
        kw["device"] = dev_idx
    rec = sd.rec(frames, **kw)
    sd.wait()
    raw_pcm = rec.tobytes()

    stats = assess_audio_levels(raw_pcm)
    print(f"Raw Audio Levels: RMS={stats['rms']} | Peak={stats['peak']} -> {stats['verdict']}")

    clean_pcm = _vl.preprocess_pcm16_audio(raw_pcm, sample_rate=16000, pad_tail_sec=0.25)
    wav_bytes = _vl.encode_pcm16_wav(clean_pcm, sample_rate=16000, channels=1)
    saved_path = _vl.save_debug_voice_wav(wav_bytes, enabled=True)
    print(f"Saved preprocessed audio: {saved_path} ({len(wav_bytes)} bytes)")

    print("Calling Gemini Audio STT (temperature=0.0 + Installed Apps grounding)...")
    ok, parsed, err = _da.parse_audio_command_to_goal(wav_bytes)
    if not ok:
        print(f"Gemini STT Error: {err}")
        return 1

    print(
        f"raw_transcript : {parsed.get('raw_transcript', '')!r}\n"
        f"heard_text     : {parsed.get('heard_text', '')!r}\n"
        f"confidence     : {parsed.get('confidence', '')}\n"
        f"intent_type    : {parsed.get('intent_type', '')}\n"
        f"corrected_goal : {parsed.get('goal', '')!r}\n"
        f"quick_action   : {parsed.get('quick_action', '')} params={parsed.get('quick_params', {})}"
    )

    cand_app = (
        (parsed.get("quick_params") or {}).get("app_key")
        or parsed.get("goal")
        or parsed.get("heard_text")
        or ""
    )
    if cand_app:
        res = _ac.resolve_installed_app(str(cand_app))
        m_name = (res.get("match") or {}).get("name") if res.get("match") else None
        print(
            f"App Resolver   : ok={res['ok']} match={m_name!r} score={res['score']} "
            f"type={res['match_type']} ambiguous={res['ambiguous']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
