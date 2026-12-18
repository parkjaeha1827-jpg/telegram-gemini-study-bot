"""
Live Health Checker & WHO Biometrics Analysis Service
File: health_service.py
Provides:
1. Interactive Telegram Mini App `/health-check` with:
   - Robust Fingertip Camera PPG Heart Rate Scanner (safe `video.play()` + readiness wait,
     camera constraint fallback, guarded torch check, 60x60 probe, 0.7s detrending + 4-frame
     smoothing, live waveform canvas, and Autocorrelation + Adaptive Peak Detection using
     real `performance.now()` timestamps across 42–180 BPM)
   - Dedicated Tap BPM mode (`👆 វាស់ដោយចុច (Tap)`) for PCs & devices without Flash
   - Instant Client-Side WHO Calculator (0ms) + Fast Gemini Advice Backend (`POST /api/health-analyze`)
2. Chat & Photo WHO Analysis Helpers for `/health` command (numbers, lab slips, BP monitor photos)
"""

from __future__ import annotations

import html
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

HEALTH_DISCLAIMER_KM = (
    "ℹ️ លទ្ធផលនេះសម្រាប់តែតាមដានបឋមប៉ុណ្ណោះ មិនជំនួសឧបករណ៍ពេទ្យ ឬការពិនិត្យពីវេជ្ជបណ្ឌិតឡើយ។"
)

# Fast, currently active Gemini models (never gemini-2.5-flash 404 or omni 429)
HEALTH_AI_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
)


def evaluate_heart_rate_who(bpm: float) -> Dict[str, str]:
    val = int(round(bpm))
    if val < 45:
        return {
            "level": "low",
            "label": "ទាបខុសធម្មតា (Severe Bradycardia < 45 BPM)",
            "advice": "គួរពិគ្រោះគ្រូពេទ្យភ្លាមៗ បើមានវិលមុខ ឬអស់កម្លាំង",
        }
    if val < 60:
        return {
            "level": "borderline",
            "label": "ចង្វាក់បេះដូងដើរយឺត (Bradycardia < 60 BPM)",
            "advice": "អាចជារឿងធម្មតាសម្រាប់អ្នកហាត់កីឡា ប៉ុន្តែបើវិលមុខគួរជួបពេទ្យ",
        }
    if val <= 100:
        return {
            "level": "normal",
            "label": "ធម្មតាតាមស្តង់ដារ WHO (60–100 BPM)",
            "advice": "ចង្វាក់បេះដូងពេលសម្រាកស្ថិតក្នុងកម្រិតល្អ",
        }
    if val <= 120:
        return {
            "level": "elevated",
            "label": "ចង្វាក់បេះដូងដើរញាប់បន្តិច (> 100 BPM)",
            "advice": "សម្រាក ៥–១០ នាទី ផឹកទឹក រួចវាស់ម្ដងទៀត",
        }
    return {
        "level": "high",
        "label": "ចង្វាក់បេះដូងដើរញាប់ខ្លាំង (Tachycardia > 120 BPM)",
        "advice": "គួរសម្រាកភ្លាម ហើយពិគ្រោះគ្រូពេទ្យបើនៅតែញាប់",
    }


def evaluate_blood_pressure_who(systolic: float, diastolic: float) -> Dict[str, str]:
    s = float(systolic)
    d = float(diastolic)
    if s >= 180 or d >= 120:
        return {
            "level": "critical",
            "label": "គ្រោះថ្នាក់បន្ទាន់ (Hypertensive Crisis >= 180/120 mmHg)",
            "advice": "ប្រញាប់ទៅមន្ទីរពេទ្យជាបន្ទាន់!",
        }
    if s >= 160 or d >= 100:
        return {
            "level": "high",
            "label": "លើសសម្ពាធឈាមកម្រិត ២ WHO (Stage 2 >= 160/100 mmHg)",
            "advice": "គួរជួបគ្រូពេទ្យពិនិត្យ និងតាមដានការព្យាបាលឱ្យបានឆាប់",
        }
    if s >= 140 or d >= 90:
        return {
            "level": "high",
            "label": "លើសសម្ពាធឈាមកម្រិត ១ WHO (Stage 1 >= 140/90 mmHg)",
            "advice": "កាត់បន្ថយប្រៃ គ្រប់គ្រងស្ត្រេស ហាត់ប្រាណ និងជួបគ្រូពេទ្យតាមដាន",
        }
    if (130 <= s <= 139) or (80 <= d <= 89):
        return {
            "level": "borderline",
            "label": "លើសបន្តិច / High Normal (130-139 / 80-89 mmHg)",
            "advice": "បន្ថយអាហារប្រៃ ហាត់ប្រាណទៀងទាត់ ៣០ នាទី/ថ្ងៃ",
        }
    if 120 <= s <= 129 and d < 80:
        return {
            "level": "elevated",
            "label": "លើសបន្តិច (Elevated 120-129 / <80 mmHg)",
            "advice": "រក្សាទម្ងន់សមស្រប បន្ថយប្រៃ និងគេងឱ្យគ្រប់គ្រាន់",
        }
    if s < 90 or d < 60:
        return {
            "level": "low",
            "label": "សម្ពាធឈាមទាប (Hypotension < 90/60 mmHg)",
            "advice": "ផឹកទឹកឱ្យគ្រប់ សម្រាក និងពិនិត្យពេទ្យបើមានអាការៈវិលមុខ",
        }
    return {
        "level": "normal",
        "label": "ធម្មតា WHO (< 120/80 mmHg)",
        "advice": "រក្សាទម្លាប់រស់នៅ និងរបបអាហារល្អបន្តទៀត!",
    }


def evaluate_glucose_who(value: float, fasting: bool = True, unit: str = "mg/dL") -> Dict[str, str]:
    v = float(value)
    if str(unit or "").lower().startswith("mmol") or v < 35:
        mg = v * 18.0182
    else:
        mg = v
    mmol = mg / 18.0182

    if mg < 70:
        return {
            "level": "low",
            "label": f"ជាតិស្ករទាប ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
            "advice": "អាចញ៉ាំទឹកផ្លែឈើ ឬស្ករគ្រាប់បន្តិច និងតាមដានអាការៈញ័រ/វិលមុខ",
        }

    if fasting:
        if mg < 100:
            return {
                "level": "normal",
                "label": f"ជាតិស្ករមុនអាហារធម្មតា WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "កម្រិតល្អ (< 100 mg/dL ឬ < 5.6 mmol/L)",
            }
        if mg < 126:
            return {
                "level": "borderline",
                "label": f"ត្រៀមទឹកនោមផ្អែម WHO / IFG ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "បន្ថយបាយស/ភេសជ្ជៈផ្អែម និងហាត់ប្រាណទៀងទាត់",
            }
        return {
            "level": "high",
            "label": f"ជាតិស្ករខ្ពស់ WHO / សញ្ញាទឹកនោមផ្អែម ({mg:.0f} mg/dL / {mmol:.1f} mmol/L >= 126)",
            "advice": "គួរទៅមន្ទីរពេទ្យពិនិត្យ HbA1c និងពិគ្រោះគ្រូពេទ្យ",
        }
    else:
        if mg < 140:
            return {
                "level": "normal",
                "label": f"ជាតិស្ករក្រោយអាហារធម្មតា WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "កម្រិតល្អ (< 140 mg/dL ឬ < 7.8 mmol/L)",
            }
        if mg < 200:
            return {
                "level": "borderline",
                "label": f"ត្រៀមទឹកនោមផ្អែម / ខ្ពស់បន្តិច ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "គួរពិនិត្យជាតិស្ករពេលព្រឹកតមអាហារ និងគ្រប់គ្រងជាតិផ្អែម",
            }
        return {
            "level": "high",
            "label": f"ជាតិស្ករក្រោយអាហារខ្ពស់ខ្លាំង WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L >= 200)",
            "advice": "គួរជួបគ្រូពេទ្យពិនិត្យជំងឺទឹកនោមផ្អែមជាបន្ទាន់",
        }


def _to_mg_dl_chol(val: float) -> Tuple[float, str]:
    """Auto-converts mmol/L (< 25 for TC, < 15 for LDL/HDL) to mg/dL for WHO grading."""
    v = float(val)
    if v < 25:
        mg = v * 38.67
        return mg, f"{mg:.0f} mg/dL / {v:.1f} mmol/L"
    mmol = v / 38.67
    return v, f"{v:.0f} mg/dL / {mmol:.1f} mmol/L"


def evaluate_lipids_who(
    total_chol: Optional[float] = None,
    ldl: Optional[float] = None,
    hdl: Optional[float] = None,
    triglycerides: Optional[float] = None,
) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    if total_chol is not None:
        tc, fmt = _to_mg_dl_chol(total_chol)
        if tc >= 240:
            results.append({"metric": "Total Cholesterol", "level": "high", "label": f"ខ្លាញ់សរុបខ្ពស់ ({fmt} >= 240)", "advice": "តមខ្លាញ់សត្វ អាហារបំពង និងជួបគ្រូពេទ្យពិនិត្យ"})
        elif tc >= 200:
            results.append({"metric": "Total Cholesterol", "level": "borderline", "label": f"ខ្លាញ់សរុបខ្ពស់បង្គួរ ({fmt})", "advice": "បង្កើនបន្លែផ្លែឈើ និងហាត់ប្រាណទៀងទាត់"})
        else:
            results.append({"metric": "Total Cholesterol", "level": "normal", "label": f"ខ្លាញ់សរុបធម្មតា ({fmt} < 200)", "advice": "កម្រិតខ្លាញ់សរុបល្អ"})

    if ldl is not None:
        raw_l = float(ldl)
        val = raw_l * 38.67 if raw_l < 15 else raw_l
        fmt = f"{val:.0f} mg/dL / {val/38.67:.1f} mmol/L"
        if val >= 160:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "high", "label": f"LDL ខ្ពស់ ({fmt} >= 160)", "advice": "កាត់បន្ថយខ្លាញ់ឆ្អែត ស្បែកសត្វ និងគ្រឿងក្នុង"})
        elif val >= 130:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "borderline", "label": f"LDL ខ្ពស់បន្តិច ({fmt})", "advice": "បន្ថយអាហារបំពង និងបង្កើនកាកសរសៃ"})
        else:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "normal", "label": f"LDL ធម្មតា ({fmt} < 130)", "advice": "កម្រិត LDL ល្អ"})

    if hdl is not None:
        raw_h = float(hdl)
        val = raw_h * 38.67 if raw_h < 10 else raw_h
        fmt = f"{val:.0f} mg/dL / {val/38.67:.1f} mmol/L"
        if val < 40:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "borderline", "label": f"HDL ទាប ({fmt} < 40)", "advice": "ហាត់ប្រាណ និងញ៉ាំខ្លាញ់ល្អ (ត្រីសមុទ្រ ផ្លែបឺរ គ្រាប់ធញ្ញជាតិ)"})
        else:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "normal", "label": f"HDL ល្អ ({fmt} >= 40)", "advice": "កម្រិតខ្លាញ់ល្អការពារសរសៃឈាម"})

    if triglycerides is not None:
        raw_tg = float(triglycerides)
        val = raw_tg * 88.57 if raw_tg < 15 else raw_tg
        fmt = f"{val:.0f} mg/dL / {val/88.57:.1f} mmol/L"
        if val >= 200:
            results.append({"metric": "Triglycerides", "level": "high", "label": f"ទ្រីគ្លីសេរីតខ្ពស់ ({fmt} >= 200)", "advice": "តមគ្រឿងស្រវឹង ស្ករផ្អែម និងអាហារខ្លាញ់"})
        elif val >= 150:
            results.append({"metric": "Triglycerides", "level": "borderline", "label": f"ទ្រីគ្លីសេរីតខ្ពស់បង្គួរ ({fmt})", "advice": "បន្ថយបាយ/ភេសជ្ជៈផ្អែម និងហាត់ប្រាណ"})
        else:
            results.append({"metric": "Triglycerides", "level": "normal", "label": f"ទ្រីគ្លីសេរីតធម្មតា ({fmt} < 150)", "advice": "កម្រិតទ្រីគ្លីសេរីតល្អ"})

    return results


def parse_health_metrics(text: str) -> Dict[str, Any]:
    """Parses BP (e.g. 120/80), heart rate (bpm), glucose, and cholesterol from free-form text."""
    raw = (text or "").strip()
    metrics: Dict[str, Any] = {}

    m_bp = re.search(r"\b(2[0-4]\d|1\d\d|[6-9]\d)\s*/\s*(1[0-4]\d|[4-9]\d)\b", raw)
    if m_bp:
        metrics["systolic"] = int(m_bp.group(1))
        metrics["diastolic"] = int(m_bp.group(2))

    m_bpm = re.search(r"(?:ជីពចរ|ចង្វាក់បេះដូង|heart\s*rate|pulse|hr|bpm)\s*[:=]?\s*(\d{2,3})", raw, re.IGNORECASE)
    if not m_bpm:
        m_bpm = re.search(r"\b(\d{2,3})\s*bpm\b", raw, re.IGNORECASE)
    if m_bpm:
        metrics["heart_rate"] = int(m_bpm.group(1))

    m_glu = re.search(r"(?:ជាតិស្ករ|ស្ករ|glucose|sugar|fbs|rbs)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(mmol/l|mg/dl)?", raw, re.IGNORECASE)
    if m_glu:
        metrics["glucose"] = float(m_glu.group(1))
        if m_glu.group(2):
            metrics["glucose_unit"] = m_glu.group(2)

    m_tc = re.search(r"(?:ខ្លាញ់សរុប|កូឡេស្តេរ៉ុល|cholesterol|chol|tc)\s*[:=]?\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if m_tc:
        metrics["total_chol"] = float(m_tc.group(1))

    m_ldl = re.search(r"\bldl\s*[:=]?\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if m_ldl:
        metrics["ldl"] = float(m_ldl.group(1))

    m_hdl = re.search(r"\bhdl\s*[:=]?\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if m_hdl:
        metrics["hdl"] = float(m_hdl.group(1))

    m_tg = re.search(r"(?:triglycerides|ទ្រីគ្លីសេរីត|\btg)\s*[:=]?\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if m_tg:
        metrics["triglycerides"] = float(m_tg.group(1))

    return metrics


def summarize_who_assessment(metrics: Dict[str, Any]) -> str:
    """Builds a deterministic WHO reference summary block from parsed metrics."""
    lines: List[str] = []
    if "systolic" in metrics and "diastolic" in metrics:
        bp = evaluate_blood_pressure_who(metrics["systolic"], metrics["diastolic"])
        lines.append(f"• សម្ពាធឈាម {metrics['systolic']}/{metrics['diastolic']} mmHg -> {bp['label']} ({bp['advice']})")
    if "heart_rate" in metrics:
        hr = evaluate_heart_rate_who(metrics["heart_rate"])
        lines.append(f"• ចង្វាក់បេះដូង {metrics['heart_rate']} BPM -> {hr['label']} ({hr['advice']})")
    if "glucose" in metrics:
        fasting = str(metrics.get("glucose_mode", "fasting")).lower() != "random"
        glu = evaluate_glucose_who(metrics["glucose"], fasting=fasting, unit=metrics.get("glucose_unit", "mg/dL"))
        lines.append(f"• ជាតិស្ករក្នុងឈាម -> {glu['label']} ({glu['advice']})")
    lipids = evaluate_lipids_who(
        total_chol=metrics.get("total_chol"),
        ldl=metrics.get("ldl"),
        hdl=metrics.get("hdl"),
        triglycerides=metrics.get("triglycerides"),
    )
    for item in lipids:
        lines.append(f"• {item['metric']} -> {item['label']}")
    return "\n".join(lines)


def build_health_analysis_prompt(user_text: str = "", has_photo: bool = False) -> str:
    """
    Wraps user's health numbers or photo (BP monitor / blood glucose / lipid lab result)
    with WHO clinical grading rules so Gemini delivers clear, caring Khmer medical guidance.
    """
    clean_req = (user_text or "").strip()
    metrics = parse_health_metrics(clean_req)
    who_precheck = summarize_who_assessment(metrics)

    parts: List[str] = [
        "សូមវិភាគលទ្ធផលសុខភាពខាងក្រោមតាមស្តង់ដារអង្គការសុខភាពពិភពលោក (WHO Guidelines) ជាភាសាខ្មែរងាយយល់ និងយកចិត្តទុកដាក់បំផុត។"
    ]
    if has_photo:
        parts.append("📸 [អ្នកប្រើប្រាស់បានផ្ញើរូបភាពម៉ាស៊ីនវាស់សម្ពាធឈាម ឧបករណ៍វាស់ជាតិស្ករ ឬក្រដាសពិនិត្យឈាម] — សូមអានតួលេខទាំងអស់ក្នុងរូបភាពឱ្យបានច្បាស់ជាមុនសិន។")
    if clean_req:
        parts.append(f"📝 ទិន្នន័យ/សំណួររបស់អ្នកប្រើ៖ {clean_req}")
    if who_precheck:
        parts.append(f"🩺 ការផ្ទៀងផ្ទាត់បឋមតាមស្តង់ដារ WHO៖\n{who_precheck}")

    parts.append(
        "📌 រចនាសម្ព័ន្ធចម្លើយដែលត្រូវបង្ហាញ៖\n"
        "១. សង្ខេបតួលេខនីមួយៗ និងកម្រិតវាយតម្លៃ WHO (ធម្មតា / ព្រំដែន / ខ្ពស់ / ទាប ឬគ្រោះថ្នាក់)។\n"
        "២. ការពន្យល់អំពីអត្ថន័យ និងហានិភ័យ (បើមាន) ដោយភាសាសាមញ្ញកក់ក្ដៅ។\n"
        "៣. ការណែនាំជាក់ស្ដែង៖ អាហារគួរញ៉ាំ និងគួរតម, ទម្លាប់គេង/ហាត់ប្រាណ និងសញ្ញាព្រមានដែលត្រូវទៅមន្ទីរពេទ្យភ្លាមៗ។\n"
        f"៤. បញ្ចប់ដោយកំណត់ចំណាំវេជ្ជសាស្ត្រថា៖ «{HEALTH_DISCLAIMER_KM}»។\n"
        "៥. ហាមដាច់ខាតកុំប្រើអក្សរថៃ ឬសញ្ញាគណិតវិទ្យា LaTeX។"
    )
    return "\n\n".join(parts)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return num if num == num else None  # NaN check
    except (TypeError, ValueError):
        return None


def _build_local_who_payload(payload: Dict[str, Any]) -> Tuple[List[Dict[str, str]], str]:
    sys_v = _safe_float(payload.get("systolic") or payload.get("sys"))
    dia_v = _safe_float(payload.get("diastolic") or payload.get("dia"))
    bpm_v = _safe_float(payload.get("heart_rate") or payload.get("bpm"))
    glu_v = _safe_float(payload.get("glucose") or payload.get("glu"))
    glu_mode = str(payload.get("glucose_mode") or payload.get("glu_mode") or "fasting").strip().lower()
    chol_v = _safe_float(payload.get("total_chol") or payload.get("chol"))
    ldl_v = _safe_float(payload.get("ldl"))
    hdl_v = _safe_float(payload.get("hdl"))
    tg_v = _safe_float(payload.get("triglycerides") or payload.get("tg"))

    items: List[Dict[str, str]] = []
    if sys_v is not None and dia_v is not None:
        bp = evaluate_blood_pressure_who(sys_v, dia_v)
        items.append({"raw": f"សម្ពាធឈាម: {int(round(sys_v))}/{int(round(dia_v))} mmHg", "level": bp["level"], "label": bp["label"], "advice": bp["advice"]})
    if bpm_v is not None:
        hr = evaluate_heart_rate_who(bpm_v)
        items.append({"raw": f"ចង្វាក់បេះដូង: {int(round(bpm_v))} BPM", "level": hr["level"], "label": hr["label"], "advice": hr["advice"]})
    if glu_v is not None:
        fasting = glu_mode != "random"
        glu = evaluate_glucose_who(glu_v, fasting=fasting, unit="mmol/L" if glu_v < 35 else "mg/dL")
        items.append({"raw": f"ជាតិស្ករ ({'តមអាហារ' if fasting else 'ក្រោយអាហារ'}): {glu_v}", "level": glu["level"], "label": glu["label"], "advice": glu["advice"]})

    lipids = evaluate_lipids_who(total_chol=chol_v, ldl=ldl_v, hdl=hdl_v, triglycerides=tg_v)
    for lp in lipids:
        items.append({"raw": lp["metric"], "level": lp["level"], "label": lp["label"], "advice": lp.get("advice", "")})

    advice_lines = [f"• {it['raw']}: {it['advice']}" for it in items if it.get("advice")]
    local_advice = "\n".join(advice_lines)
    return items, local_advice


def analyze_health_metrics_and_advice(
    payload: Dict[str, Any],
    total_budget_sec: float = 11.0,
) -> Dict[str, Any]:
    """
    Fast WHO deterministic grading + Gemini multi-key failover medical lifestyle advice.
    Uses `gemini_key_manager.py` and current fast models (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`,
    `gemini-3.6-flash`, `gemini-3.5-flash`) with `thinkingBudget: 0`.
    NEVER hangs or returns empty: falls back cleanly to local WHO guidance on timeout/error.
    """
    who_items, local_advice = _build_local_who_payload(payload or {})
    if not who_items:
        return {
            "ok": False,
            "who_items": [],
            "local_advice": "សូមបញ្ចូលតួលេខសុខភាពយ៉ាងតិច ១ មុខជាមុនសិន។",
            "ai_advice": "",
            "model_used": "",
            "disclaimer": HEALTH_DISCLAIMER_KM,
        }

    summary_text = "; ".join(f"{it['raw']} ({it['label']})" for it in who_items)
    prompt = build_health_analysis_prompt(summary_text, has_photo=False)

    ai_advice = ""
    model_used = ""
    try:
        import requests
        import gemini_key_manager as gkm

        keys = gkm.get_ordered_keys()
        if keys:
            deadline = time.monotonic() + float(total_budget_sec)
            for mdl in HEALTH_AI_MODELS:
                if time.monotonic() >= deadline:
                    break
                for key in keys[:2]:
                    rem = deadline - time.monotonic()
                    if rem <= 1.0:
                        break
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={key}"
                    req_body = {
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "temperature": 0.35,
                            "maxOutputTokens": 900,
                            "thinkingConfig": {"thinkingBudget": 0},
                        },
                    }
                    try:
                        resp = requests.post(url, json=req_body, timeout=min(6.0, rem))
                        if resp.status_code == 200:
                            data = resp.json()
                            cands = data.get("candidates") or []
                            if cands:
                                parts = ((cands[0].get("content") or {}).get("parts") or [])
                                txt = "".join(str(p.get("text") or "") for p in parts).strip()
                                if txt:
                                    ai_advice = txt
                                    model_used = mdl
                                    break
                        else:
                            gkm.report_key_error(key, status_code=resp.status_code, error_text=resp.text[:250])
                            if resp.status_code in (404, 503):
                                break  # jump model immediately on 404/503
                    except Exception:
                        continue
                if ai_advice:
                    break
    except Exception as exc:
        print(f"[HealthAI Fallback] {type(exc).__name__}: {exc}")

    return {
        "ok": True,
        "who_items": who_items,
        "local_advice": local_advice,
        "ai_advice": ai_advice,
        "model_used": model_used,
        "disclaimer": HEALTH_DISCLAIMER_KM,
    }


def get_health_check_html() -> str:
    """
    Returns self-contained Telegram Mini App `/health-check` HTML featuring:
    1) Fingertip Camera PPG Heart-Rate Scanner (`video.play()` + readiness wait, camera fallback,
       guarded torch check, 60x60 probe, 0.7s detrending + 4-frame smoothing, live waveform,
       Autocorrelation + Adaptive Peak Detection 42-180 BPM with real timestamps)
    2) Tap BPM manual pulse tap mode (`👆 វាស់ដោយចុច (Tap)`) for PC & iOS fallback
    3) Instant WHO Biometrics Calculator + Fast `/api/health-analyze` AI Consultation
    """
    return r"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>🩺 Live Health Check • WHO &amp; PPG Scanner</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #07111a;
      --card: rgba(15, 29, 43, 0.92);
      --border: rgba(56, 189, 248, 0.22);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #10b981;
      --danger: #ef4444;
      --warn: #f59e0b;
      --blue: #38bdf8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 14px 14px 28px;
      font-family: 'Khmer OS Siemreap', 'Battambang', system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at 20% 10%, #0f293a 0%, var(--bg) 65%);
      color: var(--text);
      min-height: 100vh;
    }
    .container { max-width: 560px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; }
    .header {
      display: flex; align-items: center; justify-content: space-between;
      padding: 12px 14px; border-radius: 16px;
      background: var(--card); border: 1px solid var(--border);
      backdrop-filter: blur(12px);
    }
    .title { font-size: 16px; font-weight: 700; display: flex; align-items: center; gap: 8px; }
    .badge {
      font-size: 11px; padding: 3px 9px; border-radius: 999px;
      background: rgba(16, 185, 129, 0.16); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35);
    }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 18px; padding: 14px; backdrop-filter: blur(12px);
    }
    .card h2 { margin: 0 0 8px; font-size: 15px; color: #e2e8f0; }
    .hint { font-size: 12.5px; color: var(--muted); line-height: 1.55; margin: 0 0 10px; }
    .ppg-box {
      display: flex; flex-direction: column; align-items: center; gap: 10px;
      background: rgba(3, 10, 18, 0.72); border-radius: 14px; padding: 12px;
      border: 1px dashed rgba(239, 68, 68, 0.35);
    }
    .ppg-top { display: flex; align-items: center; justify-content: space-between; width: 100%; gap: 10px; }
    .bpm-readout { font-size: 32px; font-weight: 800; color: #f87171; line-height: 1; }
    .bpm-unit { font-size: 12.5px; color: #cbd5e1; margin-top: 4px; line-height: 1.4; }
    .cam-wrap {
      position: relative; width: 68px; height: 68px; flex-shrink: 0;
      border-radius: 50%; padding: 2px;
      background: linear-gradient(135deg, #ef4444, #10b981);
    }
    .cam-preview {
      width: 100%; height: 100%; border-radius: 50%; object-fit: cover;
      background: #0f172a; display: block;
    }
    .progress-track {
      width: 100%; height: 6px; border-radius: 999px;
      background: rgba(148, 163, 184, 0.16); overflow: hidden;
    }
    .progress-fill {
      width: 0%; height: 100%;
      background: linear-gradient(90deg, #ef4444, #10b981);
      transition: width 0.2s linear;
    }
    .torch-notice {
      width: 100%; font-size: 11.5px; color: #fbbf24;
      background: rgba(245, 158, 11, 0.12); border: 1px solid rgba(245, 158, 11, 0.28);
      border-radius: 10px; padding: 7px 10px; display: none; line-height: 1.45;
    }
    canvas#ppgWave { width: 100%; height: 96px; border-radius: 10px; background: #040911; border: 1px solid rgba(56,189,248,0.14); }
    .btn-row { display: flex; flex-wrap: wrap; gap: 8px; width: 100%; }
    button {
      flex: 1; min-width: 110px; padding: 11px 12px; border: none; border-radius: 12px;
      font-family: inherit; font-size: 13px; font-weight: 600; cursor: pointer;
      transition: transform 0.12s ease, opacity 0.15s ease;
    }
    button:active { transform: scale(0.97); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-red { background: linear-gradient(135deg, #ef4444, #dc2626); color: #fff; }
    .btn-amber { background: linear-gradient(135deg, #f59e0b, #d97706); color: #fff; }
    .btn-slate { background: rgba(148, 163, 184, 0.16); color: #e2e8f0; border: 1px solid rgba(148,163,184,0.28); }
    .btn-green { background: linear-gradient(135deg, #10b981, #059669); color: #fff; }
    .btn-blue { background: linear-gradient(135deg, #0284c7, #2563eb); color: #fff; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .field label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }
    .field input, .field select {
      width: 100%; padding: 9px 10px; border-radius: 10px;
      border: 1px solid rgba(148, 163, 184, 0.25); background: rgba(2, 8, 16, 0.78);
      color: var(--text); font-size: 14px; font-family: inherit;
    }
    .result-box {
      margin-top: 10px; padding: 12px; border-radius: 12px;
      background: rgba(2, 8, 16, 0.88); border: 1px solid rgba(56, 189, 248, 0.25);
      font-size: 13px; line-height: 1.65;
    }
    .who-advice { margin-top: 4px; font-size: 12px; color: #cbd5e1; }
    .ai-box {
      margin-top: 10px; padding-top: 10px;
      border-top: 1px dashed rgba(56, 189, 248, 0.28);
      white-space: pre-wrap; font-size: 13px; color: #e2e8f0;
    }
    .pill {
      display: inline-block; font-size: 11.5px; padding: 3px 8px; border-radius: 8px; margin: 2px 4px 2px 0; font-weight: 600;
    }
    .pill-normal { background: rgba(16,185,129,0.2); color: #34d399; }
    .pill-warn { background: rgba(245,158,11,0.2); color: #fbbf24; }
    .pill-high { background: rgba(239,68,68,0.2); color: #f87171; }
    .pill-critical { background: rgba(220,38,38,0.38); color: #fecaca; border: 1px solid #ef4444; }
    .disclaimer {
      font-size: 11.5px; color: #94a3b8; text-align: center; line-height: 1.5; margin-top: 6px;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div class="title">🩺 Live Health Check</div>
      <span class="badge">WHO Standard + PPG</span>
    </div>

    <!-- 1. Fingertip Camera PPG + Tap BPM Scanner -->
    <div class="card">
      <h2>❤️ វាស់ចង្វាក់បេះដូងតាមកាមេរ៉ា ឬ ចុច (PPG / Tap BPM)</h2>
      <p class="hint">
        ដាក់ចុងម្រាមដៃចង្អុលគ្របឱ្យជិត <b>កាមេរ៉ាក្រោយ</b> និង <b>ភ្លើង Flash</b> រយៈពេល ១៥ វិនាទី ឬចុច <b>«👆 វាស់ដោយចុច (Tap)»</b> ពេលស្ទាបជីពចរលើកុំព្យូទ័រ/iPhone។
      </p>
      <div class="ppg-box">
        <div class="ppg-top">
          <div style="flex:1;">
            <div class="bpm-readout" id="bpmText">--</div>
            <div class="bpm-unit" id="ppgStatus">រង់ចាំចាប់ផ្ដើមស្កេន ឬចុច Tap BPM...</div>
          </div>
          <div class="cam-wrap">
            <video id="ppgVideo" class="cam-preview" autoplay playsinline muted></video>
          </div>
        </div>
        <div class="progress-track"><div class="progress-fill" id="ppgProgress"></div></div>
        <canvas id="ppgWave" width="500" height="96"></canvas>
        <canvas id="ppgProbe" width="60" height="60" style="display:none;"></canvas>
        <div id="torchNotice" class="torch-notice"></div>
        <div class="btn-row">
          <button class="btn-red" id="btnStartPPG" onclick="togglePPG()">▶️ ចាប់ផ្ដើមវាស់</button>
          <button class="btn-slate" id="btnTorch" onclick="toggleTorch()" disabled>🔦 Flash</button>
          <button class="btn-amber" id="btnTapBpm" onclick="tapHeartRate()">👆 វាស់ដោយចុច (Tap)</button>
        </div>
      </div>
    </div>

    <!-- 2. WHO Biometrics Calculator + AI Consultation -->
    <div class="card">
      <h2>🧪 វិភាគសម្ពាធឈាម ជាតិស្ករ និងខ្លាញ់ (ស្តង់ដារ WHO)</h2>
      <div class="grid">
        <div class="field">
          <label>សម្ពាធឈាមលើ (SYS mmHg)</label>
          <input type="number" id="inSys" placeholder="ឧ. 120" min="50" max="260" />
        </div>
        <div class="field">
          <label>សម្ពាធឈាមក្រោម (DIA mmHg)</label>
          <input type="number" id="inDia" placeholder="ឧ. 80" min="30" max="160" />
        </div>
        <div class="field">
          <label>ចង្វាក់បេះដូង (BPM)</label>
          <input type="number" id="inBpm" placeholder="ឧ. 72" min="30" max="220" />
        </div>
        <div class="field">
          <label>ជាតិស្ករ (mg/dL ឬ mmol/L)</label>
          <input type="number" id="inGlu" step="0.1" placeholder="ឧ. 95 ឬ 5.3" />
        </div>
        <div class="field">
          <label>ប្រភេទតេស្តស្ករ</label>
          <select id="inGluMode">
            <option value="fasting">មុនអាហារ (Fasting)</option>
            <option value="random">ក្រោយអាហារ (Random)</option>
          </select>
        </div>
        <div class="field">
          <label>ខ្លាញ់សរុប Total Chol (mg/dL ឬ mmol/L)</label>
          <input type="number" id="inChol" step="0.1" placeholder="ឧ. 185 ឬ 4.8" />
        </div>
        <div class="field">
          <label>LDL ខ្លាញ់អាក្រក់ (mg/dL)</label>
          <input type="number" id="inLdl" step="0.1" placeholder="ឧ. 110" />
        </div>
        <div class="field">
          <label>Triglycerides (mg/dL)</label>
          <input type="number" id="inTg" step="0.1" placeholder="ឧ. 135" />
        </div>
      </div>

      <div class="btn-row" style="margin-top: 12px;">
        <button class="btn-green" onclick="runWhoLocalCheck()">🩺 វាយតម្លៃ WHO ភ្លាម</button>
        <button class="btn-blue" id="btnAiConsult" onclick="askAiHealthDoctor()">🤖 វិភាគលម្អិត (AI)</button>
      </div>

      <div id="whoResult" class="result-box" style="display:none;"></div>
    </div>

    <div class="disclaimer">
      ℹ️ លទ្ធផលនេះសម្រាប់តែតាមដានបឋមប៉ុណ្ណោះ មិនជំនួសឧបករណ៍ពេទ្យ ឬការពិនិត្យពីវេជ្ជបណ្ឌិតឡើយ។
    </div>
  </div>

  <script>
    try {
      if (window.Telegram && window.Telegram.WebApp) {
        window.Telegram.WebApp.ready();
        window.Telegram.WebApp.expand();
      }
    } catch (e) {}

    const DISCLAIMER_TEXT = "ℹ️ លទ្ធផលនេះសម្រាប់តែតាមដានបឋមប៉ុណ្ណោះ មិនជំនួសឧបករណ៍ពេទ្យ ឬការពិនិត្យពីវេជ្ជបណ្ឌិតឡើយ។";
    const MEASURE_MS = 15000;

    let ppgStream = null;
    let ppgTrack = null;
    let torchOn = false;
    let torchSupported = false;
    let ppgRunning = false;
    let ppgRaf = null;
    let samples = [];
    let startTs = 0;
    let tapTimestamps = [];

    function escHtml(str) {
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function showTorchNotice(msg) {
      const el = document.getElementById("torchNotice");
      if (!el) return;
      if (msg) {
        el.textContent = msg;
        el.style.display = "block";
      } else {
        el.textContent = "";
        el.style.display = "none";
      }
    }

    async function waitForVideoReady(video, timeoutMs) {
      const start = performance.now();
      while (ppgRunning && (performance.now() - start) < (timeoutMs || 3500)) {
        if (video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) {
          return true;
        }
        await new Promise(r => setTimeout(r, 60));
      }
      return (video.readyState >= 2 && video.videoWidth > 0);
    }

    function formatCameraErrorKhmer(err) {
      const name = (err && err.name) ? err.name : "CameraError";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        return "មិនអាចបើកកាមេរ៉ាបានទេ (NotAllowedError) — សូមអនុញ្ញាតសិទ្ធិកាមេរ៉ា ឬប្រើរបៀបចុចវាស់ Tap BPM";
      }
      if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        return "មិនអាចបើកកាមេរ៉ាបានទេ (NotFoundError) — រកមិនឃើញកាមេរ៉ាទេ សូមប្រើរបៀបចុចវាស់ Tap BPM";
      }
      if (name === "NotReadableError" || name === "TrackStartError") {
        return "កាមេរ៉ាកំពុងជាប់ប្រើដោយកម្មវិធីផ្សេង (" + name + ") — សូមបិទកម្មវិធីនោះ ឬប្រើ Tap BPM";
      }
      return "មិនអាចបើកកាមេរ៉ាបានទេ (" + name + ") — " + ((err && err.message) || "") + " សូមប្រើ Tap BPM";
    }

    async function togglePPG() {
      if (ppgRunning) {
        stopPPG("បានបញ្ឈប់ការវាស់។");
        return;
      }
      const statusEl = document.getElementById("ppgStatus");
      const btn = document.getElementById("btnStartPPG");
      const video = document.getElementById("ppgVideo");
      const torchBtn = document.getElementById("btnTorch");

      showTorchNotice("");
      document.getElementById("ppgProgress").style.width = "0%";

      if (window.isSecureContext === false) {
        statusEl.textContent = "🔒 ទាមទារ HTTPS ដើម្បីបើកកាមេរ៉ា — សូមចុច «👆 វាស់ដោយចុច (Tap)»";
        return;
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        statusEl.textContent = "❌ ឧបករណ៍នេះមិនគាំទ្រការបើកកាមេរ៉ាទេ — សូមចុច «👆 វាស់ដោយចុច (Tap)»";
        return;
      }

      ppgRunning = true;
      btn.textContent = "⏹️ បញ្ឈប់";
      statusEl.textContent = "⏳ កំពុងបើកកាមេរ៉ា...";

      try {
        try {
          ppgStream = await navigator.mediaDevices.getUserMedia({
            video: {
              facingMode: { ideal: "environment" },
              width: { ideal: 320 },
              height: { ideal: 240 },
              frameRate: { ideal: 30 }
            },
            audio: false
          });
        } catch (primaryErr) {
          if (primaryErr && (primaryErr.name === "NotAllowedError" || primaryErr.name === "PermissionDeniedError")) {
            throw primaryErr;
          }
          ppgStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
        }

        if (!ppgRunning) {
          stopPPG();
          return;
        }

        video.muted = true;
        video.setAttribute("playsinline", "");
        video.setAttribute("autoplay", "");
        video.srcObject = ppgStream;
        try {
          await video.play();
        } catch (playErr) {}

        const ready = await waitForVideoReady(video, 3500);
        if (!ppgRunning) {
          stopPPG();
          return;
        }
        if (!ready) {
          stopPPG("⚠️ កាមេរ៉ាមិនបង្ហាញរូបភាព — សូមសាកល្បងម្ដងទៀត ឬចុច «👆 វាស់ដោយចុច (Tap)»");
          return;
        }

        ppgTrack = ppgStream.getVideoTracks()[0] || null;
        const caps = (ppgTrack && typeof ppgTrack.getCapabilities === "function")
          ? ppgTrack.getCapabilities()
          : {};
        torchSupported = Boolean(caps && caps.torch === true);
        if (torchSupported) {
          torchBtn.disabled = false;
          try {
            await ppgTrack.applyConstraints({ advanced: [{ torch: true }] });
            torchOn = true;
            torchBtn.textContent = "🔦 បិទ Flash";
          } catch (te) {
            torchOn = false;
            torchBtn.textContent = "🔦 បើក Flash";
          }
        } else {
          torchBtn.disabled = true;
          torchOn = false;
          torchBtn.textContent = "🔦 គ្មាន Flash";
          showTorchNotice("ឧបករណ៍នេះមិនគាំទ្រភ្លើង Flash ទេ — សូមប្រើលើទូរសព្ទមាន Flash ឬចុច «👆 វាស់ដោយចុចតាមចង្វាក់ (Tap BPM)»");
        }

        samples = [];
        startTs = performance.now();
        statusEl.textContent = "🩸 ដាក់ចុងម្រាមដៃគ្របកាមេរ៉ា (0/15 វិនាទី)...";
        ppgRaf = requestAnimationFrame(scanFrame);
      } catch (err) {
        stopPPG("❌ " + formatCameraErrorKhmer(err));
      }
    }

    async function toggleTorch() {
      if (!ppgTrack) return;
      const caps = (typeof ppgTrack.getCapabilities === "function") ? ppgTrack.getCapabilities() : {};
      if (!caps || caps.torch !== true) {
        document.getElementById("btnTorch").disabled = true;
        showTorchNotice("ឧបករណ៍នេះមិនគាំទ្រភ្លើង Flash ទេ — សូមប្រើលើទូរសព្ទមាន Flash ឬចុច «👆 វាស់ដោយចុចតាមចង្វាក់ (Tap BPM)»");
        return;
      }
      try {
        torchOn = !torchOn;
        await ppgTrack.applyConstraints({ advanced: [{ torch: torchOn }] });
        document.getElementById("btnTorch").textContent = torchOn ? "🔦 បិទ Flash" : "🔦 បើក Flash";
      } catch (e) {
        torchOn = false;
        document.getElementById("btnTorch").textContent = "🔦 បើក Flash";
      }
    }

    function stopPPG(msg) {
      ppgRunning = false;
      if (ppgRaf) {
        cancelAnimationFrame(ppgRaf);
        ppgRaf = null;
      }
      if (ppgTrack && torchOn) {
        try { ppgTrack.applyConstraints({ advanced: [{ torch: false }] }).catch(() => {}); } catch (e) {}
      }
      if (ppgStream) {
        try { ppgStream.getTracks().forEach(t => t.stop()); } catch (e) {}
        ppgStream = null;
        ppgTrack = null;
      }
      const video = document.getElementById("ppgVideo");
      if (video) {
        try { video.srcObject = null; } catch (e) {}
      }
      torchOn = false;
      torchSupported = false;
      document.getElementById("btnStartPPG").textContent = "▶️ ចាប់ផ្ដើមវាស់";
      const torchBtn = document.getElementById("btnTorch");
      torchBtn.disabled = true;
      torchBtn.textContent = "🔦 Flash";
      if (msg) document.getElementById("ppgStatus").textContent = msg;
    }

    function tapHeartRate() {
      if (ppgRunning) stopPPG();
      const now = performance.now();
      const statusEl = document.getElementById("ppgStatus");
      const bpmEl = document.getElementById("bpmText");
      const inBpm = document.getElementById("inBpm");

      if (tapTimestamps.length > 0) {
        const dtLast = now - tapTimestamps[tapTimestamps.length - 1];
        if (dtLast > 2500) {
          tapTimestamps = [];
        } else if (dtLast < 240) {
          return; // debounce accidental double tap
        }
      }
      tapTimestamps.push(now);
      if (tapTimestamps.length > 10) tapTimestamps.shift();

      drawTapPulse(tapTimestamps.length);

      if (tapTimestamps.length === 1) {
        statusEl.textContent = "👆 ចាប់ផ្ដើមរាប់! សូមស្ទាបជីពចរ ហើយចុចតាមចង្វាក់ (1/6)...";
        return;
      }

      const intervals = [];
      for (let i = 1; i < tapTimestamps.length; i++) {
        const dt = tapTimestamps[i] - tapTimestamps[i - 1];
        if (dt >= 250 && dt <= 1800) intervals.push(dt);
      }
      if (!intervals.length) return;
      const avgDt = intervals.reduce((a, b) => a + b, 0) / intervals.length;
      const bpm = Math.max(40, Math.min(200, Math.round(60000 / avgDt)));
      bpmEl.textContent = bpm;
      inBpm.value = bpm;

      if (tapTimestamps.length < 5) {
        statusEl.textContent = "👆 កំពុងវាស់ Tap: " + bpm + " BPM (" + tapTimestamps.length + "/6 ដង)...";
      } else {
        statusEl.textContent = "✅ វាស់ Tap រួចរាល់៖ " + bpm + " BPM (បានបំពេញចូលប្រអប់ខាងក្រោម)";
        runWhoLocalCheck();
      }
    }

    function drawTapPulse(tapIdx) {
      const waveCanvas = document.getElementById("ppgWave");
      const ctx = waveCanvas.getContext("2d");
      const w = waveCanvas.width, h = waveCanvas.height;
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = "rgba(148,163,184,0.18)";
      ctx.beginPath();
      ctx.moveTo(0, h / 2);
      ctx.lineTo(w, h / 2);
      ctx.stroke();

      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 2.6;
      ctx.beginPath();
      const pulses = Math.min(8, tapIdx);
      for (let x = 0; x <= w; x += 2) {
        const pos = (x / w) * pulses;
        const frac = pos - Math.floor(pos);
        let y = h * 0.55;
        if (frac > 0.35 && frac < 0.45) y = h * 0.16;
        else if (frac >= 0.45 && frac < 0.55) y = h * 0.82;
        else if (frac >= 0.55 && frac < 0.70) y = h * 0.42;
        if (x === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    function scanFrame(now) {
      if (!ppgRunning) return;
      const video = document.getElementById("ppgVideo");
      const probe = document.getElementById("ppgProbe");
      const waveCanvas = document.getElementById("ppgWave");
      const pctx = probe.getContext("2d", { willReadFrequently: true });
      const wctx = waveCanvas.getContext("2d");

      if (video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) {
        const vw = video.videoWidth;
        const vh = video.videoHeight;
        const side = Math.min(vw, vh, Math.max(60, Math.floor(Math.min(vw, vh) * 0.6)));
        const sx = Math.max(0, Math.floor((vw - side) / 2));
        const sy = Math.max(0, Math.floor((vh - side) / 2));

        pctx.drawImage(video, sx, sy, side, side, 0, 0, 60, 60);
        const img = pctx.getImageData(0, 0, 60, 60).data;
        let rSum = 0, gSum = 0, bSum = 0;
        const count = img.length / 4;
        for (let i = 0; i < img.length; i += 4) {
          rSum += img[i];
          gSum += img[i + 1];
          bSum += img[i + 2];
        }
        const avgR = rSum / count;
        const avgG = gSum / count;
        const avgB = bSum / count;

        const elapsedMs = now - startTs;
        const elapsedSec = Math.min(15, Math.floor(elapsedMs / 1000));
        const pct = Math.min(100, Math.round((elapsedMs / MEASURE_MS) * 100));
        document.getElementById("ppgProgress").style.width = pct + "%";

        const fingerPresent = (avgR >= 40) && ((avgR / (avgG + 1)) >= 1.15);
        const statusEl = document.getElementById("ppgStatus");

        if (!fingerPresent) {
          statusEl.textContent = "💡 សូមគ្របកាមេរ៉ាឱ្យជិត និងមានពន្លឺគ្រប់គ្រាន់ (" + elapsedSec + "/15 វិនាទី)";
        } else {
          // Use red minus weighted green residual to suppress ambient brightness drift
          const val = avgR - 0.15 * avgB;
          samples.push({ t: now, r: avgR, g: avgG, b: avgB, v: val });
          if (samples.length > 600) samples.shift();

          const conditioned = detrendAndSmooth(samples);
          const est = computeBpmFromSamples(samples, conditioned);
          if (est) {
            document.getElementById("bpmText").textContent = est;
            document.getElementById("inBpm").value = est;
            statusEl.textContent = "💓 កំពុងវាស់... " + elapsedSec + "/15 វិនាទី (" + est + " BPM)";
          } else {
            statusEl.textContent = "💓 កំពុងវាស់... " + elapsedSec + "/15 វិនាទី";
          }
          drawWaveform(wctx, waveCanvas.width, waveCanvas.height, conditioned, Boolean(est));
        }

        if (elapsedMs >= MEASURE_MS) {
          const conditioned = detrendAndSmooth(samples);
          const finalBpm = computeBpmFromSamples(samples, conditioned);
          if (finalBpm) {
            document.getElementById("bpmText").textContent = finalBpm;
            document.getElementById("inBpm").value = finalBpm;
            stopPPG("✅ វាស់រួចរាល់៖ " + finalBpm + " BPM (បានបំពេញស្វ័យប្រវត្តិ)");
            runWhoLocalCheck();
          } else {
            stopPPG("⚠️ ចាប់សញ្ញាមិនច្បាស់ — សូមបើក Flash គ្របម្រាមដៃឱ្យជិត ឬប្រើ «👆 វាស់ដោយចុច (Tap)»");
          }
          return;
        }
      }
      ppgRaf = requestAnimationFrame(scanFrame);
    }

    function detrendAndSmooth(arr) {
      if (!arr || arr.length === 0) return [];
      const n = arr.length;
      const hp = new Array(n);

      // 1) Subtract 0.7s timestamp-based centered moving average (+/-350ms)
      let left = 0, right = 0, winSum = 0;
      for (let i = 0; i < n; i++) {
        const ti = arr[i].t;
        while (right < n && arr[right].t <= ti + 350) {
          winSum += arr[right].v;
          right++;
        }
        while (left < i && arr[left].t < ti - 350) {
          winSum -= arr[left].v;
          left++;
        }
        const cnt = Math.max(1, right - left);
        hp[i] = arr[i].v - (winSum / cnt);
      }

      // 2) Smooth across 4 frames (Moving Average)
      const smooth = new Array(n);
      for (let i = 0; i < n; i++) {
        const a = Math.max(0, i - 1);
        const b = Math.min(n, i + 3);
        let s = 0;
        for (let k = a; k < b; k++) s += hp[k];
        smooth[i] = s / (b - a);
      }
      return smooth;
    }

    function computeBpmFromSamples(arr, smoothVals) {
      if (!arr || arr.length < 36) return null;
      const sliceCount = Math.min(arr.length, 320);
      const sub = arr.slice(-sliceCount);
      const vals = smoothVals.slice(-sliceCount);
      const spanMs = sub[sub.length - 1].t - sub[0].t;
      if (spanMs < 3000) return null;

      // Method A: Autocorrelation on 25ms uniformly resampled real-time grid (40 Hz)
      const dtMs = 25;
      const m = Math.floor(spanMs / dtMs);
      if (m < 80) return null;
      const grid = new Array(m);
      let ptr = 0;
      for (let k = 0; k < m; k++) {
        const tk = sub[0].t + k * dtMs;
        while (ptr + 1 < sub.length && sub[ptr + 1].t < tk) ptr++;
        if (ptr + 1 >= sub.length) {
          grid[k] = vals[vals.length - 1];
        } else {
          const t0 = sub[ptr].t, t1 = sub[ptr + 1].t;
          const frac = (t1 > t0) ? ((tk - t0) / (t1 - t0)) : 0;
          grid[k] = vals[ptr] + frac * (vals[ptr + 1] - vals[ptr]);
        }
      }
      let gMean = 0;
      for (let k = 0; k < m; k++) gMean += grid[k];
      gMean /= m;
      let energy = 0;
      for (let k = 0; k < m; k++) {
        grid[k] -= gMean;
        energy += grid[k] * grid[k];
      }
      if (energy < 1e-4) return null;

      // Lag range for 42..180 BPM => 1428ms..333ms => 57..13 lags at 25ms
      const minLag = Math.max(13, Math.floor((60000 / 180) / dtMs));
      const maxLag = Math.min(Math.floor(m * 0.65), Math.ceil((60000 / 42) / dtMs));
      let bestLag = -1, bestCorr = -1;
      for (let lag = minLag; lag <= maxLag; lag++) {
        let num = 0, d1 = 0, d2 = 0;
        const limit = m - lag;
        for (let k = 0; k < limit; k++) {
          num += grid[k] * grid[k + lag];
          d1 += grid[k] * grid[k];
          d2 += grid[k + lag] * grid[k + lag];
        }
        const denom = Math.sqrt(d1 * d2) || 1;
        const corr = num / denom;
        if (corr > bestCorr) {
          bestCorr = corr;
          bestLag = lag;
        }
      }
      const bpmAC = (bestLag > 0 && bestCorr >= 0.22) ? Math.round(60000 / (bestLag * dtMs)) : null;

      // Method B: Adaptive Peak Detection using real timestamps (42..180 BPM)
      const maxAmp = Math.max(...vals.map(Math.abs));
      let bpmPeak = null;
      if (maxAmp >= 0.04) {
        const thresh = maxAmp * 0.30;
        const peaks = [];
        for (let i = 1; i < vals.length - 1; i++) {
          if (vals[i] > thresh && vals[i] >= vals[i - 1] && vals[i] > vals[i + 1]) {
            if (!peaks.length || (sub[i].t - sub[peaks[peaks.length - 1]].t) >= 333) {
              peaks.push(i);
            }
          }
        }
        const ibis = [];
        for (let i = 1; i < peaks.length; i++) {
          const dt = sub[peaks[i]].t - sub[peaks[i - 1]].t;
          if (dt >= 333 && dt <= 1428) ibis.push(dt);
        }
        if (ibis.length >= 2) {
          ibis.sort((a, b) => a - b);
          const med = ibis[Math.floor(ibis.length / 2)];
          const cand = Math.round(60000 / med);
          if (cand >= 42 && cand <= 180) bpmPeak = cand;
        }
      }

      if (bpmAC && bpmPeak && Math.abs(bpmAC - bpmPeak) <= 12) {
        return Math.round((bpmAC + bpmPeak) / 2);
      }
      return bpmAC || bpmPeak;
    }

    function drawWaveform(ctx, w, h, smoothVals, locked) {
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = "rgba(148,163,184,0.14)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, h / 2);
      ctx.lineTo(w, h / 2);
      ctx.stroke();

      if (!smoothVals || smoothVals.length < 4) return;
      const slice = smoothVals.slice(-150);
      const minV = Math.min(...slice);
      const maxV = Math.max(...slice);
      const span = Math.max(0.25, maxV - minV);

      ctx.strokeStyle = locked ? "#10b981" : "#f87171";
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      slice.forEach((v, idx) => {
        const x = (idx / (slice.length - 1)) * w;
        const y = h - 10 - ((v - minV) / span) * (h - 20);
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    function buildWhoSummaryLines() {
      const sys = parseFloat(document.getElementById("inSys").value);
      const dia = parseFloat(document.getElementById("inDia").value);
      const bpm = parseFloat(document.getElementById("inBpm").value);
      const glu = parseFloat(document.getElementById("inGlu").value);
      const gluMode = document.getElementById("inGluMode").value;
      const chol = parseFloat(document.getElementById("inChol").value);
      const ldl = parseFloat(document.getElementById("inLdl").value);
      const tg = parseFloat(document.getElementById("inTg").value);

      const out = [];
      if (!isNaN(sys) && !isNaN(dia)) {
        let lbl = "ធម្មតា WHO (< 120/80 mmHg)", cls = "pill-normal", advice = "រក្សាទម្លាប់រស់នៅ និងរបបអាហារល្អបន្តទៀត!";
        if (sys >= 180 || dia >= 120) {
          lbl = "គ្រោះថ្នាក់បន្ទាន់ (>= 180/120 mmHg)"; cls = "pill-critical";
          advice = "ប្រញាប់ទៅមន្ទីរពេទ្យជាបន្ទាន់!";
        } else if (sys >= 160 || dia >= 100) {
          lbl = "លើសកម្រិត ២ WHO (>= 160/100 mmHg)"; cls = "pill-high";
          advice = "គួរជួបគ្រូពេទ្យពិនិត្យ និងតាមដានការព្យាបាលឱ្យបានឆាប់";
        } else if (sys >= 140 || dia >= 90) {
          lbl = "លើសកម្រិត ១ WHO (>= 140/90 mmHg)"; cls = "pill-high";
          advice = "កាត់បន្ថយប្រៃ គ្រប់គ្រងស្ត្រេស ហាត់ប្រាណ និងជួបគ្រូពេទ្យតាមដាន";
        } else if ((sys >= 130 && sys <= 139) || (dia >= 80 && dia <= 89) || (sys >= 120 && sys <= 129 && dia < 80)) {
          lbl = "លើសបន្តិច (" + Math.round(sys) + "/" + Math.round(dia) + " mmHg)"; cls = "pill-warn";
          advice = "បន្ថយអាហារប្រៃ ហាត់ប្រាណទៀងទាត់ ៣០ នាទី/ថ្ងៃ";
        } else if (sys < 90 || dia < 60) {
          lbl = "សម្ពាធឈាមទាប (< 90/60 mmHg)"; cls = "pill-warn";
          advice = "ផឹកទឹកឱ្យគ្រប់ សម្រាក និងពិនិត្យពេទ្យបើមានអាការៈវិលមុខ";
        }
        out.push({ raw: "សម្ពាធឈាម: " + Math.round(sys) + "/" + Math.round(dia) + " mmHg", badge: lbl, cls, advice });
      }
      if (!isNaN(bpm)) {
        let lbl = "ធម្មតា WHO (60–100 BPM)", cls = "pill-normal", advice = "ចង្វាក់បេះដូងពេលសម្រាកស្ថិតក្នុងកម្រិតល្អ";
        if (bpm < 60) { lbl = "យឺត (< 60 BPM)"; cls = "pill-warn"; advice = "បើមានវិលមុខ ឬអស់កម្លាំង គួរពិនិត្យពេទ្យ"; }
        else if (bpm > 100) { lbl = "ញាប់ (> 100 BPM)"; cls = "pill-high"; advice = "សម្រាក ៥–១០ នាទី ផឹកទឹក រួចវាស់ម្ដងទៀត"; }
        out.push({ raw: "ចង្វាក់បេះដូង: " + Math.round(bpm) + " BPM", badge: lbl, cls, advice });
      }
      if (!isNaN(glu)) {
        const isMmol = glu < 35;
        const mg = isMmol ? glu * 18.0182 : glu;
        const mmol = mg / 18.0182;
        const gluDisp = Math.round(mg) + " mg/dL (" + mmol.toFixed(1) + " mmol/L)";
        const modeTxt = gluMode === "fasting" ? "មុនអាហារ" : "ក្រោយអាហារ";
        let lbl = "ជាតិស្ករធម្មតា WHO", cls = "pill-normal", advice = "កម្រិតជាតិស្ករស្ថិតក្នុងស្តង់ដារល្អ";
        if (mg < 70) {
          lbl = "ជាតិស្ករទាប (< 70 mg/dL)"; cls = "pill-warn";
          advice = "ញ៉ាំទឹកផ្លែឈើ ឬស្ករគ្រាប់បន្តិច និងតាមដានអាការៈវិលមុខ";
        } else if (gluMode === "fasting") {
          if (mg >= 126) { lbl = "ជាតិស្ករខ្ពស់ WHO (>= 126 mg/dL)"; cls = "pill-high"; advice = "គួរទៅមន្ទីរពេទ្យពិនិត្យ HbA1c និងពិគ្រោះគ្រូពេទ្យ"; }
          else if (mg >= 100) { lbl = "ត្រៀមទឹកនោមផ្អែម WHO (100–125 mg/dL)"; cls = "pill-warn"; advice = "បន្ថយបាយស/ភេសជ្ជៈផ្អែម និងហាត់ប្រាណទៀងទាត់"; }
        } else {
          if (mg >= 200) { lbl = "ជាតិស្ករខ្ពស់ WHO (>= 200 mg/dL)"; cls = "pill-high"; advice = "គួរជួបគ្រូពេទ្យពិនិត្យជំងឺទឹកនោមផ្អែមជាបន្ទាន់"; }
          else if (mg >= 140) { lbl = "ត្រៀមទឹកនោមផ្អែម / ខ្ពស់បន្តិច (140–199 mg/dL)"; cls = "pill-warn"; advice = "គួរពិនិត្យជាតិស្ករពេលព្រឹកតមអាហារបន្ថែម"; }
        }
        out.push({ raw: "ជាតិស្ករ (" + modeTxt + "): " + gluDisp, badge: lbl, cls, advice });
      }
      if (!isNaN(chol)) {
        const tcMg = chol < 25 ? chol * 38.67 : chol;
        const tcMmol = tcMg / 38.67;
        const tcDisp = Math.round(tcMg) + " mg/dL (" + tcMmol.toFixed(1) + " mmol/L)";
        const cls = tcMg >= 240 ? "pill-high" : (tcMg >= 200 ? "pill-warn" : "pill-normal");
        const lbl = tcMg >= 240 ? "ខ្លាញ់សរុបខ្ពស់ (>= 240 mg/dL)" : (tcMg >= 200 ? "ខ្ពស់បង្គួរ (200–239 mg/dL)" : "ធម្មតា (< 200 mg/dL)");
        const advice = tcMg >= 240 ? "តមខ្លាញ់សត្វ អាហារបំពង និងជួបគ្រូពេទ្យ" : (tcMg >= 200 ? "បង្កើនបន្លែផ្លែឈើ និងហាត់ប្រាណ" : "កម្រិតខ្លាញ់សរុបល្អ");
        out.push({ raw: "Total Cholesterol: " + tcDisp, badge: lbl, cls, advice });
      }
      if (!isNaN(ldl)) {
        const ldlMg = ldl < 15 ? ldl * 38.67 : ldl;
        const cls = ldlMg >= 160 ? "pill-high" : (ldlMg >= 130 ? "pill-warn" : "pill-normal");
        const lbl = ldlMg >= 160 ? "LDL ខ្ពស់ (>= 160 mg/dL)" : (ldlMg >= 130 ? "LDL ខ្ពស់បន្តិច" : "LDL ធម្មតា");
        const advice = ldlMg >= 130 ? "កាត់បន្ថយខ្លាញ់ឆ្អែត និងអាហារបំពង" : "កម្រិត LDL ល្អ";
        out.push({ raw: "LDL: " + Math.round(ldlMg) + " mg/dL", badge: lbl, cls, advice });
      }
      if (!isNaN(tg)) {
        const tgMg = tg < 15 ? tg * 88.57 : tg;
        const cls = tgMg >= 200 ? "pill-high" : (tgMg >= 150 ? "pill-warn" : "pill-normal");
        const lbl = tgMg >= 200 ? "TG ខ្ពស់ (>= 200 mg/dL)" : (tgMg >= 150 ? "TG ខ្ពស់បង្គួរ" : "TG ធម្មតា");
        const advice = tgMg >= 150 ? "តមគ្រឿងស្រវឹង ស្ករផ្អែម និងអាហារខ្លាញ់" : "កម្រិត Triglycerides ល្អ";
        out.push({ raw: "Triglycerides: " + Math.round(tgMg) + " mg/dL", badge: lbl, cls, advice });
      }
      return out;
    }

    function runWhoLocalCheck() {
      const box = document.getElementById("whoResult");
      const items = buildWhoSummaryLines();
      box.style.display = "block";
      if (!items.length) {
        box.innerHTML = "<div>សូមបញ្ចូលតួលេខសម្ពាធឈាម ជីពចរ ជាតិស្ករ ឬខ្លាញ់យ៉ាងតិចមួយ។</div>";
        return items;
      }
      const cardsHtml = items.map(it =>
        "<div><b>" + escHtml(it.raw) + "</b><br>" +
        "<span class='pill " + it.cls + "'>" + escHtml(it.badge) + "</span>" +
        (it.advice ? "<div class='who-advice'>💡 " + escHtml(it.advice) + "</div>" : "") +
        "</div>"
      ).join("<hr style='border-color:rgba(148,163,184,0.14);margin:8px 0;'>");
      box.innerHTML = cardsHtml + "<div class='who-advice' style='margin-top:8px;color:#94a3b8;'>" + escHtml(DISCLAIMER_TEXT) + "</div>";
      return items;
    }

    async function askAiHealthDoctor() {
      const items = runWhoLocalCheck();
      const box = document.getElementById("whoResult");
      const btn = document.getElementById("btnAiConsult");
      if (!items.length) return;

      const payload = {
        systolic: document.getElementById("inSys").value || null,
        diastolic: document.getElementById("inDia").value || null,
        heart_rate: document.getElementById("inBpm").value || null,
        glucose: document.getElementById("inGlu").value || null,
        glucose_mode: document.getElementById("inGluMode").value || "fasting",
        total_chol: document.getElementById("inChol").value || null,
        ldl: document.getElementById("inLdl").value || null,
        triglycerides: document.getElementById("inTg").value || null
      };

      const aiContainer = document.createElement("div");
      aiContainer.className = "ai-box";
      aiContainer.textContent = "🩺 កំពុងស្នើដំបូន្មានបន្ថែមពី Gemini AI...";
      box.appendChild(aiContainer);

      btn.disabled = true;
      btn.textContent = "⏳ កំពុងវិភាគ...";

      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 14000);

      try {
        const resp = await fetch("/api/health-analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json; charset=utf-8" },
          body: JSON.stringify(payload),
          signal: ctrl.signal
        });
        const buf = await resp.arrayBuffer();
        const rawTxt = new TextDecoder("utf-8").decode(buf);
        const data = JSON.parse(rawTxt || "{}");

        if (data.ai_advice) {
          aiContainer.innerHTML =
            "<b>🤖 ដំបូន្មានពី Gemini AI (" + escHtml(data.model_used || "Gemini") + "):</b>\n" +
            escHtml(data.ai_advice);
        } else {
          aiContainer.innerHTML =
            "<b>📋 ដំបូន្មានសុខភាពបឋម WHO:</b>\n" +
            escHtml(data.local_advice || "លទ្ធផល WHO ត្រូវបានគណនាខាងលើរួចរាល់។") +
            "\n\n<i>" + escHtml(DISCLAIMER_TEXT) + "</i>";
        }
      } catch (err) {
        aiContainer.innerHTML =
          "<b>📋 ដំបូន្មានសុខភាពបឋម WHO (Offline Fallback):</b>\n" +
          items.map(i => "• " + i.raw + "៖ " + i.advice).join("\n") +
          "\n\n<i>" + escHtml(DISCLAIMER_TEXT) + "</i>";
      } finally {
        clearTimeout(timer);
        btn.disabled = false;
        btn.textContent = "🤖 វិភាគលម្អិត (AI)";
      }
    }
  </script>
</body>
</html>
"""
