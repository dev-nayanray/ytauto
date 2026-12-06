# ytauto Studio — downloads

Desktop app for making and uploading YouTube videos (meditation / sleep videos with real 4K footage,
3D camera moves, AI music, SEO and a daily schedule). Windows and Mac. Python and ffmpeg are included.

## ⬇ Download

Open **[Releases](../../releases/latest)** and pick the file for your computer:

| Your computer | File |
|---|---|
| Windows 10 / 11 | `ytauto-Studio-<version>-windows-setup.exe` |
| Windows, without installing | `ytauto-Studio-<version>-windows-portable.zip` |
| Mac with Apple chip (M1, M2, M3, M4) | `ytauto-Studio-<version>-mac-apple-silicon.dmg` |
| Mac with Intel chip | `ytauto-Studio-<version>-mac-intel.dmg` |

Which Mac do I have? Apple menu → **About This Mac**: "Chip: Apple M…" = Apple chip, "Processor: Intel…" = Intel.

(Ignore "Source code (zip)" — that is only this page, not the app.)

## Install on Windows

1. Run `…-windows-setup.exe`.
2. "Windows protected your PC" → **More info** → **Run anyway** (the app is not code-signed).
3. Click **Next** to the end — no admin password needed. Tick *Start ytauto Studio when I sign in* if the
   daily schedule should run by itself.
4. Closing the window keeps ytauto in the tray (next to the clock); right-click the tray icon → **Quit** to stop it.

## Install on Mac

1. Open the `.dmg` and drag **ytauto Studio** onto **Applications**.
2. First start only: in Applications, right-click **ytauto Studio** → **Open** → **Open**.
   On macOS 15 or newer, if there is no Open button: **System Settings → Privacy & Security → Open Anyway**.
3. If macOS says the app **"is damaged"**, run once in Terminal, then open it again:
   ```
   xattr -dr com.apple.quarantine "/Applications/ytauto Studio.app"
   ```
4. When you close the window, choose **Cancel** to keep it running (the schedule only runs while it is open).

## First start

1. **Settings → API keys**: Anthropic (required), Pexels (real footage), optional ElevenLabs (AI music), Pixabay.
2. **Account → Connect YouTube**: add your Google `client_secrets.json`, sign in, assign your channels.
3. **Schedule**: add daily runs, switch on, **Save**.

Your settings, keys, YouTube logins and videos are stored on your computer only:
Windows `%LOCALAPPDATA%\ytauto Studio`, Mac `~/Library/Application Support/ytauto Studio`.
Updating or uninstalling the app keeps them.
