# Brave PWA Live Desktop Investigation

## 1. Per-Monitor DPI Awareness & Scaling
- **Process DPI Awareness**: `PER_MONITOR_AWARE_V2 (-4)`
- **Monitor 1**: rect=`(0, 0, 1920, 1080)`, DPI=`120`, scale=`125%`

## 2. Visible `brave.exe` & `chrome_proxy.exe` Top-Level Windows
- **HWND `5704330`** | Class: `Chrome_WidgetWin_1` | PID: `2564`
  - Title: `Meet – cbe-rwrs-pgd`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave.HJ36HPR5WO4GB43E7NR4CH6JYM`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --source-shortcut-location=taskbar`
- **HWND `18287478`** | Class: `Chrome_WidgetWin_1` | PID: `2564`
  - Title: `meet.google.com is sharing your screen and audio.`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave.HJ36HPR5WO4GB43E7NR4CH6JYM`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --source-shortcut-location=taskbar`
- **HWND `1444396`** | Class: `Chrome_WidgetWin_1` | PID: `2564`
  - Title: `YouTube`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave._crx_agimnkijcamfeangaknmldooml`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --source-shortcut-location=taskbar`
- **HWND `1706846`** | Class: `Chrome_WidgetWin_1` | PID: `2564`
  - Title: `Spotify - Web Player: Listen to Music, Podcasts, and Audiobooks Online`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave._crx_pjibgcllelbfgfagdaldikeohf`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --source-shortcut-location=taskbar`
- **HWND `2493488`** | Class: `Chrome_WidgetWin_1` | PID: `30680`
  - Title: `Afsaana Banaaya Aapne | Gunmaaster G9 | Emraan,Genelia, Aditya| Himesh Reshammiya| Asees K| Deepak M - YouTube - Brave`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave.HJ36HPR5W4GB43E7NR4CH6JYM.bravecdpprofile.Default`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir=C:\Users\adity\.gemini\antigravity\scratch\buggu\data\brave_cdp_profile --no-first-run`
- **HWND `265356`** | Class: `Chrome_WidgetWin_1` | PID: `2564`
  - Title: `YouTube - Hijr (ہجر) | Agar Ijazat Ho | Soulful Urdu Ghazal (Jaun Elia) | Ramz. - YouTube`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave._crx_agimnkijcamfeangaknmldooml`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --source-shortcut-location=taskbar`
- **HWND `723156`** | Class: `Chrome_WidgetWin_1` | PID: `2564`
  - Title: `Meet – cbe-rwrs-pgd - Brave`
  - Exe: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
  - AUMID (`System.AppUserModel.ID`): `Brave.HJ36HPR5WO4GB43E7NR4CH6JYM`
  - CmdLine: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe --source-shortcut-location=taskbar`
- **Track-change identification verdict**: Distinct AUMIDs observed=`['Brave.HJ36HPR5W4GB43E7NR4CH6JYM.bravecdpprofile.Default', 'Brave.HJ36HPR5WO4GB43E7NR4CH6JYM', 'Brave._crx_agimnkijcamfeangaknmldooml', 'Brave._crx_pjibgcllelbfgfagdaldikeohf']`, `--app-id` values in cmdline=`[]` -> **YES, distinguishable by AUMID/cmdline regardless of title**.

## 3. SMTC Sessions & Window Matching
- **Status**: `PAUSED` | **Source AUMID**: `Brave.HJ36HPR5WO4GB43E7NR4CH6JYM` | **Title**: `Recent - Google Drive` | **Artist**: `` | **Matched Window**: `HWND=18287478` (`meet.google.com is sharing your screen and audio.`, score=57.89473684210527)
- **Status**: `PAUSED` | **Source AUMID**: `Brave.HJ36HPR5WO4GB43E7NR4CH6JYM` | **Title**: `New Hindi Song 2026 | Non-Stop Playlist | Best of Arijit Singh, Jubin Nautiyal,Atif Aslam 💖` | **Artist**: `DASALIF` | **Matched Window**: `HWND=None` (``, score=42.85714285714286)
- **Status**: `PLAYING` | **Source AUMID**: `Brave._crx_agimnkijcamfeangaknmldooml` | **Title**: `100+ System Design Concepts For Beginners - Part 02` | **Artist**: `Codist` | **Matched Window**: `HWND=None` (``, score=44.44444444444444)

## 4. YouTube PWA Deep-Link Launch Test
### Variant A: --app-launch-url-for-shortcuts-menu-item=<url>
- Command: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\chrome_proxy.exe --profile-directory=Default --app-id=agimnkijcaahngcdmfeangaknmldooml --app-launch-url-for-shortcuts-menu-item=https://www.youtube.com/watch?v=dQw4w9WgXcQ`
- Window count: before=`7`, after=`8`
- Reused existing window (title changed): `[]`
- New windows spawned: `[(3738346, 'YouTube')]`
### Variant B: plain extra <url> argument
- Command: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\chrome_proxy.exe --profile-directory=Default --app-id=agimnkijcaahngcdmfeangaknmldooml https://www.youtube.com/watch?v=dQw4w9WgXcQ`
- Window count: before=`8`, after=`9`
- Reused existing window (title changed): `[]`
- New windows spawned: `[(1903686, 'YouTube')]`

## 5. SUMMARY
### Confirmed
- DPI awareness active (PER_MONITOR_AWARE_V2 (-4)) across 1 monitor(s).
- Enumerated 7 visible Brave/chrome_proxy window(s).
- Captured 3 SMTC session(s) with human-readable status.
- Variant A: --app-launch-url-for-shortcuts-menu-item=<url> SPAWNED new window: [(3738346, 'YouTube')]
- Variant B: plain extra <url> argument SPAWNED new window: [(1903686, 'YouTube')]
### Failed
- None
### Unknown
- None
