"""
Live Health Checker & WHO Biometrics Analysis Service
File: health_service.py
Provides:
1. Interactive Telegram Mini App `/health-check` with:
   - Fingertip Camera PPG (Photoplethysmography) Heart Rate Scanner (30fps canvas, torch toggle, R-peak BPM)
   - Instant WHO Blood Pressure, Blood Glucose, and Blood Lipid Panel Assessment
   - Real-time Gemini 2.5 Pro medical lifestyle streaming consultation via `/api/chat-stream`
2. Chat & Photo WHO Analysis Helpers for `/health` command (numbers, lab slips, BP monitor photos)
"""

import re
from typing import Dict, Any, List, Optional


def evaluate_heart_rate_who(bpm: float) -> Dict[str, str]:
    val = int(round(bpm))
    if val < 45:
        return {"level": "low", "label": "ទាបខុសធម្មតា (Severe Bradycardia)", "advice": "គួរពិគ្រោះគ្រូពេទ្យភ្លាមៗ បើមានវិលមុខ ឬអស់កម្លាំង"}
    if val < 60:
        return {"level": "borderline", "label": "ជីពចរដើរយឺត (Bradycardia < 60 BPM)", "advice": "ធម្មតាសម្រាប់អ្នកហាត់កីឡាខ្លាំង ប៉ុន្តែបើវិលមុខគួរជួបពេទ្យ"}
    if val <= 100:
        return {"level": "normal", "label": "ធម្មតាតាមស្តង់ដារ WHO (60–100 BPM)", "advice": "ចង្វាក់បេះដូងពេលសម្រាកស្ថិតក្នុងកម្រិតល្អ"}
    if val <= 120:
        return {"level": "elevated", "label": "ជីពចរដើរញាប់បន្តិច (> 100 BPM)", "advice": "សម្រាក ៥ នាទី ផឹកទឹក រួចវាស់ម្ដងទៀត"}
    return {"level": "high", "label": "ជីពចរដើរញាប់ខ្លាំង (Tachycardia > 120 BPM)", "advice": "គួរសម្រាកភ្លាម ហើយពិគ្រោះគ្រូពេទ្យបើនៅតែញាប់"}


def evaluate_blood_pressure_who(systolic: float, diastolic: float) -> Dict[str, str]:
    s = float(systolic)
    d = float(diastolic)
    if s >= 180 or d >= 120:
        return {"level": "critical", "label": "សម្ពាធឈាមខ្ពស់គ្រោះថ្នាក់បន្ទាន់ (Hypertensive Crisis >= 180/120 mmHg)", "advice": "ប្រញាប់ទៅមន្ទីរពេទ្យជាបន្ទាន់!"}
    if s >= 140 or d >= 90:
        return {"level": "high", "label": "ជំងឺលើសសម្ពាធឈាម WHO (Hypertension >= 140/90 mmHg)", "advice": "កាត់បន្ថយប្រៃ គ្រប់គ្រងស្ត្រេស និងជួបគ្រូពេទ្យពិនិត្យតាមដាន"}
    if (130 <= s <= 139) or (80 <= d <= 89):
        return {"level": "borderline", "label": "លើសឈាមកម្រិតដំបូង / High Normal (130-139 / 80-89 mmHg)", "advice": "បន្ថយអាហារប្រៃ ហាត់ប្រាណទៀងទាត់ ៣០ នាទី/ថ្ងៃ"}
    if 120 <= s <= 129 and d < 80:
        return {"level": "elevated", "label": "សម្ពាធឈាមខ្ពស់បន្តិច (Elevated 120-129 / <80 mmHg)", "advice": "រក្សាទម្ងន់សមស្រប និងគេងឱ្យគ្រប់គ្រាន់"}
    if s < 90 or d < 60:
        return {"level": "low", "label": "សម្ពាធឈាមទាប (Hypotension < 90/60 mmHg)", "advice": "ផឹកទឹកឱ្យគ្រប់ សម្រាក និងពិនិត្យពេទ្យបើមានអាការៈវិលមុខ"}
    return {"level": "normal", "label": "សម្ពាធឈាមធម្មតាតាម WHO (< 120/80 mmHg)", "advice": "រក្សាទម្លាប់រស់នៅល្អបន្តទៀត!"}


def evaluate_glucose_who(value: float, fasting: bool = True, unit: str = "mg/dL") -> Dict[str, str]:
    v = float(value)
    if unit.lower().startswith("mmol") or v < 35:
        mg = v * 18.0182
    else:
        mg = v
    mmol = mg / 18.0182

    if mg < 70:
        return {"level": "low", "label": f"ជាតិស្ករក្នុងឈាមទាប ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)", "advice": "អាចញ៉ាំទឹកផ្លែឈើ ឬស្ករគ្រាប់បន្តិច និងតាមដានអាការៈញ័រ/វិលមុខ"}

    if fasting:
        if mg < 100:
            return {"level": "normal", "label": f"ជាតិស្ករពេលតមអាហារធម្មតា WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)", "advice": "កម្រិតល្អ (< 100 mg/dL)"}
        if mg < 126:
            return {"level": "borderline", "label": f"ត្រៀមទឹកនោមផ្អែម WHO / IFG ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)", "advice": "បន្ថយបាយស/ភេសជ្ជៈផ្អែម និងហាត់ប្រាណទៀងទាត់"}
        return {"level": "high", "label": f"សញ្ញាជំងឺទឹកនោមផ្អែម WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L >= 126)", "advice": "គួរទៅមន្ទីរពេទ្យពិនិត្យ HbA1c និងពិគ្រោះគ្រូពេទ្យ"}
    else:
        if mg < 140:
            return {"level": "normal", "label": f"ជាតិស្ករក្រោយអាហារធម្មតា WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)", "advice": "កម្រិតល្អ (< 140 mg/dL)"}
        if mg < 200:
            return {"level": "borderline", "label": f"ជាតិស្កររាងខ្ពស់ WHO / IGT ({mg:.0f} mg/dL / {mmol:.1f} mmol/L)", "advice": "គួរពិនិត្យជាតិស្ករពេលព្រឹកតមអាហារបន្ថែម"}
        return {"level": "high", "label": f"ជាតិស្ករខ្ពស់ខ្លាំង WHO ({mg:.0f} mg/dL / {mmol:.1f} mmol/L >= 200)", "advice": "គួរជួបគ្រូពេទ្យពិនិត្យជំងឺទឹកនោមផ្អែមជាបន្ទាន់"}


def evaluate_lipids_who(
    total_chol: Optional[float] = None,
    ldl: Optional[float] = None,
    hdl: Optional[float] = None,
    triglycerides: Optional[float] = None
) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    if total_chol is not None:
        tc = float(total_chol)
        if tc >= 240:
            results.append({"metric": "Total Cholesterol", "level": "high", "label": f"ខ្លាញ់សរុបខ្ពស់ ({tc:.0f} mg/dL >= 240)"})
        elif tc >= 200:
            results.append({"metric": "Total Cholesterol", "level": "borderline", "label": f"ខ្លាញ់សរុបខ្ពស់បង្គួរ ({tc:.0f} mg/dL)"})
        else:
            results.append({"metric": "Total Cholesterol", "level": "normal", "label": f"ខ្លាញ់សរុបធម្មតា ({tc:.0f} mg/dL < 200)"})

    if ldl is not None:
        val = float(ldl)
        if val >= 160:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "high", "label": f"LDL ខ្ពស់ ({val:.0f} mg/dL >= 160)"})
        elif val >= 130:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "borderline", "label": f"LDL ខ្ពស់បន្តិច ({val:.0f} mg/dL)"})
        else:
            results.append({"metric": "LDL (ខ្លាញ់អាក្រក់)", "level": "normal", "label": f"LDL ធម្មតា ({val:.0f} mg/dL < 130)"})

    if hdl is not None:
        val = float(hdl)
        if val < 40:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "borderline", "label": f"HDL ទាប ({val:.0f} mg/dL < 40)"})
        else:
            results.append({"metric": "HDL (ខ្លាញ់ល្អ)", "level": "normal", "label": f"HDL ល្អ ({val:.0f} mg/dL >= 40)"})

    if triglycerides is not None:
        val = float(triglycerides)
        if val >= 200:
            results.append({"metric": "Triglycerides", "level": "high", "label": f"ទ្រីគ្លីសេរីតខ្ពស់ ({val:.0f} mg/dL >= 200)"})
        elif val >= 150:
            results.append({"metric": "Triglycerides", "level": "borderline", "label": f"ទ្រីគ្លីសេរីតខ្ពស់បង្គួរ ({val:.0f} mg/dL)"})
        else:
            results.append({"metric": "Triglycerides", "level": "normal", "label": f"ទ្រីគ្លីសេរីតធម្មតា ({val:.0f} mg/dL < 150)"})

    return results


def parse_health_metrics(text: str) -> Dict[str, Any]:
    """Parses BP (e.g. 120/80), heart rate (bpm), glucose, and cholesterol from free-form text."""
    raw = (text or "").strip()
    metrics: Dict[str, Any] = {}

    m_bp = re.search(r'\b(2[0-4]\d|1\d\d|[6-9]\d)\s*/\s*(1[0-4]\d|[4-9]\d)\b', raw)
    if m_bp:
        metrics["systolic"] = int(m_bp.group(1))
        metrics["diastolic"] = int(m_bp.group(2))

    m_bpm = re.search(r'(?:ជីពចរ|ចង្វាក់បេះដូង|heart\s*rate|pulse|hr|bpm)\s*[:=]?\s*(\d{2,3})', raw, re.IGNORECASE)
    if not m_bpm:
        m_bpm = re.search(r'\b(\d{2,3})\s*bpm\b', raw, re.IGNORECASE)
    if m_bpm:
        metrics["heart_rate"] = int(m_bpm.group(1))

    m_glu = re.search(r'(?:ជាតិស្ករ|ស្ករ|glucose|sugar|fbs|rbs)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(mmol/l|mg/dl)?', raw, re.IGNORECASE)
    if m_glu:
        metrics["glucose"] = float(m_glu.group(1))
        if m_glu.group(2):
            metrics["glucose_unit"] = m_glu.group(2)

    m_tc = re.search(r'(?:ខ្លាញ់សរុប|កូឡេស្តេរ៉ុល|cholesterol|chol|tc)\s*[:=]?\s*(\d+(?:\.\d+)?)', raw, re.IGNORECASE)
    if m_tc:
        metrics["total_chol"] = float(m_tc.group(1))

    m_ldl = re.search(r'\bldl\s*[:=]?\s*(\d+(?:\.\d+)?)', raw, re.IGNORECASE)
    if m_ldl:
        metrics["ldl"] = float(m_ldl.group(1))

    m_hdl = re.search(r'\bhdl\s*[:=]?\s*(\d+(?:\.\d+)?)', raw, re.IGNORECASE)
    if m_hdl:
        metrics["hdl"] = float(m_hdl.group(1))

    m_tg = re.search(r'(?:triglycerides|ទ្រីគ្លីសេរីត|\btg)\s*[:=]?\s*(\d+(?:\.\d+)?)', raw, re.IGNORECASE)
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
        glu = evaluate_glucose_who(metrics["glucose"], fasting=True, unit=metrics.get("glucose_unit", "mg/dL"))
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
    with WHO clinical grading rules so Gemini 2.5 Pro delivers clear, caring Khmer medical guidance.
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
        "៤. បញ្ចប់ដោយកំណត់ចំណាំវេជ្ជសាស្ត្រថា៖ «នេះជាការវិភាគបឋមតាមស្តង់ដារ WHO សម្រាប់ជាឯកសារយោងប៉ុណ្ណោះ មិនមែនជាការធ្វើរោគវិនិច្ឆ័យជំនួសគ្រូពេទ្យជំនាញឡើយ»។\n"
        "៥. ហាមដាច់ខាតកុំប្រើអក្សរថៃ ឬសញ្ញាគណិតវិទ្យា LaTeX។"
    )
    return "\n\n".join(parts)


def get_health_check_html() -> str:
    """
    Returns self-contained Telegram Mini App `/health-check` HTML featuring:
    1) Fingertip Camera PPG Heart-Rate Scanner (torch control + Red channel waveform canvas + BPM)
    2) Interactive WHO Assessment Calculator (BP, Fasting/Random Glucose, Lipid Panel)
    3) Real-time Gemini AI Streaming Health Consultation via `POST /api/chat-stream`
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
      --card: rgba(15, 29, 43, 0.9);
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
    .bpm-unit { font-size: 12px; color: var(--muted); }
    .cam-preview {
      width: 64px; height: 64px; border-radius: 50%; object-fit: cover;
      border: 2px solid #ef4444; background: #1e293b;
    }
    canvas#ppgWave { width: 100%; height: 92px; border-radius: 10px; background: #040911; }
    .btn-row { display: flex; gap: 8px; width: 100%; }
    button {
      flex: 1; padding: 11px 14px; border: none; border-radius: 12px;
      font-family: inherit; font-size: 13.5px; font-weight: 600; cursor: pointer;
      transition: transform 0.12s ease, opacity 0.15s ease;
    }
    button:active { transform: scale(0.98); }
    .btn-red { background: linear-gradient(135deg, #ef4444, #dc2626); color: #fff; }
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
      background: rgba(2, 8, 16, 0.85); border: 1px solid rgba(56, 189, 248, 0.25);
      font-size: 13px; line-height: 1.65; white-space: pre-wrap;
    }
    .pill {
      display: inline-block; font-size: 11.5px; padding: 3px 8px; border-radius: 8px; margin: 2px 4px 2px 0;
    }
    .pill-normal { background: rgba(16,185,129,0.2); color: #34d399; }
    .pill-warn { background: rgba(245,158,11,0.2); color: #fbbf24; }
    .pill-high { background: rgba(239,68,68,0.2); color: #f87171; }
    .disclaimer {
      font-size: 11.5px; color: #94a3b8; text-align: center; line-height: 1.5; margin-top: 4px;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div class="title">🩺 Live Health Check</div>
      <span class="badge">WHO Standard + PPG</span>
    </div>

    <!-- 1. Fingertip Camera PPG Heart Rate Scanner -->
    <div class="card">
      <h2>❤️ វាស់ចង្វាក់បេះដូងតាមកាមេរ៉ា (PPG Fingertip)</h2>
      <p class="hint">
        ដាក់ចុងម្រាមដៃចង្អុលគ្របឱ្យជិត <b>កាមេរ៉ាក្រោយ</b> និង <b>ភ្លើង Flash</b> រួចរក្សាដៃឱ្យនឹងប្រមាណ ១៥ វិនាទី។
      </p>
      <div class="ppg-box">
        <div class="ppg-top">
          <div>
            <div class="bpm-readout" id="bpmText">--</div>
            <div class="bpm-unit" id="ppgStatus">រង់ចាំចាប់ផ្ដើមស្កេន...</div>
          </div>
          <video id="ppgVideo" class="cam-preview" playsinline muted autoplay></video>
        </div>
        <canvas id="ppgWave" width="500" height="92"></canvas>
        <canvas id="ppgProbe" width="48" height="48" style="display:none;"></canvas>
        <div class="btn-row">
          <button class="btn-red" id="btnStartPPG" onclick="togglePPG()">▶️ ចាប់ផ្ដើមវាស់</button>
          <button class="btn-slate" id="btnTorch" onclick="toggleTorch()" disabled>🔦 Flash</button>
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
            <option value="fasting">តមអាហារ (Fasting)</option>
            <option value="random">ក្រោយញ៉ាំ / ធម្មតា</option>
          </select>
        </div>
        <div class="field">
          <label>ខ្លាញ់សរុប Total Chol (mg/dL)</label>
          <input type="number" id="inChol" placeholder="ឧ. 185" />
        </div>
        <div class="field">
          <label>LDL ខ្លាញ់អាក្រក់ (mg/dL)</label>
          <input type="number" id="inLdl" placeholder="ឧ. 110" />
        </div>
        <div class="field">
          <label>Triglycerides (mg/dL)</label>
          <input type="number" id="inTg" placeholder="ឧ. 135" />
        </div>
      </div>

      <div class="btn-row" style="margin-top: 12px;">
        <button class="btn-green" onclick="runWhoLocalCheck()">🩺 វាយតម្លៃ WHO ភ្លាម</button>
        <button class="btn-blue" id="btnAiConsult" onclick="askAiHealthDoctor()">🤖 វិភាគលម្អិត (AI)</button>
      </div>

      <div id="whoResult" class="result-box" style="display:none;"></div>
    </div>

    <div class="disclaimer">
      ⚠️ កម្មវិធីនេះសម្រាប់តាមដាន និងពិគ្រោះបឋមតាមស្តង់ដារ WHO ប៉ុណ្ណោះ មិនអាចជំនួសការពិនិត្យ និងរោគវិនិច្ឆ័យដោយគ្រូពេទ្យជំនាញបានឡើយ។
    </div>
  </div>

  <script>
    try {
      if (window.Telegram && window.Telegram.WebApp) {
        window.Telegram.WebApp.ready();
        window.Telegram.WebApp.expand();
      }
    } catch (e) {}

    let ppgStream = null;
    let ppgTrack = null;
    let torchOn = false;
    let ppgRunning = false;
    let ppgRaf = null;
    let samples = [];
    let startTs = 0;

    async function togglePPG() {
      if (ppgRunning) {
        stopPPG("បានបញ្ឈប់ការវាស់។");
        return;
      }
      const statusEl = document.getElementById("ppgStatus");
      const btn = document.getElementById("btnStartPPG");
      const video = document.getElementById("ppgVideo");

      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        statusEl.textContent = "❌ ឧបករណ៍នេះមិនគាំទ្រការបើកកាមេរ៉ាទេ។";
        return;
      }
      try {
        statusEl.textContent = "⏳ កំពុងបើកកាមេរ៉ា និង Flash...";
        ppgStream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" }, width: { ideal: 320 }, height: { ideal: 240 } },
          audio: false
        });
        video.srcObject = ppgStream;
        ppgTrack = ppgStream.getVideoTracks()[0];
        const caps = ppgTrack.getCapabilities ? ppgTrack.getCapabilities() : {};
        const torchBtn = document.getElementById("btnTorch");
        if (caps.torch) {
          torchBtn.disabled = false;
          try {
            await ppgTrack.applyConstraints({ advanced: [{ torch: true }] });
            torchOn = true;
            torchBtn.textContent = "🔦 បិទ Flash";
          } catch (te) {}
        }
        samples = [];
        ppgRunning = true;
        startTs = performance.now();
        btn.textContent = "⏹️ បញ្ឈប់";
        statusEl.textContent = "🩸 ដាក់ចុងម្រាមដៃឱ្យជិតកាមេរ៉ា (0/15s)...";
        ppgRaf = requestAnimationFrame(scanFrame);
      } catch (err) {
        statusEl.textContent = "❌ មិនអាចបើកកាមេរ៉ាបានទេ៖ " + (err.message || err);
      }
    }

    async function toggleTorch() {
      if (!ppgTrack) return;
      try {
        torchOn = !torchOn;
        await ppgTrack.applyConstraints({ advanced: [{ torch: torchOn }] });
        document.getElementById("btnTorch").textContent = torchOn ? "🔦 បិទ Flash" : "🔦 បើក Flash";
      } catch (e) {}
    }

    function stopPPG(msg) {
      ppgRunning = false;
      if (ppgRaf) cancelAnimationFrame(ppgRaf);
      if (ppgStream) {
        ppgStream.getTracks().forEach(t => t.stop());
        ppgStream = null;
        ppgTrack = null;
      }
      torchOn = false;
      document.getElementById("btnStartPPG").textContent = "▶️ ចាប់ផ្ដើមវាស់";
      document.getElementById("btnTorch").disabled = true;
      document.getElementById("btnTorch").textContent = "🔦 Flash";
      if (msg) document.getElementById("ppgStatus").textContent = msg;
    }

    function scanFrame(now) {
      if (!ppgRunning) return;
      const video = document.getElementById("ppgVideo");
      const probe = document.getElementById("ppgProbe");
      const waveCanvas = document.getElementById("ppgWave");
      const pctx = probe.getContext("2d", { willReadFrequently: true });
      const wctx = waveCanvas.getContext("2d");

      if (video.readyState >= 2) {
        pctx.drawImage(video, 0, 0, probe.width, probe.height);
        const img = pctx.getImageData(12, 12, 24, 24).data;
        let rSum = 0, gSum = 0, count = img.length / 4;
        for (let i = 0; i < img.length; i += 4) {
          rSum += img[i];
          gSum += img[i + 1];
        }
        const rMean = rSum / count;
        const gMean = gSum / count;

        // Check finger covers lens properly (red dominates over green)
        const fingerPresent = rMean > 105 && rMean > gMean * 1.25;
        if (fingerPresent) {
          samples.push({ t: now, v: rMean });
          if (samples.length > 360) samples.shift();
        }

        const elapsedSec = Math.min(15, Math.floor((now - startTs) / 1000));
        const statusEl = document.getElementById("ppgStatus");
        if (!fingerPresent) {
          statusEl.textContent = "☝️ សូមដាក់ចុងម្រាមដៃគ្របកាមេរ៉ា និងភ្លើងឱ្យជិត (" + elapsedSec + "/15s)";
        } else {
          const est = computeBpmFromSamples(samples);
          if (est) {
            document.getElementById("bpmText").textContent = est;
            document.getElementById("inBpm").value = est;
          }
          statusEl.textContent = "💓 កំពុងចាប់រលកជីពចរ (" + elapsedSec + "/15s)...";
        }

        drawWaveform(wctx, waveCanvas.width, waveCanvas.height, samples);

        if (now - startTs >= 15000) {
          const finalBpm = computeBpmFromSamples(samples);
          if (finalBpm) {
            document.getElementById("bpmText").textContent = finalBpm;
            document.getElementById("inBpm").value = finalBpm;
            stopPPG("✅ វាស់រួចរាល់៖ " + finalBpm + " BPM");
            runWhoLocalCheck();
          } else {
            stopPPG("⚠️ ចាប់សញ្ញាមិនច្បាស់ សូមសាកល្បងម្ដងទៀតដោយរក្សាដៃឱ្យនឹង");
          }
          return;
        }
      }
      ppgRaf = requestAnimationFrame(scanFrame);
    }

    function computeBpmFromSamples(arr) {
      if (arr.length < 75) return null;
      const win = arr.slice(-240);
      const vals = win.map(s => s.v);
      // Simple moving baseline removal (~15 samples window)
      const hp = vals.map((v, idx) => {
        const a = Math.max(0, idx - 7), b = Math.min(vals.length, idx + 8);
        let sum = 0;
        for (let i = a; i < b; i++) sum += vals[i];
        return v - sum / (b - a);
      });
      const maxAmp = Math.max(...hp.map(Math.abs));
      if (maxAmp < 0.08) return null;
      const threshold = maxAmp * 0.35;
      const peaks = [];
      for (let i = 2; i < hp.length - 2; i++) {
        if (hp[i] > threshold && hp[i] > hp[i - 1] && hp[i] >= hp[i + 1]) {
          if (!peaks.length || (win[i].t - win[peaks[peaks.length - 1]].t) > 350) {
            peaks.push(i);
          }
        }
      }
      if (peaks.length < 3) return null;
      const intervals = [];
      for (let i = 1; i < peaks.length; i++) {
        const dt = win[peaks[i]].t - win[peaks[i - 1]].t;
        if (dt >= 350 && dt <= 1400) intervals.push(dt);
      }
      if (!intervals.length) return null;
      intervals.sort((a, b) => a - b);
      const medianDt = intervals[Math.floor(intervals.length / 2)];
      const bpm = Math.round(60000 / medianDt);
      return (bpm >= 45 && bpm <= 185) ? bpm : null;
    }

    function drawWaveform(ctx, w, h, arr) {
      ctx.clearRect(0, 0, w, h);
      if (arr.length < 4) return;
      const slice = arr.slice(-140);
      const minV = Math.min(...slice.map(x => x.v));
      const maxV = Math.max(...slice.map(x => x.v));
      const span = Math.max(0.5, maxV - minV);
      ctx.strokeStyle = "#f87171";
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      slice.forEach((pt, idx) => {
        const x = (idx / (slice.length - 1)) * w;
        const y = h - 10 - ((pt.v - minV) / span) * (h - 20);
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
        let lbl = "ធម្មតា WHO (< 120/80 mmHg)", cls = "pill-normal";
        if (sys >= 180 || dia >= 120) { lbl = "ខ្ពស់គ្រោះថ្នាក់បន្ទាន់ (>= 180/120)!"; cls = "pill-high"; }
        else if (sys >= 140 || dia >= 90) { lbl = "លើសសម្ពាធឈាម WHO (>= 140/90)"; cls = "pill-high"; }
        else if ((sys >= 130 && sys <= 139) || (dia >= 80 && dia <= 89)) { lbl = "ខ្ពស់ដំបូង (130-139/80-89)"; cls = "pill-warn"; }
        else if (sys >= 120 && dia < 80) { lbl = "លើសបន្តិច (120-129)"; cls = "pill-warn"; }
        else if (sys < 90 || dia < 60) { lbl = "សម្ពាធឈាមទាប (< 90/60)"; cls = "pill-warn"; }
        out.push({ raw: "សម្ពាធឈាម: " + sys + "/" + dia + " mmHg", badge: lbl, cls });
      }
      if (!isNaN(bpm)) {
        let lbl = "ជីពចរធម្មតា (60-100 BPM)", cls = "pill-normal";
        if (bpm < 60) { lbl = "ដើរយឺត (< 60 BPM)"; cls = "pill-warn"; }
        else if (bpm > 100) { lbl = "ដើរញាប់ (> 100 BPM)"; cls = "pill-high"; }
        out.push({ raw: "ចង្វាក់បេះដូង: " + Math.round(bpm) + " BPM", badge: lbl, cls });
      }
      if (!isNaN(glu)) {
        const mg = glu < 35 ? glu * 18.0182 : glu;
        let lbl = "ជាតិស្ករធម្មតា WHO", cls = "pill-normal";
        if (mg < 70) { lbl = "ជាតិស្ករទាប (< 70 mg/dL)"; cls = "pill-warn"; }
        else if (gluMode === "fasting") {
          if (mg >= 126) { lbl = "សញ្ញាទឹកនោមផ្អែម WHO (>= 126)"; cls = "pill-high"; }
          else if (mg >= 100) { lbl = "ត្រៀមទឹកនោមផ្អែម (100-125)"; cls = "pill-warn"; }
        } else {
          if (mg >= 200) { lbl = "សញ្ញាទឹកនោមផ្អែម (>= 200)"; cls = "pill-high"; }
          else if (mg >= 140) { lbl = "រាងខ្ពស់បន្តិច (140-199)"; cls = "pill-warn"; }
        }
        out.push({ raw: "ជាតិស្ករ (" + gluMode + "): " + Math.round(mg) + " mg/dL", badge: lbl, cls });
      }
      if (!isNaN(chol)) {
        const cls = chol >= 240 ? "pill-high" : (chol >= 200 ? "pill-warn" : "pill-normal");
        const lbl = chol >= 240 ? "ខ្លាញ់សរុបខ្ពស់ (>= 240)" : (chol >= 200 ? "ខ្ពស់បង្គួរ (200-239)" : "ធម្មតា (< 200)");
        out.push({ raw: "Total Cholesterol: " + chol + " mg/dL", badge: lbl, cls });
      }
      if (!isNaN(ldl)) {
        const cls = ldl >= 160 ? "pill-high" : (ldl >= 130 ? "pill-warn" : "pill-normal");
        const lbl = ldl >= 160 ? "LDL ខ្ពស់ (>= 160)" : (ldl >= 130 ? "LDL ខ្ពស់បន្តិច" : "LDL ធម្មតា");
        out.push({ raw: "LDL: " + ldl + " mg/dL", badge: lbl, cls });
      }
      if (!isNaN(tg)) {
        const cls = tg >= 200 ? "pill-high" : (tg >= 150 ? "pill-warn" : "pill-normal");
        const lbl = tg >= 200 ? "TG ខ្ពស់ (>= 200)" : (tg >= 150 ? "TG ខ្ពស់បង្គួរ" : "TG ធម្មតា");
        out.push({ raw: "Triglycerides: " + tg + " mg/dL", badge: lbl, cls });
      }
      return out;
    }

    function runWhoLocalCheck() {
      const box = document.getElementById("whoResult");
      const items = buildWhoSummaryLines();
      box.style.display = "block";
      if (!items.length) {
        box.textContent = "សូមបញ្ចូលតួលេខសម្ពាធឈាម ជីពចរ ជាតិស្ករ ឬខ្លាញ់យ៉ាងតិចមួយ។";
        return;
      }
      box.innerHTML = items.map(it =>
        "<div><b>" + it.raw + "</b><br><span class='pill " + it.cls + "'>" + it.badge + "</span></div>"
      ).join("<hr style='border-color:rgba(148,163,184,0.12);margin:6px 0;'>");
    }

    async function askAiHealthDoctor() {
      const items = buildWhoSummaryLines();
      const box = document.getElementById("whoResult");
      const btn = document.getElementById("btnAiConsult");
      box.style.display = "block";
      if (!items.length) {
        box.textContent = "សូមបញ្ចូលតួលេខសុខភាពយ៉ាងតិច ១ មុខជាមុនសិន!";
        return;
      }
      const metricsStr = items.map(i => i.raw + " (" + i.badge + ")").join("; ");
      const prompt = "វិភាគលទ្ធផលសុខភាពតាមស្តង់ដារ WHO និងណែនាំរបបអាហារជាភាសាខ្មែរ៖ " + metricsStr;

      btn.disabled = true;
      btn.textContent = "⏳ កំពុងវិភាគ...";
      box.textContent = "🩺 កំពុងពិគ្រោះជាមួយ Gemini AI តាមស្តង់ដារ WHO...\n\n";

      try {
        const resp = await fetch("/api/chat-stream", {
          method: "POST",
          headers: { "Content-Type": "application/json; charset=utf-8" },
          body: JSON.stringify({ prompt })
        });
        if (!resp.ok || !resp.body) {
          throw new Error("HTTP " + resp.status);
        }
        const reader = resp.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buf = "";
        let finalAns = "";
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const lines = buf.split("\n");
          buf = lines.pop() || "";
          for (const line of lines) {
            if (!line.startsWith("data:")) continue;
            const d = line.slice(5).trim();
            if (!d || d === "[DONE]") continue;
            try {
              const obj = JSON.parse(d);
              if (obj.chunk) {
                finalAns += obj.chunk;
                box.textContent = finalAns;
              }
            } catch (e) {}
          }
        }
      } catch (err) {
        box.textContent += "\n❌ មិនអាចភ្ជាប់ AI បានទេ៖ " + (err.message || err);
      } finally {
        btn.disabled = false;
        btn.textContent = "🤖 វិភាគលម្អិត (AI)";
      }
    }
  </script>
</body>
</html>
"""
