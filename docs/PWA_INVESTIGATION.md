# Brave PWA & Automation Investigation (Prompt 0)

Generated on this machine without modifying Buggu's source code.

---

## 1. Brave Version & `--remote-debugging-port` Status

- **Executable**: `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe`
- **Version**: `ProductVersion: 158.1.100.59` (`Chrome/158.0.8127.92`, `V8 15.8.62.31`)
- **DPI Scale Factor**: `--device-scale-factor=1.25` (125% Windows scaling observed on Brave renderer command lines)
- **Running Processes & Port `9222`**:
  - User's Default Brave (`PID 2564`): `"...\brave.exe" --source-shortcut-location=taskbar` — **NOT** running with `--remote-debugging-port`.
  - Buggu's separate CDP profile (`--user-data-dir="C:\Users\adity\.gemini\antigravity\scratch\buggu\data\brave_cdp_profile"`): **IS** running with `--remote-debugging-port=9222`.
  - `http://127.0.0.1:9222/json/version` returned `Chrome/158.0.8127.92` (`ws://127.0.0.1:9222/devtools/browser/69c619bb-b381-482c-94fb-efd250d064db`).
  - Whether Brave's `Default` profile accepts `--remote-debugging-port=9222` when launched fresh was not tested because Default Brave (`PID 2564`) is already running without it (and Chromium ignores/delegates to the existing browser process).

---

## 2. Spotify & YouTube PWA `AppUserModelID` & Win32 Class

- **Shortcut & `Get-StartApps` AUMIDs (verified)**:
  - `Brave` -> `Brave.HJ36HPR5WO4GB43E7NR4CH6JYM`
  - `Spotify` -> `Brave._crx_pjibgcllelbfgfagdaldikeohf`
    (`User Pinned\TaskBar\Spotify.lnk` -> `chrome_proxy.exe --profile-directory=Default --app-id=pjibgclleladliembfgfagdaldikeohf --source-shortcut-location=taskbar`)
  - `YouTube` -> `Brave._crx_agimnkijcamfeangaknmldooml`
    (`Start Menu\Programs\Brave Apps\YouTube.lnk` -> `chrome_proxy.exe --profile-directory=Default --app-id=agimnkijcamfeangaknmldooml`)
- **Live `HWND` `IPropertyStore` (`System.AppUserModel.ID`) & Win32 Class**:
  - Could not be read from this background shell because `win32gui.EnumWindows` returned `VISIBLE_WINDOWS: 0` (non-interactive WinStation). See `STUCK/UNKNOWN`.

---

## 3. PWA Deep-Link Flag (`--app-launch-url-for-shortcuts-menu-item`)

- Not verified on the live interactive desktop because this shell cannot observe interactive desktop `HWND`s (`VISIBLE_WINDOWS: 0`). See `STUCK/UNKNOWN`.

---

## 4. `GlobalSystemMediaTransportControls` (SMTC) Sessions

Live output from `GlobalSystemMediaTransportControlsSessionManager.request_async()`:

```text
SMTC_SESSION_COUNT: 2
  SMTC: Brave.HJ36HPR5WO4GB43E7NR4CH6JYM | status= 5 | title= Recent - Google Drive | artist= 
  SMTC: Brave.HJ36HPR5WO4GB43E7NR4CH6JYM | status= 5 | title= New Hindi Song 2026 | Non-Stop Playlist | Best of Arijit Singh, Jubin Nautiyal,Atif Aslam 💖 | artist= DASALIF
```

- **Key finding**: Brave/PWA SMTC sessions both report the **parent Brave `source_app_user_model_id`** (`Brave.HJ36HPR5WO4GB43E7NR4CH6JYM`), NOT per-PWA `_crx_...` AUMIDs. Status `5` = `PAUSED`.

---

## 5. Widevine DRM & Spotify Account Tier

- **Widevine**: **Enabled and installed** (verified on disk):
  - `WidevineCdm\4.10.3112.0` present in `C:\Users\adity\AppData\Local\BraveSoftware\Brave-Browser\User Data\WidevineCdm\4.10.3112.0`
  - `User Data\Local State`: `brave.widevine_opted_in = True`
- **Spotify Premium vs Free**: Not verified from web UI in this non-interactive shell. See `STUCK/UNKNOWN`.

---

## 6. Unpacked MV3 Extension Probe (`tests/mv3_probe_ext/`)

- Checked `User Data\Default\Preferences`:
  - `extensions.ui.developer_mode = None` (not yet toggled ON in Default profile)
  - `EXT_COUNT = 0`
- Created unpacked MV3 test extension at `tests/mv3_probe_ext/` (`manifest.json` + `content.js`) targeting `*://www.youtube.com/*` and `*://open.spotify.com/*` to log `"hello"` and test `document.querySelector('video').play()`.
- Loading it via `brave://extensions` and observing DevTools console inside the PWA windows requires interactive desktop access. See `STUCK/UNKNOWN`.

---

## 7. Autoplay Policy (`video.play()` without prior click)

- Not verified in the live YouTube PWA window from this shell. See `STUCK/UNKNOWN`.

---

## STUCK/UNKNOWN

1. **Non-interactive shell (`VISIBLE_WINDOWS: 0`)**: `win32gui.EnumWindows` sees 0 visible windows in this background command environment, so live `HWND` `System.AppUserModel.ID` (`SHGetPropertyStoreForWindow`) and Win32 `GetClassName` could not be captured here.
2. **Deep-link flag (`--app-launch-url-for-shortcuts-menu-item`)**: Needs an interactive desktop test with the user's open `YouTube.lnk` PWA window to confirm whether it reuses the existing PWA window or spawns a new one.
3. **Spotify Free vs Premium**: Needs inspection of the logged-in `open.spotify.com` web player UI (e.g., presence of `"Upgrade"` / `"Explore Premium"` button).
4. **MV3 Extension in PWA Windows & Autoplay**: `tests/mv3_probe_ext/` is created on disk, but needs Developer Mode toggled ON in `brave://extensions` -> Load unpacked -> open Spotify/YouTube PWAs -> check DevTools console for `[BugguProbe] hello` and `[BugguProbe] video.play()` result.
