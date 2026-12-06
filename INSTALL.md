# Install ytauto Studio

## 1. Download

On GitHub, open the ytauto repo → **Releases** → **ytauto Studio desktop-v1.0.0**, then download the file for your computer:

| Your computer | Download |
|---|---|
| Windows 10 / 11 | `ytauto-Studio-1.0.0-windows-setup.exe` |
| Windows, without installing | `ytauto-Studio-1.0.0-windows-portable.zip` |
| Mac with an Apple chip (M1, M2, M3, M4) | `ytauto-Studio-1.0.0-mac-apple-silicon.dmg` |
| Mac with an Intel chip | `ytauto-Studio-1.0.0-mac-intel.dmg` |

Not sure which Mac you have? Click the Apple menu → **About This Mac**. "Chip: Apple M…" means Apple chip. "Processor: Intel…" means Intel.

## 2. Install

### Windows

1. Double-click `ytauto-Studio-1.0.0-windows-setup.exe`.
2. If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**. This happens because the app is not code-signed.
3. Click **Next** through the installer. No admin password is needed.
   - Tick **Start ytauto Studio when I sign in to Windows** if you want the daily schedule to run on its own.
4. Click **Finish**. ytauto Studio opens.

**Portable zip instead:** right-click the zip → **Extract All**, open the folder, then double-click `ytauto Studio.exe`.

### Mac

1. Double-click the `.dmg` file.
2. Drag **ytauto Studio** onto the **Applications** folder in the window that opens.
3. Open **Applications**, right-click **ytauto Studio** → **Open** → **Open**. You need this step only the first time, because the app is not notarized by Apple.
4. If macOS says the app **"is damaged and can't be opened"**, open **Terminal**, paste this line and press Enter, then open the app again:
   ```
   xattr -dr com.apple.quarantine "/Applications/ytauto Studio.app"
   ```

## 3. First start

1. ytauto Studio opens in its own window. The first start takes up to a minute.
2. Go to **Settings → API keys** and add your keys:
   - **Anthropic** (required)
   - **Pexels** (required for real footage)
   - **ElevenLabs** (AI music)
   - **Pixabay** (more footage)
3. Go to **Account → Connect YouTube**: add your `client_secrets.json`, sign in, and assign each channel (main and meditation).
4. Optional: go to **Schedule**, add daily runs, switch the schedule on, then click **Save**.

The schedule runs only while the app is open:
- **Windows:** closing the window keeps the app running in the tray (the icon near the clock). To quit, right-click the tray icon → **Quit ytauto**.
- **Mac:** when you close the window, choose **Cancel** to keep the app running in the Dock.

## Already used ytauto from the Python folder?

Copy these files from your old ytauto folder into the app's folder, then restart the app:

- `.env`
- `client_secrets.json`
- `token.json` and `token_meditation.json`
- the `tokens` folder and the `data` folder
- all `*_settings.json` files

The app's folder is here:
- **Windows:** press Win+R, type `%LOCALAPPDATA%\ytauto Studio`, and press Enter.
- **Mac:** in Finder, press Cmd+Shift+G and type `~/Library/Application Support/ytauto Studio`.

## Update or uninstall

- **Update:** install the new version over the old one. Your settings, keys, logins and videos are kept.
- **Uninstall on Windows:** Settings → Apps → **ytauto Studio** → Uninstall.
- **Uninstall on Mac:** drag the app from Applications to the Trash.

Uninstalling keeps your data folder. Delete that folder yourself to remove everything.

## Build the Mac app yourself

Use this when no `.dmg` is on the Releases page yet.

1. Install **Python 3.12** from https://www.python.org/downloads/macos/ (the "macOS 64-bit universal2 installer"). Do not use the `python3` that comes with macOS: it is Python 3.9 and cannot install the app's libraries.
2. Close Terminal, open it again, then run:
   ```
   cd ~/ytauto
   git pull
   rm -rf .venv .venv-build
   bash desktop_build/build_mac.sh
   ```
3. The build takes 5–15 minutes. When it finishes, Finder opens `desktop_build/dist` with `ytauto-Studio-…-mac-apple-silicon.dmg` (or `-mac-intel.dmg`). Install it as in step 2 above.

## Problems

- **"ytauto Studio could not start":** another copy is probably running. Quit it from the tray (Windows) or the Dock (Mac), then open the app again. The full error is saved in `data/desktop_error.log` and `data/app.log` in the app's folder.
- **Port already in use:** the app uses port 8000, or the next free port (8001-8020) when another program holds 8000.
- **Videos have no burned-in captions:** this is expected, because the app leaves out Whisper to stay small. YouTube adds its own automatic captions.
