# មគ្គុទ្ទេសក៍ដំឡើង Voice-Controlled Windows Desktop AI Agent (`/pc`)

ប្រព័ន្ធនេះអនុញ្ញាតឱ្យម្ចាស់កុំព្យូទ័រផ្ញើ **Voice Note ភាសាខ្មែរ/អង់គ្លេស** ឬអក្សរចូល Telegram Bot (`/pc`) ដើម្បីបញ្ជាកុំព្យូទ័រ Windows ដោយសុវត្ថិភាពខ្ពស់បំផុត។

---

## ១. ការកំណត់ Environment Variables នៅលើ Vercel (Cloud Bot)

ចូលទៅ **Vercel Dashboard > Project Settings > Environment Variables** រួចបន្ថែម៖
1. `PC_OWNER_TELEGRAM_ID` = Telegram User ID របស់អ្នក (វាយ `/myid` ក្នុង Bot ដើម្បីមើល)
2. `PC_AGENT_SECRET` = ពាក្យសម្ងាត់ចៃដន្យវែង (`32+` តួអក្សរ) — **ត្រូវដាក់ឱ្យដូចគ្នាបេះបិទនឹង `pc_agent\.env`**
3. **Upstash Redis / Vercel KV** (`KV_REST_API_URL` & `KV_REST_API_TOKEN` ឬ `UPSTASH_REDIS_REST_URL` & `UPSTASH_REDIS_REST_TOKEN`) សម្រាប់ Queue (ប្រើ Smart Adaptive Polling 5s Idle / 1.5s Active ដើម្បីសន្សំកូតា Free Tier 500K/ខែ)។

*(ជម្រើសបម្រុង៖ បើមិនប្រើ Upstash ក៏អាចប្រើ `PC_QUEUE_BACKEND=cloudflare_kv` ឬ `firestore` បានដែរ)*

---

## ២. ការដំឡើងនៅលើកុំព្យូទ័រ Windows (`pc_agent\`)

១. បើក Command Prompt / PowerShell ក្នុង Folder `C:\Users\PC\DARA\pc_agent` រួចដំឡើង Libraries៖
```bat
pip install -r requirements_pc_agent.txt
```

២. ចម្លង `.env.example` ទៅជា `.env`៖
```bat
copy .env.example .env
```
រួចបំពេញព័ត៌មានពិតក្នុង `pc_agent\.env` (`BOT_BASE_URL`, `PC_AGENT_SECRET`, `TELEGRAM_BOT_TOKEN`, `PC_OWNER_TELEGRAM_ID`, `GEMINI_API_KEY`)។

---

## ៣. ការតេស្ដសុវត្ថិភាពមុនប្រើពិត (`--dry-run`)

ចុច ២ ដងលើ **`start_pc_agent_dryrun.bat`** (ឬរត់ `python pc_agent.py --dry-run`)៖
- Agent នឹងថតអេក្រង់ + ឱ្យ Gemini វិភាគ + គូររង្វង់ក្រហមចំចំណុច `(x, y)` ផ្ញើមក Telegram **ដោយមិនចុច Mouse ឬវាយអក្សរពិតឡើយ**។

ពេលប្រាកដថាត្រឹមត្រូវហើយ ចុច ២ ដងលើ **`start_pc_agent.bat`** ដើម្បីដំណើរការពេញលេញ!

---

## ៤. ពាក្យបញ្ជាក្នុង Telegram និងប្រព័ន្ធសុវត្ថិភាព ៤ ស្រទាប់

- **`/pc` + Voice Note** (ឬ `/pc បើក Chrome រួចស្វែងរក...`) ៖ បញ្ជាការងារ ១ ជំហាន ឬច្រើនជំហាន
- **`/pc_screen`** ៖ ថតអេក្រង់ភ្លាមៗ
- **`/pc_status`** ៖ មើលស្ថានភាព Online/Offline និងជំហានការងារ
- **`/pc_stop`** ៖ Emergency Abort បញ្ឈប់ភ្នាក់ងារភ្លាមៗ
- **`/pc_pause` / `/pc_resume`** ៖ បិទ/បើកការទទួលបញ្ជាពីចម្ងាយ
- **`/pc_continue`** ៖ បន្តការងារពី Auto-Checkpoint ឬ Session ចុងក្រោយ (`+15 ជំហាន`)
- **`/pc_autosend on|off`** ៖ បើក/បិទការចុច Enter ផ្ញើសារ Telegram ដោយស្វ័យប្រវត្តិ (កំណត់លំនាំដើមតាម `PC_AUTO_SEND_TELEGRAM` ក្នុង `pc_agent\.env`)
- **Hardware Kill Switch** ៖ អូស Mouse ទៅជ្រុងកំពូលខាងឆ្វេង `(0, 0)` ដើម្បីបញ្ឈប់ `pyautogui` ភ្លាមៗ (`FAILSAFE = True`)។
- **Mandatory Confirmation** ៖ ជំហានហានិភ័យ (`Delete`, `run_command`, `Bank/Password/Administrator`, ផ្ញើសារ/Submit) នឹងផ្អាកសុំប៊ូតុង **`✅ អនុញ្ញាតជំហាននេះ`** / **`❌ បោះបង់ការងារ`** ក្នុង Telegram (ផុតកំណត់ 60s = Deny)។

---

## ៥. រត់ស្ងាត់គ្មានផ្ទាំងខ្មៅ CMD + System Tray + បើកស្វ័យប្រវត្តិ (Silent Auto-Start)

- ចុច ២ ដងលើ **`install_autostart.bat`** ដើម្បីបង្កើត Shortcut ទៅ **`start_pc_agent_silent.vbs`** ក្នុង Windows Startup (`shell:startup`) ហើយចាប់ផ្ដើមរត់ស្ងាត់ជាមួយ Icon តូចនៅជ្រុងក្រោមស្ដាំ Windows (System Tray: `Status`, `Open Log`, `Pause / Resume`, `Exit PC Agent`)។
- ដើម្បីដក Auto-Start និងបិទភ្នាក់ងារវិញ សូមចុច ២ ដងលើ **`uninstall_autostart.bat`**។
- ព័ត៌មាន Log ទាំងអស់ត្រូវបានកត់ត្រាក្នុង **`pc_agent\pc_agent.log`** (បង្វិលឯកសារស្វ័យប្រវត្តិអតិបរមា 2MB)។
