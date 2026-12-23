# ការណែនាំស្រេចចិត្ត៖ ដាក់ប៊ូតុង «AI Assistant» លើ Quick Access Toolbar (Word / Excel / PowerPoint)

ប្រព័ន្ធ **Office-Docked AI Copilot Sidebar** តោងជាប់គែមខាងស្ដាំរបស់ Microsoft Word, Excel, និង PowerPoint ដោយស្វ័យប្រវត្តិ (មិនកែ `Normal.dotm`, `PERSONAL.XLSB`, ឬ Windows Registry ដោយស្វ័យប្រវត្តិឡើយ)។

## ១. របៀបបើក/បិទភ្លាមៗ
- **Hotkey លំនាំដើម៖** `Ctrl + Alt + Space` (កែបានក្នុង `pc_agent/.env` តាម `PC_OFFICE_COPILOT_HOTKEY`)
- **System Tray៖** ចុចស្ដាំលើរូបតំណាង DARA PC Agent ក្បែរនាឡិកា Windows ➜ ជ្រើស **`Show/Hide Office AI Sidebar`**
- **បង្រួម/ពង្រីក៖** ចុច **`▶`** លើក្បាល Sidebar ដើម្បីបង្រួមសល់របារតូច **`🤖 AI`** នៅគែមស្ដាំ (មិនបាំងអត្ថបទ)។

## ២. ជម្រើសស្រេចចិត្ត (បើចង់ចុចពីរបារខាងលើ Office)
1. បើក **Word / Excel / PowerPoint** ➜ ចុច **File ➜ Options ➜ Quick Access Toolbar**។
2. អ្នកអាចបង្កើត shortcut ទៅ `pc_agent\start_pc_agent_silent.vbs` ឬប្រើ Hotkey **`Ctrl + Alt + Space`** ដើម្បីហៅផ្ទាំង AI Copilot ភ្លាមៗពេលកំពុងធ្វើការ។
3. កំណត់ទំហំទទឹង Sidebar បានក្នុង `pc_agent/.env`៖
   ```env
   PC_OFFICE_COPILOT=true
   PC_OFFICE_COPILOT_HOTKEY=<ctrl>+<alt>+space
   PC_OFFICE_SIDEBAR_WIDTH=370
   ```

## ៣. សុវត្ថិភាព
- មិនអនុញ្ញាតឱ្យ AI រត់ VBA Macro ឬ Shell commands ឡើយ។
- មុនពេលលុប/ជំនួសអត្ថបទទាំងមូល ឬសរសេរជាន់ក្រឡា Excel ដែលមានទិន្នន័យ (> 1 cell) ផ្ទាំង Sidebar នឹងបង្ហាញ **`✅ យល់ព្រម` / `❌ បោះបង់`** ជាមុនជានិច្ច។
- Word edits ប្រើ `UndoRecord` ដូច្នេះអ្នកអាចចុច **`Ctrl + Z`** ត្រឡប់វិញបានភ្លាមៗ។
