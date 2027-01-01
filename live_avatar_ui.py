"""
live_avatar_ui.py - Expressive 60fps 2D Cartoon/Anime SVG Live AI Call Mini App
===============================================================================
Standalone UI template module loaded lazily by `live_avatar_service.get_live_avatar_html()`.
- High-craft layered 2D Cartoon/Anime SVG Avatars (`male` & `female`) with:
    * Natural blinking (2.5-4.5s), eye saccades, happy curved eyes, thinking upward gaze
    * Expressive eyebrows, shoulder breathing, attentive listening tilt, speaking head nod
    * Real-time 5-Viseme Lip-Sync (`closed_smile`, `small_open`, `wide_aa`, `round_oo`, `teeth_ee`)
      driven at 60fps by `AudioContext` + `AnalyserNode` (0ms delay!)
- Clean, clutter-free UI (no D-ID video toggle, no Three.js spheres, no Gemini voice chips).
- Anti-Freeze reliability: 1500ms mic calibration (0 auto-calls), 350ms pre-roll, 1300ms silence-end,
  3-layer speech gate, AbortController 14s timeout, audio playback watchdog, mic readyState recovery.
- Strictly XSS-safe: 100% `textContent` for dynamic text, zero raw secrets.
"""

from __future__ import annotations


def render_live_avatar_html() -> str:
    return r"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Live AI Call</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Battambang:wght@400;700&family=Noto+Sans+Khmer:wght@400;500;600;700&display=swap" rel="stylesheet">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {
    --bg1: #2a1242;
    --bg2: #0a0819;
    --accent: #ec4899;
    --accent2: #a855f7;
    --glow: rgba(236, 72, 153, 0.48);
    --surface: rgba(255, 255, 255, 0.08);
    --border: rgba(255, 255, 255, 0.14);
    --text: #f8fafc;
    --muted: #94a3b8;
  }
  body[data-gender="male"] {
    --bg1: #0c2448;
    --bg2: #050a18;
    --accent: #38bdf8;
    --accent2: #6366f1;
    --glow: rgba(56, 189, 248, 0.48);
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body, button, div, span, pre, input {
    font-family: "Noto Sans Khmer", "Battambang", "Khmer OS Battambang", sans-serif;
    letter-spacing: 0;
  }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: radial-gradient(circle at 50% 28%, var(--bg1) 0%, var(--bg2) 68%, #03050b 100%);
    color: var(--text);
    transition: background 0.35s ease;
  }
  .shell {
    position: relative; display: flex; flex-direction: column; justify-content: space-between;
    height: 100dvh; max-width: 480px; margin: 0 auto;
    padding: max(10px, env(safe-area-inset-top)) 14px max(14px, env(safe-area-inset-bottom));
    gap: 6px;
  }
  .top-header { display: flex; flex-direction: column; gap: 7px; flex-shrink: 0; }
  .top-row { display: flex; align-items: center; gap: 6px; }
  .pill-switch {
    display: grid; grid-template-columns: 1fr 1fr; flex: 1;
    background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 3px;
  }
  .pill-btn {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 7px 10px; font-size: 13px; font-weight: 700; cursor: pointer;
    transition: all 0.2s ease; line-height: 1.3;
  }
  .pill-btn.active {
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff; box-shadow: 0 3px 12px var(--glow);
  }
  .icon-btn {
    border: 1px solid var(--border); background: var(--surface); color: var(--text);
    border-radius: 999px; width: 37px; height: 37px; font-size: 15px; cursor: pointer;
    display: flex; align-items: center; justify-content: center; flex-shrink: 0;
    transition: all 0.2s ease;
  }
  .icon-btn.cam-active {
    background: linear-gradient(135deg, #0ea5e9, #6366f1);
    border-color: rgba(186, 230, 253, 0.72);
    box-shadow: 0 0 14px rgba(56, 189, 248, 0.55);
  }
  .camera-pip {
    position: absolute; top: 4px; right: 2px; z-index: 15;
    width: 104px; height: 136px; border-radius: 16px; overflow: hidden;
    display: none; border: 2px solid rgba(255, 255, 255, 0.42);
    background: #020617; box-shadow: 0 14px 32px rgba(0, 0, 0, 0.65);
  }
  .camera-pip.open { display: block; }
  .camera-pip video {
    width: 100%; height: 100%; object-fit: cover; display: block;
  }
  .camera-pip video.mirror { transform: scaleX(-1); }
  .camera-pip-actions {
    position: absolute; top: 5px; left: 5px; right: 5px;
    display: flex; justify-content: space-between; align-items: center;
    pointer-events: none;
  }
  .pip-btn {
    pointer-events: auto; border: 1px solid rgba(255, 255, 255, 0.28);
    background: rgba(15, 23, 42, 0.68); color: #f8fafc;
    border-radius: 999px; width: 26px; height: 26px; font-size: 12px;
    display: flex; align-items: center; justify-content: center;
    cursor: pointer; backdrop-filter: blur(4px); padding: 0; line-height: 1;
  }
  .camera-pip-badge {
    position: absolute; bottom: 5px; left: 50%; transform: translateX(-50%);
    padding: 2px 7px; border-radius: 999px; font-size: 9.5px; font-weight: 700;
    background: rgba(14, 165, 233, 0.8); color: #fff; white-space: nowrap;
    pointer-events: none;
  }
  .mode-row { display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; }
  .mode-switch {
    display: inline-flex; background: rgba(255,255,255,0.06);
    border: 1px solid var(--border); border-radius: 999px; padding: 2px; gap: 2px;
  }
  .mode-chip {
    border: 0; background: transparent; color: var(--muted); border-radius: 999px;
    padding: 4.5px 10px; font-size: 11px; font-weight: 700; cursor: pointer; transition: all 0.2s ease;
  }
  .mode-chip.active { background: rgba(255,255,255,0.18); color: #fff; }
  .voice-picker-row {
    display: none; align-items: center; justify-content: center; gap: 5px;
  }
  .voice-picker-row.open { display: flex; }
  .voice-chip {
    border: 1px solid var(--border); background: rgba(255,255,255,0.05); color: var(--muted);
    border-radius: 999px; padding: 3px 10px; font-size: 10.5px; font-weight: 700; cursor: pointer;
    transition: all 0.18s ease;
  }
  .voice-chip.active {
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff; border-color: transparent; box-shadow: 0 2px 10px var(--glow);
  }

  .stage {
    flex: 1; min-height: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 8px; position: relative;
  }
  .avatar-wrap {
    position: relative; width: min(62vw, 248px); height: min(62vw, 248px);
    display: flex; align-items: center; justify-content: center;
    cursor: pointer; user-select: none;
  }
  .halo {
    position: absolute; inset: -15px; border-radius: 50%;
    background: radial-gradient(circle, var(--glow) 0%, transparent 72%);
    opacity: 0.48; transition: transform 0.08s linear, opacity 0.22s ease;
    pointer-events: none;
  }
  .halo-ring {
    position: absolute; inset: -5px; border-radius: 50%;
    border: 2.5px solid var(--accent); opacity: 0.36;
    transition: transform 0.08s linear, opacity 0.2s ease, border-color 0.25s ease;
    pointer-events: none;
  }
  .avatar-frame {
    position: relative; width: 100%; height: 100%; border-radius: 50%; overflow: hidden;
    border: 3px solid rgba(255, 255, 255, 0.32);
    background: radial-gradient(circle at 50% 25%, rgba(255,255,255,0.18), rgba(14,18,40,0.96));
    box-shadow: 0 22px 54px rgba(0, 0, 0, 0.62), inset 0 0 26px rgba(255,255,255,0.1);
  }
  #cartoonAvatarSvg {
    position: absolute; inset: 0; width: 100%; height: 100%; display: block;
  }
  #customPhotoImg {
    position: absolute; inset: 0; width: 100%; height: 100%; display: none;
    object-fit: cover; object-position: center 20%;
  }

  .viz-bar {
    position: absolute; bottom: 9px; left: 50%; transform: translateX(-50%);
    display: flex; align-items: flex-end; justify-content: center; gap: 3px;
    height: 19px; padding: 3px 10px; border-radius: 999px;
    background: rgba(8, 12, 26, 0.66); border: 1px solid rgba(255,255,255,0.18);
    backdrop-filter: blur(6px); pointer-events: none;
  }
  .viz-stick {
    width: 3px; height: 4px; border-radius: 3px;
    background: linear-gradient(to top, var(--accent), #fff);
    transition: height 0.06s linear;
  }

  .status-row { display: flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; }
  .status-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 13px;
    border-radius: 999px; background: var(--surface); border: 1px solid var(--border);
    font-size: 12px; font-weight: 600; color: #e2e8f0;
  }
  .latency-badge {
    display: none; padding: 4px 10px; border-radius: 999px;
    background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(16, 185, 129, 0.36);
    color: #a7f3d0; font-size: 11px; font-weight: 700;
  }
  .latency-badge.visible { display: inline-flex; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #22c55e; box-shadow: 0 0 8px #22c55e; }
  .status-pill[data-state="listening"] .dot { background: #ef4444; box-shadow: 0 0 10px #ef4444; }
  .status-pill[data-state="thinking"] .dot { background: #f59e0b; box-shadow: 0 0 10px #f59e0b; }
  .status-pill[data-state="speaking"] .dot { background: var(--accent); box-shadow: 0 0 12px var(--accent); }
  .status-pill[data-state="cooldown"] .dot, .status-pill[data-state="error"] .dot { background: #f97316; box-shadow: 0 0 10px #f97316; }

  .mic-meter-row {
    display: flex; align-items: center; justify-content: center; gap: 7px;
    width: min(86%, 275px); padding: 3px 10px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.11);
    font-size: 10.5px; color: var(--muted);
  }
  .mic-meter-track {
    position: relative; flex: 1; height: 6px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.1); overflow: hidden;
  }
  .mic-meter-fill {
    height: 100%; width: 0%; border-radius: 999px;
    background: linear-gradient(90deg, #38bdf8, #818cf8);
    transition: width 0.05s linear, background 0.15s ease;
  }
  .mic-meter-fill.voice-active { background: linear-gradient(90deg, #10b981, #34d399); }
  .mic-meter-gate {
    position: absolute; top: 0; bottom: 0; left: 32%; width: 2px;
    background: rgba(250, 204, 21, 0.85); pointer-events: none;
  }
  .mic-meter-label { min-width: 48px; text-align: right; font-weight: 600; }
  .mic-meter-label.voice-active { color: #6ee7b7; }

  .heard-box {
    display: none; width: 100%; padding: 5px 12px; border-radius: 12px;
    background: rgba(56, 189, 248, 0.11); border: 1px solid rgba(56, 189, 248, 0.26);
    text-align: center; font-size: 12px; line-height: 1.45; color: #bae6fd;
    overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
  }
  .heard-box.visible { display: block; }
  .subtitle-box {
    width: 100%; min-height: 48px; max-height: 78px; padding: 8px 13px;
    border-radius: 16px; background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.11);
    text-align: center; font-size: 13px; line-height: 1.5; color: #f8fafc;
    overflow: hidden; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical;
  }
  .retry-bar { display: none; align-items: center; justify-content: center; gap: 8px; width: 100%; flex-wrap: wrap; }
  .retry-bar.visible { display: flex; }
  .retry-btn {
    border: 1px solid rgba(251, 146, 60, 0.6); background: rgba(251, 146, 60, 0.2);
    color: #fed7aa; border-radius: 999px; padding: 6px 16px; font-size: 12.5px; font-weight: 700; cursor: pointer;
  }
  .tap-play-bar { display: none; align-items: center; justify-content: center; width: 100%; }
  .tap-play-bar.visible { display: flex; }
  .tap-play-btn {
    border: 1px solid rgba(16, 185, 129, 0.65); background: linear-gradient(135deg, #10b981, #059669);
    color: #fff; border-radius: 999px; padding: 7px 18px; font-size: 13px; font-weight: 700; cursor: pointer;
    box-shadow: 0 6px 18px rgba(16, 185, 129, 0.35);
  }
  .notice-banner {
    display: none; width: 100%; padding: 6px 11px; border-radius: 11px;
    background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.3);
    color: #bae6fd; font-size: 11px; line-height: 1.45; text-align: center;
  }
  .notice-banner.visible { display: block; }

  .controls { display: flex; flex-direction: column; align-items: center; gap: 7px; flex-shrink: 0; }
  .dual-input-bar {
    display: flex; align-items: center; gap: 6px; width: 100%;
    padding: 5px 6px 5px 13px; border-radius: 999px;
    background: rgba(255, 255, 255, 0.08); border: 1px solid rgba(255, 255, 255, 0.18);
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.28);
  }
  .dual-input-bar:focus-within {
    border-color: rgba(168, 85, 247, 0.65);
    box-shadow: 0 0 0 2px rgba(168, 85, 247, 0.2), 0 8px 24px rgba(0, 0, 0, 0.3);
  }
  .dual-text-input {
    flex: 1; min-width: 0; border: 0; background: transparent; color: #f8fafc;
    font-size: 13.5px; padding: 6px 4px; outline: none;
  }
  .dual-text-input::placeholder { color: rgba(203, 213, 225, 0.68); font-size: 12.5px; }
  .dual-send-btn {
    width: 38px; height: 38px; flex-shrink: 0; border: 0; border-radius: 999px;
    display: inline-flex; align-items: center; justify-content: center;
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff; font-size: 15px; font-weight: 700; cursor: pointer;
    box-shadow: 0 4px 12px rgba(139, 92, 246, 0.35);
    transition: transform 0.12s ease;
  }
  .dual-send-btn:active { transform: scale(0.94); }
  .dual-mic-btn {
    width: 42px; height: 42px; flex-shrink: 0; border: 0; border-radius: 999px;
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 18px; color: #fff; cursor: pointer;
    background: linear-gradient(135deg, #10b981, #059669);
    box-shadow: 0 6px 18px rgba(16, 185, 129, 0.4);
    transition: transform 0.14s ease, background 0.22s ease, box-shadow 0.22s ease;
    touch-action: manipulation; user-select: none;
  }
  .dual-mic-btn:active { transform: scale(0.94); }
  .dual-mic-btn.active-call {
    background: linear-gradient(135deg, #ef4444, #dc2626);
    box-shadow: 0 0 0 3px rgba(239, 68, 68, 0.28), 0 6px 20px rgba(239, 68, 68, 0.5);
  }
  .sub-actions { display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%; }
  .mini-btn {
    border: 1px solid var(--border); background: var(--surface); color: #e2e8f0;
    border-radius: 999px; padding: 6px 12px; font-size: 12px; font-weight: 600; cursor: pointer;
  }
  .hint-line { font-size: 11px; color: var(--muted); text-align: center; }

  .drawer-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.58); display: none; z-index: 40; }
  .drawer-backdrop.open { display: block; }
  .history-drawer {
    position: fixed; left: 50%; bottom: 0; transform: translate(-50%, 102%);
    width: min(100%, 480px); max-height: 66dvh; z-index: 50;
    background: #0f172a; border-top: 1px solid var(--border);
    border-radius: 20px 20px 0 0; display: flex; flex-direction: column;
    transition: transform 0.24s ease; padding: 12px 14px max(14px, env(safe-area-inset-bottom));
  }
  .history-drawer.open { transform: translate(-50%, 0); }
  .drawer-head {
    display: flex; align-items: center; justify-content: space-between;
    padding-bottom: 8px; border-bottom: 1px solid var(--border); font-weight: 700; font-size: 14px;
  }
  .drawer-list { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; padding: 10px 0; }
  .msg-row {
    max-width: 88%; padding: 8px 12px; border-radius: 14px; font-size: 13px;
    line-height: 1.5; white-space: pre-wrap; word-break: break-word;
  }
  .msg-row.user { align-self: flex-end; background: linear-gradient(135deg, #2563eb, #4f46e5); color: #fff; }
  .msg-row.ai { align-self: flex-start; background: rgba(255,255,255,0.09); border: 1px solid var(--border); color: #f8fafc; }
  .drawer-input-row { display: flex; gap: 7px; padding-top: 6px; border-top: 1px solid var(--border); }
  .drawer-input {
    flex: 1; border: 1px solid var(--border); background: rgba(255,255,255,0.07); color: #fff;
    border-radius: 999px; padding: 9px 14px; font-size: 13px; outline: none;
  }
  .drawer-send {
    border: 0; border-radius: 999px; padding: 0 16px; font-weight: 700; font-size: 13px;
    background: linear-gradient(135deg, var(--accent), var(--accent2)); color: #fff; cursor: pointer;
  }

  .diag-modal {
    position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%) scale(0.94);
    width: min(92vw, 395px); z-index: 60; display: none;
    background: #0f172a; border: 1px solid rgba(255,255,255,0.2);
    border-radius: 18px; padding: 14px 16px; box-shadow: 0 24px 60px rgba(0,0,0,0.7);
  }
  .diag-modal.open { display: block; transform: translate(-50%, -50%) scale(1); }
  .diag-pre {
    margin: 10px 0 0; padding: 10px 12px; border-radius: 12px;
    background: rgba(255,255,255,0.06); border: 1px solid var(--border);
    font-size: 12px; line-height: 1.62; color: #e2e8f0; white-space: pre-wrap; word-break: break-word;
  }
  .diag-actions {
    display: flex; justify-content: flex-end; gap: 8px; margin-top: 10px; flex-wrap: wrap;
  }
  .diag-probe-btn {
    border: 1px solid rgba(16, 185, 129, 0.55); background: rgba(16, 185, 129, 0.18);
    color: #a7f3d0; border-radius: 999px; padding: 6px 14px; font-size: 12px; font-weight: 700; cursor: pointer;
  }
  .diag-clear-btn {
    border: 1px solid rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.16);
    color: #bae6fd; border-radius: 999px; padding: 6px 14px; font-size: 12px; font-weight: 700; cursor: pointer;
  }
</style>
</head>
<body data-gender="female">
<div class="shell">
  <div class="top-header">
    <div class="top-row">
      <div class="pill-switch" role="tablist">
        <button id="btnMale" class="pill-btn" type="button">👨 ប្រុស</button>
        <button id="btnFemale" class="pill-btn active" type="button">👩 ស្រី</button>
      </div>
      <button id="btnCamera" class="icon-btn" type="button" title="បើក/បិទកាំមេរ៉ាផ្ទាល់ (AI Vision)">📷</button>
      <button id="btnDiag" class="icon-btn" type="button" title="ឆែកស្ថានភាពប្រព័ន្ធ">🩺</button>
      <button id="btnDrawer" class="icon-btn" type="button" title="ប្រវត្តិសន្ទនា & វាយអក្សរ">💬</button>
    </div>

    <div class="mode-row">
      <div class="mode-switch" role="group" aria-label="Voice provider mode">
        <button id="btnVoiceFast" class="mode-chip active" type="button">⚡ រហ័ស</button>
        <button id="btnVoiceStudio" class="mode-chip" type="button">🎙️ សំឡេងពិត</button>
      </div>
    </div>

    <div id="voicePickerRow" class="voice-picker-row" role="group" aria-label="Google AI Studio Voice"></div>
  </div>

  <div class="stage">
    <div id="cameraPip" class="camera-pip" aria-label="Camera Preview">
      <video id="cameraVideo" autoplay playsinline muted></video>
      <div class="camera-pip-actions">
        <button id="btnCameraFlip" class="pip-btn" type="button" title="ប្ដូរកាំមេរ៉ាមុខ/ក្រោយ">🔄</button>
        <button id="btnCameraClose" class="pip-btn" type="button" title="បិទកាំមេរ៉ា">✕</button>
      </div>
      <div class="camera-pip-badge">👁️ AI កំពុងមើល</div>
    </div>

    <div id="avatarWrap" class="avatar-wrap" title="ចុចដើម្បីនិយាយកាត់ AI">
      <div id="halo" class="halo"></div>
      <div id="haloRing" class="halo-ring"></div>
      <div id="avatarFrame" class="avatar-frame">
        <!-- High-Craft Layered 2D Cartoon/Anime SVG Avatar (60fps Eyes, Brows, Head, Shoulders & 5-Viseme Lip-Sync) -->
        <svg id="cartoonAvatarSvg" viewBox="0 0 280 280" xmlns="http://www.w3.org/2000/svg" aria-label="Animated AI Cartoon Avatar">
          <defs>
            <radialGradient id="bgGlowFemale" cx="50%" cy="38%" r="65%">
              <stop offset="0%" stop-color="#4c1d6e"/>
              <stop offset="60%" stop-color="#21103b"/>
              <stop offset="100%" stop-color="#0d081e"/>
            </radialGradient>
            <radialGradient id="bgGlowMale" cx="50%" cy="38%" r="65%">
              <stop offset="0%" stop-color="#143b6b"/>
              <stop offset="60%" stop-color="#0d1e3d"/>
              <stop offset="100%" stop-color="#070d1d"/>
            </radialGradient>
            <linearGradient id="skinGrad" x1="0%" y1="0%" x2="0%" y2="100%">
              <stop offset="0%" stop-color="#ffe5d0"/>
              <stop offset="68%" stop-color="#fcd3b6"/>
              <stop offset="100%" stop-color="#f2ba97"/>
            </linearGradient>
            <linearGradient id="neckGrad" x1="0%" y1="0%" x2="0%" y2="100%">
              <stop offset="0%" stop-color="#df9e7a"/>
              <stop offset="55%" stop-color="#f5c3a2"/>
              <stop offset="100%" stop-color="#fcd4b7"/>
            </linearGradient>
            <linearGradient id="hairGradFemale" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="#2a193d"/>
              <stop offset="50%" stop-color="#1b1129"/>
              <stop offset="100%" stop-color="#110a1d"/>
            </linearGradient>
            <linearGradient id="hairGradMale" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="#202a44"/>
              <stop offset="55%" stop-color="#12182b"/>
              <stop offset="100%" stop-color="#0b0f1c"/>
            </linearGradient>
            <radialGradient id="irisGradFemale" cx="45%" cy="38%" r="62%">
              <stop offset="0%" stop-color="#a855f7"/>
              <stop offset="55%" stop-color="#581c87"/>
              <stop offset="100%" stop-color="#1e0836"/>
            </radialGradient>
            <radialGradient id="irisGradMale" cx="45%" cy="38%" r="62%">
              <stop offset="0%" stop-color="#38bdf8"/>
              <stop offset="55%" stop-color="#1d4ed8"/>
              <stop offset="100%" stop-color="#0c1b47"/>
            </radialGradient>
            <linearGradient id="outfitFemale" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="#ec4899"/>
              <stop offset="100%" stop-color="#9333ea"/>
            </linearGradient>
            <linearGradient id="outfitMale" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="#0284c7"/>
              <stop offset="100%" stop-color="#3730a3"/>
            </linearGradient>
            <radialGradient id="blushGrad" cx="50%" cy="50%" r="50%">
              <stop offset="0%" stop-color="#fb7185" stop-opacity="0.58"/>
              <stop offset="100%" stop-color="#fb7185" stop-opacity="0"/>
            </radialGradient>
          </defs>

          <!-- Ambient backdrop -->
          <rect id="avBgRect" x="0" y="0" width="280" height="280" fill="url(#bgGlowFemale)"/>
          <circle cx="72" cy="64" r="3.5" fill="#fff" opacity="0.35"/>
          <circle cx="218" cy="82" r="2.5" fill="#fff" opacity="0.28"/>
          <circle cx="204" cy="50" r="2" fill="#fbcfe8" opacity="0.4"/>

          <!-- Breathing Shoulders & Neck -->
          <g id="avBody">
            <!-- Long female back hair behind shoulders -->
            <path id="hairBackFemale" d="M62 126 C52 178 48 232 58 278 L222 278 C232 232 228 178 218 126 C214 70 182 36 140 36 C98 36 66 70 62 126 Z" fill="url(#hairGradFemale)"/>
            <!-- Male shoulders & stylish jacket -->
            <g id="outfitMaleGroup" style="display:none;">
              <path d="M44 282 C50 226 88 206 140 206 C192 206 230 226 236 282 Z" fill="url(#outfitMale)"/>
              <path d="M114 206 L140 246 L166 206 Z" fill="#f8fafc"/>
              <path d="M104 208 L138 250 L122 216 Z" fill="#bae6fd" opacity="0.8"/>
              <path d="M176 208 L142 250 L158 216 Z" fill="#bae6fd" opacity="0.8"/>
              <path d="M135 232 L145 232 L148 278 L132 278 Z" fill="#38bdf8" opacity="0.9"/>
            </g>
            <!-- Female shoulders & pastel cardigan -->
            <g id="outfitFemaleGroup">
              <path d="M48 282 C54 228 92 208 140 208 C188 208 226 228 232 282 Z" fill="url(#outfitFemale)"/>
              <path d="M112 208 Q140 244 168 208 L160 204 Q140 228 120 204 Z" fill="#fdf2f8"/>
              <circle cx="140" cy="233" r="4.5" fill="#fde68a"/>
            </g>
            <!-- Neck -->
            <path d="M123 182 L157 182 L159 216 Q140 226 121 216 Z" fill="url(#neckGrad)"/>
          </g>

          <!-- Animated Head Group (tilt, nod, lean) -->
          <g id="avHead">
            <!-- Male short back hair -->
            <path id="hairBackMale" style="display:none;" d="M74 114 C72 68 100 38 140 38 C180 38 208 68 206 114 C205 130 198 144 192 150 L88 150 C82 144 75 130 74 114 Z" fill="url(#hairGradMale)"/>

            <!-- Ears -->
            <ellipse cx="83" cy="138" rx="9" ry="13" fill="#f5c3a2"/>
            <ellipse cx="84" cy="138" rx="4.5" ry="7" fill="#e5a07d" opacity="0.65"/>
            <ellipse cx="197" cy="138" rx="9" ry="13" fill="#f5c3a2"/>
            <ellipse cx="196" cy="138" rx="4.5" ry="7" fill="#e5a07d" opacity="0.65"/>

            <!-- Face Contour -->
            <path d="M86 118 C86 76 110 56 140 56 C170 56 194 76 194 118 C194 156 174 190 140 194 C106 190 86 156 86 118 Z" fill="url(#skinGrad)"/>

            <!-- Cheek Blush -->
            <ellipse id="blushL" cx="106" cy="150" rx="15" ry="9" fill="url(#blushGrad)" opacity="0.72"/>
            <ellipse id="blushR" cx="174" cy="150" rx="15" ry="9" fill="url(#blushGrad)" opacity="0.72"/>

            <!-- Eyes Group -->
            <g id="avEyes">
              <!-- Open Eyes (with saccade pupils & blink eyelids) -->
              <g id="openEyesGroup">
                <!-- Left Eye -->
                <g id="eyeLWrap">
                  <ellipse cx="114" cy="132" rx="14.5" ry="15" fill="#ffffff"/>
                  <g id="pupilL">
                    <circle id="irisL" cx="115" cy="133" r="9.5" fill="url(#irisGradFemale)"/>
                    <circle cx="115" cy="134" r="4.6" fill="#0f071c"/>
                    <circle cx="111.5" cy="128.5" r="3.1" fill="#ffffff"/>
                    <circle cx="118.5" cy="137.5" r="1.4" fill="#ffffff" opacity="0.88"/>
                  </g>
                  <path d="M98 128 Q114 114 130 127" fill="none" stroke="#1e1030" stroke-width="3.6" stroke-linecap="round"/>
                  <path id="lashL" d="M97 127 L93 122" stroke="#1e1030" stroke-width="2.4" stroke-linecap="round"/>
                  <!-- Animated Eyelid Curtain for Blink -->
                  <rect id="lidL" x="97" y="114" width="35" height="34" rx="14" fill="#fcd3b6" transform="translate(0,0) scale(1,0)"/>
                </g>
                <!-- Right Eye -->
                <g id="eyeRWrap">
                  <ellipse cx="166" cy="132" rx="14.5" ry="15" fill="#ffffff"/>
                  <g id="pupilR">
                    <circle id="irisR" cx="165" cy="133" r="9.5" fill="url(#irisGradFemale)"/>
                    <circle cx="165" cy="134" r="4.6" fill="#0f071c"/>
                    <circle cx="161.5" cy="128.5" r="3.1" fill="#ffffff"/>
                    <circle cx="168.5" cy="137.5" r="1.4" fill="#ffffff" opacity="0.88"/>
                  </g>
                  <path d="M150 127 Q166 114 182 128" fill="none" stroke="#1e1030" stroke-width="3.6" stroke-linecap="round"/>
                  <path id="lashR" d="M183 127 L187 122" stroke="#1e1030" stroke-width="2.4" stroke-linecap="round"/>
                  <!-- Animated Eyelid Curtain for Blink -->
                  <rect id="lidR" x="148" y="114" width="35" height="34" rx="14" fill="#fcd3b6" transform="translate(0,0) scale(1,0)"/>
                </g>
              </g>

              <!-- Happy Curved Smiling Eyes (`^ ^`) -->
              <g id="happyEyesGroup" style="display:none;">
                <path d="M101 134 Q114 120 127 134" fill="none" stroke="#1e1030" stroke-width="3.8" stroke-linecap="round"/>
                <path d="M153 134 Q166 120 179 134" fill="none" stroke="#1e1030" stroke-width="3.8" stroke-linecap="round"/>
              </g>

              <!-- Playful / Teasing Wink Eyes (`O ;)`) -->
              <g id="playfulEyesGroup" style="display:none;">
                <g id="playfulEyeL">
                  <ellipse cx="114" cy="132" rx="14.5" ry="15" fill="#ffffff"/>
                  <circle id="irisLPlayful" cx="116" cy="132" r="9.5" fill="url(#irisGradFemale)"/>
                  <circle cx="116" cy="133" r="4.6" fill="#0f071c"/>
                  <circle cx="112" cy="127.5" r="3.4" fill="#ffffff"/>
                  <circle cx="119" cy="137" r="1.6" fill="#ffffff" opacity="0.9"/>
                  <path d="M98 128 Q114 114 130 127" fill="none" stroke="#1e1030" stroke-width="3.6" stroke-linecap="round"/>
                </g>
                <!-- Cheeky wink right eye -->
                <path d="M152 134 Q166 123 180 133" fill="none" stroke="#1e1030" stroke-width="4" stroke-linecap="round"/>
                <path d="M155 137 Q166 131 177 137" fill="none" stroke="#1e1030" stroke-width="2" stroke-linecap="round" opacity="0.45"/>
              </g>
            </g>

            <!-- Expressive Eyebrows -->
            <g id="avBrows">
              <path id="browL" d="M100 112 Q114 106 127 111" fill="none" stroke="#2c1d3d" stroke-width="3" stroke-linecap="round"/>
              <path id="browR" d="M153 111 Q166 106 180 112" fill="none" stroke="#2c1d3d" stroke-width="3" stroke-linecap="round"/>
            </g>

            <!-- Soft Anime Nose -->
            <path d="M139 144 Q142 150 138 153" fill="none" stroke="#d89674" stroke-width="2.1" stroke-linecap="round"/>

            <!-- Real-Time 5-Viseme Lip-Sync Mouth Group -->
            <g id="avMouth">
              <!-- 1) closed_smile -->
              <g id="viseme_closed_smile">
                <path d="M128 166 Q140 174 152 166" fill="none" stroke="#b95663" stroke-width="2.8" stroke-linecap="round"/>
              </g>
              <!-- 2) small_open -->
              <g id="viseme_small_open" style="display:none;">
                <ellipse cx="140" cy="168" rx="9" ry="5.5" fill="#9f2b42" stroke="#b95663" stroke-width="1.8"/>
                <ellipse cx="140" cy="171" rx="5.5" ry="2.2" fill="#f472b6" opacity="0.8"/>
              </g>
              <!-- 3) wide_aa -->
              <g id="viseme_wide_aa" style="display:none;">
                <path d="M125 163 Q140 160 155 163 C156 179 149 183 140 183 C131 183 124 179 125 163 Z" fill="#881337" stroke="#b95663" stroke-width="1.8"/>
                <path d="M129 164 L151 164 L149 168 L131 168 Z" fill="#ffffff"/>
                <ellipse cx="140" cy="178" rx="9" ry="4" fill="#fb7185"/>
              </g>
              <!-- 4) round_oo -->
              <g id="viseme_round_oo" style="display:none;">
                <ellipse cx="140" cy="170" rx="7.5" ry="9.5" fill="#881337" stroke="#b95663" stroke-width="2"/>
                <ellipse cx="140" cy="175" rx="4.5" ry="3" fill="#fb7185"/>
              </g>
              <!-- 5) teeth_ee -->
              <g id="viseme_teeth_ee" style="display:none;">
                <path d="M124 165 Q140 162 156 165 Q154 176 140 176 Q126 176 124 165 Z" fill="#9f2b42" stroke="#b95663" stroke-width="1.8"/>
                <path d="M127 166 L153 166 L151 170.5 L129 170.5 Z" fill="#ffffff"/>
              </g>
              <!-- 6) cheeky playful smirk -->
              <g id="viseme_smirk" style="display:none;">
                <path d="M128 168 Q142 174 155 162" fill="none" stroke="#b95663" stroke-width="3" stroke-linecap="round"/>
                <path d="M151 163 Q156 161 157 165" fill="none" stroke="#b95663" stroke-width="2" stroke-linecap="round"/>
              </g>
            </g>

            <!-- Front Hair Bangs (Female) -->
            <g id="hairFrontFemale">
              <path d="M74 128 C72 74 102 42 140 42 C178 42 208 74 206 128 C202 104 192 92 180 86 C176 102 168 112 160 116 C161 98 154 84 142 78 C134 94 122 108 108 114 C108 98 102 88 94 84 C84 96 78 112 74 128 Z" fill="url(#hairGradFemale)"/>
              <!-- Soft hair highlight sheen -->
              <path d="M102 74 Q120 62 138 66" fill="none" stroke="#c084fc" stroke-width="3" stroke-linecap="round" opacity="0.45"/>
              <path d="M150 67 Q166 66 178 76" fill="none" stroke="#f472b6" stroke-width="2.6" stroke-linecap="round" opacity="0.4"/>
              <!-- Cute hair clip accent -->
              <rect x="171" y="92" width="16" height="5.5" rx="2.7" transform="rotate(24 179 95)" fill="#f472b6"/>
              <circle cx="173" cy="92" r="2.2" fill="#fde68a"/>
            </g>

            <!-- Front Hair Bangs (Male) -->
            <g id="hairFrontMale" style="display:none;">
              <path d="M78 122 C74 72 102 42 140 42 C178 42 206 72 202 122 C196 100 186 88 174 82 C166 96 154 104 142 106 C140 92 132 82 120 78 C112 94 100 102 88 106 C84 112 80 117 78 122 Z" fill="url(#hairGradMale)"/>
              <path d="M104 68 Q126 56 150 60" fill="none" stroke="#38bdf8" stroke-width="2.8" stroke-linecap="round" opacity="0.42"/>
              <path d="M158 63 Q172 66 182 75" fill="none" stroke="#818cf8" stroke-width="2.4" stroke-linecap="round" opacity="0.38"/>
            </g>
          </g>
        </svg>
        <img id="customPhotoImg" alt="Custom Avatar">
        <div id="vizBar" class="viz-bar" aria-hidden="true">
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
          <span class="viz-stick"></span>
        </div>
      </div>
    </div>

    <div class="status-row">
      <div id="statusPill" class="status-pill" data-state="idle">
        <span class="dot"></span>
        <span id="statusText">រួចរាល់ — វាយសំណួរ ឬចុច 🎙️ និយាយ</span>
      </div>
      <div id="latencyBadge" class="latency-badge"></div>
    </div>

    <div id="micMeterRow" class="mic-meter-row" title="កម្រិតសំឡេងមីក្រូហ្វូនផ្ទាល់">
      <span>🎤</span>
      <div class="mic-meter-track">
        <div id="micMeterFill" class="mic-meter-fill"></div>
        <div id="micMeterGate" class="mic-meter-gate"></div>
      </div>
      <span id="micMeterLabel" class="mic-meter-label">ស្ងាត់</span>
    </div>

    <div id="heardBox" class="heard-box"></div>
    <div id="subtitleBox" class="subtitle-box">វាយសំណួរខាងក្រោម ឬចុច «🎙️» ដើម្បីនិយាយស្វ័យប្រវត្តិជាមួយ AI Avatar!</div>
    <div id="retryBar" class="retry-bar">
      <button id="btnManualRetry" class="retry-btn" type="button">🔄 សាកម្ដងទៀត</button>
    </div>
    <div id="tapPlayBar" class="tap-play-bar">
      <button id="btnTapPlayAudio" class="tap-play-btn" type="button">🔊 ចុចដើម្បីស្ដាប់សំឡេង</button>
    </div>
    <div id="noticeBanner" class="notice-banner"></div>
  </div>

  <div class="controls">
    <div class="dual-input-bar">
      <input id="mainTextInput" class="dual-text-input" type="text" placeholder="វាយសំណួរ ឬចុចមីក្រូហ្វូននិយាយ..." autocomplete="off">
      <button id="btnMainSend" class="dual-send-btn" type="button" title="ផ្ញើសំណួរ">➤</button>
      <button id="btnCall" class="dual-mic-btn" type="button" title="និយាយស្វ័យប្រវត្តិ Hands-Free">🎙️</button>
    </div>
    <div class="sub-actions">
      <button id="btnUpload" class="mini-btn" type="button">🖼️ ប្ដូររូប</button>
      <button id="btnResetPhoto" class="mini-btn" type="button">↺ រូបដើម</button>
      <input id="avatarFile" type="file" accept="image/jpeg,image/png,image/webp" hidden>
    </div>
    <div class="hint-line">វាយសំណួរ ឬចុច 🎙️ និយាយស្វ័យប្រវត្តិ • ចុចលើតុក្កតា AI ពេលកំពុងនិយាយ ដើម្បីកាត់សម្ដីភ្លាម</div>
  </div>
</div>

<div id="drawerBackdrop" class="drawer-backdrop"></div>
<div id="historyDrawer" class="history-drawer">
  <div class="drawer-head">
    <span>💬 ប្រវត្តិសន្ទនា</span>
    <button id="btnCloseDrawer" class="mini-btn" type="button">✕ បិទ</button>
  </div>
  <div id="drawerList" class="drawer-list"></div>
  <div class="drawer-input-row">
    <input id="drawerInput" class="drawer-input" type="text" placeholder="វាយសំណួរ..." autocomplete="off">
    <button id="drawerSend" class="drawer-send" type="button">ផ្ញើ</button>
  </div>
</div>

<div id="diagModal" class="diag-modal" role="dialog" aria-label="System Diagnostics">
  <div class="drawer-head">
    <span>🩺 ស្ថានភាពប្រព័ន្ធ Live AI</span>
    <button id="btnCloseDiag" class="mini-btn" type="button">✕ បិទ</button>
  </div>
  <pre id="diagText" class="diag-pre">កំពុងពិនិត្យស្ថានភាព...</pre>
  <div class="diag-actions">
    <button id="btnTestSpeaker" class="diag-probe-btn" type="button">🔊 តេស្តសំឡេង</button>
    <button id="btnProbeApi" class="diag-probe-btn" type="button">🧪 តេស្ត API</button>
    <button id="btnClearCooldown" class="diag-clear-btn" type="button">🧹 សម្អាត Cooldown</button>
  </div>
</div>

<script>
(function () {
  "use strict";
  const tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;
  if (tg) { try { tg.ready(); tg.expand(); } catch (_) {} }

  const AVATAR_STORAGE_KEYS = {
    male: "live_avatar_male",
    female: "live_avatar_female",
  };
  const PREF_KEY = "live_avatar_prefs_v9";

  // Smooth Hands-Free Auto-VAD + Clean 16kHz PCM WAV Recorder Constants
  const MIC_CALIB_MS = 1200;
  const PRE_ROLL_MS = 350;
  const VAD_TRIGGER_MS = 180;
  const MIN_SPEECH_MS = 300;
  const VAD_THRESH_MIN = 0.014;
  const VAD_THRESH_MAX = 0.04;
  const VAD_NOISE_MULT = 2.2;
  const VAD_NOISE_OFFSET = 0.007;
  const PCM_TARGET_RATE = 16000;
  const MIN_AUDIO_BYTES = 3200;
  const SILENCE_SEND_MS = 1100;
  const MAX_UTTERANCE_MS = 12000;
  const ECHO_COOLDOWN_MS = 450;
  const TURN_TIMEOUT_MS = 12000;
  const CAMERA_MAX_WIDTH = 512;
  const CAMERA_MAX_JPEG_BYTES = 120 * 1024;
  // Disable Browser SpeechRecognition by default so Server AI (`gemini-2.5-flash` / `whisper-large-v3-turbo`)
  // transcribes Khmer accurately with 16kbps Opus audio!
  const USE_BROWSER_STT = false;
  const STUDIO_VOICES = {
    male: ["Charon", "Orus", "Puck"],
    female: ["Aoede", "Kore", "Zephyr"],
  };

  let gender = "female";
  let micMode = "auto";
  let voiceMode = "fast";
  let selectedVoiceByGender = { male: "Charon", female: "Aoede" };
  let emotion = "calm";
  let history = [];
  let inCall = false;
  let pttRecording = false;
  let state = "idle";
  let hasCustomPhoto = false;

  // Strict single-flight lock, AbortController, & audio playback watchdog
  let isRequestInFlight = false;
  let activeFetchController = null;
  let playbackWatchdogTimer = null;
  let echoLocked = false;
  let cooldownUntilMs = 0;
  let cooldownInterval = null;
  let lastFailedPayload = null;
  let activeTurnId = 0;
  let preRollRmsRing = [];

  const SpeechRecCtor = window.SpeechRecognition || window.webkitSpeechRecognition || null;
  let speechRec = null;
  let browserSttFailed = false;

  let micStream = null;
  let cameraStream = null;
  let cameraEnabled = false;
  let cameraFacing = "user";
  let vadAudioCtx = null;
  let vadAnalyser = null;
  let pcmProcessor = null;
  let pcmSilentGain = null;
  let isRecordingPcm = false;
  let pcmPreRollChunks = [];
  let pcmPreRollSamples = 0;
  let pcmActiveChunks = [];
  let vadRaf = 0;
  let meterRaf = 0;
  let calibRaf = 0;
  let isCalibratingMic = false;
  let lastProbeSummary = "";
  let lastMicDebug = "idle";
  let noticeTimer = null;
  let speechDetected = false;
  let activeStreakStartAt = 0;
  let lastVadFrameAt = 0;
  let speechDurationMs = 0;
  let peakRms = 0;
  let noiseFloor = 0.006;
  let noiseSamples = [];
  let lastVoiceAt = 0;
  let recordStartedAt = 0;

  // Native Direct <audio> Playback + Detached 30Hz Envelope Lip-Sync State (ZERO WebAudio hijack!)
  let decodeAudioCtx = null;
  let activeEnvelope = null;
  let currentAudioEl = null;
  let pendingPlayTurnId = 0;
  let currentObjUrl = null;
  let playLevel = 0;
  let blinkVal = 0;
  let blinkPhase = 0;
  let nextBlinkAt = performance.now() + 2600;
  let gazeX = 0;
  let gazeY = 0;
  let targetGazeX = 0;
  let targetGazeY = 0;
  let nextSaccadeAt = performance.now() + 1900;
  let currentViseme = "closed_smile";

  // DOM refs
  const btnMale = document.getElementById("btnMale");
  const btnFemale = document.getElementById("btnFemale");
  const btnCamera = document.getElementById("btnCamera");
  const cameraPip = document.getElementById("cameraPip");
  const cameraVideo = document.getElementById("cameraVideo");
  const btnCameraFlip = document.getElementById("btnCameraFlip");
  const btnCameraClose = document.getElementById("btnCameraClose");
  const btnDiag = document.getElementById("btnDiag");
  const btnDrawer = document.getElementById("btnDrawer");
  const btnVoiceFast = document.getElementById("btnVoiceFast");
  const btnVoiceStudio = document.getElementById("btnVoiceStudio");
  const voicePickerRow = document.getElementById("voicePickerRow");
  const avatarWrap = document.getElementById("avatarWrap");
  const cartoonAvatarSvg = document.getElementById("cartoonAvatarSvg");
  const customPhotoImg = document.getElementById("customPhotoImg");
  const avBgRect = document.getElementById("avBgRect");
  const avBody = document.getElementById("avBody");
  const avHead = document.getElementById("avHead");
  const hairBackFemale = document.getElementById("hairBackFemale");
  const hairBackMale = document.getElementById("hairBackMale");
  const hairFrontFemale = document.getElementById("hairFrontFemale");
  const hairFrontMale = document.getElementById("hairFrontMale");
  const outfitFemaleGroup = document.getElementById("outfitFemaleGroup");
  const outfitMaleGroup = document.getElementById("outfitMaleGroup");
  const irisL = document.getElementById("irisL");
  const irisR = document.getElementById("irisR");
  const irisLPlayful = document.getElementById("irisLPlayful");
  const pupilL = document.getElementById("pupilL");
  const pupilR = document.getElementById("pupilR");
  const lidL = document.getElementById("lidL");
  const lidR = document.getElementById("lidR");
  const lashL = document.getElementById("lashL");
  const lashR = document.getElementById("lashR");
  const openEyesGroup = document.getElementById("openEyesGroup");
  const happyEyesGroup = document.getElementById("happyEyesGroup");
  const playfulEyesGroup = document.getElementById("playfulEyesGroup");
  const browL = document.getElementById("browL");
  const browR = document.getElementById("browR");
  const blushL = document.getElementById("blushL");
  const blushR = document.getElementById("blushR");
  const visemeEls = {
    closed_smile: document.getElementById("viseme_closed_smile"),
    small_open: document.getElementById("viseme_small_open"),
    wide_aa: document.getElementById("viseme_wide_aa"),
    round_oo: document.getElementById("viseme_round_oo"),
    teeth_ee: document.getElementById("viseme_teeth_ee"),
    smirk: document.getElementById("viseme_smirk"),
  };
  const vizSticks = Array.from(document.querySelectorAll("#vizBar .viz-stick"));
  const halo = document.getElementById("halo");
  const haloRing = document.getElementById("haloRing");
  const statusPill = document.getElementById("statusPill");
  const statusText = document.getElementById("statusText");
  const latencyBadge = document.getElementById("latencyBadge");
  const micMeterFill = document.getElementById("micMeterFill");
  const micMeterGate = document.getElementById("micMeterGate");
  const micMeterLabel = document.getElementById("micMeterLabel");
  const heardBox = document.getElementById("heardBox");
  const subtitleBox = document.getElementById("subtitleBox");
  const retryBar = document.getElementById("retryBar");
  const btnManualRetry = document.getElementById("btnManualRetry");
  const tapPlayBar = document.getElementById("tapPlayBar");
  const btnTapPlayAudio = document.getElementById("btnTapPlayAudio");
  const noticeBanner = document.getElementById("noticeBanner");
  const mainTextInput = document.getElementById("mainTextInput");
  const btnMainSend = document.getElementById("btnMainSend");
  const btnCall = document.getElementById("btnCall");
  const btnUpload = document.getElementById("btnUpload");
  const btnResetPhoto = document.getElementById("btnResetPhoto");
  const avatarFile = document.getElementById("avatarFile");
  const btnCloseDrawer = document.getElementById("btnCloseDrawer");
  const drawerBackdrop = document.getElementById("drawerBackdrop");
  const historyDrawer = document.getElementById("historyDrawer");
  const drawerList = document.getElementById("drawerList");
  const drawerInput = document.getElementById("drawerInput");
  const drawerSend = document.getElementById("drawerSend");
  const diagModal = document.getElementById("diagModal");
  const diagText = document.getElementById("diagText");
  const btnCloseDiag = document.getElementById("btnCloseDiag");
  const btnTestSpeaker = document.getElementById("btnTestSpeaker");
  const btnProbeApi = document.getElementById("btnProbeApi");
  const btnClearCooldown = document.getElementById("btnClearCooldown");

  // -------------------------------------------------------------------------
  // Preferences, Gender Character Styling & Safe DOM (`textContent` ONLY!)
  // -------------------------------------------------------------------------
  function getSavedPhotoForGender(g) {
    try {
      const raw = localStorage.getItem(AVATAR_STORAGE_KEYS[g]);
      if (raw && raw.startsWith("data:image/")) return raw;
    } catch (_) {}
    return "";
  }

  function loadPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(PREF_KEY) || "{}");
      if (saved.gender === "male" || saved.gender === "female") gender = saved.gender;
      micMode = "auto";
      if (saved.voiceMode === "fast" || saved.voiceMode === "studio") voiceMode = saved.voiceMode;
      if (saved.selectedVoiceByGender && typeof saved.selectedVoiceByGender === "object") {
        if (STUDIO_VOICES.male.indexOf(saved.selectedVoiceByGender.male) >= 0) {
          selectedVoiceByGender.male = saved.selectedVoiceByGender.male;
        }
        if (STUDIO_VOICES.female.indexOf(saved.selectedVoiceByGender.female) >= 0) {
          selectedVoiceByGender.female = saved.selectedVoiceByGender.female;
        }
      }
    } catch (_) {}
  }

  function savePrefs() {
    try {
      localStorage.setItem(PREF_KEY, JSON.stringify({
        gender: gender,
        voiceMode: voiceMode,
        selectedVoiceByGender: selectedVoiceByGender,
      }));
    } catch (_) {}
  }

  function renderVoicePicker() {
    if (!voicePickerRow) return;
    while (voicePickerRow.firstChild) voicePickerRow.removeChild(voicePickerRow.firstChild);
    const list = STUDIO_VOICES[gender] || STUDIO_VOICES.female;
    const activeV = selectedVoiceByGender[gender] || list[0];
    for (let i = 0; i < list.length; i++) {
      const vName = list[i];
      const b = document.createElement("button");
      b.type = "button";
      b.className = "voice-chip" + (vName === activeV ? " active" : "");
      b.textContent = vName;
      b.addEventListener("click", function () {
        selectedVoiceByGender[gender] = vName;
        savePrefs();
        renderVoicePicker();
      });
      voicePickerRow.appendChild(b);
    }
    voicePickerRow.classList.toggle("open", voiceMode === "studio");
  }

  function showNotice(msg) {
    if (noticeTimer) {
      clearTimeout(noticeTimer);
      noticeTimer = null;
    }
    if (!msg) {
      noticeBanner.classList.remove("visible");
      noticeBanner.textContent = "";
      return;
    }
    noticeBanner.textContent = msg;
    noticeBanner.classList.add("visible");
  }

  function showTransientNotice(msg, ms) {
    showNotice(msg);
    if (!msg) return;
    noticeTimer = setTimeout(function () {
      noticeTimer = null;
      if (noticeBanner.textContent === msg) {
        noticeBanner.classList.remove("visible");
        noticeBanner.textContent = "";
      }
    }, Math.max(1200, ms || 2200));
  }

  function setStatus(newState, label) {
    state = newState;
    statusPill.setAttribute("data-state", newState);
    statusText.textContent = label;
  }

  function stripDisplayTimestamps(text) {
    return String(text || "")
      .replace(/(?:\[\s*)?\b\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\s*[-–—~]\s*\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\b(?:\s*\])?(?:\s*[:\-–—]\s*)?/gi, " ")
      .replace(/^(?:\[\s*)?\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:\s*\])?\s*[:\-–—]?\s*/i, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function setHeardText(text) {
    const clean = stripDisplayTimestamps(text);
    if (!clean) {
      heardBox.classList.remove("visible");
      heardBox.textContent = "";
      return;
    }
    heardBox.textContent = "🗣️ អ្នក៖ " + clean;
    heardBox.classList.add("visible");
  }

  function setSubtitle(text) {
    subtitleBox.textContent = stripDisplayTimestamps(text);
  }

  function setLatencyBadge(latencyMs, timingSummary, providerTag) {
    if (!latencyMs) {
      latencyBadge.classList.remove("visible");
      latencyBadge.textContent = "";
      return;
    }
    const secTxt = (latencyMs / 1000).toFixed(1) + "s";
    latencyBadge.textContent = providerTag ? (secTxt + " • " + providerTag) : secTxt;
    if (timingSummary) latencyBadge.title = timingSummary;
    latencyBadge.classList.add("visible");
  }

  function appendDrawerMessage(role, text) {
    const clean = String(text || "").trim();
    if (!clean) return;
    const div = document.createElement("div");
    div.className = "msg-row " + (role === "user" ? "user" : "ai");
    div.textContent = clean;
    drawerList.appendChild(div);
    drawerList.scrollTop = drawerList.scrollHeight;
  }

  function setMouthViseme(vName) {
    if (vName === currentViseme) return;
    currentViseme = vName;
    const keys = Object.keys(visemeEls);
    for (let i = 0; i < keys.length; i++) {
      const k = keys[i];
      if (visemeEls[k]) visemeEls[k].style.display = (k === vName) ? "block" : "none";
    }
  }

  function applyAvatarDisplay() {
    const isMale = (gender === "male");
    avBgRect.setAttribute("fill", isMale ? "url(#bgGlowMale)" : "url(#bgGlowFemale)");
    hairBackFemale.style.display = isMale ? "none" : "block";
    hairFrontFemale.style.display = isMale ? "none" : "block";
    outfitFemaleGroup.style.display = isMale ? "none" : "block";
    hairBackMale.style.display = isMale ? "block" : "none";
    hairFrontMale.style.display = isMale ? "block" : "none";
    outfitMaleGroup.style.display = isMale ? "block" : "none";
    lashL.style.display = isMale ? "none" : "block";
    lashR.style.display = isMale ? "none" : "block";
    irisL.setAttribute("fill", isMale ? "url(#irisGradMale)" : "url(#irisGradFemale)");
    irisR.setAttribute("fill", isMale ? "url(#irisGradMale)" : "url(#irisGradFemale)");
    if (irisLPlayful) irisLPlayful.setAttribute("fill", isMale ? "url(#irisGradMale)" : "url(#irisGradFemale)");
    browL.setAttribute("stroke", isMale ? "#1e293b" : "#3b1d4a");
    browR.setAttribute("stroke", isMale ? "#1e293b" : "#3b1d4a");
    browL.setAttribute("stroke-width", isMale ? "3.5" : "2.8");
    browR.setAttribute("stroke-width", isMale ? "3.5" : "2.8");

    const savedPhoto = getSavedPhotoForGender(gender);
    if (savedPhoto) {
      hasCustomPhoto = true;
      customPhotoImg.src = savedPhoto;
      customPhotoImg.style.display = "block";
      cartoonAvatarSvg.style.display = "none";
    } else {
      hasCustomPhoto = false;
      customPhotoImg.style.display = "none";
      cartoonAvatarSvg.style.display = "block";
    }
  }

  function updateCallButtonUI() {
    btnCall.classList.remove("active-call");
    if (inCall) {
      btnCall.classList.add("active-call");
      btnCall.textContent = "🔴";
      btnCall.title = "បិទមីក្រូហ្វូនស្វ័យប្រវត្តិ";
    } else {
      btnCall.textContent = "🎙️";
      btnCall.title = "បើកនិយាយស្វ័យប្រវត្តិ Hands-Free";
    }
  }

  function applyModeUI() {
    btnVoiceFast.classList.toggle("active", voiceMode === "fast");
    btnVoiceStudio.classList.toggle("active", voiceMode === "studio");
    renderVoicePicker();
    updateCallButtonUI();
  }

  function switchGender(newGender) {
    if (newGender !== "male" && newGender !== "female") return;
    const changed = (newGender !== gender);
    gender = newGender;
    document.body.setAttribute("data-gender", gender);
    btnMale.classList.toggle("active", gender === "male");
    btnFemale.classList.toggle("active", gender === "female");
    if (changed) {
      history = [];
      emotion = "happy";
      clearCooldown();
      interruptPlayback();
      setHeardText("");
      while (drawerList.firstChild) drawerList.removeChild(drawerList.firstChild);
      setSubtitle(gender === "male" ? "បាទ បានប្ដូរទៅតុក្កតា AI ភេទប្រុសរួចរាល់។" : "ចាស បានប្ដូរទៅតុក្កតា AI ភេទស្រីរួចរាល់។");
    }
    savePrefs();
    applyModeUI();
    applyAvatarDisplay();
  }

  function getInitDataHeader() {
    if (tg && tg.initData) return tg.initData;
    return "";
  }

  // -------------------------------------------------------------------------
  // Single-Place Countdown & Diagnostics Popup (`🩺` — Active Providers Only)
  // -------------------------------------------------------------------------
  function clearCooldown() {
    cooldownUntilMs = 0;
    if (cooldownInterval) { clearInterval(cooldownInterval); cooldownInterval = null; }
    retryBar.classList.remove("visible");
  }

  function startSingleCountdown(seconds, reasonMsg, errorKind, failedPayload) {
    stopListeningQuietly();
    clearCooldown();
    lastFailedPayload = failedPayload || null;
    setSubtitle(reasonMsg);

    if (errorKind === "daily_quota" || errorKind === "auth_error" || errorKind === "upstream" || errorKind === "timeout" || errorKind === "network") {
      setStatus("error", "មានបញ្ហាតភ្ជាប់ — អាចសាកម្ដងទៀត");
      retryBar.classList.add("visible");
      return;
    }

    const waitSec = Math.max(5, Math.round(seconds || 15));
    cooldownUntilMs = Date.now() + waitSec * 1000;
    retryBar.classList.remove("visible");

    function tick() {
      const rem = Math.max(0, Math.ceil((cooldownUntilMs - Date.now()) / 1000));
      if (rem > 0) {
        setStatus("cooldown", "⏳ រង់ចាំ " + rem + " វិនាទី...");
      } else {
        if (cooldownInterval) { clearInterval(cooldownInterval); cooldownInterval = null; }
        cooldownUntilMs = 0;
        setStatus("idle", "អាចនិយាយ ឬសាកម្ដងទៀតបានហើយ");
        retryBar.classList.add("visible");
      }
    }
    tick();
    cooldownInterval = setInterval(tick, 1000);
  }

  async function refreshDiagModal() {
    diagText.textContent = "កំពុងពិនិត្យស្ថានភាពប្រព័ន្ធ...";
    try {
      const resp = await fetch("/api/live/diag", {
        method: "GET",
        headers: { "X-Telegram-Init-Data": getInitDataHeader() },
      });
      const d = await resp.json().catch(function () { return {}; });
      if (!resp.ok || !d.ok) {
        diagText.textContent = "⚠️ មិនអាចទាញស្ថានភាពបានទេ (HTTP " + resp.status + ")";
        return;
      }
      const edgeVoice = (gender === "male") ? "km-KH-PisethNeural" : "km-KH-SreymomNeural";
      const skipped403 = Number(d.keys_403_skipped || 0);
      const gemStatus = (d.gemini_403_fast_fail && Number(d.keys_active || 0) === 0)
        ? ("HTTP403 (" + String(d.last_gemini_reason || "ប្ដូរ Key ថ្មីពី aistudio.google.com/apikey") + ")")
        : (String(d.keys_active || 0) + "/" + String(d.keys_count || 0) + " active" + (skipped403 > 0 ? (" (" + skipped403 + " skipped 403)") : (" (" + String(d.last_gemini_error || "OK") + ")")));
      const primaryModel = String(d.primary_llm_model || "gemini-3.5-flash-lite");
      const groqModel = String(d.groq_backup_model || "");
      const groqLine = d.groq_enabled
        ? ("ACTIVE (" + (groqModel || "auto-discover") + ")")
        : "NOT SET";
      const lines = [
        "Primary LLM: Gemini AI Studio (" + primaryModel + ")",
        "Gemini Keys: " + gemStatus,
        "Backup LLM (Groq): " + groqLine,
        "ElevenLabs: " + (d.elevenlabs_enabled ? "ACTIVE (eleven_flash_v2_5)" : "NOT SET"),
        "Edge-TTS: " + edgeVoice + " (+6%)",
        "Voice Mode: " + (voiceMode === "studio" ? ("សំឡេងពិត (" + (selectedVoiceByGender[gender] || "") + ")") : "រហ័ស (edge-tts)"),
        "Camera Vision: " + (cameraEnabled ? ("ON (" + cameraFacing + ")") : "OFF"),
        "Last turn: " + String(d.last_turn_timing || "idle"),
        "Last trace: " + String(d.last_turn_trace || "idle"),
        "Last mic debug: " + String(lastMicDebug || "idle"),
      ];
      if (lastProbeSummary) {
        lines.push("----------------");
        lines.push(lastProbeSummary);
      }
      diagText.textContent = lines.join("\n");
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/diag បានទេ";
    }
  }

  async function openDiagModal() {
    drawerBackdrop.classList.add("open");
    diagModal.classList.add("open");
    await refreshDiagModal();
  }

  async function handleProbeApiClick() {
    btnProbeApi.disabled = true;
    btnProbeApi.textContent = "⏳ កំពុងតេស្ត...";
    diagText.textContent = "⏳ កំពុងតេស្ត Gemini AI Studio + Groq LLM + Edge-TTS...";
    try {
      const resp = await fetch("/api/live/probe", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: "{}",
      });
      const d = await resp.json().catch(function () { return {}; });
      if (resp.ok && d.ok) {
        const probeLines = [
          "Primary LLM (Gemini): " + String((d.gemini && d.gemini.label) || "N/A"),
          "Gemini TTS: " + String((d.gemini_tts && d.gemini_tts.label) || "N/A"),
          "Backup LLM (Groq): " + String((d.groq && d.groq.label) || "N/A"),
          "Edge-TTS: " + String((d.edge_tts && d.edge_tts.label) || "N/A"),
        ];
        lastProbeSummary = probeLines.join("\n");
        await refreshDiagModal();
      } else {
        diagText.textContent = "⚠️ មិនអាចតេស្ត API បានទេ (HTTP " + resp.status + ")";
      }
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/probe បានទេ";
    } finally {
      btnProbeApi.disabled = false;
      btnProbeApi.textContent = "🧪 តេស្ត API";
    }
  }

  async function handleClearCooldownClick() {
    btnClearCooldown.disabled = true;
    btnClearCooldown.textContent = "⏳ កំពុងសម្អាត...";
    try {
      const resp = await fetch("/api/live/reset-cooldown", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: "{}",
      });
      const d = await resp.json().catch(function () { return {}; });
      if (resp.ok && d.ok) {
        lastProbeSummary = "";
        clearCooldown();
        setStatus("idle", "បានសម្អាត Cooldown រួចរាល់!");
        await refreshDiagModal();
      } else {
        diagText.textContent = "⚠️ មិនអាចសម្អាត Cooldown បានទេ (HTTP " + resp.status + ")";
      }
    } catch (_) {
      diagText.textContent = "⚠️ មិនអាចភ្ជាប់ទៅ /api/live/reset-cooldown បានទេ";
    } finally {
      btnClearCooldown.disabled = false;
      btnClearCooldown.textContent = "🧹 សម្អាត Cooldown";
    }
  }

  function closeAllOverlays() {
    drawerBackdrop.classList.remove("open");
    historyDrawer.classList.remove("open");
    diagModal.classList.remove("open");
  }

  // -------------------------------------------------------------------------
  // Clean 16kHz Mono PCM WAV Encoder + Native Direct <audio> Playback & Detached 60fps Lip-Sync
  // -------------------------------------------------------------------------
  function downsampleTo16k(floatBuf, srcRate) {
    const targetRate = PCM_TARGET_RATE;
    if (!srcRate || srcRate <= targetRate) return new Float32Array(floatBuf);
    const ratio = srcRate / targetRate;
    const outLen = Math.max(1, Math.floor(floatBuf.length / ratio));
    const out = new Float32Array(outLen);
    let offsetResult = 0;
    let offsetBuffer = 0;
    while (offsetResult < outLen) {
      const nextOffsetBuffer = Math.min(floatBuf.length, Math.round((offsetResult + 1) * ratio));
      let accum = 0;
      let count = 0;
      for (let i = offsetBuffer; i < nextOffsetBuffer; i++) {
        accum += floatBuf[i];
        count += 1;
      }
      out[offsetResult] = count > 0 ? (accum / count) : 0;
      offsetResult += 1;
      offsetBuffer = nextOffsetBuffer;
    }
    return out;
  }

  function encodePcm16Wav(samples, sampleRate) {
    const sr = sampleRate || PCM_TARGET_RATE;
    const numSamples = samples.length;
    const buffer = new ArrayBuffer(44 + numSamples * 2);
    const view = new DataView(buffer);
    function writeStr(off, s) {
      for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i));
    }
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + numSamples * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);         // PCM chunk size
    view.setUint16(20, 1, true);          // Linear PCM format
    view.setUint16(22, 1, true);          // Mono
    view.setUint32(24, sr, true);         // 16000 Hz
    view.setUint32(28, sr * 2, true);     // Byte rate
    view.setUint16(32, 2, true);          // Block align
    view.setUint16(34, 16, true);         // Bits per sample
    writeStr(36, "data");
    view.setUint32(40, numSamples * 2, true);
    let offset = 44;
    for (let i = 0; i < numSamples; i++) {
      let s = samples[i];
      if (s > 1) s = 1;
      else if (s < -1) s = -1;
      view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      offset += 2;
    }
    return buffer;
  }

  function ensurePlayAudioCtx() {
    // Only unlocks optional detached decoder context — NEVER routes <audio> through WebAudio!
    if (!decodeAudioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        try { decodeAudioCtx = new AC(); } catch (_) { decodeAudioCtx = null; }
      }
    }
    if (decodeAudioCtx && decodeAudioCtx.state === "suspended") {
      try { decodeAudioCtx.resume(); } catch (_) {}
    }
  }

  function extractAmplitudeEnvelope(rawBytes, turnId) {
    activeEnvelope = null;
    if (!rawBytes || rawBytes.byteLength < 64) return;
    try {
      const AC = window.OfflineAudioContext || window.webkitOfflineAudioContext || window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      const ctx = decodeAudioCtx || new AC(1, 1, 16000);
      if (!ctx || !ctx.decodeAudioData) return;
      const ab = rawBytes.buffer.slice(rawBytes.byteOffset, rawBytes.byteOffset + rawBytes.byteLength);
      ctx.decodeAudioData(ab).then(function (decoded) {
        if (turnId !== activeTurnId || !decoded) return;
        const ch = decoded.getChannelData(0);
        const sr = decoded.sampleRate || 24000;
        const hop = Math.max(1, Math.floor(sr / 30)); // 30Hz envelope
        const frames = Math.max(1, Math.floor(ch.length / hop));
        const env = new Float32Array(frames);
        for (let f = 0; f < frames; f++) {
          let sq = 0;
          const base = f * hop;
          const end = Math.min(ch.length, base + hop);
          for (let j = base; j < end; j++) sq += ch[j] * ch[j];
          env[f] = Math.min(1, Math.sqrt(sq / Math.max(1, end - base)) * 4.2);
        }
        activeEnvelope = env;
      }).catch(function () {
        // Detached decode optional — smooth cadence lip-sync runs automatically!
      });
    } catch (_) {}
  }

  function hideTapPlayBar() {
    if (tapPlayBar) tapPlayBar.classList.remove("visible");
    pendingPlayTurnId = 0;
  }

  function clearPlaybackWatchdog() {
    if (playbackWatchdogTimer) {
      clearTimeout(playbackWatchdogTimer);
      playbackWatchdogTimer = null;
    }
  }

  function startPlaybackWatchdog(maxMs, turnId) {
    clearPlaybackWatchdog();
    const safeMs = Math.min(25000, Math.max(6000, Math.round(maxMs || 25000)));
    playbackWatchdogTimer = setTimeout(function () {
      playbackWatchdogTimer = null;
      if (turnId !== activeTurnId) return;
      if (currentAudioEl) {
        try { currentAudioEl.pause(); currentAudioEl.src = ""; } catch (_) {}
        currentAudioEl = null;
      }
      activeEnvelope = null;
      hideTapPlayBar();
      finishSpeakingCycle(turnId);
    }, safeMs);
  }

  function interruptPlayback() {
    activeTurnId += 1;
    clearPlaybackWatchdog();
    hideTapPlayBar();
    if (activeFetchController) {
      try { activeFetchController.abort(); } catch (_) {}
      activeFetchController = null;
    }
    isRequestInFlight = false;
    if (currentAudioEl) {
      try { currentAudioEl.pause(); currentAudioEl.src = ""; } catch (_) {}
      currentAudioEl = null;
    }
    activeEnvelope = null;
    if (currentObjUrl) {
      try { URL.revokeObjectURL(currentObjUrl); } catch (_) {}
      currentObjUrl = null;
    }
    playLevel = 0;
    setMouthViseme("closed_smile");
    echoLocked = false;
  }

  function finishSpeakingCycle(turnId) {
    if (turnId !== activeTurnId) return;
    clearPlaybackWatchdog();
    hideTapPlayBar();
    activeEnvelope = null;
    playLevel = 0;
    setMouthViseme("closed_smile");
    setTimeout(async function () {
      if (turnId !== activeTurnId) return;
      echoLocked = false;
      if (inCall && Date.now() >= cooldownUntilMs && !isRequestInFlight) {
        const okLive = await ensureMicReady();
        if (okLive && turnId === activeTurnId) startListeningCycle();
      } else {
        setStatus("idle", "រួចរាល់ — វាយសំណួរ ឬចុច 🎙️ និយាយ");
      }
    }, ECHO_COOLDOWN_MS);
  }

  function playSingleTurnAudio(audioB64, audioMime, turnId) {
    echoLocked = true;
    stopListeningQuietly();
    hideTapPlayBar();
    if (!audioB64) {
      finishSpeakingCycle(turnId);
      return;
    }
    try {
      const binStr = atob(audioB64);
      const bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
      const blob = new Blob([bytes], { type: audioMime || "audio/mpeg" });
      if (currentObjUrl) { try { URL.revokeObjectURL(currentObjUrl); } catch (_) {} }
      currentObjUrl = URL.createObjectURL(blob);

      // Extract decoupled 30Hz amplitude envelope asynchronously (NEVER blocks or hijacks <audio>!)
      extractAmplitudeEnvelope(bytes, turnId);

      // Native direct <audio> playback to OS/Telegram speaker (100% immune to suspended AudioContext!)
      const audio = new Audio(currentObjUrl);
      audio.volume = 1.0;
      audio.muted = false;
      audio.playsInline = true;
      audio.setAttribute("playsinline", "");
      currentAudioEl = audio;

      setStatus("speaking", "🗣️ កំពុងនិយាយ...");
      startPlaybackWatchdog(25000, turnId);
      audio.onloadedmetadata = function () {
        if (turnId !== activeTurnId) return;
        const d = Number(audio.duration);
        if (isFinite(d) && d > 0) startPlaybackWatchdog((d + 3) * 1000, turnId);
      };
      const doneAudio = function () {
        if (turnId !== activeTurnId) return;
        currentAudioEl = null;
        finishSpeakingCycle(turnId);
      };
      audio.onended = doneAudio;
      audio.onerror = doneAudio;
      audio.onstalled = doneAudio;
      audio.onabort = doneAudio;

      const playPromise = audio.play();
      if (playPromise && typeof playPromise.catch === "function") {
        playPromise.catch(function (err) {
          if (turnId !== activeTurnId) return;
          const errName = String((err && err.name) || "");
          // Browser autoplay block (`NotAllowedError`) -> show explicit 1-tap speaker button instead of silent failure!
          if (errName === "NotAllowedError" || errName === "AbortError" || true) {
            clearPlaybackWatchdog();
            pendingPlayTurnId = turnId;
            if (tapPlayBar) tapPlayBar.classList.add("visible");
            setStatus("idle", "🔇 ចុច «🔊 ចុចដើម្បីស្ដាប់សំឡេង» ដើម្បីបើកសំឡេង");
          }
        });
      }
    } catch (_) {
      finishSpeakingCycle(turnId);
    }
  }

  function handleTestSpeakerClick() {
    // Plays a short pleasant 0.45s native WAV chime directly via <audio> to verify Telegram speaker!
    try {
      const sr = 16000;
      const len = Math.floor(sr * 0.45);
      const samples = new Float32Array(len);
      for (let i = 0; i < len; i++) {
        const t = i / sr;
        const freq = t < 0.22 ? 523.25 : 659.25;
        const env = Math.sin(Math.PI * (t / 0.45)) * 0.45;
        samples[i] = Math.sin(2 * Math.PI * freq * t) * env;
      }
      const wavBuf = encodePcm16Wav(samples, sr);
      const url = URL.createObjectURL(new Blob([wavBuf], { type: "audio/wav" }));
      const a = new Audio(url);
      a.volume = 1.0;
      a.muted = false;
      a.playsInline = true;
      a.onended = function () { try { URL.revokeObjectURL(url); } catch (_) {} };
      a.play().then(function () {
        showTransientNotice("🔊 តេស្តសំឡេងជោគជ័យ — Speaker ដំណើរការល្អ!", 2500);
      }).catch(function (err) {
        showTransientNotice("⚠️ Speaker ត្រូវបានរារាំង៖ " + String((err && err.name) || "blocked"), 3000);
      });
    } catch (_) {
      showTransientNotice("⚠️ មិនអាចតេស្តសំឡេងបានទេ", 2500);
    }
  }

  function animateAvatar(now) {
    // 1) Natural Eye Blink (every 2.5 - 4.5s)
    if (now >= nextBlinkAt && blinkPhase === 0) blinkPhase = 1;
    if (blinkPhase === 1) {
      blinkVal += 0.24;
      if (blinkVal >= 1) { blinkVal = 1; blinkPhase = 2; }
    } else if (blinkPhase === 2) {
      blinkVal -= 0.18;
      if (blinkVal <= 0) {
        blinkVal = 0;
        blinkPhase = 0;
        nextBlinkAt = now + 2500 + Math.random() * 2000;
      }
    }

    // 2) Subtle Eye Saccades & State Gaze (thinking looks upward-right!)
    if (state === "thinking") {
      targetGazeX = 3.2;
      targetGazeY = -3.4;
    } else if (now >= nextSaccadeAt) {
      targetGazeX = (Math.random() - 0.5) * 4.2;
      targetGazeY = (Math.random() - 0.5) * 2.4;
      nextSaccadeAt = now + 1800 + Math.random() * 2200;
    }
    gazeX += (targetGazeX - gazeX) * 0.14;
    gazeY += (targetGazeY - gazeY) * 0.14;

    // 3) Decoupled 60fps Envelope / Cadence -> 5-Viseme Lip-Sync & Equalizer (NEVER mutes <audio>!)
    const bandHeights = [4, 4, 4, 4, 4, 4, 4];
    let nextViseme = "closed_smile";

    if (state === "speaking" && currentAudioEl && !currentAudioEl.paused) {
      const ct = Number(currentAudioEl.currentTime || 0);
      let rmsLvl = 0;
      if (activeEnvelope && activeEnvelope.length > 0) {
        const idx = Math.min(activeEnvelope.length - 1, Math.max(0, Math.floor(ct * 30)));
        rmsLvl = activeEnvelope[idx] || 0;
      } else {
        // Smooth natural speech cadence fallback when detached decode is unavailable
        const syll = Math.abs(Math.sin(ct * 11.5)) * (0.45 + 0.55 * Math.abs(Math.sin(ct * 4.3 + 0.6)));
        rmsLvl = Math.min(0.88, 0.12 + syll * 0.68);
      }
      playLevel += (rmsLvl - playLevel) * 0.42;

      const phase = Math.floor(ct * 7.5) % 4;
      if (playLevel < 0.08) {
        nextViseme = "closed_smile";
      } else if (playLevel < 0.19) {
        nextViseme = "small_open";
      } else if (playLevel > 0.52) {
        nextViseme = (phase === 1) ? "round_oo" : "wide_aa";
      } else if (phase === 2) {
        nextViseme = "teeth_ee";
      } else if (phase === 3) {
        nextViseme = "round_oo";
      } else {
        nextViseme = "wide_aa";
      }

      for (let b = 0; b < 7; b++) {
        const shape = 0.55 + 0.45 * Math.sin(ct * (9 + b * 1.9) + b * 1.1);
        bandHeights[b] = Math.round(4 + Math.min(1, playLevel * shape * 1.35) * 13);
      }
    } else if (state === "listening") {
      playLevel *= 0.85;
      for (let b = 0; b < 7; b++) {
        bandHeights[b] = Math.round(4 + (Math.sin(now * 0.006 + b * 0.8) * 0.5 + 0.5) * 5);
      }
    } else {
      playLevel *= 0.82;
    }

    for (let s = 0; s < vizSticks.length; s++) {
      vizSticks[s].style.height = bandHeights[s] + "px";
    }

    // 4) Halo glow pulse
    const pulse = 1 + playLevel * 0.18 + (state === "listening" ? 0.04 : 0);
    halo.style.transform = "scale(" + pulse.toFixed(3) + ")";
    halo.style.opacity = (0.4 + playLevel * 0.54).toFixed(2);
    haloRing.style.transform = "scale(" + (1 + playLevel * 0.07).toFixed(3) + ")";
    haloRing.style.opacity = (0.32 + playLevel * 0.62).toFixed(2);

    // 5) Expressive 2D Cartoon SVG Motion (Shoulders, Head, Eyes, Eyebrows, Blush & 5-Viseme Mouth)
    if (!hasCustomPhoto) {
      const breathY = Math.sin(now * 0.0022) * 2.2;
      avBody.setAttribute("transform", "translate(0," + breathY.toFixed(2) + ")");

      let headRot = Math.sin(now * 0.0014) * 1.4;
      let headY = breathY * 0.85;
      if (state === "listening") {
        headRot = 3.2 + Math.sin(now * 0.0026) * 1.6;
        headY += Math.sin(now * 0.0032) * 1.2;
      } else if (state === "thinking") {
        headRot = -4.2 + Math.sin(now * 0.0016) * 1.2;
        headY -= 1.5;
      } else if (state === "speaking") {
        const teasingBias = (emotion === "playful") ? -4.5 : 0;
        headRot = teasingBias + Math.sin(now * 0.0042) * (1.8 + playLevel * 3.8);
        headY += Math.sin(now * 0.0075) * (playLevel * 3.4);
      } else if (emotion === "playful") {
        headRot = -5.2 + Math.sin(now * 0.0022) * 1.8;
      }
      avHead.setAttribute("transform", "translate(0," + headY.toFixed(2) + ") rotate(" + headRot.toFixed(2) + " 140 175)");

      // Expressive eyes: Spooky/Serious stays focused (NEVER winks!), Playful wink (`emotion === "playful"`), Happy curved (`^ ^`)
      const isSeriousOrSpooky = (emotion === "spooky" || emotion === "serious");
      const showPlayfulEyes = (!isSeriousOrSpooky && emotion === "playful" && state !== "thinking");
      const showHappyEyes = (!isSeriousOrSpooky && !showPlayfulEyes && emotion === "happy" && state !== "thinking" && playLevel < 0.28);
      if (playfulEyesGroup) playfulEyesGroup.style.display = showPlayfulEyes ? "block" : "none";
      openEyesGroup.style.display = (showPlayfulEyes || showHappyEyes) ? "none" : "block";
      happyEyesGroup.style.display = showHappyEyes ? "block" : "none";

      if (!showHappyEyes && !showPlayfulEyes) {
        pupilL.setAttribute("transform", "translate(" + gazeX.toFixed(2) + "," + gazeY.toFixed(2) + ")");
        pupilR.setAttribute("transform", "translate(" + gazeX.toFixed(2) + "," + gazeY.toFixed(2) + ")");
        lidL.setAttribute("transform", "translate(0," + (114 * (1 - blinkVal)).toFixed(2) + ") scale(1," + blinkVal.toFixed(3) + ")");
        lidR.setAttribute("transform", "translate(0," + (114 * (1 - blinkVal)).toFixed(2) + ") scale(1," + blinkVal.toFixed(3) + ")");
      }

      // Eyebrow dynamics (furrowed serious/spooky, cheeky asymmetric raise for playful, raise while speaking, tilt while thinking)
      let browLY = 0, browRY = 0;
      if (isSeriousOrSpooky) {
        browLY = 2.4 - (playLevel * 1.4);
        browRY = 2.4 - (playLevel * 1.4);
      } else if (emotion === "playful" && state !== "thinking") {
        browLY = -4.2 - (playLevel * 3.0);
        browRY = 2.2 - (playLevel * 1.8);
      } else if (state === "speaking") {
        browLY = -(playLevel * 5.2);
        browRY = -(playLevel * 5.2);
      } else if (state === "thinking") {
        browLY = -2.8;
        browRY = 1.6;
      } else if (state === "listening") {
        browLY = -1.8;
        browRY = -1.8;
      }
      browL.setAttribute("transform", "translate(0," + browLY.toFixed(2) + ")");
      browR.setAttribute("transform", "translate(0," + browRY.toFixed(2) + ")");

      // Cheek blush warmth
      const blushOp = isSeriousOrSpooky ? "0.32" : ((emotion === "happy" || emotion === "playful") ? "0.92" : "0.62");
      blushL.setAttribute("opacity", blushOp);
      blushR.setAttribute("opacity", blushOp);

      // 5-Viseme lip-sync + cheeky smirk when playful at rest (NEVER smirk during spooky/serious!)
      const finalViseme = (!isSeriousOrSpooky && emotion === "playful" && nextViseme === "closed_smile") ? "smirk" : nextViseme;
      setMouthViseme(finalViseme);
    }

    requestAnimationFrame(animateAvatar);
  }

  // -------------------------------------------------------------------------
  // Realistic Adaptive Auto-VAD (0.014..0.045) + Pre-Roll + PTT 100% Bypass
  // -------------------------------------------------------------------------
  function getCurrentStartGate() {
    return Math.min(VAD_THRESH_MAX, Math.max(VAD_THRESH_MIN, noiseFloor * VAD_NOISE_MULT + VAD_NOISE_OFFSET));
  }

  function updateMicMeterUI(rms, threshold) {
    if (!micMeterFill || !micMeterGate || !micMeterLabel) return;
    const gate = threshold || VAD_THRESH_MIN;
    const scaleMax = 0.10;
    const pct = Math.min(100, Math.max(0, Math.round((rms / scaleMax) * 100)));
    const gatePct = Math.min(92, Math.max(10, Math.round((gate / scaleMax) * 100)));
    const active = rms > gate;
    micMeterFill.style.width = pct + "%";
    micMeterGate.style.left = gatePct + "%";
    micMeterFill.classList.toggle("voice-active", active);
    micMeterLabel.classList.toggle("voice-active", active);
    micMeterLabel.textContent = isCalibratingMic ? "សម្រប..." : (active ? "ចាប់សំឡេង" : "ស្ងាត់");
  }

  function startMicMeterLoop() {
    if (meterRaf) cancelAnimationFrame(meterRaf);
    function sampleMeter() {
      if (!micStream || !vadAnalyser) {
        updateMicMeterUI(0, VAD_THRESH_MIN);
        meterRaf = 0;
        return;
      }
      const buf = new Float32Array(vadAnalyser.fftSize);
      vadAnalyser.getFloatTimeDomainData(buf);
      let sumSq = 0;
      for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
      const rms = Math.sqrt(sumSq / buf.length);
      updateMicMeterUI(echoLocked ? 0 : rms, getCurrentStartGate());
      meterRaf = requestAnimationFrame(sampleMeter);
    }
    meterRaf = requestAnimationFrame(sampleMeter);
  }

  function stopListeningQuietly() {
    if (calibRaf) { cancelAnimationFrame(calibRaf); calibRaf = 0; }
    isCalibratingMic = false;
    if (vadRaf) { cancelAnimationFrame(vadRaf); vadRaf = 0; }
    if (speechRec) {
      try { speechRec.onend = null; speechRec.onerror = null; speechRec.onresult = null; speechRec.abort(); } catch (_) {}
      speechRec = null;
    }
    isRecordingPcm = false;
    pcmActiveChunks = [];
    speechDetected = false;
    activeStreakStartAt = 0;
    pttRecording = false;
    updateCallButtonUI();
  }

  async function ensureMicReady() {
    if (micStream) {
      const tracks = micStream.getAudioTracks ? micStream.getAudioTracks() : [];
      const isLive = tracks.length > 0 && tracks[0].readyState === "live";
      if (isLive && vadAnalyser && pcmProcessor) {
        if (vadAudioCtx && vadAudioCtx.state === "suspended") {
          try { vadAudioCtx.resume(); } catch (_) {}
        }
        if (!meterRaf) startMicMeterLoop();
        return true;
      }
      try { micStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      micStream = null;
      if (pcmProcessor) { try { pcmProcessor.disconnect(); } catch (_) {} pcmProcessor = null; }
      if (pcmSilentGain) { try { pcmSilentGain.disconnect(); } catch (_) {} pcmSilentGain = null; }
      if (vadAudioCtx) {
        try { vadAudioCtx.close(); } catch (_) {}
        vadAudioCtx = null;
        vadAnalyser = null;
      }
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showNotice("Browser នេះមិនគាំទ្រមីក្រូហ្វូនទេ — សូមវាយសំណួរក្នុងប្រអប់ខាងក្រោមជំនួស។");
      return false;
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      const AC = window.AudioContext || window.webkitAudioContext;
      vadAudioCtx = new AC();
      const src = vadAudioCtx.createMediaStreamSource(micStream);
      vadAnalyser = vadAudioCtx.createAnalyser();
      vadAnalyser.fftSize = 2048;
      src.connect(vadAnalyser);

      // Clean 16kHz Mono PCM Ring Buffer (REAL 350ms pre-roll, ZERO WebM header corruption!)
      pcmProcessor = vadAudioCtx.createScriptProcessor(2048, 1, 1);
      pcmSilentGain = vadAudioCtx.createGain();
      pcmSilentGain.gain.value = 0;
      const maxPreRollSamples = Math.round((PCM_TARGET_RATE * PRE_ROLL_MS) / 1000);
      pcmProcessor.onaudioprocess = function (ev) {
        if (!inCall || echoLocked || isRequestInFlight || isCalibratingMic) return;
        const input = ev.inputBuffer.getChannelData(0);
        const ds = downsampleTo16k(input, vadAudioCtx ? vadAudioCtx.sampleRate : 48000);
        if (isRecordingPcm) {
          pcmActiveChunks.push(ds);
        } else {
          pcmPreRollChunks.push(ds);
          pcmPreRollSamples += ds.length;
          while (pcmPreRollSamples > maxPreRollSamples && pcmPreRollChunks.length > 1) {
            const dropped = pcmPreRollChunks.shift();
            pcmPreRollSamples -= dropped.length;
          }
        }
      };
      src.connect(pcmProcessor);
      pcmProcessor.connect(pcmSilentGain);
      pcmSilentGain.connect(vadAudioCtx.destination);

      startMicMeterLoop();
      return true;
    } catch (_) {
      showNotice("មិនអាចបើកមីក្រូហ្វូនបានទេ — សូមអនុញ្ញាត Microphone ឬវាយសំណួរខាងក្រោម។");
      return false;
    }
  }

  async function startCall() {
    // ZERO API calls on Start Call! Calibrate ambient noiseFloor for 1500ms with ZERO recording!
    ensurePlayAudioCtx();
    showNotice("");
    clearCooldown();
    const okMic = await ensureMicReady();
    if (!okMic) return;

    stopListeningQuietly();
    inCall = true;
    echoLocked = false;
    isCalibratingMic = true;
    noiseSamples = [];
    noiseFloor = 0.006;
    updateCallButtonUI();
    setSubtitle("សួស្ដី! សូមនិយាយមក ខ្ញុំកំពុងស្ដាប់...");
    setStatus("listening", "🎚️ កំពុងសម្របមីក្រូហ្វូន...");

    const calibStart = performance.now();
    function runCalibStep() {
      if (!inCall || micMode !== "auto" || !vadAnalyser) {
        isCalibratingMic = false;
        calibRaf = 0;
        return;
      }
      const buf = new Float32Array(vadAnalyser.fftSize);
      vadAnalyser.getFloatTimeDomainData(buf);
      let sumSq = 0;
      for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
      const rms = Math.sqrt(sumSq / buf.length);
      if (performance.now() - calibStart >= 300) {
        noiseSamples.push(rms);
      }
      if (performance.now() - calibStart < MIC_CALIB_MS) {
        calibRaf = requestAnimationFrame(runCalibStep);
        return;
      }
      calibRaf = 0;
      isCalibratingMic = false;
      if (noiseSamples.length > 0) {
        let s = 0;
        for (let j = 0; j < noiseSamples.length; j++) s += noiseSamples[j];
        noiseFloor = Math.min(0.025, Math.max(0.003, (s / noiseSamples.length) * 1.1));
      }
      if (inCall && micMode === "auto" && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
        startListeningCycle();
      }
    }
    calibRaf = requestAnimationFrame(runCalibStep);
  }

  function endCall() {
    inCall = false;
    clearCooldown();
    interruptPlayback();
    stopListeningQuietly();
    if (meterRaf) { cancelAnimationFrame(meterRaf); meterRaf = 0; }
    if (micStream) {
      try { micStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      micStream = null;
    }
    if (pcmProcessor) { try { pcmProcessor.disconnect(); } catch (_) {} pcmProcessor = null; }
    if (pcmSilentGain) { try { pcmSilentGain.disconnect(); } catch (_) {} pcmSilentGain = null; }
    pcmPreRollChunks = [];
    pcmPreRollSamples = 0;
    pcmActiveChunks = [];
    if (vadAudioCtx) {
      try { vadAudioCtx.close(); } catch (_) {}
      vadAudioCtx = null;
      vadAnalyser = null;
    }
    updateMicMeterUI(0, VAD_THRESH_MIN);
    updateCallButtonUI();
    setStatus("idle", "បានបិទមីក្រូហ្វូន — អាចវាយសំណួរ ឬចុច 🎙️");
  }

  function startBrowserSttCycle() {
    if (!SpeechRecCtor || browserSttFailed) return false;
    try {
      const rec = new SpeechRecCtor();
      rec.lang = "km-KH";
      rec.interimResults = true;
      rec.continuous = false;
      rec.maxAlternatives = 1;
      let finalTranscript = "";

      rec.onresult = function (ev) {
        let interim = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const t = String(ev.results[i][0].transcript || "").trim();
          if (ev.results[i].isFinal) finalTranscript = (finalTranscript + " " + t).trim();
          else interim = (interim + " " + t).trim();
        }
        if (interim || finalTranscript) setHeardText(finalTranscript || interim);
      };

      rec.onerror = function (ev) {
        const errName = String((ev && ev.error) || "");
        speechRec = null;
        if (errName === "no-speech" || errName === "aborted" || !errName) {
          if (inCall && micMode === "auto" && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
            setTimeout(startListeningCycle, 300);
          }
          return;
        }
        browserSttFailed = true;
        if (inCall && micMode === "auto" && !echoLocked && !isRequestInFlight && Date.now() >= cooldownUntilMs) {
          startIdleVadMonitor();
        }
      };

      rec.onend = function () {
        speechRec = null;
        if (!inCall || micMode !== "auto" || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
        const spoken = finalTranscript.trim();
        const realWords = spoken.replace(/[\s.។,!?…\-]+/g, "");
        if (spoken.length >= 2 && realWords.length >= 2) executeSingleTurn({ text: spoken });
        else setTimeout(startListeningCycle, 300);
      };

      speechRec = rec;
      rec.start();
      setStatus("listening", "👂 កំពុងស្ដាប់...");
      return true;
    } catch (_) {
      browserSttFailed = true;
      return false;
    }
  }

  function startListeningCycle() {
    if (!inCall || micMode !== "auto" || echoLocked || isRequestInFlight || isCalibratingMic || Date.now() < cooldownUntilMs) return;
    stopListeningQuietly();
    // Always prefer compact 16kbps Opus audio -> Server AI STT (`USE_BROWSER_STT = false`) for accurate Khmer!
    if (USE_BROWSER_STT && SpeechRecCtor && !browserSttFailed) {
      if (startBrowserSttCycle()) return;
    }
    startIdleVadMonitor();
  }

  function startIdleVadMonitor() {
    if (!inCall || micMode !== "auto" || !micStream || !vadAnalyser || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    stopListeningQuietly();
    activeStreakStartAt = 0;
    peakRms = 0;
    speechDurationMs = 0;
    setStatus("listening", "👂 កំពុងស្ដាប់...");

    function monitorLoop() {
      if (!inCall || !vadAnalyser || echoLocked || isRequestInFlight || isRecordingPcm) {
        vadRaf = 0;
        return;
      }
      const buf = new Float32Array(vadAnalyser.fftSize);
      vadAnalyser.getFloatTimeDomainData(buf);
      let sumSq = 0;
      for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
      const rms = Math.sqrt(sumSq / buf.length);
      const now = performance.now();
      const startGate = getCurrentStartGate();

      preRollRmsRing.push({ ts: now, rms: rms });
      while (preRollRmsRing.length > 0 && now - preRollRmsRing[0].ts > PRE_ROLL_MS) {
        preRollRmsRing.shift();
      }

      if (rms > startGate) {
        if (rms > peakRms) peakRms = rms;
        if (!activeStreakStartAt) activeStreakStartAt = now;
        const streakMs = now - activeStreakStartAt;
        if (streakMs >= VAD_TRIGGER_MS) {
          vadRaf = 0;
          let preActiveMs = 0;
          for (let k = 0; k < preRollRmsRing.length; k++) {
            if (preRollRmsRing[k].rms > startGate * 0.7) preActiveMs += 16;
          }
          startActiveSpeechRecording(Math.max(streakMs, Math.min(PRE_ROLL_MS, preActiveMs)), peakRms);
          return;
        }
      } else {
        activeStreakStartAt = 0;
        peakRms = 0;
        noiseFloor = Math.min(0.025, Math.max(0.003, noiseFloor * 0.985 + rms * 0.015));
      }
      vadRaf = requestAnimationFrame(monitorLoop);
    }
    vadRaf = requestAnimationFrame(monitorLoop);
  }

  function trimTrailingPcmSilence(samples, sampleRate, gate) {
    // Cuts trailing silence tail (`~1.1s`) down to a crisp 160ms tail so WAV uploads 2x faster (`~35-55KB`)!
    const sr = sampleRate || PCM_TARGET_RATE;
    const frameLen = Math.max(160, Math.floor(sr * 0.02)); // 20ms frame
    const tailKeep = Math.floor(sr * 0.16);                // keep 160ms natural fade tail
    const minKeep = Math.floor(sr * 0.35);
    if (!samples || samples.length <= minKeep + tailKeep) return samples;
    const silenceThresh = Math.max(0.008, (gate || VAD_THRESH_MIN) * 0.65);
    let lastActiveEnd = samples.length;
    for (let end = samples.length; end >= frameLen; end -= frameLen) {
      let sq = 0;
      const start = Math.max(0, end - frameLen);
      for (let i = start; i < end; i++) sq += samples[i] * samples[i];
      const rms = Math.sqrt(sq / Math.max(1, end - start));
      if (rms >= silenceThresh) {
        lastActiveEnd = Math.min(samples.length, end + tailKeep);
        break;
      }
      lastActiveEnd = start;
    }
    const finalLen = Math.max(Math.min(samples.length, minKeep), Math.min(samples.length, lastActiveEnd));
    return finalLen < samples.length ? samples.subarray(0, finalLen) : samples;
  }

  function finalizePcmWavRecording() {
    isRecordingPcm = false;
    const chunks = pcmActiveChunks.slice();
    pcmActiveChunks = [];
    pcmPreRollChunks = [];
    pcmPreRollSamples = 0;
    const dur = speechDurationMs;
    const pk = peakRms;
    const gate = getCurrentStartGate();
    if (!inCall || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;

    let totalSamples = 0;
    for (let i = 0; i < chunks.length; i++) totalSamples += chunks[i].length;
    const merged = new Float32Array(totalSamples);
    let pos = 0;
    for (let j = 0; j < chunks.length; j++) {
      merged.set(chunks[j], pos);
      pos += chunks[j].length;
    }
    const trimmed = trimTrailingPcmSilence(merged, PCM_TARGET_RATE, gate);
    const wavBuf = encodePcm16Wav(trimmed, PCM_TARGET_RATE);
    const audioBlob = new Blob([wavBuf], { type: "audio/wav" });
    const okSpeech = (dur >= MIN_SPEECH_MS && pk >= gate * 0.85 && audioBlob.size >= MIN_AUDIO_BYTES);
    lastMicDebug = "wav rms=" + pk.toFixed(3) + " / thresh=" + gate.toFixed(3) + " / blob=" + audioBlob.size + "B / sent=" + (okSpeech ? "yes" : "no");
    if (!okSpeech) {
      showTransientNotice("🔇 សំឡេងតិចពេក — សាកនិយាយឱ្យជិតមីក្រូហ្វូន ឬវាយសំណួរខាងក្រោម", 2000);
      startIdleVadMonitor();
      return;
    }
    setStatus("thinking", "📤 កំពុងផ្ញើទៅ AI...");
    sendAudioTurn(audioBlob, "audio/wav");
  }

  function startActiveSpeechRecording(initialSpeechMs, initialPeakRms) {
    if (!inCall || !micStream || echoLocked || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    // Start active PCM WAV capture prepending REAL 350ms PCM pre-roll (0 lost opening syllables!)
    pcmActiveChunks = pcmPreRollChunks.slice();
    pcmPreRollChunks = [];
    pcmPreRollSamples = 0;
    isRecordingPcm = true;
    speechDetected = true;
    speechDurationMs = Math.max(0, initialSpeechMs || 0);
    peakRms = Math.max(0, initialPeakRms || 0);
    recordStartedAt = performance.now();
    lastVoiceAt = recordStartedAt;
    lastVadFrameAt = recordStartedAt;

    setStatus("listening", "🎙️ កំពុងស្ដាប់អ្នកនិយាយ...");
    runActiveRecordLoop();
  }

  function runActiveRecordLoop() {
    if (!inCall || !vadAnalyser || !isRecordingPcm || echoLocked || isRequestInFlight) return;
    const buf = new Float32Array(vadAnalyser.fftSize);
    vadAnalyser.getFloatTimeDomainData(buf);
    let sumSq = 0;
    for (let i = 0; i < buf.length; i++) sumSq += buf[i] * buf[i];
    const rms = Math.sqrt(sumSq / buf.length);
    const now = performance.now();
    const dt = Math.min(120, Math.max(0, now - lastVadFrameAt));
    lastVadFrameAt = now;

    const gate = getCurrentStartGate();
    if (rms > gate) {
      if (rms > peakRms) peakRms = rms;
      speechDurationMs += dt;
      lastVoiceAt = now;
      if (statusText.textContent !== "🎙️ កំពុងស្ដាប់អ្នកនិយាយ...") {
        setStatus("listening", "🎙️ កំពុងស្ដាប់អ្នកនិយាយ...");
      }
    }

    const silenceFor = now - lastVoiceAt;
    const totalFor = now - recordStartedAt;
    if (silenceFor >= SILENCE_SEND_MS || totalFor >= MAX_UTTERANCE_MS) {
      vadRaf = 0;
      finalizePcmWavRecording();
      return;
    }
    if (silenceFor >= 350) {
      const remSec = Math.max(0.1, (SILENCE_SEND_MS - silenceFor) / 1000).toFixed(1);
      setStatus("listening", "⏳ ផ្ញើក្នុង " + remSec + "s...");
    }
    vadRaf = requestAnimationFrame(runActiveRecordLoop);
  }

  function sendAudioTurn(blob, mime) {
    setStatus("thinking", "📤 កំពុងផ្ញើទៅ AI...");
    const reader = new FileReader();
    reader.onloadend = function () {
      const dataUrl = String(reader.result || "");
      const b64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
      if (!b64) {
        showTransientNotice("🔇 សំឡេងតិចពេក — សាកនិយាយម្ដងទៀត ឬវាយសំណួរខាងក្រោម", 2000);
        if (inCall) startListeningCycle();
        else setStatus("idle", "រួចរាល់ — វាយសំណួរ ឬចុច 🎙️ និយាយ");
        return;
      }
      executeSingleTurn({ audio_base64: b64, audio_mime: mime });
    };
    reader.readAsDataURL(blob);
  }

  // -------------------------------------------------------------------------
  // Independent Camera PiP Stream (`📷`) + JPEG Frame Capture (`<= 120KB`) for AI Vision
  // -------------------------------------------------------------------------
  function stopCameraStream() {
    cameraEnabled = false;
    if (cameraStream) {
      try { cameraStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      cameraStream = null;
    }
    if (cameraVideo) {
      try { cameraVideo.srcObject = null; } catch (_) {}
    }
    if (cameraPip) cameraPip.classList.remove("open");
    if (btnCamera) btnCamera.classList.remove("cam-active");
  }

  async function startCameraStream(facing) {
    const targetFacing = (facing === "environment") ? "environment" : "user";
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showNotice("⚠️ សូមអនុញ្ញាតសិទ្ធិប្រើកាំមេរ៉ាក្នុង Telegram");
      return false;
    }
    if (cameraStream) {
      try { cameraStream.getTracks().forEach(function (t) { t.stop(); }); } catch (_) {}
      cameraStream = null;
    }
    try {
      cameraStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: targetFacing, width: { ideal: 640 }, height: { ideal: 480 } },
        audio: false,
      });
      cameraFacing = targetFacing;
      cameraEnabled = true;
      if (cameraVideo) {
        cameraVideo.srcObject = cameraStream;
        cameraVideo.classList.toggle("mirror", cameraFacing === "user");
        try { await cameraVideo.play(); } catch (_) {}
      }
      if (cameraPip) cameraPip.classList.add("open");
      if (btnCamera) btnCamera.classList.add("cam-active");
      showNotice("");
      return true;
    } catch (_) {
      stopCameraStream();
      showNotice("⚠️ សូមអនុញ្ញាតសិទ្ធិប្រើកាំមេរ៉ាក្នុង Telegram");
      return false;
    }
  }

  async function toggleCamera() {
    if (cameraEnabled) stopCameraStream();
    else await startCameraStream(cameraFacing);
  }

  async function flipCameraFacing() {
    const nextFacing = (cameraFacing === "user") ? "environment" : "user";
    await startCameraStream(nextFacing);
  }

  function captureCameraFrame() {
    if (!cameraEnabled || !cameraStream || !cameraVideo) return null;
    const vw = cameraVideo.videoWidth || 0;
    const vh = cameraVideo.videoHeight || 0;
    if (cameraVideo.readyState < 2 || vw < 16 || vh < 16) return null;
    try {
      const scale = Math.min(1, CAMERA_MAX_WIDTH / vw);
      const cw = Math.max(64, Math.round(vw * scale));
      const ch = Math.max(64, Math.round(vh * scale));
      const c = document.createElement("canvas");
      c.width = cw;
      c.height = ch;
      const ctx = c.getContext("2d");
      ctx.drawImage(cameraVideo, 0, 0, cw, ch);
      let dataUrl = c.toDataURL("image/jpeg", 0.70);
      let b64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
      if ((b64.length * 3) / 4 > CAMERA_MAX_JPEG_BYTES) {
        dataUrl = c.toDataURL("image/jpeg", 0.52);
        b64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
      }
      if (!b64 || (b64.length * 3) / 4 > CAMERA_MAX_JPEG_BYTES) return null;
      return { image_base64: b64, image_mime: "image/jpeg" };
    } catch (_) {
      return null;
    }
  }

  async function executeSingleTurn(payloadPart) {
    if (isRequestInFlight) return;
    if (Date.now() < cooldownUntilMs) return;

    isRequestInFlight = true;
    const turnId = ++activeTurnId;
    echoLocked = true;
    clearCooldown();
    stopListeningQuietly();
    if (payloadPart && payloadPart.text) {
      setHeardText(payloadPart.text);
    }
    setStatus("thinking", cameraEnabled ? "👁️ កំពុងមើល & គិត..." : "💭 AI កំពុងគិត...");

    const camSnap = captureCameraFrame();
    const bodyObj = Object.assign({
      gender: gender,
      voice_mode: voiceMode,
      voice_name: selectedVoiceByGender[gender] || "",
      history: history.slice(-4),
    }, camSnap || {}, payloadPart);

    const ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
    activeFetchController = ctrl;
    const fetchTimer = setTimeout(function () {
      if (ctrl) { try { ctrl.abort(); } catch (_) {} }
    }, TURN_TIMEOUT_MS);

    try {
      const resp = await fetch("/api/live/turn", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": getInitDataHeader(),
        },
        body: JSON.stringify(bodyObj),
        signal: ctrl ? ctrl.signal : undefined,
      });
      clearTimeout(fetchTimer);
      if (activeFetchController === ctrl) activeFetchController = null;
      const data = await resp.json().catch(function () { return {}; });
      if (turnId !== activeTurnId) return;
      isRequestInFlight = false;

      if (resp.ok && data.ok && data.no_speech) {
        echoLocked = false;
        clearCooldown();
        showNotice("");
        if (inCall) startListeningCycle();
        else setStatus("idle", "រួចរាល់ — វាយសំណួរ ឬចុច 🎙️ និយាយ");
        return;
      }

      if (!resp.ok || !data.ok) {
        const errKind = String(data.error_kind || (resp.status === 429 ? "rpm" : "upstream"));
        const retrySec = Math.max(10, parseInt(data.retry_after_sec || (errKind === "daily_quota" ? 60 : 15), 10) || 15);
        const errMsg = data.error || ("⚠️ ការតភ្ជាប់យឺត (HTTP " + resp.status + ") — សូមនិយាយម្ដងទៀត!");
        echoLocked = false;
        startSingleCountdown(retrySec, errMsg, errKind, payloadPart);
        return;
      }

      lastFailedPayload = null;
      emotion = String(data.emotion || "calm");
      const cleanHeard = stripDisplayTimestamps(data.user_transcript || (payloadPart && payloadPart.text) || "");
      if (cleanHeard) {
        setHeardText(cleanHeard);
        history.push({ role: "user", text: cleanHeard });
        appendDrawerMessage("user", cleanHeard);
      }
      const cleanAiReply = stripDisplayTimestamps(data.reply_text || "");
      if (cleanAiReply) {
        history.push({ role: "model", text: cleanAiReply });
        appendDrawerMessage("ai", cleanAiReply);
        setSubtitle("🤖 AI៖ " + cleanAiReply);
      }
      if (history.length > 8) history = history.slice(-8);

      showNotice("");
      setLatencyBadge(data.latency_ms || 0, (data.timings && data.timings.summary) ? data.timings.summary : "", data.tts_badge || "");
      playSingleTurnAudio(data.audio_base64, data.audio_mime, turnId);
    } catch (err) {
      clearTimeout(fetchTimer);
      if (activeFetchController === ctrl) activeFetchController = null;
      if (turnId !== activeTurnId) return;
      isRequestInFlight = false;
      echoLocked = false;
      const isAbort = err && err.name === "AbortError";
      if (isAbort) {
        showNotice("⏳ ការឆ្លើយតបលើសពេលកំណត់ — ប្រព័ន្ធបានស្ដារឡើងវិញដោយស្វ័យប្រវត្តិ!");
        if (micMode === "auto" && inCall) startListeningCycle();
        else setStatus("idle", "👂 រួចរាល់ — សូមសាកម្ដងទៀត");
        return;
      }
      startSingleCountdown(10, "⚠️ ការតភ្ជាប់យឺត (network) — សូមនិយាយម្ដងទៀត!", "network", payloadPart);
    }
  }

  // -------------------------------------------------------------------------
  // Optional Custom Photo Upload & Reset Back to Animated 2D Cartoon Avatar
  // -------------------------------------------------------------------------
  function handleFileUpload(file) {
    if (!file || !file.type || !file.type.startsWith("image/")) {
      showNotice("សូមជ្រើសឯកសាររូបភាព JPG/PNG/WebP ប៉ុណ្ណោះ។");
      return;
    }
    const targetG = gender;
    const reader = new FileReader();
    reader.onload = function (ev) {
      const img = new Image();
      img.onload = function () {
        const maxSide = 512;
        const scale = Math.min(1, maxSide / Math.max(img.width || 1, img.height || 1));
        const cw = Math.max(64, Math.round(img.width * scale));
        const ch = Math.max(64, Math.round(img.height * scale));
        const c = document.createElement("canvas");
        c.width = cw; c.height = ch;
        c.getContext("2d").drawImage(img, 0, 0, cw, ch);
        const compressed = c.toDataURL("image/jpeg", 0.85);
        try { localStorage.setItem(AVATAR_STORAGE_KEYS[targetG], compressed); } catch (_) {}
        if (gender === targetG) applyAvatarDisplay();
      };
      img.src = String(ev.target.result || "");
    };
    reader.readAsDataURL(file);
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------
  btnMale.addEventListener("click", function () { switchGender("male"); });
  btnFemale.addEventListener("click", function () { switchGender("female"); });
  btnCamera.addEventListener("click", toggleCamera);
  btnCameraFlip.addEventListener("click", flipCameraFacing);
  btnCameraClose.addEventListener("click", stopCameraStream);
  btnDiag.addEventListener("click", openDiagModal);
  btnCloseDiag.addEventListener("click", closeAllOverlays);
  btnTestSpeaker.addEventListener("click", handleTestSpeakerClick);
  btnProbeApi.addEventListener("click", handleProbeApiClick);
  btnClearCooldown.addEventListener("click", handleClearCooldownClick);

  btnTapPlayAudio.addEventListener("click", function () {
    const tid = pendingPlayTurnId;
    hideTapPlayBar();
    if (!currentAudioEl || !tid || tid !== activeTurnId) return;
    setStatus("speaking", "🗣️ កំពុងនិយាយ...");
    startPlaybackWatchdog(25000, tid);
    currentAudioEl.play().catch(function () {
      finishSpeakingCycle(tid);
    });
  });

  btnVoiceFast.addEventListener("click", function () {
    if (voiceMode === "fast") return;
    voiceMode = "fast";
    savePrefs();
    applyModeUI();
  });
  btnVoiceStudio.addEventListener("click", function () {
    if (voiceMode === "studio") return;
    voiceMode = "studio";
    savePrefs();
    applyModeUI();
  });

  function submitMainText() {
    const txt = (mainTextInput.value || "").trim();
    if (!txt || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    mainTextInput.value = "";
    ensurePlayAudioCtx();
    interruptPlayback();
    stopListeningQuietly();
    executeSingleTurn({ text: txt });
  }
  btnMainSend.addEventListener("click", submitMainText);
  mainTextInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); submitMainText(); }
  });

  btnCall.addEventListener("click", function () {
    if (inCall) endCall(); else startCall();
  });

  btnManualRetry.addEventListener("click", function () {
    if (Date.now() < cooldownUntilMs || isRequestInFlight) return;
    clearCooldown();
    if (lastFailedPayload) {
      const retryPayload = lastFailedPayload;
      lastFailedPayload = null;
      executeSingleTurn(retryPayload);
    } else if (micMode === "auto" && inCall) {
      startListeningCycle();
    }
  });

  avatarWrap.addEventListener("click", function () {
    if (state === "speaking" || state === "thinking") {
      interruptPlayback();
      if (micMode === "auto" && inCall && Date.now() >= cooldownUntilMs) startListeningCycle();
      else setStatus("idle", "បានផ្អាក — រួចរាល់");
    }
  });

  btnUpload.addEventListener("click", function () { avatarFile.click(); });
  avatarFile.addEventListener("change", function (e) {
    const f = e.target.files && e.target.files[0];
    avatarFile.value = "";
    handleFileUpload(f);
  });

  btnResetPhoto.addEventListener("click", function () {
    try { localStorage.removeItem(AVATAR_STORAGE_KEYS[gender]); } catch (_) {}
    applyAvatarDisplay();
    showNotice("");
  });

  btnDrawer.addEventListener("click", function () {
    diagModal.classList.remove("open");
    drawerBackdrop.classList.add("open");
    historyDrawer.classList.add("open");
  });
  btnCloseDrawer.addEventListener("click", closeAllOverlays);
  drawerBackdrop.addEventListener("click", closeAllOverlays);

  function submitDrawerText() {
    const txt = (drawerInput.value || "").trim();
    if (!txt || isRequestInFlight || Date.now() < cooldownUntilMs) return;
    drawerInput.value = "";
    closeAllOverlays();
    ensurePlayAudioCtx();
    interruptPlayback();
    executeSingleTurn({ text: txt });
  }
  drawerSend.addEventListener("click", submitDrawerText);
  drawerInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); submitDrawerText(); }
  });

  window.addEventListener("pagehide", stopCameraStream);

  loadPrefs();
  document.body.setAttribute("data-gender", gender);
  btnMale.classList.toggle("active", gender === "male");
  btnFemale.classList.toggle("active", gender === "female");
  applyModeUI();
  applyAvatarDisplay();
  requestAnimationFrame(animateAvatar);
})();
</script>
</body>
</html>"""
