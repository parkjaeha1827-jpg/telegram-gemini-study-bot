"""
Live Health Checker & Clinical WHO / ADA / NCEP ATP III / US Navy Biometrics Service
File: health_service.py
Provides:
1. Interactive Telegram Mini App `/health-check` (3 Clean Mobile-First Tabs):
   - Tab 1 (Heart & BP): Camera PPG Heart Rate (60x60 probe, detrend+smooth, real timestamps,
     torch fallback, Tap BPM mode) & Blood Pressure (WHO)
   - Tab 2 (Blood Lab Panel + OCR Auto-Fill): Lab Sheet Photo OCR (`/api/health-ocr`),
     ABO/Rh Blood Type guide, CBC (Hb, WBC, Platelets), Glucose & HbA1c, Lipid Panel,
     Blood Proteins (Total Protein, Albumin) with deterministic auto-unit conversion
   - Tab 3 (Body Fat, Daily Protein & Diabetes Prevention): US Navy Body Fat %, Asian WHO BMI,
     Daily Protein (g/day with Adjusted Body Weight for BMI >= 28), Modified FINDRISC score,
     and 2:1:1 Khmer Diabetes Prevention Plan + Red-Flag Emergency Alert Banner
2. Backend Endpoints:
   - `ocr_lab_sheet_with_gemini`: Vision JSON OCR via `gemini_key_manager.py` (anti-hallucination)
   - `analyze_health_metrics_and_advice`: Accepts pre-classified findings & renders structured
     4-section Khmer guidance using fast active Gemini models (`thinkingBudget: 0`), with 0ms fallback
3. Chat & Photo WHO Analysis Helpers for `/health` command
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

HEALTH_DISCLAIMER_KM = (
    "ℹ️ ការវិភាគនេះផ្អែកលើស្តង់ដារវេជ្ជសាស្ត្រ WHO / ADA / NCEP ATP III "
    "សម្រាប់ជាជំនួយក្នុងការតាមដាន និងការពារសុខភាពបឋមប៉ុណ្ណោះ — "
    "មិនអាចជំនួសការពិនិត្យវិនិច្ឆ័យ ឬវេជ្ជបញ្ជាពីវេជ្ជបណ្ឌិតឡើយ។"
)

HEALTH_EMERGENCY_BANNER_KM = (
    "🚨 សញ្ញាគ្រោះថ្នាក់បន្ទាន់ — សូមប្រញាប់ទៅជួបគ្រូពេទ្យ ឬមន្ទីរពេទ្យជាបន្ទាន់!"
)

try:
    from model_config import (
        HEALTH_MODELS as _MC_HEALTH_MODELS,
        get_health_models as _mc_get_health_models,
        is_lite_model as _mc_is_lite_model,
    )
except ImportError:
    _MC_HEALTH_MODELS = (
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-flash-lite-latest",
    )
    def _mc_get_health_models() -> Tuple[str, ...]:
        return _MC_HEALTH_MODELS
    def _mc_is_lite_model(model_name: str) -> bool:
        low = (model_name or "").strip().lower()
        return ("-lite" in low) or low.endswith("lite")

# Fast, currently active Gemini models (never gemini-2.5-flash 404 or omni 429)
HEALTH_AI_MODELS: Tuple[str, ...] = tuple(_MC_HEALTH_MODELS)

_SAFETY_BLOCK_NONE: List[Dict[str, str]] = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]

BLOOD_TYPE_COMPATIBILITY: Dict[str, Dict[str, str]] = {
    "O-": {
        "donate_to": "គ្រប់ប្រភេទ (O-, O+, A-, A+, B-, B+, AB-, AB+)",
        "receive_from": "O- តែប៉ុណ្ណោះ",
        "note": "ជាអ្នកបរិច្ចាគឈាមក្រហមសកល (Universal Donor) មានតម្រូវការខ្ពស់ពេលបន្ទាន់ និង Rh- កម្រ",
    },
    "O+": {
        "donate_to": "O+, A+, B+, AB+",
        "receive_from": "O+, O-",
        "note": "ជាប្រភេទឈាមទូទៅដែលជួយអ្នកជំងឺ Rh+ បានច្រើនក្រុម",
    },
    "A-": {
        "donate_to": "A-, A+, AB-, AB+",
        "receive_from": "A-, O-",
        "note": "Rh- កម្រ — ស្ត្រីមានផ្ទៃពោះ Rh- គួរពិគ្រោះពេទ្យអំពីការចាក់ថ្នាំការពារ Anti-D",
    },
    "A+": {
        "donate_to": "A+, AB+",
        "receive_from": "A+, A-, O+, O-",
        "note": "ប្រភេទឈាមទូទៅ អាចទទួលឈាមពីក្រុម A និង O",
    },
    "B-": {
        "donate_to": "B-, B+, AB-, AB+",
        "receive_from": "B-, O-",
        "note": "Rh- កម្រ — ស្ត្រីមានផ្ទៃពោះ Rh- គួរពិគ្រោះពេទ្យអំពី Anti-D",
    },
    "B+": {
        "donate_to": "B+, AB+",
        "receive_from": "B+, B-, O+, O-",
        "note": "ប្រភេទឈាមទូទៅ អាចទទួលឈាមពីក្រុម B និង O",
    },
    "AB-": {
        "donate_to": "AB-, AB+",
        "receive_from": "AB-, A-, B-, O-",
        "note": "Rh- កម្រ — អាចទទួលឈាមក្រហម Rh- គ្រប់ប្រភេទ",
    },
    "AB+": {
        "donate_to": "AB+ តែប៉ុណ្ណោះ",
        "receive_from": "គ្រប់ប្រភេទ (A+, A-, B+, B-, AB+, AB-, O+, O-)",
        "note": "ជាអ្នកទទួលឈាមក្រហមសកល (Universal Recipient)",
    },
}


# ---------------------------------------------------------------------------
# Deterministic Clinical Calculators (WHO / ADA / NCEP ATP III / US Navy)
# ---------------------------------------------------------------------------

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

    if mg < 54:
        return {
            "level": "critical",
            "mg_dl": round(mg, 1),
            "label": f"ខ្វះជាតិស្ករធ្ងន់ធ្ងរគ្រោះថ្នាក់ ({mg:.0f} mg/dL / {mmol:.1f} mmol/L < 54)",
            "advice": "🚨 គ្រោះថ្នាក់បន្ទាន់! ញ៉ាំស្ករ/ទឹកផ្អែមភ្លាម បើនៅស្រវាំង/សន្លប់ត្រូវទៅមន្ទីរពេទ្យបន្ទាន់!",
        }
    if mg < 70:
        return {
            "level": "low",
            "mg_dl": round(mg, 1),
            "label": f"ខ្វះជាតិស្ករ / Hypoglycemia ({mg:.0f} mg/dL / {mmol:.1f} mmol/L < 70)",
            "advice": "គួរញ៉ាំទឹកផ្លែឈើ ឬស្ករគ្រាប់បន្តិច និងតាមដានអាការៈញ័រ/វិលមុខ",
        }

    if fasting:
        if mg < 100:
            return {
                "level": "normal",
                "mg_dl": round(mg, 1),
                "label": f"ធម្មតា មុនអាហារ WHO/ADA ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "កម្រិតល្អ (70–99 mg/dL)",
            }
        if mg < 126:
            return {
                "level": "borderline",
                "mg_dl": round(mg, 1),
                "label": f"ត្រៀមទឹកនោមផ្អែម Prediabetes ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "កាត់បន្ថយស្ករ/ភេសជ្ជៈផ្អែម បរិភោគបន្លែ ២:១:១ និងហាត់ប្រាណ ១៥០ នាទី/សប្ដាហ៍",
            }
        return {
            "level": "critical" if mg >= 300 else "high",
            "mg_dl": round(mg, 1),
            "label": f"លើសខ្ពស់ កម្រិតទឹកនោមផ្អែម ({mg:.0f} mg/dL / {mmol:.1f} mmol/L >= 126)",
            "advice": "គួរទៅមន្ទីរពេទ្យពិនិត្យ HbA1c និងពិគ្រោះគ្រូពេទ្យ",
        }
    else:
        if mg < 140:
            return {
                "level": "normal",
                "mg_dl": round(mg, 1),
                "label": f"ធម្មតា ក្រោយអាហារ ២ម៉ោង WHO/ADA ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "កម្រិតល្អ (70–139 mg/dL)",
            }
        if mg < 200:
            return {
                "level": "borderline",
                "mg_dl": round(mg, 1),
                "label": f"ត្រៀមទឹកនោមផ្អែម Prediabetes ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)",
                "advice": "បន្ថយបាយស/បង្អែម និងពិនិត្យជាតិស្ករពេលព្រឹកតមអាហារបន្ថែម",
            }
        return {
            "level": "critical" if mg >= 300 else "high",
            "mg_dl": round(mg, 1),
            "label": f"លើសខ្ពស់ កម្រិតទឹកនោមផ្អែម ({mg:.0f} mg/dL / {mmol:.1f} mmol/L >= 200)",
            "advice": "គួរជួបគ្រូពេទ្យពិនិត្យជំងឺទឹកនោមផ្អែមឱ្យបានឆាប់",
        }


def evaluate_hba1c_ada(hba1c: float) -> Dict[str, str]:
    v = float(hba1c)
    if v < 5.7:
        return {"level": "normal", "label": f"HbA1c ធម្មតា ({v:.1f}% < 5.7%)", "advice": "កម្រិតស្ករមធ្យម ៣ ខែចុងក្រោយល្អ"}
    if v < 6.5:
        return {"level": "borderline", "label": f"HbA1c ត្រៀមទឹកនោមផ្អែម ({v:.1f}% [5.7–6.4%])", "advice": "អនុវត្តផែនការការពារទឹកនោមផ្អែម និងតេស្តឡើងវិញ ៣–៦ ខែ"}
    return {"level": "high", "label": f"HbA1c កម្រិតទឹកនោមផ្អែម ({v:.1f}% >= 6.5%)", "advice": "គួរជួបវេជ្ជបណ្ឌិតដើម្បីតាមដាន និងរៀបចំការព្យាបាល"}


def _to_mg_dl_chol(val: float) -> Tuple[float, str]:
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
    sex: str = "male",
) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    sex_norm = "female" if str(sex or "").lower().startswith("f") else "male"

    if total_chol is not None:
        tc, fmt = _to_mg_dl_chol(total_chol)
        if tc >= 240:
            results.append({"metric": "Total Cholesterol", "level": "high", "label": f"លើសខ្ពស់ ({fmt} >= 240)", "advice": "តមខ្លាញ់សត្វ អាហារបំពង និងជួបគ្រូពេទ្យពិនិត្យ"})
        elif tc >= 200:
            results.append({"metric": "Total Cholesterol", "level": "borderline", "label": f"លើសកម្រិតប្រឈម ({fmt} [200–239])", "advice": "បង្កើនបន្លែផ្លែឈើ និងហាត់ប្រាណទៀងទាត់"})
        else:
            results.append({"metric": "Total Cholesterol", "level": "normal", "label": f"ធម្មតា ({fmt} < 200)", "advice": "កម្រិតខ្លាញ់សរុបល្អ"})

    if ldl is not None:
        raw_l = float(ldl)
        val = raw_l * 38.67 if raw_l < 15 else raw_l
        fmt = f"{val:.0f} mg/dL / {val/38.67:.1f} mmol/L"
        if val >= 160:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "high", "label": f"លើសខ្ពស់ ({fmt} >= 160)", "advice": "កាត់បន្ថយខ្លាញ់ឆ្អែត ស្បែកសត្វ គ្រឿងក្នុង និងអាហារបំពង"})
        elif val >= 130:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "borderline", "label": f"លើសកម្រិតប្រឈម ({fmt} [130–159])", "advice": "បន្ថយអាហារបំពង និងបង្កើនកាកសរសៃ"})
        elif val >= 100:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "normal", "label": f"ជិតល្អ ({fmt} [100–129])", "advice": "កម្រិត LDL ស្ថិតក្នុងកម្រិតអាចទទួលយកបាន"})
        else:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "normal", "label": f"ល្អបំផុត ({fmt} < 100)", "advice": "កម្រិត LDL ល្អបំផុតសម្រាប់បេះដូង"})

    if hdl is not None:
        raw_h = float(hdl)
        val = raw_h * 38.67 if raw_h < 10 else raw_h
        fmt = f"{val:.0f} mg/dL / {val/38.67:.1f} mmol/L"
        low_thresh = 50.0 if sex_norm == "female" else 40.0
        if val < low_thresh:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "low", "label": f"ខ្វះខ្លាញ់ល្អ ({fmt} < {int(low_thresh)})", "advice": "ហាត់ប្រាណបែប Aerobic និងញ៉ាំខ្លាញ់ល្អ (ត្រីសមុទ្រ ផ្លែបឺរ គ្រាប់ធញ្ញជាតិ)"})
        elif val >= 60:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "normal", "label": f"ល្អប្រសើរការពារបេះដូង ({fmt} >= 60)", "advice": "កម្រិតខ្លាញ់ល្អខ្ពស់ ជួយការពារសរសៃឈាម"})
        else:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "normal", "label": f"ធម្មតា ({fmt})", "advice": "រក្សាទម្លាប់ហាត់ប្រាណជាប្រចាំ"})

    if triglycerides is not None:
        raw_tg = float(triglycerides)
        val = raw_tg * 88.57 if raw_tg < 15 else raw_tg
        fmt = f"{val:.0f} mg/dL / {val/88.57:.1f} mmol/L"
        if val >= 200:
            results.append({"metric": "Triglycerides", "level": "high", "label": f"លើសខ្ពស់ ({fmt} >= 200)", "advice": "តមគ្រឿងស្រវឹង ស្ករផ្អែម និងម្សៅចម្រាញ់"})
        elif val >= 150:
            results.append({"metric": "Triglycerides", "level": "borderline", "label": f"លើសកម្រិតប្រឈម ({fmt} [150–199])", "advice": "បន្ថយបាយ/ភេសជ្ជៈផ្អែម និងហាត់ប្រាណ"})
        else:
            results.append({"metric": "Triglycerides", "level": "normal", "label": f"ធម្មតា ({fmt} < 150)", "advice": "កម្រិត Triglycerides ល្អ"})

    return results


def evaluate_cbc_who(
    hb: Optional[float] = None,
    wbc: Optional[float] = None,
    platelets: Optional[float] = None,
    sex: str = "male",
) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    sex_norm = "female" if str(sex or "").lower().startswith("f") else "male"

    if hb is not None:
        val = float(hb)
        if val > 35:  # g/L -> g/dL
            val = val / 10.0
        low_thr = 12.0 if sex_norm == "female" else 13.0
        hi_thr = 15.5 if sex_norm == "female" else 17.0
        if val < 8.0:
            out.append({"metric": "Hemoglobin (Hb)", "level": "critical", "label": f"ខ្វះឈាមក្រហមធ្ងន់ធ្ងរ ({val:.1f} g/dL < 8.0)", "advice": "🚨 គ្រោះថ្នាក់បន្ទាន់ — ត្រូវទៅមន្ទីរពេទ្យពិនិត្យបន្ទាន់!"})
        elif val < low_thr:
            out.append({"metric": "Hemoglobin (Hb)", "level": "low", "label": f"ខ្វះឈាមក្រហម ({val:.1f} g/dL < {low_thr:.1f})", "advice": "បរិភោគអាហារសម្បូរជាតិដែក (សាច់ក្រហម ថ្លើម បន្លែបៃតង) និងជួបពេទ្យរកមូលហេតុ"})
        elif val > hi_thr:
            out.append({"metric": "Hemoglobin (Hb)", "level": "high", "label": f"លើសឈាមក្រហម ({val:.1f} g/dL > {hi_thr:.1f})", "advice": "ផឹកទឹកឱ្យគ្រប់ និងពិគ្រោះគ្រូពេទ្យដើម្បីពិនិត្យបន្ថែម"})
        else:
            out.append({"metric": "Hemoglobin (Hb)", "level": "normal", "label": f"ធម្មតា ({val:.1f} g/dL [{low_thr:.1f}–{hi_thr:.1f}])", "advice": "កម្រិតឈាមក្រហមល្អ"})

    if wbc is not None:
        val = float(wbc)
        if val < 4.0:
            out.append({"metric": "WBC (កោសិកាឈាមស)", "level": "low", "label": f"ទាប ({val:.1f} × 10⁹/L < 4.0)", "advice": "គួរពិគ្រោះគ្រូពេទ្យពិនិត្យប្រព័ន្ធភាពស៊ាំ"})
        elif val > 11.0:
            out.append({"metric": "WBC (កោសិកាឈាមស)", "level": "high", "label": f"ខ្ពស់ ({val:.1f} × 10⁹/L > 11.0)", "advice": "អាចមានការរលាក ឬឆ្លងមេរោគ — គួរពិគ្រោះគ្រូពេទ្យ"})
        else:
            out.append({"metric": "WBC (កោសិកាឈាមស)", "level": "normal", "label": f"ធម្មតា ({val:.1f} × 10⁹/L [4.0–11.0])", "advice": "កម្រិតកោសិកាឈាមសល្អ"})

    if platelets is not None:
        val = float(platelets)
        if val < 150:
            out.append({"metric": "Platelets (ប្លាកែត)", "level": "low", "label": f"ទាប ({val:.0f} × 10⁹/L < 150)", "advice": "គួរជួបពេទ្យពិនិត្យ ជៀសវាងការប៉ះទង្គិចខ្លាំង"})
        elif val > 450:
            out.append({"metric": "Platelets (ប្លាកែត)", "level": "high", "label": f"ខ្ពស់ ({val:.0f} × 10⁹/L > 450)", "advice": "គួរពិគ្រោះគ្រូពេទ្យពិនិត្យបន្ថែម"})
        else:
            out.append({"metric": "Platelets (ប្លាកែត)", "level": "normal", "label": f"ធម្មតា ({val:.0f} × 10⁹/L [150–450])", "advice": "កម្រិតប្លាកែតល្អ"})

    return out


def evaluate_blood_proteins(
    total_protein: Optional[float] = None,
    albumin: Optional[float] = None,
) -> List[Dict[str, str]]:
    """Auto-converts g/L (> 20) -> g/dL (/ 10) for Total Protein & Albumin."""
    out: List[Dict[str, str]] = []
    if total_protein is not None:
        raw_tp = float(total_protein)
        tp = raw_tp / 10.0 if raw_tp > 20 else raw_tp
        fmt = f"{tp:.1f} g/dL ({tp * 10:.0f} g/L)"
        if tp < 6.0:
            out.append({"metric": "Total Protein", "level": "low", "label": f"ខ្វះជាតិប្រូតេអ៊ីន ({fmt} < 6.0 g/dL)", "advice": "បង្កើនអាហារប្រូតេអ៊ីន (ត្រី ស៊ុត សាច់គ្មានខ្លាញ់ សណ្ដែក) និងពិនិត្យថ្លើម/តម្រងនោម"})
        elif tp > 8.3:
            out.append({"metric": "Total Protein", "level": "high", "label": f"លើសជាតិប្រូតេអ៊ីន ({fmt} > 8.3 g/dL)", "advice": "ផឹកទឹកឱ្យគ្រប់ និងពិគ្រោះគ្រូពេទ្យពិនិត្យមូលហេតុ"})
        else:
            out.append({"metric": "Total Protein", "level": "normal", "label": f"ធម្មតា ({fmt} [6.0–8.3])", "advice": "កម្រិតប្រូតេអ៊ីនសរុបក្នុងឈាមល្អ"})

    if albumin is not None:
        raw_alb = float(albumin)
        alb = raw_alb / 10.0 if raw_alb > 20 else raw_alb
        fmt = f"{alb:.1f} g/dL ({alb * 10:.0f} g/L)"
        if alb < 3.5:
            out.append({"metric": "Albumin", "level": "low", "label": f"ខ្វះ Albumin ({fmt} < 3.5 g/dL)", "advice": "បង្កើនប្រូតេអ៊ីនគុណភាពខ្ពស់ និងពិគ្រោះគ្រូពេទ្យពិនិត្យថ្លើម/តម្រងនោម"})
        elif alb > 5.0:
            out.append({"metric": "Albumin", "level": "high", "label": f"លើស Albumin ({fmt} > 5.0 g/dL)", "advice": "ភាគច្រើនអាចបណ្ដាលមកពីខ្វះជាតិទឹក — សូមផឹកទឹកឱ្យគ្រប់"})
        else:
            out.append({"metric": "Albumin", "level": "normal", "label": f"ធម្មតា ({fmt} [3.5–5.0])", "advice": "កម្រិត Albumin ល្អ"})

    return out


def compute_body_composition_and_protein(
    sex: str = "male",
    height_cm: Optional[float] = None,
    weight_kg: Optional[float] = None,
    waist_cm: Optional[float] = None,
    neck_cm: Optional[float] = None,
    hip_cm: Optional[float] = None,
    activity: str = "normal",
) -> Dict[str, Any]:
    """Computes Asian WHO BMI, US Navy Body Fat %, and Daily Protein g/day."""
    sex_norm = "female" if str(sex or "").lower().startswith("f") else "male"
    res: Dict[str, Any] = {}

    bmi: Optional[float] = None
    if height_cm and weight_kg and height_cm > 50 and weight_kg > 15:
        h_m = float(height_cm) / 100.0
        bmi = float(weight_kg) / (h_m * h_m)
        if bmi < 18.5:
            b_lvl, b_lbl = "low", f"ស្គម / ខ្វះទម្ងន់ (BMI {bmi:.1f} < 18.5)"
        elif bmi < 23.0:
            b_lvl, b_lbl = "normal", f"ធម្មតា Asian WHO (BMI {bmi:.1f} [18.5–22.9])"
        elif bmi < 25.0:
            b_lvl, b_lbl = "borderline", f"លើសទម្ងន់ Asian WHO (BMI {bmi:.1f} [23.0–24.9])"
        else:
            b_lvl, b_lbl = "high", f"ធាត់ Asian WHO (BMI {bmi:.1f} >= 25.0)"
        res["bmi"] = round(bmi, 1)
        res["bmi_level"] = b_lvl
        res["bmi_label"] = b_lbl

    if height_cm and waist_cm and neck_cm and height_cm > 50:
        try:
            if sex_norm == "male" and waist_cm > neck_cm:
                bf = 495.0 / (1.0324 - 0.19077 * math.log10(waist_cm - neck_cm) + 0.15456 * math.log10(height_cm)) - 450.0
                if bf < 6.0:
                    f_lvl, f_lbl = "low", f"ខ្វះខ្លាញ់ ({bf:.1f}% < 6%)"
                elif bf <= 17.0:
                    f_lvl, f_lbl = "normal", f"ល្អ / កីឡា ({bf:.1f}% [6–17%])"
                elif bf <= 24.0:
                    f_lvl, f_lbl = "normal", f"ធម្មតា ({bf:.1f}% [18–24%])"
                else:
                    f_lvl, f_lbl = "high", f"លើសខ្លាញ់ ({bf:.1f}% >= 25%)"
                res["body_fat_pct"] = round(bf, 1)
                res["body_fat_level"] = f_lvl
                res["body_fat_label"] = f_lbl
            elif sex_norm == "female" and hip_cm and (waist_cm + hip_cm) > neck_cm:
                bf = 495.0 / (1.29579 - 0.35004 * math.log10(waist_cm + hip_cm - neck_cm) + 0.22100 * math.log10(height_cm)) - 450.0
                if bf < 14.0:
                    f_lvl, f_lbl = "low", f"ខ្វះខ្លាញ់ ({bf:.1f}% < 14%)"
                elif bf <= 24.0:
                    f_lvl, f_lbl = "normal", f"ល្អ / កីឡា ({bf:.1f}% [14–24%])"
                elif bf <= 31.0:
                    f_lvl, f_lbl = "normal", f"ធម្មតា ({bf:.1f}% [25–31%])"
                else:
                    f_lvl, f_lbl = "high", f"លើសខ្លាញ់ ({bf:.1f}% >= 32%)"
                res["body_fat_pct"] = round(bf, 1)
                res["body_fat_level"] = f_lvl
                res["body_fat_label"] = f_lbl
        except ValueError:
            pass

    if weight_kg and weight_kg > 15:
        ref_w = float(weight_kg)
        used_adj = False
        if bmi is not None and bmi >= 28.0 and height_cm:
            h_m = float(height_cm) / 100.0
            ideal_w = 22.0 * h_m * h_m
            ref_w = ideal_w + 0.4 * (ref_w - ideal_w)
            used_adj = True
        act = str(activity or "normal").lower()
        if act == "moderate":
            lo_f, hi_f = 1.2, 1.5
        elif act == "intense":
            lo_f, hi_f = 1.6, 2.0
        else:
            lo_f, hi_f = 0.8, 1.0
        res["protein_min_g"] = int(round(ref_w * lo_f))
        res["protein_max_g"] = int(round(ref_w * hi_f))
        res["protein_used_adjusted_weight"] = used_adj

    return res


def parse_health_metrics(text: str) -> Dict[str, Any]:
    """Parses BP (e.g. 120/80), heart rate (bpm), glucose, HbA1c, lipids, and proteins from text."""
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

    m_a1c = re.search(r"\bhba1c\s*[:=]?\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if m_a1c:
        metrics["hba1c"] = float(m_a1c.group(1))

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

    m_hb = re.search(r"(?:hemoglobin|\bhb|\bhgb)\s*[:=]?\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if m_hb:
        metrics["hb"] = float(m_hb.group(1))

    return metrics


def summarize_who_assessment(metrics: Dict[str, Any]) -> str:
    """Builds a deterministic WHO/ADA/NCEP reference summary block from parsed metrics."""
    lines: List[str] = []
    if "systolic" in metrics and "diastolic" in metrics:
        bp = evaluate_blood_pressure_who(metrics["systolic"], metrics["diastolic"])
        lines.append(f"• សម្ពាធឈាម {metrics['systolic']}/{metrics['diastolic']} mmHg -> {bp['label']} ({bp['advice']})")
    if "heart_rate" in metrics:
        hr = evaluate_heart_rate_who(metrics["heart_rate"])
        lines.append(f"• ចង្វាក់បេះដូង {metrics['heart_rate']} BPM -> {hr['label']} ({hr['advice']})")
    if "glucose" in metrics:
        fasting = str(metrics.get("glucose_mode", "fasting")).lower() not in ("postmeal", "random")
        glu = evaluate_glucose_who(metrics["glucose"], fasting=fasting, unit=metrics.get("glucose_unit", "mg/dL"))
        lines.append(f"• ជាតិស្ករក្នុងឈាម -> {glu['label']} ({glu['advice']})")
    if "hba1c" in metrics:
        a1c = evaluate_hba1c_ada(metrics["hba1c"])
        lines.append(f"• {a1c['label']} ({a1c['advice']})")
    for item in evaluate_cbc_who(hb=metrics.get("hb"), wbc=metrics.get("wbc"), platelets=metrics.get("platelets"), sex=metrics.get("sex", "male")):
        lines.append(f"• {item['metric']} -> {item['label']}")
    for item in evaluate_lipids_who(
        total_chol=metrics.get("total_chol"),
        ldl=metrics.get("ldl"),
        hdl=metrics.get("hdl"),
        triglycerides=metrics.get("triglycerides"),
        sex=metrics.get("sex", "male"),
    ):
        lines.append(f"• {item['metric']} -> {item['label']}")
    for item in evaluate_blood_proteins(total_protein=metrics.get("total_protein"), albumin=metrics.get("albumin")):
        lines.append(f"• {item['metric']} -> {item['label']}")
    return "\n".join(lines)


def build_health_analysis_prompt(user_text: str = "", has_photo: bool = False) -> str:
    """
    Wraps user's health numbers or photo (BP monitor / blood glucose / lipid lab result)
    with WHO/ADA/NCEP clinical grading rules for clear, caring Khmer medical guidance.
    """
    clean_req = (user_text or "").strip()
    metrics = parse_health_metrics(clean_req)
    who_precheck = summarize_who_assessment(metrics)

    parts: List[str] = [
        "សូមវិភាគលទ្ធផលសុខភាពខាងក្រោមតាមស្តង់ដារ WHO / ADA / NCEP ATP III ជាភាសាខ្មែរងាយយល់ និងយកចិត្តទុកដាក់បំផុត។"
    ]
    if has_photo:
        parts.append("📸 [អ្នកប្រើប្រាស់បានផ្ញើរូបភាពម៉ាស៊ីនវាស់សម្ពាធឈាម ឬក្រដាសពិនិត្យឈាម] — សូមអានតួលេខទាំងអស់ក្នុងរូបភាពឱ្យបានច្បាស់ជាមុនសិន។")
    if clean_req:
        parts.append(f"📝 ទិន្នន័យ/សំណួររបស់អ្នកប្រើ៖ {clean_req}")
    if who_precheck:
        parts.append(f"🩺 ការផ្ទៀងផ្ទាត់បឋមតាមស្តង់ដារវេជ្ជសាស្ត្រ៖\n{who_precheck}")

    parts.append(
        "📌 រចនាសម្ព័ន្ធចម្លើយដែលត្រូវបង្ហាញ៖\n"
        "១. សង្ខេបស្ថានភាពឈាម ខ្លាញ់ ប្រូតេអ៊ីន និងជាតិស្ករ (ពន្យល់ថាហេតុអ្វីលើស ឬខ្វះ)។\n"
        "២. ផែនការការពារជំងឺទឹកនោមផ្អែមជាក់ស្ដែង (របបអាហារខ្មែរ ២:១:១ បន្លែពាក់កណ្ដាលចាន, កាត់បន្ថយស្ករ/ភេសជ្ជៈផ្អែម, ហាត់ប្រាណ ១៥០ នាទី/សប្ដាហ៍, ពេលវេលាគួរពិនិត្យឈាមម្ដងទៀត)។\n"
        "៣. អាហារគួរញ៉ាំ និងគួរតម/កាត់បន្ថយ។\n"
        "៤. ពេលណាគួរទៅពិគ្រោះជាមួយវេជ្ជបណ្ឌិតឯកទេស។\n"
        f"៥. បញ្ចប់ដោយកំណត់ចំណាំវេជ្ជសាស្ត្រថា៖ «{HEALTH_DISCLAIMER_KM}»។\n"
        "៦. ហាមដាច់ខាតកុំប្រើអក្សរថៃ ឬសញ្ញាគណិតវិទ្យា LaTeX។"
    )
    return "\n\n".join(parts)


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return num if num == num else None
    except (TypeError, ValueError):
        return None


def _build_full_clinical_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    sex = "female" if str(payload.get("sex") or "male").lower().startswith("f") else "male"
    blood_type = str(payload.get("blood_type") or "").strip().upper()
    bt_info = BLOOD_TYPE_COMPATIBILITY.get(blood_type)

    sys_v = _safe_float(payload.get("systolic") or payload.get("sys"))
    dia_v = _safe_float(payload.get("diastolic") or payload.get("dia"))
    bpm_v = _safe_float(payload.get("heart_rate") or payload.get("bpm"))
    hb_v = _safe_float(payload.get("hb"))
    wbc_v = _safe_float(payload.get("wbc"))
    plt_v = _safe_float(payload.get("platelets"))
    glu_v = _safe_float(payload.get("glucose") or payload.get("glu"))
    glu_mode = str(payload.get("glucose_mode") or payload.get("glu_mode") or "fasting").strip().lower()
    a1c_v = _safe_float(payload.get("hba1c"))
    chol_v = _safe_float(payload.get("total_chol") or payload.get("chol"))
    ldl_v = _safe_float(payload.get("ldl"))
    hdl_v = _safe_float(payload.get("hdl"))
    tg_v = _safe_float(payload.get("triglycerides") or payload.get("tg"))
    tp_v = _safe_float(payload.get("total_protein"))
    alb_v = _safe_float(payload.get("albumin"))

    items: List[Dict[str, str]] = []
    red_flags: List[str] = []

    if sys_v is not None and dia_v is not None:
        bp = evaluate_blood_pressure_who(sys_v, dia_v)
        items.append({"raw": f"សម្ពាធឈាម: {int(round(sys_v))}/{int(round(dia_v))} mmHg", "level": bp["level"], "label": bp["label"], "advice": bp["advice"]})
        if sys_v >= 180 or dia_v >= 120:
            red_flags.append(f"សម្ពាធឈាមខ្ពស់គ្រោះថ្នាក់ {int(round(sys_v))}/{int(round(dia_v))} mmHg (>= 180/120)")
    if bpm_v is not None:
        hr = evaluate_heart_rate_who(bpm_v)
        items.append({"raw": f"ចង្វាក់បេះដូង: {int(round(bpm_v))} BPM", "level": hr["level"], "label": hr["label"], "advice": hr["advice"]})

    for cbc in evaluate_cbc_who(hb=hb_v, wbc=wbc_v, platelets=plt_v, sex=sex):
        items.append({"raw": cbc["metric"], "level": cbc["level"], "label": cbc["label"], "advice": cbc["advice"]})
        if cbc["level"] == "critical":
            red_flags.append(cbc["label"])

    if glu_v is not None:
        fasting = glu_mode not in ("postmeal", "random")
        glu = evaluate_glucose_who(glu_v, fasting=fasting, unit="mmol/L" if glu_v < 35 else "mg/dL")
        items.append({"raw": f"ជាតិស្ករ ({'មុនអាហារ' if fasting else 'ក្រោយអាហារ ២ម៉ោង'}): {glu_v}", "level": glu["level"], "label": glu["label"], "advice": glu["advice"]})
        mg_v = float(glu.get("mg_dl") or 0)
        if mg_v < 54 or mg_v >= 300:
            red_flags.append(f"ជាតិស្ករគ្រោះថ្នាក់ {mg_v:.0f} mg/dL")

    if a1c_v is not None:
        a1c = evaluate_hba1c_ada(a1c_v)
        items.append({"raw": f"HbA1c: {a1c_v}%", "level": a1c["level"], "label": a1c["label"], "advice": a1c["advice"]})

    for lp in evaluate_lipids_who(total_chol=chol_v, ldl=ldl_v, hdl=hdl_v, triglycerides=tg_v, sex=sex):
        items.append({"raw": lp["metric"], "level": lp["level"], "label": lp["label"], "advice": lp.get("advice", "")})

    for pr in evaluate_blood_proteins(total_protein=tp_v, albumin=alb_v):
        items.append({"raw": pr["metric"], "level": pr["level"], "label": pr["label"], "advice": pr.get("advice", "")})

    body_comp = compute_body_composition_and_protein(
        sex=sex,
        height_cm=_safe_float(payload.get("height_cm")),
        weight_kg=_safe_float(payload.get("weight_kg")),
        waist_cm=_safe_float(payload.get("waist_cm")),
        neck_cm=_safe_float(payload.get("neck_cm")),
        hip_cm=_safe_float(payload.get("hip_cm")),
        activity=str(payload.get("activity") or "normal"),
    )
    if "bmi_label" in body_comp:
        items.append({"raw": "Asian WHO BMI", "level": body_comp["bmi_level"], "label": body_comp["bmi_label"], "advice": "រក្សាទម្ងន់ក្នុងកម្រិត BMI 18.5–22.9"})
    if "body_fat_label" in body_comp:
        items.append({"raw": "US Navy Body Fat %", "level": body_comp["body_fat_level"], "label": body_comp["body_fat_label"], "advice": "ហាត់ប្រាណបង្កើនសាច់ដុំ និងបន្ថយខ្លាញ់ក្បាលពោះ"})

    advice_lines = [f"• {it['raw']}: {it['advice']}" for it in items if it.get("advice")]
    local_advice = "\n".join(advice_lines)

    return {
        "who_items": items,
        "red_flags": red_flags,
        "blood_type_info": bt_info,
        "body_comp": body_comp,
        "local_advice": local_advice,
    }


def _build_gemini_headers_and_keys() -> List[str]:
    import gemini_key_manager as gkm
    return gkm.get_ordered_keys()


def ocr_lab_sheet_with_gemini(
    image_base64: str,
    mime_type: str = "image/jpeg",
    total_budget_sec: float = 12.0,
) -> Dict[str, Any]:
    """
    Extracts ONLY visible lab values printed on a hospital lab sheet photo.
    Missing fields strictly return None (`null`) — never invents values.
    """
    b64 = str(image_base64 or "").strip()
    if "," in b64 and b64.lower().startswith("data:"):
        b64 = b64.split(",", 1)[1].strip()
    if not b64 or len(b64) < 64:
        return {"ok": False, "error": "មិនមានទិន្នន័យរូបភាពក្រដាសតេស្តឈាមទេ", "fields": {}, "extracted_count": 0}

    clean_mime = "image/png" if "png" in str(mime_type or "").lower() else "image/jpeg"
    ocr_prompt = (
        "You are a strict medical laboratory OCR extractor.\n"
        "Read the uploaded hospital lab report image and extract ONLY numeric values clearly printed on the paper.\n"
        "STRICT RULES:\n"
        "1. NEVER guess, estimate, or invent any number not clearly visible on the sheet. Put null if absent.\n"
        "2. Return valid JSON ONLY using exact keys:\n"
        "{\n"
        '  "blood_type": "A+" | "A-" | "B+" | "B-" | "AB+" | "AB-" | "O+" | "O-" | null,\n'
        '  "hb": number_or_null,\n'
        '  "wbc": number_or_null,\n'
        '  "platelets": number_or_null,\n'
        '  "glucose": number_or_null,\n'
        '  "glucose_type": "fasting" | "postmeal" | null,\n'
        '  "hba1c": number_or_null,\n'
        '  "total_chol": number_or_null,\n'
        '  "ldl": number_or_null,\n'
        '  "hdl": number_or_null,\n'
        '  "triglycerides": number_or_null,\n'
        '  "total_protein": number_or_null,\n'
        '  "albumin": number_or_null\n'
        "}\n"
        "Convert WBC like 7500/uL -> 7.5 (10^9/L), Platelets like 250000/uL -> 250 (10^9/L) if printed in /uL."
    )

    try:
        import requests
        import gemini_key_manager as gkm

        keys = gkm.get_ordered_keys()
        if not keys:
            return {"ok": False, "error": "មិនមាន GEMINI_API_KEY សម្រាប់ OCR ទេ", "fields": {}, "extracted_count": 0}

        deadline = time.monotonic() + float(total_budget_sec)
        last_err = ""
        for mdl in (_mc_get_health_models() if (os.environ.get("GEMINI_FAST_MODELS") or "").strip() else HEALTH_AI_MODELS):
            if time.monotonic() >= deadline:
                break
            for key in keys[:2]:
                rem = deadline - time.monotonic()
                if rem <= 1.0:
                    break
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={key}"
                req_body = {
                    "contents": [{
                        "role": "user",
                        "parts": [
                            {"text": ocr_prompt},
                            {"inline_data": {"mime_type": clean_mime, "data": b64}},
                        ],
                    }],
                    "safetySettings": _SAFETY_BLOCK_NONE,
                    "generationConfig": {
                        "temperature": 0.0,
                        "maxOutputTokens": 700,
                        "responseMimeType": "application/json",
                        **({} if _mc_is_lite_model(mdl) else {"thinkingConfig": {"thinkingBudget": 0}}),
                    },
                }
                try:
                    resp = requests.post(url, json=req_body, timeout=min(7.5, rem))
                    if resp.status_code == 200:
                        data = resp.json()
                        cands = data.get("candidates") or []
                        if cands:
                            parts = ((cands[0].get("content") or {}).get("parts") or [])
                            raw_txt = "".join(str(p.get("text") or "") for p in parts).strip()
                            raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE | re.DOTALL).strip()
                            parsed = json.loads(raw_txt) if raw_txt else {}
                            if isinstance(parsed, dict):
                                num_keys = (
                                    "hb", "wbc", "platelets", "glucose", "hba1c",
                                    "total_chol", "ldl", "hdl", "triglycerides",
                                    "total_protein", "albumin",
                                )
                                clean_fields: Dict[str, Any] = {}
                                bt = str(parsed.get("blood_type") or "").strip().upper()
                                clean_fields["blood_type"] = bt if bt in BLOOD_TYPE_COMPATIBILITY else None
                                gt = str(parsed.get("glucose_type") or "").strip().lower()
                                clean_fields["glucose_type"] = gt if gt in ("fasting", "postmeal") else None
                                for k in num_keys:
                                    clean_fields[k] = _safe_float(parsed.get(k))
                                count = sum(1 for v in clean_fields.values() if v is not None)
                                return {
                                    "ok": True,
                                    "fields": clean_fields,
                                    "extracted_count": count,
                                    "model_used": mdl,
                                }
                    else:
                        last_err = f"{mdl}:HTTP {resp.status_code}"
                        gkm.report_key_error(key, status_code=resp.status_code, error_text=resp.text[:250])
                        if resp.status_code in (404, 503):
                            break
                except Exception as exc:
                    last_err = f"{mdl}:{type(exc).__name__}"
                    continue

        return {"ok": False, "error": last_err or "OCR មិនទទួលបានទិន្នន័យ", "fields": {}, "extracted_count": 0}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:120]}", "fields": {}, "extracted_count": 0}


def analyze_health_metrics_and_advice(
    payload: Dict[str, Any],
    total_budget_sec: float = 12.0,
) -> Dict[str, Any]:
    """
    Deterministic clinical classification + structured 4-section Khmer Gemini consultation.
    Always accepts pre-classified statuses (`precomputed_items`) or computes them identically
    server-side, so AI NEVER guesses Low/Normal/High grades.
    """
    data_in = payload or {}
    server_eval = _build_full_clinical_payload(data_in)
    who_items = server_eval["who_items"]
    pre_items = data_in.get("precomputed_items")
    if isinstance(pre_items, list) and pre_items and not who_items:
        who_items = [
            {
                "raw": str(it.get("raw") or ""),
                "level": str(it.get("level") or "normal"),
                "label": str(it.get("badge") or it.get("label") or ""),
                "advice": str(it.get("advice") or ""),
            }
            for it in pre_items
            if isinstance(it, dict) and it.get("raw")
        ]

    local_advice = server_eval["local_advice"]
    findrisc = data_in.get("findrisc") or {}
    has_any = bool(who_items or server_eval.get("blood_type_info") or findrisc.get("score") is not None)
    if not has_any:
        return {
            "ok": False,
            "who_items": [],
            "red_flags": [],
            "local_advice": "សូមបញ្ចូលតួលេខសុខភាពយ៉ាងតិច ១ មុខជាមុនសិន។",
            "ai_advice": "",
            "model_used": "",
            "disclaimer": HEALTH_DISCLAIMER_KM,
        }

    # Build strict verified prompt from pre-classified results
    fact_lines: List[str] = []
    if data_in.get("sex"):
        fact_lines.append(f"- ភេទ: {'ស្រី' if str(data_in.get('sex')).startswith('f') else 'ប្រុស'}")
    if data_in.get("blood_type") and server_eval.get("blood_type_info"):
        fact_lines.append(f"- ប្រភេទឈាម: {data_in.get('blood_type')}")
    for it in who_items:
        fact_lines.append(f"- {it['raw']} => ចំណាត់ថ្នាក់ពិត: [{it['level'].upper()}] {it['label']}")
    if server_eval["body_comp"].get("protein_min_g"):
        bc = server_eval["body_comp"]
        fact_lines.append(f"- តម្រូវការប្រូតេអ៊ីនប្រចាំថ្ងៃគណនារួច: {bc['protein_min_g']}–{bc['protein_max_g']} g/ថ្ងៃ")
    if isinstance(findrisc, dict) and findrisc.get("score") is not None:
        fact_lines.append(f"- ពិន្ទុហានិភ័យទឹកនោមផ្អែម (FINDRISC): {findrisc.get('score')} ({findrisc.get('label', '')})")
    if server_eval["red_flags"]:
        fact_lines.append(f"- 🚨 សញ្ញាគ្រោះថ្នាក់បន្ទាន់: {'; '.join(server_eval['red_flags'])}")

    prompt = (
        "អ្នកគឺជាវេជ្ជបណ្ឌិតជំនួយការ AI ។ ខាងក្រោមនេះគឺជាលទ្ធផលដែលប្រព័ន្ធ Deterministic Clinical Engine "
        "បានគណនាចំណាត់ថ្នាក់ (Low / Normal / Borderline / High / Critical) រួចរាល់តាមស្តង់ដារ WHO / ADA / NCEP ATP III / US Navy៖\n\n"
        + "\n".join(fact_lines)
        + "\n\nហាមផ្លាស់ប្ដូរចំណាត់ថ្នាក់ ឬប្រឌិតលេខថ្មីដាច់ខាត។ សូមសរសេររបាយការណ៍ជាភាសាខ្មែរងាយយល់ រៀបរយ ៤ ផ្នែកខាងក្រោម៖\n"
        "១. សង្ខេបស្ថានភាពឈាម ខ្លាញ់ ប្រូតេអ៊ីន និងជាតិស្ករ (ពន្យល់ថាហេតុអ្វីលើស ឬខ្វះ)\n"
        "២. ផែនការការពារជំងឺទឹកនោមផ្អែមជាក់ស្ដែង (របបអាហារខ្មែរ ២:១:១ បន្លែពាក់កណ្ដាលចាន, កាត់បន្ថយស្ករ/ភេសជ្ជៈផ្អែម, ហាត់ប្រាណ ១៥០ នាទី/សប្ដាហ៍, ពេលវេលាគួរពិនិត្យឈាមម្ដងទៀត)\n"
        "៣. អាហារគួរញ៉ាំ និងគួរតម/កាត់បន្ថយ (តាមលទ្ធផលខ្វះ/លើសជាក់ស្ដែង)\n"
        "៤. ពេលណាគួរទៅពិគ្រោះជាមួយវេជ្ជបណ្ឌិតឯកទេស។\n"
        "ហាមប្រើអក្សរថៃ ឬសញ្ញា LaTeX។"
    )

    ai_advice = ""
    model_used = ""
    try:
        import requests
        import gemini_key_manager as gkm

        keys = gkm.get_ordered_keys()
        if keys:
            deadline = time.monotonic() + float(total_budget_sec)
            for mdl in (_mc_get_health_models() if (os.environ.get("GEMINI_FAST_MODELS") or "").strip() else HEALTH_AI_MODELS):
                if time.monotonic() >= deadline:
                    break
                for key in keys[:2]:
                    rem = deadline - time.monotonic()
                    if rem <= 1.0:
                        break
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={key}"
                    req_body = {
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "safetySettings": _SAFETY_BLOCK_NONE,
                        "generationConfig": {
                            "temperature": 0.35,
                            "maxOutputTokens": 1100,
                            **({} if _mc_is_lite_model(mdl) else {"thinkingConfig": {"thinkingBudget": 0}}),
                        },
                    }
                    try:
                        resp = requests.post(url, json=req_body, timeout=min(6.5, rem))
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
                                break
                    except Exception:
                        continue
                if ai_advice:
                    break
    except Exception as exc:
        print(f"[HealthAI Fallback] {type(exc).__name__}: {exc}")

    return {
        "ok": True,
        "who_items": who_items,
        "red_flags": server_eval["red_flags"],
        "blood_type_info": server_eval["blood_type_info"],
        "body_comp": server_eval["body_comp"],
        "local_advice": local_advice,
        "ai_advice": ai_advice,
        "model_used": model_used,
        "disclaimer": HEALTH_DISCLAIMER_KM,
    }


def get_health_check_html() -> str:
    """
    Returns self-contained 3-Tab Medical-Grade Telegram Mini App `/health-check` HTML.
    """
    return r"""<!DOCTYPE html>
<html lang="km">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <title>🩺 Live Health Check • WHO / ADA / NCEP / US Navy</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {
      --bg: #07111a;
      --card: rgba(15, 29, 43, 0.94);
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
      margin: 0; padding: 12px 12px 32px;
      font-family: 'Khmer OS Siemreap', 'Battambang', system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at 20% 8%, #0f293a 0%, var(--bg) 65%);
      color: var(--text); min-height: 100vh;
    }
    .container { max-width: 580px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
    .header {
      display: flex; align-items: center; justify-content: space-between;
      padding: 11px 14px; border-radius: 16px;
      background: var(--card); border: 1px solid var(--border);
    }
    .title { font-size: 15.5px; font-weight: 700; display: flex; align-items: center; gap: 8px; }
    .badge {
      font-size: 10.5px; padding: 3px 9px; border-radius: 999px;
      background: rgba(16, 185, 129, 0.16); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35);
    }
    .tabs {
      display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px;
      background: rgba(3, 10, 18, 0.72); padding: 6px; border-radius: 14px;
      border: 1px solid rgba(56, 189, 248, 0.18);
    }
    .tab-btn {
      padding: 9px 6px; border-radius: 10px; border: none; cursor: pointer;
      font-family: inherit; font-size: 11.5px; font-weight: 600; line-height: 1.3;
      background: transparent; color: var(--muted); transition: all 0.15s ease;
    }
    .tab-btn.active {
      background: linear-gradient(135deg, #0284c7, #10b981); color: #fff;
      box-shadow: 0 4px 12px rgba(16, 185, 129, 0.25);
    }
    .tab-panel { display: none; flex-direction: column; gap: 12px; }
    .tab-panel.active { display: flex; }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; padding: 13px;
    }
    .card h2 { margin: 0 0 6px; font-size: 14.5px; color: #e2e8f0; }
    .sub-sec {
      margin-top: 10px; padding-top: 10px;
      border-top: 1px dashed rgba(148, 163, 184, 0.2);
    }
    .sub-title { font-size: 12.5px; font-weight: 700; color: #38bdf8; margin: 0 0 8px; }
    .hint { font-size: 12px; color: var(--muted); line-height: 1.5; margin: 0 0 10px; }
    .ppg-box {
      display: flex; flex-direction: column; align-items: center; gap: 9px;
      background: rgba(3, 10, 18, 0.72); border-radius: 14px; padding: 11px;
      border: 1px dashed rgba(239, 68, 68, 0.35);
    }
    .ppg-top { display: flex; align-items: center; justify-content: space-between; width: 100%; gap: 10px; }
    .bpm-readout { font-size: 30px; font-weight: 800; color: #f87171; line-height: 1; }
    .bpm-unit { font-size: 12px; color: #cbd5e1; margin-top: 4px; line-height: 1.4; }
    .cam-wrap {
      width: 66px; height: 66px; flex-shrink: 0; border-radius: 50%; padding: 2px;
      background: linear-gradient(135deg, #ef4444, #10b981);
    }
    .cam-preview { width: 100%; height: 100%; border-radius: 50%; object-fit: cover; background: #0f172a; display: block; }
    .progress-track { width: 100%; height: 6px; border-radius: 999px; background: rgba(148,163,184,0.16); overflow: hidden; }
    .progress-fill { width: 0%; height: 100%; background: linear-gradient(90deg, #ef4444, #10b981); transition: width 0.2s linear; }
    .torch-notice {
      width: 100%; font-size: 11.5px; color: #fbbf24;
      background: rgba(245, 158, 11, 0.12); border: 1px solid rgba(245, 158, 11, 0.28);
      border-radius: 10px; padding: 7px 10px; display: none; line-height: 1.45;
    }
    canvas#ppgWave { width: 100%; height: 90px; border-radius: 10px; background: #040911; border: 1px solid rgba(56,189,248,0.14); }
    .btn-row { display: flex; flex-wrap: wrap; gap: 8px; width: 100%; }
    button {
      flex: 1; min-width: 100px; padding: 10px 11px; border: none; border-radius: 11px;
      font-family: inherit; font-size: 12.5px; font-weight: 600; cursor: pointer;
      transition: transform 0.12s ease, opacity 0.15s ease;
    }
    button:active { transform: scale(0.97); }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .btn-red { background: linear-gradient(135deg, #ef4444, #dc2626); color: #fff; }
    .btn-amber { background: linear-gradient(135deg, #f59e0b, #d97706); color: #fff; }
    .btn-slate { background: rgba(148, 163, 184, 0.16); color: #e2e8f0; border: 1px solid rgba(148,163,184,0.28); }
    .btn-green { background: linear-gradient(135deg, #10b981, #059669); color: #fff; }
    .btn-blue { background: linear-gradient(135deg, #0284c7, #2563eb); color: #fff; }
    .btn-purple { background: linear-gradient(135deg, #7c3aed, #4f46e5); color: #fff; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }
    .field label { display: block; font-size: 11.5px; color: var(--muted); margin-bottom: 4px; }
    .field input, .field select {
      width: 100%; padding: 8px 9px; border-radius: 10px;
      border: 1px solid rgba(148, 163, 184, 0.25); background: rgba(2, 8, 16, 0.8);
      color: var(--text); font-size: 13.5px; font-family: inherit;
    }
    .ocr-status { font-size: 12px; color: #34d399; margin-top: 6px; display: none; }
    .emergency-banner {
      padding: 11px 12px; border-radius: 12px; margin-bottom: 10px;
      background: rgba(220, 38, 38, 0.26); border: 1.5px solid #ef4444;
      color: #fecaca; font-size: 13px; font-weight: 700; line-height: 1.5;
    }
    .result-box {
      padding: 13px; border-radius: 14px;
      background: rgba(2, 8, 16, 0.9); border: 1px solid rgba(56, 189, 248, 0.28);
      font-size: 13px; line-height: 1.6;
    }
    .who-advice { margin-top: 3px; font-size: 12px; color: #cbd5e1; }
    .plan-card {
      margin-top: 10px; padding: 10px 11px; border-radius: 12px;
      background: rgba(16, 185, 129, 0.1); border: 1px solid rgba(16, 185, 129, 0.26);
      font-size: 12.2px; color: #e2e8f0; line-height: 1.6;
    }
    .ai-box {
      margin-top: 10px; padding-top: 10px;
      border-top: 1px dashed rgba(56, 189, 248, 0.28);
      white-space: pre-wrap; font-size: 12.8px; color: #e2e8f0; line-height: 1.65;
    }
    .pill {
      display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 8px; margin: 2px 4px 2px 0; font-weight: 600;
    }
    .pill-normal { background: rgba(16,185,129,0.2); color: #34d399; }
    .pill-warn { background: rgba(245,158,11,0.2); color: #fbbf24; }
    .pill-high { background: rgba(239,68,68,0.2); color: #f87171; }
    .pill-critical { background: rgba(220,38,38,0.42); color: #fecaca; border: 1px solid #ef4444; }
    .disclaimer { font-size: 11.5px; color: #94a3b8; text-align: center; line-height: 1.5; }
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div class="title">🩺 Live Health Check</div>
      <span class="badge">WHO / ADA / NCEP / Navy</span>
    </div>

    <!-- Navigation Tabs -->
    <div class="tabs">
      <button class="tab-btn active" id="tabBtn1" onclick="switchTab(1)">❤️ បេះដូង &amp;<br>សម្ពាធឈាម</button>
      <button class="tab-btn" id="tabBtn2" onclick="switchTab(2)">🩸 ឈាម ស្ករ<br>ខ្លាញ់ ប្រូតេអ៊ីន</button>
      <button class="tab-btn" id="tabBtn3" onclick="switchTab(3)">⚖️ ខ្លាញ់រាងកាយ<br>ការពារទឹកនោមផ្អែម</button>
    </div>

    <!-- TAB 1: Heart Rate PPG + Blood Pressure -->
    <div class="tab-panel active" id="tab1">
      <div class="card">
        <h2>❤️ វាស់ចង្វាក់បេះដូងតាមកាមេរ៉ា ឬ ចុច (PPG / Tap BPM)</h2>
        <p class="hint">
          ដាក់ចុងម្រាមដៃចង្អុលគ្របឱ្យជិត <b>កាមេរ៉ាក្រោយ</b> និង <b>ភ្លើង Flash</b> រយៈពេល ១៥ វិនាទី (វាស់តែ <b>ចង្វាក់បេះដូង BPM</b> ប៉ុណ្ណោះ) ឬចុច <b>«👆 វាស់ដោយចុច (Tap)»</b> ។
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
          <canvas id="ppgWave" width="500" height="90"></canvas>
          <canvas id="ppgProbe" width="60" height="60" style="display:none;"></canvas>
          <div id="torchNotice" class="torch-notice"></div>
          <div class="btn-row">
            <button class="btn-red" id="btnStartPPG" onclick="togglePPG()">▶️ ចាប់ផ្ដើមវាស់</button>
            <button class="btn-slate" id="btnTorch" onclick="toggleTorch()" disabled>🔦 Flash</button>
            <button class="btn-amber" id="btnTapBpm" onclick="tapHeartRate()">👆 វាស់ដោយចុច (Tap)</button>
          </div>
        </div>
      </div>

      <div class="card">
        <h2>🩺 សម្ពាធឈាម &amp; ជីពចរ (WHO)</h2>
        <div class="grid">
          <div class="field">
            <label>សម្ពាធឈាមលើ (SYS mmHg)</label>
            <input type="number" id="inSys" placeholder="ឧ. 120" min="50" max="260" />
          </div>
          <div class="field">
            <label>សម្ពាធឈាមក្រោម (DIA mmHg)</label>
            <input type="number" id="inDia" placeholder="ឧ. 80" min="30" max="160" />
          </div>
          <div class="field" style="grid-column: span 2;">
            <label>ចង្វាក់បេះដូង (BPM)</label>
            <input type="number" id="inBpm" placeholder="ឧ. 72 (បំពេញស្វ័យប្រវត្តិពី PPG/Tap)" min="30" max="220" />
          </div>
        </div>
      </div>
    </div>

    <!-- TAB 2: Blood Lab Panel + OCR Auto-Fill -->
    <div class="tab-panel" id="tab2">
      <div class="card">
        <h2>🩸 វិភាគឈាម ស្ករ ខ្លាញ់ និងប្រូតេអ៊ីន</h2>
        <input type="file" id="inLabPhoto" accept="image/*" style="display:none;" onchange="handleLabPhotoSelected(event)" />
        <button class="btn-purple" style="width:100%;" id="btnLabOcr" onclick="document.getElementById('inLabPhoto').click()">
          📸 ស្កេនក្រដាសពិនិត្យឈាម (OCR Auto-Fill)
        </button>
        <div id="ocrStatus" class="ocr-status"></div>

        <div class="sub-sec">
          <div class="sub-title">👤 ព័ត៌មានមូលដ្ឋាន &amp; ប្រភេទឈាម (ABO/Rh)</div>
          <div class="grid">
            <div class="field">
              <label>ភេទ (សម្រាប់ស្តង់ដារ Hb/HDL/Body Fat)</label>
              <select id="inSex" onchange="onSexChanged()">
                <option value="male">ប្រុស (Male)</option>
                <option value="female">ស្រី (Female)</option>
              </select>
            </div>
            <div class="field">
              <label>ប្រភេទឈាម (ពីមន្ទីរពិសោធន៍)</label>
              <select id="inBloodType">
                <option value="">មិនទាន់ដឹង</option>
                <option value="O+">O+</option>
                <option value="O-">O-</option>
                <option value="A+">A+</option>
                <option value="A-">A-</option>
                <option value="B+">B+</option>
                <option value="B-">B-</option>
                <option value="AB+">AB+</option>
                <option value="AB-">AB-</option>
              </select>
            </div>
          </div>
        </div>

        <div class="sub-sec">
          <div class="sub-title">🔬 កោសិកាឈាម (CBC - ស្រេចចិត្ត)</div>
          <div class="grid">
            <div class="field">
              <label>Hemoglobin (g/dL ឬ g/L)</label>
              <input type="number" id="inHb" step="0.1" placeholder="ឧ. 14.2" />
            </div>
            <div class="field">
              <label>WBC កោសិកាស (10⁹/L)</label>
              <input type="number" id="inWbc" step="0.1" placeholder="ឧ. 6.8" />
            </div>
            <div class="field" style="grid-column: span 2;">
              <label>Platelets ប្លាកែត (10⁹/L)</label>
              <input type="number" id="inPlatelets" step="1" placeholder="ឧ. 240" />
            </div>
          </div>
        </div>

        <div class="sub-sec">
          <div class="sub-title">🍬 ជាតិស្ករ (Glucose &amp; HbA1c - WHO/ADA)</div>
          <div class="grid">
            <div class="field">
              <label>ប្រភេទតេស្តស្ករ</label>
              <select id="inGluMode">
                <option value="fasting">មុនអាហារ (Fasting)</option>
                <option value="postmeal">ក្រោយអាហារ ២ម៉ោង</option>
              </select>
            </div>
            <div class="field">
              <label>ជាតិស្ករ (mg/dL ឬ mmol/L)</label>
              <input type="number" id="inGlu" step="0.1" placeholder="ឧ. 92 ឬ 5.8" />
            </div>
            <div class="field" style="grid-column: span 2;">
              <label>HbA1c (%)</label>
              <input type="number" id="inHba1c" step="0.1" placeholder="ឧ. 5.4" />
            </div>
          </div>
        </div>

        <div class="sub-sec">
          <div class="sub-title">🧈 ជាតិខ្លាញ់ក្នុងឈាម (Lipid Panel - NCEP ATP III)</div>
          <div class="grid">
            <div class="field">
              <label>Total Chol (mg/dL ឬ mmol/L)</label>
              <input type="number" id="inChol" step="0.1" placeholder="ឧ. 185 ឬ 4.8" />
            </div>
            <div class="field">
              <label>LDL ខ្លាញ់អាក្រក់ (mg/dL)</label>
              <input type="number" id="inLdl" step="0.1" placeholder="ឧ. 95" />
            </div>
            <div class="field">
              <label>HDL ខ្លាញ់ល្អ (mg/dL)</label>
              <input type="number" id="inHdl" step="0.1" placeholder="ឧ. 52" />
            </div>
            <div class="field">
              <label>Triglycerides (mg/dL)</label>
              <input type="number" id="inTg" step="0.1" placeholder="ឧ. 125" />
            </div>
          </div>
        </div>

        <div class="sub-sec">
          <div class="sub-title">🥩 ជាតិប្រូតេអ៊ីនក្នុងឈាម (g/dL ឬ g/L)</div>
          <div class="grid">
            <div class="field">
              <label>Total Protein (g/dL ឬ g/L)</label>
              <input type="number" id="inTotalProtein" step="0.1" placeholder="ឧ. 7.1 ឬ 71" />
            </div>
            <div class="field">
              <label>Albumin (g/dL ឬ g/L)</label>
              <input type="number" id="inAlbumin" step="0.1" placeholder="ឧ. 4.2 ឬ 42" />
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- TAB 3: Body Fat + Protein + Diabetes Risk (FINDRISC) -->
    <div class="tab-panel" id="tab3">
      <div class="card">
        <h2>⚖️ ខ្លាញ់រាងកាយ (US Navy), Asian BMI &amp; ប្រូតេអ៊ីនប្រចាំថ្ងៃ</h2>
        <div class="grid">
          <div class="field">
            <label>អាយុ (ឆ្នាំ)</label>
            <input type="number" id="inAge" placeholder="ឧ. 32" min="5" max="120" />
          </div>
          <div class="field">
            <label>កម្រិតហាត់ប្រាណ</label>
            <select id="inActivity">
              <option value="normal">សកម្មភាពធម្មតា (0.8–1.0 g/kg)</option>
              <option value="moderate">ហាត់មធ្យម (1.2–1.5 g/kg)</option>
              <option value="intense">ហាត់ខ្លាំង (1.6–2.0 g/kg)</option>
            </select>
          </div>
          <div class="field">
            <label>កម្ពស់ (cm)</label>
            <input type="number" id="inHeight" step="0.5" placeholder="ឧ. 170" />
          </div>
          <div class="field">
            <label>ទម្ងន់ (kg)</label>
            <input type="number" id="inWeight" step="0.5" placeholder="ឧ. 65" />
          </div>
          <div class="field">
            <label>ទំហំចង្កេះ (cm)</label>
            <input type="number" id="inWaist" step="0.5" placeholder="ឧ. 80" />
          </div>
          <div class="field">
            <label>ទំហំក (cm)</label>
            <input type="number" id="inNeck" step="0.5" placeholder="ឧ. 36" />
          </div>
          <div class="field" id="hipField" style="grid-column: span 2; display: none;">
            <label>ទំហំត្រគាក (cm - សម្រាប់ស្រី)</label>
            <input type="number" id="inHip" step="0.5" placeholder="ឧ. 94" />
          </div>
        </div>
      </div>

      <div class="card">
        <h2>🛡️ តេស្តវាយតម្លៃហានិភ័យទឹកនោមផ្អែម (Modified FINDRISC)</h2>
        <div class="grid">
          <div class="field" style="grid-column: span 2;">
            <label>ប្រវត្តិគ្រួសារមានជំងឺទឹកនោមផ្អែម</label>
            <select id="inFamDm">
              <option value="none">គ្មាន</option>
              <option value="second">មានសាច់ញាតិជាន់ទី២ (ជីដូនជីតា មីង ពូ)</option>
              <option value="first">មានឪពុកម្ដាយ ឬបងប្អូនបង្កើត</option>
            </select>
          </div>
          <div class="field">
            <label>ហាត់ប្រាណ ≥ ៣០ នាទី/ថ្ងៃ</label>
            <select id="inEx30">
              <option value="yes">បាទ/ចាស (ទៀងទាត់)</option>
              <option value="no">ទេ (តិចតួច)</option>
            </select>
          </div>
          <div class="field">
            <label>ញ៉ាំបន្លែផ្លែឈើរាល់ថ្ងៃ</label>
            <select id="inVeg">
              <option value="yes">បាទ/ចាស (រាល់ថ្ងៃ)</option>
              <option value="no">មិនញឹកញាប់</option>
            </select>
          </div>
          <div class="field">
            <label>ធ្លាប់មានសម្ពាធឈាមខ្ពស់</label>
            <select id="inHistBp">
              <option value="no">ទេ</option>
              <option value="yes">ធ្លាប់ / កំពុងប្រើថ្នាំ</option>
            </select>
          </div>
          <div class="field">
            <label>ធ្លាប់រកឃើញជាតិស្ករខ្ពស់</label>
            <select id="inHistGlu">
              <option value="no">ទេ</option>
              <option value="yes">ធ្លាប់</option>
            </select>
          </div>
        </div>
      </div>
    </div>

    <!-- Shared Action Buttons & Comprehensive Results Card -->
    <div class="card">
      <div class="btn-row">
        <button class="btn-green" onclick="runWhoLocalCheck()">🩺 វាយតម្លៃស្តង់ដារ 0ms</button>
        <button class="btn-blue" id="btnAiConsult" onclick="askAiHealthDoctor()">🤖 បកស្រាយ &amp; ផែនការ (AI)</button>
      </div>
      <div id="whoResult" class="result-box" style="display:none; margin-top: 10px;"></div>
    </div>

    <div class="disclaimer">
      ℹ️ ការវិភាគនេះផ្អែកលើស្តង់ដារវេជ្ជសាស្ត្រ WHO / ADA / NCEP ATP III សម្រាប់ជាជំនួយក្នុងការតាមដាន និងការពារសុខភាពបឋមប៉ុណ្ណោះ — មិនអាចជំនួសការពិនិត្យវិនិច្ឆ័យ ឬវេជ្ជបញ្ជាពីវេជ្ជបណ្ឌិតឡើយ។
    </div>
  </div>

  <script>
    try {
      if (window.Telegram && window.Telegram.WebApp) {
        window.Telegram.WebApp.ready();
        window.Telegram.WebApp.expand();
      }
    } catch (e) {}

    const DISCLAIMER_TEXT = "ℹ️ ការវិភាគនេះផ្អែកលើស្តង់ដារវេជ្ជសាស្ត្រ WHO / ADA / NCEP ATP III សម្រាប់ជាជំនួយក្នុងការតាមដាន និងការពារសុខភាពបឋមប៉ុណ្ណោះ — មិនអាចជំនួសការពិនិត្យវិនិច្ឆ័យ ឬវេជ្ជបញ្ជាពីវេជ្ជបណ្ឌិតឡើយ។";
    const EMERGENCY_BANNER = "🚨 សញ្ញាគ្រោះថ្នាក់បន្ទាន់ — សូមប្រញាប់ទៅជួបគ្រូពេទ្យ ឬមន្ទីរពេទ្យជាបន្ទាន់!";
    const MEASURE_MS = 15000;

    const BLOOD_TYPE_MAP = {
      "O-": { donate: "គ្រប់ប្រភេទ (A+, A-, B+, B-, AB+, AB-, O+, O-)", receive: "O- តែប៉ុណ្ណោះ", note: "អ្នកបរិច្ចាគសកល (Universal Donor) & Rh- កម្រ" },
      "O+": { donate: "O+, A+, B+, AB+", receive: "O+, O-", note: "អាចជួយអ្នកជំងឺ Rh+ បានគ្រប់ក្រុម" },
      "A-": { donate: "A-, A+, AB-, AB+", receive: "A-, O-", note: "Rh- កម្រ — ស្ត្រីមានផ្ទៃពោះគួរពិគ្រោះពេទ្យអំពី Anti-D" },
      "A+": { donate: "A+, AB+", receive: "A+, A-, O+, O-", note: "ប្រភេទឈាមទូទៅ អាចទទួលពីក្រុម A និង O" },
      "B-": { donate: "B-, B+, AB-, AB+", receive: "B-, O-", note: "Rh- កម្រ — ស្ត្រីមានផ្ទៃពោះគួរពិគ្រោះពេទ្យអំពី Anti-D" },
      "B+": { donate: "B+, AB+", receive: "B+, B-, O+, O-", note: "ប្រភេទឈាមទូទៅ អាចទទួលពីក្រុម B និង O" },
      "AB-": { donate: "AB-, AB+", receive: "AB-, A-, B-, O-", note: "Rh- កម្រ" },
      "AB+": { donate: "AB+ តែប៉ុណ្ណោះ", receive: "គ្រប់ប្រភេទ (A+, A-, B+, B-, AB+, AB-, O+, O-)", note: "អ្នកទទួលឈាមសកល (Universal Recipient)" }
    };

    let ppgStream = null, ppgTrack = null, torchOn = false, ppgRunning = false, ppgRaf = null;
    let samples = [], startTs = 0, tapTimestamps = [];

    function escHtml(str) {
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function switchTab(idx) {
      for (let i = 1; i <= 3; i++) {
        const b = document.getElementById("tabBtn" + i);
        const p = document.getElementById("tab" + i);
        if (b) b.classList.toggle("active", i === idx);
        if (p) p.classList.toggle("active", i === idx);
      }
    }

    function onSexChanged() {
      const sex = (document.getElementById("inSex") || {}).value || "male";
      const hipEl = document.getElementById("hipField");
      if (hipEl) hipEl.style.display = (sex === "female") ? "block" : "none";
    }

    function showTorchNotice(msg) {
      const el = document.getElementById("torchNotice");
      if (!el) return;
      el.textContent = msg || "";
      el.style.display = msg ? "block" : "none";
    }

    async function waitForVideoReady(video, timeoutMs) {
      const start = performance.now();
      while (ppgRunning && (performance.now() - start) < (timeoutMs || 3500)) {
        if (video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) return true;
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
      return "មិនអាចបើកកាមេរ៉ាបានទេ (" + name + ") — " + ((err && err.message) || "") + " សូមប្រើ Tap BPM";
    }

    async function togglePPG() {
      if (ppgRunning) { stopPPG("បានបញ្ឈប់ការវាស់។"); return; }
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
            video: { facingMode: { ideal: "environment" }, width: { ideal: 320 }, height: { ideal: 240 }, frameRate: { ideal: 30 } },
            audio: false
          });
        } catch (primaryErr) {
          if (primaryErr && (primaryErr.name === "NotAllowedError" || primaryErr.name === "PermissionDeniedError")) {
            throw primaryErr;
          }
          ppgStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
        }

        if (!ppgRunning) { stopPPG(); return; }
        video.muted = true;
        video.setAttribute("playsinline", "");
        video.setAttribute("autoplay", "");
        video.srcObject = ppgStream;
        try { await video.play(); } catch (e) {}

        const ready = await waitForVideoReady(video, 3500);
        if (!ppgRunning) { stopPPG(); return; }
        if (!ready) { stopPPG("⚠️ កាមេរ៉ាមិនបង្ហាញរូបភាព — សូមប្រើ «👆 វាស់ដោយចុច (Tap)»"); return; }

        ppgTrack = ppgStream.getVideoTracks()[0] || null;
        const caps = (ppgTrack && typeof ppgTrack.getCapabilities === "function") ? ppgTrack.getCapabilities() : {};
        if (caps && caps.torch === true) {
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
      }
    }

    function stopPPG(msg) {
      ppgRunning = false;
      if (ppgRaf) { cancelAnimationFrame(ppgRaf); ppgRaf = null; }
      if (ppgTrack && torchOn) {
        try { ppgTrack.applyConstraints({ advanced: [{ torch: false }] }).catch(() => {}); } catch (e) {}
      }
      if (ppgStream) {
        try { ppgStream.getTracks().forEach(t => t.stop()); } catch (e) {}
        ppgStream = null; ppgTrack = null;
      }
      const video = document.getElementById("ppgVideo");
      if (video) { try { video.srcObject = null; } catch (e) {} }
      torchOn = false;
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
        if (dtLast > 2500) tapTimestamps = [];
        else if (dtLast < 240) return;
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
        statusEl.textContent = "✅ វាស់ Tap រួចរាល់៖ " + bpm + " BPM (បានបំពេញស្វ័យប្រវត្តិ)";
        runWhoLocalCheck();
      }
    }

    function drawTapPulse(tapIdx) {
      const waveCanvas = document.getElementById("ppgWave");
      const ctx = waveCanvas.getContext("2d");
      const w = waveCanvas.width, h = waveCanvas.height;
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = "rgba(148,163,184,0.18)";
      ctx.beginPath(); ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2); ctx.stroke();
      ctx.strokeStyle = "#f59e0b"; ctx.lineWidth = 2.5; ctx.beginPath();
      const pulses = Math.min(8, tapIdx);
      for (let x = 0; x <= w; x += 2) {
        const pos = (x / w) * pulses, frac = pos - Math.floor(pos);
        let y = h * 0.55;
        if (frac > 0.35 && frac < 0.45) y = h * 0.16;
        else if (frac >= 0.45 && frac < 0.55) y = h * 0.82;
        else if (frac >= 0.55 && frac < 0.70) y = h * 0.42;
        if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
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
        const vw = video.videoWidth, vh = video.videoHeight;
        const side = Math.min(vw, vh, Math.max(60, Math.floor(Math.min(vw, vh) * 0.6)));
        const sx = Math.max(0, Math.floor((vw - side) / 2));
        const sy = Math.max(0, Math.floor((vh - side) / 2));
        pctx.drawImage(video, sx, sy, side, side, 0, 0, 60, 60);
        const img = pctx.getImageData(0, 0, 60, 60).data;
        let rSum = 0, gSum = 0, bSum = 0;
        const count = img.length / 4;
        for (let i = 0; i < img.length; i += 4) {
          rSum += img[i]; gSum += img[i + 1]; bSum += img[i + 2];
        }
        const avgR = rSum / count, avgG = gSum / count, avgB = bSum / count;

        const elapsedMs = now - startTs;
        const elapsedSec = Math.min(15, Math.floor(elapsedMs / 1000));
        document.getElementById("ppgProgress").style.width = Math.min(100, Math.round((elapsedMs / MEASURE_MS) * 100)) + "%";

        const fingerPresent = (avgR >= 40) && ((avgR / (avgG + 1)) >= 1.15);
        const statusEl = document.getElementById("ppgStatus");
        if (!fingerPresent) {
          statusEl.textContent = "💡 សូមគ្របកាមេរ៉ាឱ្យជិត និងមានពន្លឺគ្រប់គ្រាន់ (" + elapsedSec + "/15 វិនាទី)";
        } else {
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
      if (!arr || !arr.length) return [];
      const n = arr.length, hp = new Array(n);
      let left = 0, right = 0, winSum = 0;
      for (let i = 0; i < n; i++) {
        const ti = arr[i].t;
        while (right < n && arr[right].t <= ti + 350) { winSum += arr[right].v; right++; }
        while (left < i && arr[left].t < ti - 350) { winSum -= arr[left].v; left++; }
        hp[i] = arr[i].v - (winSum / Math.max(1, right - left));
      }
      const smooth = new Array(n);
      for (let i = 0; i < n; i++) {
        const a = Math.max(0, i - 1), b = Math.min(n, i + 3);
        let s = 0;
        for (let k = a; k < b; k++) s += hp[k];
        smooth[i] = s / (b - a);
      }
      return smooth;
    }

    function computeBpmFromSamples(arr, smoothVals) {
      if (!arr || arr.length < 36) return null;
      const sliceCount = Math.min(arr.length, 320);
      const sub = arr.slice(-sliceCount), vals = smoothVals.slice(-sliceCount);
      const spanMs = sub[sub.length - 1].t - sub[0].t;
      if (spanMs < 3000) return null;

      const dtMs = 25, m = Math.floor(spanMs / dtMs);
      if (m < 80) return null;
      const grid = new Array(m);
      let ptr = 0;
      for (let k = 0; k < m; k++) {
        const tk = sub[0].t + k * dtMs;
        while (ptr + 1 < sub.length && sub[ptr + 1].t < tk) ptr++;
        if (ptr + 1 >= sub.length) grid[k] = vals[vals.length - 1];
        else {
          const t0 = sub[ptr].t, t1 = sub[ptr + 1].t;
          grid[k] = vals[ptr] + ((t1 > t0) ? ((tk - t0) / (t1 - t0)) : 0) * (vals[ptr + 1] - vals[ptr]);
        }
      }
      let gMean = 0;
      for (let k = 0; k < m; k++) gMean += grid[k];
      gMean /= m;
      let energy = 0;
      for (let k = 0; k < m; k++) { grid[k] -= gMean; energy += grid[k] * grid[k]; }
      if (energy < 1e-4) return null;

      const minLag = Math.max(13, Math.floor((60000 / 180) / dtMs));
      const maxLag = Math.min(Math.floor(m * 0.65), Math.ceil((60000 / 42) / dtMs));
      let bestLag = -1, bestCorr = -1;
      for (let lag = minLag; lag <= maxLag; lag++) {
        let num = 0, d1 = 0, d2 = 0, limit = m - lag;
        for (let k = 0; k < limit; k++) {
          num += grid[k] * grid[k + lag];
          d1 += grid[k] * grid[k];
          d2 += grid[k + lag] * grid[k + lag];
        }
        const corr = num / (Math.sqrt(d1 * d2) || 1);
        if (corr > bestCorr) { bestCorr = corr; bestLag = lag; }
      }
      const bpmAC = (bestLag > 0 && bestCorr >= 0.22) ? Math.round(60000 / (bestLag * dtMs)) : null;

      const maxAmp = Math.max(...vals.map(Math.abs));
      let bpmPeak = null;
      if (maxAmp >= 0.04) {
        const thresh = maxAmp * 0.30, peaks = [];
        for (let i = 1; i < vals.length - 1; i++) {
          if (vals[i] > thresh && vals[i] >= vals[i - 1] && vals[i] > vals[i + 1]) {
            if (!peaks.length || (sub[i].t - sub[peaks[peaks.length - 1]].t) >= 333) peaks.push(i);
          }
        }
        const ibis = [];
        for (let i = 1; i < peaks.length; i++) {
          const dt = sub[peaks[i]].t - sub[peaks[i - 1]].t;
          if (dt >= 333 && dt <= 1428) ibis.push(dt);
        }
        if (ibis.length >= 2) {
          ibis.sort((a, b) => a - b);
          const cand = Math.round(60000 / ibis[Math.floor(ibis.length / 2)]);
          if (cand >= 42 && cand <= 180) bpmPeak = cand;
        }
      }

      if (bpmAC && bpmPeak && Math.abs(bpmAC - bpmPeak) <= 12) return Math.round((bpmAC + bpmPeak) / 2);
      return bpmAC || bpmPeak;
    }

    function drawWaveform(ctx, w, h, smoothVals, locked) {
      ctx.clearRect(0, 0, w, h);
      ctx.strokeStyle = "rgba(148,163,184,0.14)"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2); ctx.stroke();
      if (!smoothVals || smoothVals.length < 4) return;
      const slice = smoothVals.slice(-150);
      const minV = Math.min(...slice), maxV = Math.max(...slice), span = Math.max(0.25, maxV - minV);
      ctx.strokeStyle = locked ? "#10b981" : "#f87171"; ctx.lineWidth = 2.4; ctx.beginPath();
      slice.forEach((v, idx) => {
        const x = (idx / (slice.length - 1)) * w;
        const y = h - 10 - ((v - minV) / span) * (h - 20);
        if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    // --- Lab Sheet Photo OCR Auto-Fill ---
    function resizeImageFileToBase64(file, maxSide) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error("មិនអាចអានរូបភាពបានទេ"));
        reader.onload = () => {
          const img = new Image();
          img.onerror = () => reject(new Error("ទម្រង់រូបភាពមិនត្រឹមត្រូវ"));
          img.onload = () => {
            let w = img.width, h = img.height;
            const lim = maxSide || 880;
            if (Math.max(w, h) > lim) {
              if (w >= h) { h = Math.round(h * lim / w); w = lim; }
              else { w = Math.round(w * lim / h); h = lim; }
            }
            const c = document.createElement("canvas");
            c.width = w; c.height = h;
            const ctx = c.getContext("2d");
            ctx.drawImage(img, 0, 0, w, h);
            resolve(c.toDataURL("image/jpeg", 0.85));
          };
          img.src = reader.result;
        };
        reader.readAsDataURL(file);
      });
    }

    async function handleLabPhotoSelected(evt) {
      const file = evt && evt.target && evt.target.files && evt.target.files[0];
      if (!file) return;
      const btn = document.getElementById("btnLabOcr");
      const st = document.getElementById("ocrStatus");
      st.style.display = "block";
      st.style.color = "#38bdf8";
      st.textContent = "⏳ កំពុងបង្រួមរូបភាព និងស្កេនតួលេខពីក្រដាសតេស្តឈាម...";
      btn.disabled = true;

      try {
        const dataUrl = await resizeImageFileToBase64(file, 880);
        const resp = await fetch("/api/health-ocr", {
          method: "POST",
          headers: { "Content-Type": "application/json; charset=utf-8" },
          body: JSON.stringify({ image_base64: dataUrl, mime_type: "image/jpeg" })
        });
        const buf = await resp.arrayBuffer();
        const res = JSON.parse(new TextDecoder("utf-8").decode(buf) || "{}");
        if (!res.ok || !res.fields) {
          st.style.color = "#fbbf24";
          st.textContent = "⚠️ មិនអាចទាញតួលេខស្វ័យប្រវត្តិបានទេ៖ " + (res.error || "សូមថតឱ្យច្បាស់ ឬវាយលេខចូលដោយផ្ទាល់");
          return;
        }
        const f = res.fields;
        const map = {
          blood_type: "inBloodType", hb: "inHb", wbc: "inWbc", platelets: "inPlatelets",
          glucose: "inGlu", glucose_type: "inGluMode", hba1c: "inHba1c",
          total_chol: "inChol", ldl: "inLdl", hdl: "inHdl", triglycerides: "inTg",
          total_protein: "inTotalProtein", albumin: "inAlbumin"
        };
        let filled = 0;
        for (const k in map) {
          if (f[k] !== null && f[k] !== undefined && f[k] !== "") {
            const el = document.getElementById(map[k]);
            if (el) { el.value = f[k]; filled++; }
          }
        }
        st.style.color = "#34d399";
        st.textContent = "✅ ទាញតួលេខពិតបាន " + filled + " មុខ (" + (res.model_used || "OCR") + ") — សូមផ្ទៀងផ្ទាត់តួលេខមុនវាយតម្លៃ!";
        if (filled > 0) runWhoLocalCheck();
      } catch (err) {
        st.style.color = "#f87171";
        st.textContent = "❌ OCR បរាជ័យ៖ " + (err.message || err);
      } finally {
        btn.disabled = false;
        evt.target.value = "";
      }
    }

    // --- Deterministic Clinical Engine (WHO / ADA / NCEP ATP III / US Navy) ---
    function numVal(id) {
      const el = document.getElementById(id);
      if (!el) return NaN;
      return parseFloat(el.value);
    }

    function strVal(id, defVal) {
      const el = document.getElementById(id);
      return el ? String(el.value || defVal || "") : String(defVal || "");
    }

    function evaluateClinicalState() {
      const sex = strVal("inSex", "male") === "female" ? "female" : "male";
      const bloodType = strVal("inBloodType", "").toUpperCase();
      const sys = numVal("inSys"), dia = numVal("inDia"), bpm = numVal("inBpm");
      const hbRaw = numVal("inHb"), wbc = numVal("inWbc"), plt = numVal("inPlatelets");
      const gluRaw = numVal("inGlu"), gluMode = strVal("inGluMode", "fasting");
      const hba1c = numVal("inHba1c");
      const cholRaw = numVal("inChol"), ldlRaw = numVal("inLdl"), hdlRaw = numVal("inHdl"), tgRaw = numVal("inTg");
      const tpRaw = numVal("inTotalProtein"), albRaw = numVal("inAlbumin");

      const age = numVal("inAge"), height = numVal("inHeight"), weight = numVal("inWeight");
      const waist = numVal("inWaist"), neck = numVal("inNeck"), hip = numVal("inHip");
      const activity = strVal("inActivity", "normal");

      const items = [];
      const redFlags = [];
      let hasPrediabetesOrDm = false;
      let hasLipidHigh = false;
      let hasProteinLow = false;

      // 1. Blood Pressure (WHO)
      if (!isNaN(sys) && !isNaN(dia)) {
        let lbl = "ធម្មតា WHO (< 120/80 mmHg)", cls = "pill-normal", level = "normal", advice = "រក្សាទម្លាប់រស់នៅ និងរបបអាហារល្អបន្តទៀត!";
        if (sys >= 180 || dia >= 120) {
          lbl = "គ្រោះថ្នាក់បន្ទាន់ (>= 180/120 mmHg)"; cls = "pill-critical"; level = "critical";
          advice = "ប្រញាប់ទៅមន្ទីរពេទ្យជាបន្ទាន់!";
          redFlags.push("សម្ពាធឈាមខ្ពស់គ្រោះថ្នាក់ " + Math.round(sys) + "/" + Math.round(dia) + " mmHg (>= 180/120)");
        } else if (sys >= 160 || dia >= 100) {
          lbl = "លើសកម្រិត ២ WHO (>= 160/100 mmHg)"; cls = "pill-high"; level = "high";
          advice = "គួរជួបគ្រូពេទ្យពិនិត្យ និងតាមដានការព្យាបាលឱ្យបានឆាប់";
        } else if (sys >= 140 || dia >= 90) {
          lbl = "លើសកម្រិត ១ WHO (>= 140/90 mmHg)"; cls = "pill-high"; level = "high";
          advice = "កាត់បន្ថយប្រៃ គ្រប់គ្រងស្ត្រេស ហាត់ប្រាណ និងជួបគ្រូពេទ្យតាមដាន";
        } else if ((sys >= 130 && sys <= 139) || (dia >= 80 && dia <= 89) || (sys >= 120 && sys <= 129 && dia < 80)) {
          lbl = "លើសបន្តិច (" + Math.round(sys) + "/" + Math.round(dia) + " mmHg)"; cls = "pill-warn"; level = "borderline";
          advice = "បន្ថយអាហារប្រៃ ហាត់ប្រាណទៀងទាត់ ៣០ នាទី/ថ្ងៃ";
        } else if (sys < 90 || dia < 60) {
          lbl = "សម្ពាធឈាមទាប (< 90/60 mmHg)"; cls = "pill-warn"; level = "low";
          advice = "ផឹកទឹកឱ្យគ្រប់ សម្រាក និងពិនិត្យពេទ្យបើមានអាការៈវិលមុខ";
        }
        items.push({ raw: "សម្ពាធឈាម: " + Math.round(sys) + "/" + Math.round(dia) + " mmHg", badge: lbl, cls, level, advice });
      }

      // 2. Heart Rate
      if (!isNaN(bpm)) {
        let lbl = "ធម្មតា WHO (60–100 BPM)", cls = "pill-normal", level = "normal", advice = "ចង្វាក់បេះដូងពេលសម្រាកស្ថិតក្នុងកម្រិតល្អ";
        if (bpm < 60) { lbl = "យឺត (< 60 BPM)"; cls = "pill-warn"; level = "low"; advice = "បើមានវិលមុខ ឬអស់កម្លាំង គួរពិនិត្យពេទ្យ"; }
        else if (bpm > 100) { lbl = "ញាប់ (> 100 BPM)"; cls = "pill-high"; level = "high"; advice = "សម្រាក ៥–១០ នាទី ផឹកទឹក រួចវាស់ម្ដងទៀត"; }
        items.push({ raw: "ចង្វាក់បេះដូង: " + Math.round(bpm) + " BPM", badge: lbl, cls, level, advice });
      }

      // 3. CBC (Hb, WBC, Platelets)
      if (!isNaN(hbRaw)) {
        const hb = hbRaw > 35 ? hbRaw / 10.0 : hbRaw;
        const lo = sex === "female" ? 12.0 : 13.0, hi = sex === "female" ? 15.5 : 17.0;
        let lbl = "ធម្មតា (" + hb.toFixed(1) + " g/dL)", cls = "pill-normal", level = "normal", advice = "កម្រិតឈាមក្រហមល្អ";
        if (hb < 8.0) {
          lbl = "ខ្វះឈាមក្រហមធ្ងន់ធ្ងរ (" + hb.toFixed(1) + " g/dL < 8.0)"; cls = "pill-critical"; level = "critical";
          advice = "ត្រូវទៅមន្ទីរពេទ្យពិនិត្យបន្ទាន់!";
          redFlags.push("Hemoglobin ទាបគ្រោះថ្នាក់ " + hb.toFixed(1) + " g/dL (< 8.0)");
        } else if (hb < lo) {
          lbl = "ខ្វះឈាមក្រហម (" + hb.toFixed(1) + " g/dL < " + lo.toFixed(1) + ")"; cls = "pill-warn"; level = "low";
          advice = "បង្កើនអាហារសម្បូរជាតិដែក (សាច់ក្រហម ថ្លើម បន្លែបៃតង) និងជួបពេទ្យ";
        } else if (hb > hi) {
          lbl = "លើសឈាមក្រហម (" + hb.toFixed(1) + " g/dL > " + hi.toFixed(1) + ")"; cls = "pill-high"; level = "high";
          advice = "ផឹកទឹកឱ្យគ្រប់ និងពិគ្រោះគ្រូពេទ្យ";
        }
        items.push({ raw: "Hemoglobin (Hb): " + hb.toFixed(1) + " g/dL", badge: lbl, cls, level, advice });
      }
      if (!isNaN(wbc)) {
        let lbl = "ធម្មតា (4.0–11.0 × 10⁹/L)", cls = "pill-normal", level = "normal", advice = "កោសិកាឈាមសល្អ";
        if (wbc < 4.0) { lbl = "ទាប (< 4.0 × 10⁹/L)"; cls = "pill-warn"; level = "low"; advice = "ពិគ្រោះពេទ្យពិនិត្យប្រព័ន្ធភាពស៊ាំ"; }
        else if (wbc > 11.0) { lbl = "ខ្ពស់ (> 11.0 × 10⁹/L)"; cls = "pill-high"; level = "high"; advice = "អាចមានការរលាក ឬឆ្លងមេរោគ — គួរជួបពេទ្យ"; }
        items.push({ raw: "WBC: " + wbc.toFixed(1) + " × 10⁹/L", badge: lbl, cls, level, advice });
      }
      if (!isNaN(plt)) {
        let lbl = "ធម្មតា (150–450 × 10⁹/L)", cls = "pill-normal", level = "normal", advice = "ប្លាកែតធម្មតា";
        if (plt < 150) { lbl = "ទាប (< 150 × 10⁹/L)"; cls = "pill-warn"; level = "low"; advice = "គួរពិគ្រោះគ្រូពេទ្យ និងប្រយ័ត្នការប៉ះទង្គិច"; }
        else if (plt > 450) { lbl = "ខ្ពស់ (> 450 × 10⁹/L)"; cls = "pill-high"; level = "high"; advice = "គួរពិគ្រោះគ្រូពេទ្យពិនិត្យបន្ថែម"; }
        items.push({ raw: "Platelets: " + Math.round(plt) + " × 10⁹/L", badge: lbl, cls, level, advice });
      }

      // 4. Glucose (WHO / ADA - Auto mmol/L < 35 -> mg/dL * 18.0182)
      if (!isNaN(gluRaw)) {
        const mg = gluRaw < 35 ? gluRaw * 18.0182 : gluRaw;
        const mmol = mg / 18.0182;
        const disp = Math.round(mg) + " mg/dL (" + mmol.toFixed(1) + " mmol/L)";
        const isFasting = gluMode === "fasting";
        const modeTxt = isFasting ? "មុនអាហារ" : "ក្រោយអាហារ ២ម៉ោង";
        let lbl = "ធម្មតា WHO/ADA", cls = "pill-normal", level = "normal", advice = "កម្រិតជាតិស្ករល្អ";
        if (mg < 54) {
          lbl = "ខ្វះជាតិស្ករធ្ងន់ធ្ងរ (< 54 mg/dL)"; cls = "pill-critical"; level = "critical";
          advice = "ញ៉ាំទឹកផ្អែម/ស្ករគ្រាប់ភ្លាម និងទៅមន្ទីរពេទ្យបន្ទាន់!";
          redFlags.push("ជាតិស្ករទាបគ្រោះថ្នាក់ " + Math.round(mg) + " mg/dL (< 54)");
        } else if (mg < 70) {
          lbl = "ខ្វះជាតិស្ករ (< 70 mg/dL)"; cls = "pill-warn"; level = "low";
          advice = "ញ៉ាំទឹកផ្លែឈើ/ស្ករគ្រាប់បន្តិច និងតាមដានអាការៈវិលមុខ";
        } else if (isFasting) {
          if (mg >= 300) {
            lbl = "លើសខ្ពស់គ្រោះថ្នាក់ (>= 300 mg/dL)"; cls = "pill-critical"; level = "critical";
            advice = "ទៅមន្ទីរពេទ្យភ្លាមៗ!"; hasPrediabetesOrDm = true;
            redFlags.push("ជាតិស្ករខ្ពស់គ្រោះថ្នាក់ " + Math.round(mg) + " mg/dL (>= 300)");
          } else if (mg >= 126) {
            lbl = "លើសខ្ពស់ កម្រិតទឹកនោមផ្អែម (>= 126 mg/dL)"; cls = "pill-high"; level = "high";
            advice = "គួរពិនិត្យ HbA1c និងជួបវេជ្ជបណ្ឌិត"; hasPrediabetesOrDm = true;
          } else if (mg >= 100) {
            lbl = "ត្រៀមទឹកនោមផ្អែម Prediabetes (100–125 mg/dL)"; cls = "pill-warn"; level = "borderline";
            advice = "កាត់បន្ថយស្ករ ញ៉ាំបន្លែ ២:១:១ និងហាត់ប្រាណ ១៥០ នាទី/សប្ដាហ៍"; hasPrediabetesOrDm = true;
          }
        } else {
          if (mg >= 300) {
            lbl = "លើសខ្ពស់គ្រោះថ្នាក់ (>= 300 mg/dL)"; cls = "pill-critical"; level = "critical";
            advice = "ទៅមន្ទីរពេទ្យភ្លាមៗ!"; hasPrediabetesOrDm = true;
            redFlags.push("ជាតិស្ករខ្ពស់គ្រោះថ្នាក់ " + Math.round(mg) + " mg/dL (>= 300)");
          } else if (mg >= 200) {
            lbl = "លើសខ្ពស់ កម្រិតទឹកនោមផ្អែម (>= 200 mg/dL)"; cls = "pill-high"; level = "high";
            advice = "គួរជួបវេជ្ជបណ្ឌិតពិនិត្យជំងឺទឹកនោមផ្អែម"; hasPrediabetesOrDm = true;
          } else if (mg >= 140) {
            lbl = "ត្រៀមទឹកនោមផ្អែម Prediabetes (140–199 mg/dL)"; cls = "pill-warn"; level = "borderline";
            advice = "ពិនិត្យជាតិស្ករពេលព្រឹក និងអនុវត្តផែនការការពារទឹកនោមផ្អែម"; hasPrediabetesOrDm = true;
          }
        }
        items.push({ raw: "ជាតិស្ករ (" + modeTxt + "): " + disp, badge: lbl, cls, level, advice });
      }

      if (!isNaN(hba1c)) {
        let lbl = "ធម្មតា (< 5.7%)", cls = "pill-normal", level = "normal", advice = "ស្ករមធ្យម ៣ ខែល្អ";
        if (hba1c >= 6.5) {
          lbl = "កម្រិតទឹកនោមផ្អែម (>= 6.5%)"; cls = "pill-high"; level = "high";
          advice = "គួរជួបវេជ្ជបណ្ឌិតដើម្បីតាមដាន និងព្យាបាល"; hasPrediabetesOrDm = true;
        } else if (hba1c >= 5.7) {
          lbl = "ត្រៀមទឹកនោមផ្អែម (5.7–6.4%)"; cls = "pill-warn"; level = "borderline";
          advice = "អនុវត្តរបបអាហារ ២:១:១ និងតេស្តម្ដងទៀតក្នុង ៣–៦ ខែ"; hasPrediabetesOrDm = true;
        }
        items.push({ raw: "HbA1c: " + hba1c.toFixed(1) + "%", badge: lbl, cls, level, advice });
      }

      // 5. Lipid Panel (NCEP ATP III)
      if (!isNaN(cholRaw)) {
        const tc = cholRaw < 25 ? cholRaw * 38.67 : cholRaw;
        const fmt = Math.round(tc) + " mg/dL (" + (tc / 38.67).toFixed(1) + " mmol/L)";
        const cls = tc >= 240 ? "pill-high" : (tc >= 200 ? "pill-warn" : "pill-normal");
        const level = tc >= 240 ? "high" : (tc >= 200 ? "borderline" : "normal");
        const lbl = tc >= 240 ? "លើសខ្ពស់ (>= 240)" : (tc >= 200 ? "លើសកម្រិតប្រឈម (200–239)" : "ធម្មតា (< 200)");
        const advice = tc >= 240 ? "តមខ្លាញ់សត្វ អាហារបំពង និងជួបពេទ្យ" : (tc >= 200 ? "បន្ថយខ្លាញ់ឆ្អែត និងហាត់ប្រាណ" : "ខ្លាញ់សរុបល្អ");
        if (tc >= 200) hasLipidHigh = true;
        items.push({ raw: "Total Cholesterol: " + fmt, badge: lbl, cls, level, advice });
      }
      if (!isNaN(ldlRaw)) {
        const ldl = ldlRaw < 15 ? ldlRaw * 38.67 : ldlRaw;
        const fmt = Math.round(ldl) + " mg/dL (" + (ldl / 38.67).toFixed(1) + " mmol/L)";
        let cls = "pill-normal", level = "normal", lbl = "ល្អបំផុត (< 100)", advice = "LDL ល្អបំផុត";
        if (ldl >= 160) { cls = "pill-high"; level = "high"; lbl = "លើសខ្ពស់ (>= 160)"; advice = "តមខ្លាញ់សត្វ គ្រឿងក្នុង និងអាហារបំពង"; hasLipidHigh = true; }
        else if (ldl >= 130) { cls = "pill-warn"; level = "borderline"; lbl = "លើសកម្រិតប្រឈម (130–159)"; advice = "បន្ថយខ្លាញ់ឆ្អែត និងបង្កើនបន្លែ"; hasLipidHigh = true; }
        else if (ldl >= 100) { lbl = "ជិតល្អ (100–129)"; advice = "កម្រិត LDL អាចទទួលយកបាន"; }
        items.push({ raw: "LDL (ខ្លាញ់អាក្រក់): " + fmt, badge: lbl, cls, level, advice });
      }
      if (!isNaN(hdlRaw)) {
        const hdl = hdlRaw < 10 ? hdlRaw * 38.67 : hdlRaw;
        const lo = sex === "female" ? 50 : 40;
        const fmt = Math.round(hdl) + " mg/dL (" + (hdl / 38.67).toFixed(1) + " mmol/L)";
        let cls = "pill-normal", level = "normal", lbl = "ធម្មតា", advice = "រក្សាទម្លាប់ហាត់ប្រាណ";
        if (hdl < lo) { cls = "pill-warn"; level = "low"; lbl = "ខ្វះខ្លាញ់ល្អ (< " + lo + ")"; advice = "ហាត់ប្រាណ Aerobic & ញ៉ាំខ្លាញ់ល្អ (ត្រី ផ្លែបឺរ)"; hasLipidHigh = true; }
        else if (hdl >= 60) { lbl = "ល្អប្រសើរការពារបេះដូង (>= 60)"; advice = "ជួយការពារសរសៃឈាមបេះដូងបានល្អ"; }
        items.push({ raw: "HDL (ខ្លាញ់ល្អ): " + fmt, badge: lbl, cls, level, advice });
      }
      if (!isNaN(tgRaw)) {
        const tg = tgRaw < 15 ? tgRaw * 88.57 : tgRaw;
        const fmt = Math.round(tg) + " mg/dL (" + (tg / 88.57).toFixed(1) + " mmol/L)";
        const cls = tg >= 200 ? "pill-high" : (tg >= 150 ? "pill-warn" : "pill-normal");
        const level = tg >= 200 ? "high" : (tg >= 150 ? "borderline" : "normal");
        const lbl = tg >= 200 ? "លើសខ្ពស់ (>= 200)" : (tg >= 150 ? "លើសកម្រិតប្រឈម (150–199)" : "ធម្មតា (< 150)");
        const advice = tg >= 150 ? "តមគ្រឿងស្រវឹង ស្ករផ្អែម និងបង្អែម" : "Triglycerides ល្អ";
        if (tg >= 150) hasLipidHigh = true;
        items.push({ raw: "Triglycerides: " + fmt, badge: lbl, cls, level, advice });
      }

      // 6. Blood Proteins (Auto g/L > 20 -> g/dL / 10)
      if (!isNaN(tpRaw)) {
        const tp = tpRaw > 20 ? tpRaw / 10.0 : tpRaw;
        const fmt = tp.toFixed(1) + " g/dL (" + Math.round(tp * 10) + " g/L)";
        let cls = "pill-normal", level = "normal", lbl = "ធម្មតា (6.0–8.3 g/dL)", advice = "ប្រូតេអ៊ីនសរុបល្អ";
        if (tp < 6.0) { cls = "pill-warn"; level = "low"; lbl = "ខ្វះជាតិប្រូតេអ៊ីន (< 6.0 g/dL)"; advice = "បង្កើនត្រី ស៊ុត សាច់គ្មានខ្លាញ់ សណ្ដែក និងពិនិត្យថ្លើម/តម្រងនោម"; hasProteinLow = true; }
        else if (tp > 8.3) { cls = "pill-high"; level = "high"; lbl = "លើសជាតិប្រូតេអ៊ីន (> 8.3 g/dL)"; advice = "ផឹកទឹកឱ្យគ្រប់ និងពិគ្រោះគ្រូពេទ្យ"; }
        items.push({ raw: "Total Protein: " + fmt, badge: lbl, cls, level, advice });
      }
      if (!isNaN(albRaw)) {
        const alb = albRaw > 20 ? albRaw / 10.0 : albRaw;
        const fmt = alb.toFixed(1) + " g/dL (" + Math.round(alb * 10) + " g/L)";
        let cls = "pill-normal", level = "normal", lbl = "ធម្មតា (3.5–5.0 g/dL)", advice = "Albumin ល្អ";
        if (alb < 3.5) { cls = "pill-warn"; level = "low"; lbl = "ខ្វះ Albumin (< 3.5 g/dL)"; advice = "បង្កើនប្រូតេអ៊ីនគុណភាពខ្ពស់ និងពិនិត្យថ្លើម/តម្រងនោម"; hasProteinLow = true; }
        else if (alb > 5.0) { cls = "pill-high"; level = "high"; lbl = "លើស (> 5.0 g/dL អាចខ្វះជាតិទឹក)"; advice = "សូមផឹកទឹកឱ្យគ្រប់គ្រាន់"; }
        items.push({ raw: "Albumin: " + fmt, badge: lbl, cls, level, advice });
      }

      // 7. Body Composition (Asian WHO BMI, US Navy Body Fat %, Daily Protein g/day)
      let bmi = NaN, bodyFat = NaN, protMin = NaN, protMax = NaN, usedAdj = false;
      if (!isNaN(height) && !isNaN(weight) && height > 50 && weight > 15) {
        const hM = height / 100.0;
        bmi = weight / (hM * hM);
        let cls = "pill-normal", level = "normal", lbl = "ធម្មតា Asian WHO (18.5–22.9)", advice = "ទម្ងន់សមាមាត្រល្អ";
        if (bmi < 18.5) { cls = "pill-warn"; level = "low"; lbl = "ស្គម / ខ្វះទម្ងន់ (< 18.5)"; advice = "បន្ថែមអាហារសម្បូរប្រូតេអ៊ីន និងកាឡូរីល្អ"; }
        else if (bmi >= 25.0) { cls = "pill-high"; level = "high"; lbl = "ធាត់ Asian WHO (>= 25.0)"; advice = "កាត់បន្ថយកាឡូរីលើស និងហាត់ប្រាណ ១៥០+ នាទី/សប្ដាហ៍"; }
        else if (bmi >= 23.0) { cls = "pill-warn"; level = "borderline"; lbl = "លើសទម្ងន់ Asian WHO (23.0–24.9)"; advice = "គ្រប់គ្រងម្សៅ/ស្ករ និងបង្កើនសកម្មភាពរាងកាយ"; }
        items.push({ raw: "Asian WHO BMI: " + bmi.toFixed(1), badge: lbl, cls, level, advice });
      }

      if (!isNaN(height) && !isNaN(waist) && !isNaN(neck) && height > 50) {
        if (sex === "male" && waist > neck) {
          bodyFat = 495 / (1.0324 - 0.19077 * Math.log10(waist - neck) + 0.15456 * Math.log10(height)) - 450;
          let cls = "pill-normal", level = "normal", lbl = "ធម្មតា (18–24%)";
          if (bodyFat < 6) { cls = "pill-warn"; level = "low"; lbl = "ខ្វះខ្លាញ់ (< 6%)"; }
          else if (bodyFat <= 17) { lbl = "ល្អ / កីឡា (6–17%)"; }
          else if (bodyFat >= 25) { cls = "pill-high"; level = "high"; lbl = "លើសខ្លាញ់ (>= 25%)"; }
          items.push({ raw: "US Navy Body Fat: " + bodyFat.toFixed(1) + "%", badge: lbl, cls, level, advice: bodyFat >= 25 ? "ហាត់បន្ថយខ្លាញ់ និងបង្កើនប្រូតេអ៊ីនសមស្រប" : "សមាមាត្រខ្លាញ់ល្អ" });
        } else if (sex === "female" && !isNaN(hip) && (waist + hip) > neck) {
          bodyFat = 495 / (1.29579 - 0.35004 * Math.log10(waist + hip - neck) + 0.22100 * Math.log10(height)) - 450;
          let cls = "pill-normal", level = "normal", lbl = "ធម្មតា (25–31%)";
          if (bodyFat < 14) { cls = "pill-warn"; level = "low"; lbl = "ខ្វះខ្លាញ់ (< 14%)"; }
          else if (bodyFat <= 24) { lbl = "ល្អ / កីឡា (14–24%)"; }
          else if (bodyFat >= 32) { cls = "pill-high"; level = "high"; lbl = "លើសខ្លាញ់ (>= 32%)"; }
          items.push({ raw: "US Navy Body Fat: " + bodyFat.toFixed(1) + "%", badge: lbl, cls, level, advice: bodyFat >= 32 ? "ហាត់ប្រាណទៀងទាត់ និងកាត់ស្ករ/ខ្លាញ់" : "សមាមាត្រខ្លាញ់ល្អ" });
        }
      }

      if (!isNaN(weight) && weight > 15) {
        let refW = weight;
        if (!isNaN(bmi) && bmi >= 28.0 && !isNaN(height)) {
          const idealW = 22.0 * (height / 100.0) * (height / 100.0);
          refW = idealW + 0.4 * (weight - idealW);
          usedAdj = true;
        }
        let loF = 0.8, hiF = 1.0;
        if (activity === "moderate") { loF = 1.2; hiF = 1.5; }
        else if (activity === "intense") { loF = 1.6; hiF = 2.0; }
        protMin = Math.round(refW * loF);
        protMax = Math.round(refW * hiF);
        items.push({
          raw: "តម្រូវការប្រូតេអ៊ីនប្រចាំថ្ងៃ: " + protMin + "–" + protMax + " g/ថ្ងៃ",
          badge: usedAdj ? "ប្រើទម្ងន់សមស្រប (BMI >= 28)" : "គណនាតាមទម្ងន់ & សកម្មភាព",
          cls: "pill-normal",
          level: "normal",
          advice: "បែងចែកញ៉ាំ ៣ ពេល/ថ្ងៃ (ឧ. ស៊ុត ត្រី សាច់គ្មានខ្លាញ់ តៅហ៊ូ សណ្ដែក)"
        });
      }

      // 8. Modified FINDRISC Diabetes Risk Score (only if at least Age or Weight/Waist or Risk Question touched)
      let findrisc = null;
      const fam = strVal("inFamDm", "none"), ex30 = strVal("inEx30", "yes"), veg = strVal("inVeg", "yes");
      const hBp = strVal("inHistBp", "no"), hGlu = strVal("inHistGlu", "no");
      const hasFindriscInput = !isNaN(age) || !isNaN(bmi) || !isNaN(waist) || fam !== "none" || ex30 === "no" || veg === "no" || hBp === "yes" || hGlu === "yes";
      if (hasFindriscInput) {
        let sc = 0;
        if (!isNaN(age)) { if (age >= 65) sc += 4; else if (age >= 55) sc += 3; else if (age >= 45) sc += 2; }
        if (!isNaN(bmi)) { if (bmi >= 25) sc += 3; else if (bmi >= 23) sc += 1; }
        if (!isNaN(waist)) {
          if (sex === "male") { if (waist >= 100) sc += 4; else if (waist >= 90) sc += 3; }
          else { if (waist >= 88) sc += 4; else if (waist >= 80) sc += 3; }
        }
        if (ex30 === "no") sc += 2;
        if (veg === "no") sc += 1;
        if (hBp === "yes" || (!isNaN(sys) && sys >= 140) || (!isNaN(dia) && dia >= 90)) sc += 2;
        if (hGlu === "yes" || hasPrediabetesOrDm) sc += 5;
        if (fam === "second") sc += 3; else if (fam === "first") sc += 5;

        let fLbl = "ទាប (< 7 ពិន្ទុ)", fCls = "pill-normal";
        if (sc > 20) { fLbl = "ខ្ពស់ខ្លាំង (> 20 ពិន្ទុ)"; fCls = "pill-high"; hasPrediabetesOrDm = true; }
        else if (sc >= 15) { fLbl = "ខ្ពស់ (15–20 ពិន្ទុ)"; fCls = "pill-high"; hasPrediabetesOrDm = true; }
        else if (sc >= 12) { fLbl = "មធ្យម (12–14 ពិន្ទុ)"; fCls = "pill-warn"; hasPrediabetesOrDm = true; }
        else if (sc >= 7) { fLbl = "លើសបន្តិច (7–11 ពិន្ទុ)"; fCls = "pill-warn"; }
        findrisc = { score: sc, label: fLbl, cls: fCls };
      }

      const btInfo = BLOOD_TYPE_MAP[bloodType] || null;
      return {
        sex, bloodType, btInfo, items, redFlags, bodyFat, bmi,
        protMin, protMax, findrisc, hasPrediabetesOrDm, hasLipidHigh, hasProteinLow
      };
    }

    function runWhoLocalCheck() {
      const state = evaluateClinicalState();
      const box = document.getElementById("whoResult");
      box.style.display = "block";

      if (!state.items.length && !state.btInfo && !state.findrisc) {
        box.innerHTML = "<div>សូមបញ្ចូលតួលេខសុខភាពយ៉ាងតិច ១ មុខ (Tab 1, 2 ឬ 3) រួចចុចវាយតម្លៃ។</div>";
        return state;
      }

      let htmlOut = "";
      if (state.redFlags.length) {
        htmlOut += "<div class='emergency-banner'>" + escHtml(EMERGENCY_BANNER) + "<br>" +
          state.redFlags.map(r => "• " + escHtml(r)).join("<br>") + "</div>";
      }

      if (state.btInfo) {
        htmlOut += "<div class='plan-card' style='margin-top:0;margin-bottom:8px;border-color:rgba(239,68,68,0.35);background:rgba(239,68,68,0.08);'>" +
          "<b>🩸 ប្រភេទឈាម " + escHtml(state.bloodType) + "</b><br>" +
          "• អាចបរិច្ចាគឱ្យ៖ " + escHtml(state.btInfo.donate) + "<br>" +
          "• អាចទទួលពី៖ " + escHtml(state.btInfo.receive) + "<br>" +
          "• កំណត់ចំណាំ៖ " + escHtml(state.btInfo.note) + "<br>" +
          "<i>(ប្រភេទឈាមត្រូវដឹងតាមតេស្តមន្ទីរពិសោធន៍ពិតប៉ុណ្ណោះ)</i></div>";
      }

      if (state.items.length) {
        htmlOut += state.items.map(it =>
          "<div><b>" + escHtml(it.raw) + "</b><br>" +
          "<span class='pill " + it.cls + "'>" + escHtml(it.badge) + "</span>" +
          (it.advice ? "<div class='who-advice'>💡 " + escHtml(it.advice) + "</div>" : "") +
          "</div>"
        ).join("<hr style='border-color:rgba(148,163,184,0.14);margin:7px 0;'>");
      }

      if (state.findrisc) {
        htmlOut += "<hr style='border-color:rgba(148,163,184,0.14);margin:7px 0;'>" +
          "<div><b>🛡️ ហានិភ័យទឹកនោមផ្អែម (Modified FINDRISC): " + state.findrisc.score + " ពិន្ទុ</b><br>" +
          "<span class='pill " + state.findrisc.cls + "'>" + escHtml(state.findrisc.label) + "</span></div>";
      }

      // Built-in 0ms Diabetes Prevention & Nutrition Plan
      const tips = [
        "🥗 <b>ចានអាហារខ្មែរ ២:១:១៖</b> បន្លែ ៥០% (១/២ ចាន) + ប្រូតេអ៊ីនល្អ ២៥% (ត្រី ស៊ុត សាច់គ្មានខ្លាញ់ តៅហ៊ូ) + បាយ/ម្សៅ ២៥%",
        "🥤 <b>កាត់បន្ថយជាតិស្ករ៖</b> តមតែទឹកដោះគោ ភេសជ្ជៈផ្អែម កាហ្វេទឹកដោះគោខាប់ និងបង្អែមផ្អែមខ្លាំង",
        "🚶 <b>ចលនា ១៥០ នាទី/សប្ដាហ៍៖</b> ដើរលឿន រត់តិចៗ ឬជិះកង់ ៣០ នាទី/ថ្ងៃ (៥ ថ្ងៃ/សប្ដាហ៍)"
      ];
      if (state.hasLipidHigh) tips.push("🧈 <b>គ្រប់គ្រងខ្លាញ់៖</b> កាត់បន្ថយអាហារបំពង ខ្លាញ់សត្វ គ្រឿងក្នុង និងបង្កើនត្រីសមុទ្រ/កាកសរសៃ");
      if (state.hasProteinLow) tips.push("🥩 <b>បំពេញប្រូតេអ៊ីន៖</b> ញ៉ាំប្រូតេអ៊ីនឱ្យគ្រប់តាមគោលដៅ g/ថ្ងៃ និងពិនិត្យសុខភាពថ្លើម/តម្រងនោម");
      tips.push(state.hasPrediabetesOrDm
        ? "📅 <b>កាលវិភាគតាមដាន៖</b> គួរពិនិត្យជាតិស្ករ &amp; HbA1c ម្ដងទៀតក្នុង ៣–៦ ខែ (ឬឆាប់តាមការណាត់គ្រូពេទ្យ)"
        : "📅 <b>កាលវិភាគតាមដាន៖</b> គួរពិនិត្យសុខភាពទូទៅប្រចាំឆ្នាំ ១ ដង/ឆ្នាំ");

      htmlOut += "<div class='plan-card'><b>🛡️ ផែនការការពារទឹកនោមផ្អែម &amp; អាហារូបត្ថម្ភ (0ms)</b><br>" +
        tips.join("<br>") + "</div>";

      htmlOut += "<div class='who-advice' style='margin-top:8px;color:#94a3b8;'>" + escHtml(DISCLAIMER_TEXT) + "</div>";
      box.innerHTML = htmlOut;
      return state;
    }

    async function askAiHealthDoctor() {
      const state = runWhoLocalCheck();
      const box = document.getElementById("whoResult");
      const btn = document.getElementById("btnAiConsult");
      if (!state.items.length && !state.btInfo && !state.findrisc) return;

      const payload = {
        sex: state.sex,
        blood_type: state.bloodType,
        systolic: document.getElementById("inSys").value || null,
        diastolic: document.getElementById("inDia").value || null,
        heart_rate: document.getElementById("inBpm").value || null,
        hb: document.getElementById("inHb").value || null,
        wbc: document.getElementById("inWbc").value || null,
        platelets: document.getElementById("inPlatelets").value || null,
        glucose: document.getElementById("inGlu").value || null,
        glucose_mode: document.getElementById("inGluMode").value || "fasting",
        hba1c: document.getElementById("inHba1c").value || null,
        total_chol: document.getElementById("inChol").value || null,
        ldl: document.getElementById("inLdl").value || null,
        hdl: document.getElementById("inHdl").value || null,
        triglycerides: document.getElementById("inTg").value || null,
        total_protein: document.getElementById("inTotalProtein").value || null,
        albumin: document.getElementById("inAlbumin").value || null,
        height_cm: document.getElementById("inHeight").value || null,
        weight_kg: document.getElementById("inWeight").value || null,
        waist_cm: document.getElementById("inWaist").value || null,
        neck_cm: document.getElementById("inNeck").value || null,
        hip_cm: document.getElementById("inHip").value || null,
        activity: document.getElementById("inActivity").value || "normal",
        findrisc: state.findrisc,
        precomputed_items: state.items
      };

      const aiContainer = document.createElement("div");
      aiContainer.className = "ai-box";
      aiContainer.textContent = "🩺 កំពុងសរសេររបាយការណ៍លម្អិត ៤ ផ្នែក និងផែនការការពារទឹកនោមផ្អែម...";
      box.appendChild(aiContainer);

      btn.disabled = true;
      btn.textContent = "⏳ កំពុងបកស្រាយ...";
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 14500);

      try {
        const resp = await fetch("/api/health-analyze", {
          method: "POST",
          headers: { "Content-Type": "application/json; charset=utf-8" },
          body: JSON.stringify(payload),
          signal: ctrl.signal
        });
        const buf = await resp.arrayBuffer();
        const data = JSON.parse(new TextDecoder("utf-8").decode(buf) || "{}");
        if (data.ai_advice) {
          aiContainer.innerHTML =
            "<b>🤖 ការបកស្រាយលម្អិត &amp; ផែនការការពារ (" + escHtml(data.model_used || "Gemini") + "):</b>\n" +
            escHtml(data.ai_advice);
        } else {
          aiContainer.innerHTML =
            "<b>📋 សេចក្ដីសង្ខេបបន្ថែម (Deterministic WHO/ADA):</b>\n" +
            escHtml(data.local_advice || "លទ្ធផលចាត់ថ្នាក់ត្រូវបានគណនាខាងលើរួចរាល់។");
        }
      } catch (err) {
        aiContainer.innerHTML =
          "<b>📋 សេចក្ដីសង្ខេបបន្ថែម (Offline Fallback):</b>\n" +
          state.items.map(i => "• " + i.raw + "៖ " + i.advice).join("\n");
      } finally {
        clearTimeout(timer);
        btn.disabled = false;
        btn.textContent = "🤖 បកស្រាយ & ផែនការ (AI)";
      }
    }
  </script>
</body>
</html>
"""
