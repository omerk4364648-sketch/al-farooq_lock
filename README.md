<div align="center">

![AL-FAROOQ Logo](al-farooq.svg)

# 🔒 AL-FAROOQ-lock

### AL-FAROOQ OS — True System-Wide Lock Screen (Pro Sound Engine)

A professional, cross-platform system-wide lock screen that covers **all monitors**, stays **above every window**, blocks **keyboard shortcuts**, and cannot be dismissed without the correct password — powered by a fully procedural, in-app sound engine.

![Python](https://img.shields.io/badge/Python-3.8%2B-blue?logo=python&logoColor=white)
![PyQt6](https://img.shields.io/badge/PyQt6-6.x-green?logo=qt&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20WSL-lightgrey)
![License](https://img.shields.io/badge/License-MIT-yellow)

</div>

---

## 📋 Table of Contents

- [Features](#-features)
- [Requirements](#-requirements)
- [Installation](#-installation)
- [Usage](#-usage)
- [Configuration](#-configuration)
- [Sound Engine](#-sound-engine)
- [How It Works](#-how-it-works)
- [Troubleshooting](#-troubleshooting)
- [Security Notes](#-security-notes)
- [Contributing](#-contributing)
- [License](#-license)

---

## ✨ Features

### 🖥️ System-Wide Locking
- **Covers ALL monitors** — uses the primary screen's virtual geometry.
- **Always on top** — `WindowStaysOnTopHint` + periodic refocus timer.
- **Blocks keyboard shortcuts** — intercepts `Esc`, `Alt+F4`, `Ctrl+Q/W/T`, `Meta`.
- **Password-protected** — SHA-256 hashed password; cannot be closed without it.
- **Auto-close** — closes **2 seconds** after the correct password.
- **Attempt limiting** — 3 attempts, then a 15-second cooldown with countdown.
- **Cross-platform** — native Linux (X11 / Wayland) and WSL (WSLg / VcXsrv).
- **Custom logo** — loads `al-farooq.svg`; falls back to a drawn shield if missing.

### 🔊 Pro Sound Engine
A fully **procedural audio engine** — every sound is synthesized at runtime with `wave` + `struct`. **No external audio files required.**

| Feature | Description |
|---|---|
| 🎵 Procedural WAV generation | All audio synthesized in-code |
| 🎚️ Multi-layer mixing | `_mix()`, `_chord()`, `_arpeggio()` |
| 🌌 Ambient drone | 3-second looping low pad (A1/E2/A2 + noise bed) |
| ⌨️ Adaptive typing sounds | Pitch shifts with typing speed |
| ⚠️ Escalating error tones | 3 levels: buzz → harsh → alarm + drop |
| 🎼 Chord-based success | C-major-9 chord + arpeggio + shimmer + reverb |
| ⏱️ Countdown pitch ladder | 5 rising tick variants + final tick |
| 🔇 In-UI controls | Mute button + volume slider built into the lock screen |

---

## 📦 Requirements

- **Python 3.8+**
- **PyQt6** (Widgets, Core, Gui, Multimedia)

### Install dependencies

```bash
pip install PyQt6
