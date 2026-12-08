# Beskar TV Remote

Native macOS Menu Bar Apple TV remote (SwiftUI) + self-contained Companion/AirPlay daemon (`pyatv`) + zero-dependency `beskar-tv` CLI for terminal and AI agent automation.

![Beskar TV Remote UI](docs/screenshot.png)

## Features
- **Menu Bar & Pop-Out Window:** Compact D-pad, Play/Pause, skip ±15s, volume, power toggle, Now Playing progress, and full Mac keyboard navigation (`↑ ↓ ← →`, `Return`, `Esc`, `Space`).
- **Mac Keyboard Passthrough:** Paste passwords or search terms directly from macOS into Apple TV text fields (`Cmd+V` + `Enter`).
- **One-Click App Launcher:** Launch Swiftfin, YouTube, Apple TV, Settings, or any installed tvOS app directly.
- **Standalone `beskar-tv` CLI:** Scriptable and agent-friendly CLI (`beskar-tv cmd play_pause`, `beskar-tv launch swiftfin`, `beskar-tv type "Severance"`).
- **Zero TCP Exposure & Zero Telemetry:** Local IPC runs strictly over a `0600` UNIX domain socket (`~/.config/beskar-tv-remote/daemon.sock`) with local `0600` pairing credentials.

## Installation (Homebrew)

```bash
brew tap arielkap/tap
brew install --cask beskar-tv-remote
```

This installs **`BeskarTVRemote.app`** into `/Applications` and links **`beskar-tv`** into your `PATH` (self-contained Apple Silicon bundle — no separate Python or `uv` installation required).

> **Note:** On first launch, macOS may prompt for Local Network access so the daemon can discover Apple TVs via Bonjour/mDNS. If Gatekeeper flags an ad-hoc/development-signed release binary, run `xattr -dr com.apple.quarantine /Applications/BeskarTVRemote.app` once.

## Quick Start

1. Open **Beskar TV Remote** from Applications (icon appears in the Menu Bar) or use the CLI:
   ```bash
   beskar-tv scan
   beskar-tv pair --protocol companion
   # Optional for full AirPlay/metadata support:
   beskar-tv pair --protocol airplay
   ```
2. Control your Apple TV from CLI:
   ```bash
   beskar-tv status
   beskar-tv cmd play_pause
   beskar-tv vol up
   beskar-tv power on
   beskar-tv launch swiftfin
   beskar-tv type "Severance"
   ```

## Optional Background `launchd` Service

Both the GUI app and `beskar-tv` auto-start the bundled daemon on demand. If you prefer keeping it running at login, copy `launchd/com.arielkap.beskar-tv-daemon.plist.example` to `~/Library/LaunchAgents/com.arielkap.beskar-tv-daemon.plist` (replacing `__HOME__` with `$HOME`) and load it with `launchctl bootstrap`.

## Development & Tests

```bash
# Python daemon & adversarial input tests
uv sync --python 3.12 --group dev --group build
uv run pytest -v

# Swift tests & Release .app + .dmg build
cd app && swift test
./package.sh 1.0.0
```

## License

MIT — see [LICENSE](LICENSE).
