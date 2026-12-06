# Spotify Web API Setup for Buggu (OAuth 2.0 PKCE)

Buggu uses Spotify's official **Web API** with **OAuth 2.0 PKCE** (no Client Secret needed). All tokens and your Client ID are stored in **Windows Credential Manager (`keyring` service `BugguAI`)**, never in `.env` or logs.

---

## 1. Create Your Spotify Developer App

1. Open the Spotify Developer Dashboard: https://developer.spotify.com/dashboard
2. Log in with your Spotify account (the same account logged into your Brave Spotify PWA).
3. Click **Create app**:
   - **App name**: `Buggu Assistant`
   - **App description**: `Personal Windows voice assistant`
   - **Redirect URI**:
     ```text
     http://127.0.0.1:8888/callback
     ```
   - **Which API/SDKs are you planning to use?**: Check **Web API**.
4. Save the app, open **Settings**, and copy your **Client ID**.
5. Under **User Management** (Development Mode): verify your Spotify account's full name and email are listed (your owner account is included automatically, and up to 25 allowlisted users in Development Mode).

---

## 2. Required OAuth Scopes

Buggu requests only these 4 scopes:
- `user-read-playback-state` (read active devices & playback state)
- `user-modify-playback-state` (play, pause, next, previous, volume, seek, queue, transfer playback)
- `user-read-currently-playing` (check current track)
- `user-read-private` (read `/v1/me` `product` field to check `premium` vs `free`)

---

## 3. Current Spotify Developer Rules & Blockers for Personal Apps

Verified against Spotify Developer documentation:
1. **`localhost` is strictly banned**: Spotify rejects `http://localhost:...` redirect URIs. You **must** use the explicit IPv4 loopback literal `http://127.0.0.1:8888/callback` (unencrypted `http://` is permitted only for `127.0.0.1` or `[::1]`).
2. **Exact Redirect URI match**: The port and path (`http://127.0.0.1:8888/callback`) in your Dashboard must match the one Buggu uses (default port `8888`).
3. **PKCE required for desktop/public clients**: Implicit Grant is deprecated; Buggu uses Authorization Code + PKCE (`S256`).
4. **Development Mode restrictions**: New apps start in Development Mode with restricted rate limits and allowlisted users only (fine for a personal assistant).
5. **Spotify Premium required for Web API Playback Control**:
   - Calling `/v1/me/player/play`, `pause`, `next`, `previous`, `volume`, `seek`, or `queue` returns **HTTP 403 (`PREMIUM_REQUIRED`)** on a **Free** account.
   - After login, Buggu calls `/v1/me`, logs your `product` (`premium` or `free`), tells you clearly by voice, and automatically falls back to the focus-guarded UI path if you are on Free.

---

## 4. Connect Buggu Once (Interactive PKCE Login)

Run this one-time command in PowerShell inside `C:\Users\adity\.gemini\antigravity\scratch\buggu`:

```powershell
.\venv\Scripts\python.exe -m buggu.spotify_api --login --client-id YOUR_SPOTIFY_CLIENT_ID
```

This opens your browser once, completes PKCE login on `http://127.0.0.1:8888/callback`, saves `SPOTIFY_CLIENT_ID`, `SPOTIFY_ACCESS_TOKEN`, and `SPOTIFY_REFRESH_TOKEN` into **Windows Credential Manager**, calls `/v1/me`, and prints your account tier (`premium` or `free`).
