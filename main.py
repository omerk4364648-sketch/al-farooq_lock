#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AL-FAROOQ OS - True System-Wide Lock Screen (Pro Sound Engine)
===============================================================
- Covers ALL monitors
- Stays above ALL windows
- Blocks ALL keyboard shortcuts
- Cannot be closed without correct password
- Auto-closes 2 seconds after correct password
- Works on native Linux AND WSL (WSLg / VcXsrv)
- PRO SOUND ENGINE:
    * Procedural WAV generation (no external files)
    * Multi-layer mixing + soft reverb
    * Background ambient drone (looping)
    * Adaptive typing sounds (pitch varies by speed)
    * Escalating error tones (more tension per attempt)
    * Rich chord-based success/granted sequences
    * Per-second countdown pitch ladder
    * In-UI mute + volume controls
"""

import sys
import os
import hashlib
import subprocess
import struct
import wave
import math
import random
import tempfile
import atexit
import shutil

from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QGraphicsDropShadowEffect, QFrame,
    QSlider, QSizePolicy
)
from PyQt6.QtCore import (
    Qt, QTimer, QPropertyAnimation, QEasingCurve, QPoint, QSize, QPointF,
    QUrl, QObject
)
from PyQt6.QtGui import (
    QFont, QColor, QPainter, QLinearGradient, QBrush, QPen,
    QPixmap, QIcon, QRadialGradient, QPolygonF, QImageReader
)
from PyQt6.QtMultimedia import QSoundEffect

# ============================================================
#                        SETTINGS
# ============================================================
PASSWORD_HASH = hashlib.sha256(b"sh1522001").hexdigest()
MAX_ATTEMPTS = 3
COOLDOWN_SECONDS = 15
SUCCESS_DELAY_MS = 2000
LOGO_PATH = "al-farooq.svg"
APP_TITLE = "AL-FAROOQ OS — System Lock"

SOUND_ENABLED = True
SOUND_VOLUME = 0.75
AMBIENT_ENABLED = True
AMBIENT_VOLUME = 0.18


# ============================================================
#                   ENVIRONMENT DETECTION
# ============================================================
def detect_env():
    if os.path.exists("/proc/version"):
        ver = open("/proc/version").read().lower()
        if "microsoft" in ver:
            if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("PULSE_SERVER"):
                return "wslg"
            return "wsl"
    if os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return "wayland"
    return "x11"


ENV = detect_env()

COLORS = {
    "bg_top":      "#050d18",
    "bg_bottom":   "#0a1a2f",
    "card":        "#0b1d33",
    "card_border": "#163a5c",
    "accent":      "#00d4ff",
    "accent_dim":  "#0099bb",
    "silver":      "#c8d2dc",
    "text":        "#e8f0f8",
    "text_muted":  "#7f95ad",
    "success":     "#00e676",
    "danger":      "#ff3b5c",
    "warning":     "#ffb74d",
}


# ============================================================
#              PRO SOUND ENGINE
# ============================================================
class SoundEngine(QObject):
    """
    Professional procedural sound engine.
    - Generates all WAV files in a temp folder (auto-cleaned).
    - Supports multi-layer mixing, soft reverb, chord stacks,
      noise textures, pitch ladders, ambient drones.
    - Plays via QSoundEffect (QtMultimedia).
    """

    RATE = 44100

    def __init__(self, volume=SOUND_VOLUME):
        super().__init__()
        self.temp_dir = tempfile.mkdtemp(prefix="alfarooq_snd_")
        atexit.register(self._cleanup)
        self.volume = volume
        self.enabled = SOUND_ENABLED
        self._cache = {}
        self._ambient = None

        # Typing-adaptive state
        self._last_key_ts = 0.0
        self._key_speed = 0.0

        self._build_all()

    # ---------- cleanup ----------
    def _cleanup(self):
        try:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
        except Exception:
            pass

    # ========================================================
    #                LOW-LEVEL DSP HELPERS
    # ========================================================
    def _write_wav(self, filename, samples, rate=None):
        rate = rate or self.RATE
        path = os.path.join(self.temp_dir, filename)
        with wave.open(path, "w") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            frames = bytearray()
            for s in samples:
                s = max(-1.0, min(1.0, s))
                frames += struct.pack("<h", int(s * 32767))
            w.writeframes(bytes(frames))
        return path

    def _silence(self, dur):
        return [0.0] * int(dur * self.RATE)

    def _envelope(self, n, attack, release):
        a_n = max(1, int(attack * self.RATE))
        r_n = max(1, int(release * self.RATE))
        env = [1.0] * n
        for i in range(min(a_n, n)):
            env[i] = i / a_n
        for i in range(min(r_n, n)):
            idx = n - 1 - i
            if idx >= 0:
                env[idx] = min(env[idx], i / r_n)
        return env

    # ---- basic waveforms ----
    def _sine(self, freq, dur, amp=0.5, attack=0.01, release=0.05):
        n = int(dur * self.RATE)
        env = self._envelope(n, attack, release)
        return [amp * env[i] * math.sin(2 * math.pi * freq * i / self.RATE)
                for i in range(n)]

    def _square(self, freq, dur, amp=0.35, attack=0.005, release=0.03,
                duty=0.5):
        n = int(dur * self.RATE)
        env = self._envelope(n, attack, release)
        out = []
        for i in range(n):
            phase = (i * freq / self.RATE) % 1.0
            val = 1.0 if phase < duty else -1.0
            out.append(amp * env[i] * val)
        return out

    def _triangle(self, freq, dur, amp=0.4, attack=0.005, release=0.04):
        n = int(dur * self.RATE)
        env = self._envelope(n, attack, release)
        out = []
        for i in range(n):
            t = (i * freq / self.RATE) % 1.0
            tri = 4 * abs(t - 0.5) - 1
            out.append(amp * env[i] * tri)
        return out

    def _saw(self, freq, dur, amp=0.3, attack=0.005, release=0.04):
        n = int(dur * self.RATE)
        env = self._envelope(n, attack, release)
        out = []
        for i in range(n):
            t = (i * freq / self.RATE) % 1.0
            out.append(amp * env[i] * (2 * t - 1))
        return out

    def _noise(self, dur, amp=0.15, attack=0.002, release=0.05):
        n = int(dur * self.RATE)
        env = self._envelope(n, attack, release)
        return [amp * env[i] * (random.random() * 2 - 1) for i in range(n)]

    def _freq_sweep(self, f_start, f_end, dur, amp=0.4, curve="exp"):
        n = int(dur * self.RATE)
        env = self._envelope(n, 0.01, 0.06)
        out = []
        for i in range(n):
            t = i / n
            if curve == "exp":
                freq = f_start * ((f_end / f_start) ** t)
            else:
                freq = f_start + (f_end - f_start) * t
            out.append(amp * env[i] * math.sin(2 * math.pi * freq * i / self.RATE))
        return out

    # ---- mixer + effects ----
    def _mix(self, *tracks):
        length = max(len(t) for t in tracks) if tracks else 0
        out = [0.0] * length
        for t in tracks:
            for i, s in enumerate(t):
                out[i] += s
        return [max(-1.0, min(1.0, s)) for s in out]

    def _concat(self, *tracks):
        out = []
        for t in tracks:
            out.extend(t)
        return out

    def _delay(self, samples, dur):
        return self._silence(dur) + list(samples)

    def _gain(self, samples, g):
        return [s * g for s in samples]

    def _soft_clip(self, samples, drive=1.5):
        return [math.tanh(s * drive) for s in samples]

    def _reverb(self, samples, decay=0.35, taps=(0.06, 0.11, 0.17, 0.23),
                wet=0.35):
        """Simple multi-tap delay reverb (cheap & convincing)."""
        if not samples:
            return samples
        tail = int(max(taps) * self.RATE) + 1
        total = len(samples) + tail
        out = [0.0] * total
        # dry
        for i, s in enumerate(samples):
            out[i] += s * (1 - wet)
        # wet taps
        for k, tap in enumerate(taps):
            d = int(tap * self.RATE)
            g = wet * (decay ** k)
            for i, s in enumerate(samples):
                if i + d < total:
                    out[i + d] += s * g
        return [max(-1.0, min(1.0, s)) for s in out]

    def _chord(self, freqs, dur, wave_fn=None, amp=0.22):
        """Stack multiple notes simultaneously."""
        wave_fn = wave_fn or self._sine
        per = amp / max(1, len(freqs)) * 2.0
        tracks = [wave_fn(f, dur, amp=per) for f in freqs]
        return self._mix(*tracks)

    def _arpeggio(self, freqs, step=0.09, tail=0.0, wave_fn=None, amp=0.28):
        wave_fn = wave_fn or self._triangle
        out = []
        for f in freqs:
            out.extend(wave_fn(f, step, amp=amp))
            out.extend(self._silence(0.015))
        if tail > 0:
            out.extend(self._silence(tail))
        return out

    # ========================================================
    #                BUILD ALL SOUND EFFECTS
    # ========================================================
    def _build_all(self):
        # ----- KEY CLICK (will be pitch-shifted variants) -----
        # base variant — mechanical click with tiny noise burst
        base_click = self._mix(
            self._sine(1500, 0.040, amp=0.22, attack=0.001, release=0.02),
            self._sine(3000, 0.030, amp=0.08, attack=0.001, release=0.015),
            self._noise(0.020, amp=0.06, attack=0.001, release=0.01),
        )
        self._register("key_0", base_click)
        self._register("key_1", self._mix(
            self._sine(1650, 0.040, amp=0.22, attack=0.001, release=0.02),
            self._sine(3300, 0.030, amp=0.08, attack=0.001, release=0.015),
            self._noise(0.020, amp=0.06, attack=0.001, release=0.01),
        ))
        self._register("key_2", self._mix(
            self._sine(1800, 0.040, amp=0.22, attack=0.001, release=0.02),
            self._sine(3600, 0.030, amp=0.08, attack=0.001, release=0.015),
            self._noise(0.020, amp=0.06, attack=0.001, release=0.01),
        ))

        # ----- ERROR (3 escalating variants) -----
        # attempt 1 — mild buzz
        e1 = self._mix(
            self._square(220, 0.13, amp=0.28, duty=0.4),
            self._square(110, 0.13, amp=0.16, duty=0.4),
        )
        e2 = self._mix(
            self._square(185, 0.18, amp=0.28, duty=0.4),
            self._square(92, 0.18, amp=0.16, duty=0.4),
        )
        err_lvl1 = self._reverb(self._concat(
            e1, self._silence(0.03), e2
        ), decay=0.25, wet=0.20)
        self._register("error_1", err_lvl1)

        # attempt 2 — harsher, lower, longer
        e1 = self._mix(
            self._square(196, 0.16, amp=0.32, duty=0.3),
            self._saw(98, 0.16, amp=0.16),
        )
        e2 = self._mix(
            self._square(147, 0.22, amp=0.32, duty=0.3),
            self._saw(73.5, 0.22, amp=0.18),
        )
        err_lvl2 = self._reverb(self._concat(
            e1, self._silence(0.04), e2, self._silence(0.04),
            self._mix(self._square(110, 0.24, amp=0.30, duty=0.3),
                      self._saw(55, 0.24, amp=0.20)),
        ), decay=0.35, wet=0.28)
        self._register("error_2", err_lvl2)

        # attempt 3 — "alarm-like" triple burst + drop
        burst = self._mix(
            self._square(330, 0.10, amp=0.30, duty=0.3),
            self._saw(165, 0.10, amp=0.18),
        )
        drop = self._freq_sweep(220, 55, 0.50, amp=0.42)
        err_lvl3 = self._reverb(self._concat(
            burst, self._silence(0.04),
            burst, self._silence(0.04),
            burst, self._silence(0.05),
            drop,
        ), decay=0.40, wet=0.35)
        self._register("error_3", err_lvl3)

        # ----- SUCCESS (two-stage) -----
        # granted chime — bright + reverb
        c1 = self._sine(880, 0.16, amp=0.30, release=0.10)
        c2 = self._sine(1318.5, 0.26, amp=0.26, release=0.20)
        c3 = self._sine(1760, 0.34, amp=0.20, release=0.26)
        granted = self._reverb(self._mix(
            self._delay(c1, 0.00),
            self._delay(c2, 0.06),
            self._delay(c3, 0.12),
        ), decay=0.55, taps=(0.08, 0.15, 0.24, 0.33), wet=0.40)
        self._register("granted", granted)

        # main success — C major 9 chord + arpeggio + shimmer
        chord = self._chord(
            [523.25, 659.25, 783.99, 1046.50, 1318.5],
            dur=0.55, wave_fn=self._triangle, amp=0.38
        )
        arp = self._arpeggio(
            [523.25, 659.25, 783.99, 1046.50, 1318.5],
            step=0.085, wave_fn=self._triangle, amp=0.28
        )
        shimmer = self._mix(
            self._sine(2093, 0.60, amp=0.06, release=0.40),
            self._sine(2637, 0.50, amp=0.04, release=0.35),
        )
        success = self._reverb(
            self._mix(arp, self._delay(chord, 0.10),
                      self._delay(shimmer, 0.20)),
            decay=0.55, taps=(0.09, 0.17, 0.27, 0.37), wet=0.42
        )
        self._register("success", success)

        # ----- LOCK (heavy sub boom + metallic tone) -----
        boom = self._freq_sweep(180, 45, 0.60, amp=0.55, curve="exp")
        metal = self._mix(
            self._sine(740, 0.35, amp=0.14, release=0.25),
            self._sine(1110, 0.30, amp=0.08, release=0.22),
        )
        tail = self._sine(60, 0.45, amp=0.22, release=0.35)
        lock = self._reverb(
            self._mix(boom, self._delay(metal, 0.08),
                      self._delay(tail, 0.25)),
            decay=0.55, taps=(0.11, 0.22, 0.33), wet=0.42
        )
        self._register("lock", lock)

        # ----- WARNING (dual-tri + upper fifths) -----
        w1 = self._triangle(660, 0.12, amp=0.26)
        w2 = self._triangle(880, 0.12, amp=0.26)
        w3 = self._triangle(1100, 0.16, amp=0.24)
        warning = self._reverb(
            self._concat(w1, self._silence(0.05), w2, self._silence(0.05), w3),
            decay=0.30, wet=0.25
        )
        self._register("warning", warning)

        # ----- TOGGLE -----
        self._register("toggle", self._mix(
            self._sine(1200, 0.05, amp=0.18, release=0.03),
            self._sine(2400, 0.04, amp=0.06, release=0.02),
        ))

        # ----- TICK LADDER (pitch rises as countdown reaches 0) -----
        # 5 variants — reused across countdown
        tick_freqs = [720, 780, 840, 900, 960]
        for idx, f in enumerate(tick_freqs):
            self._register(f"tick_{idx}", self._mix(
                self._sine(f, 0.045, amp=0.20, release=0.02),
                self._sine(f * 2, 0.030, amp=0.06, release=0.015),
                self._noise(0.010, amp=0.03, attack=0.001, release=0.008),
            ))

        # ----- FINAL TICK (countdown hits zero) -----
        self._register("tick_final", self._reverb(self._mix(
            self._sine(1200, 0.16, amp=0.30, release=0.10),
            self._sine(1800, 0.14, amp=0.18, release=0.09),
            self._freq_sweep(1200, 600, 0.25, amp=0.16),
        ), decay=0.35, wet=0.28))

        # ----- AMBIENT DRONE (looping) -----
        self._register("ambient", self._build_ambient())

    # ---------- ambient drone ----------
    def _build_ambient(self):
        """A 3-second loopable low drone for atmosphere."""
        dur = 3.0
        n = int(dur * self.RATE)
        # 3 detuned sines + very low noise
        f1, f2, f3 = 55.0, 82.5, 110.0     # A1, E2, A2
        out = [0.0] * n
        for i in range(n):
            t = i / self.RATE
            # slow amplitude modulation
            mod = 0.5 + 0.5 * math.sin(2 * math.pi * 0.25 * t)
            v = (
                0.55 * math.sin(2 * math.pi * f1 * t) +
                0.25 * math.sin(2 * math.pi * f2 * t + 0.3) +
                0.20 * math.sin(2 * math.pi * f3 * t + 0.7)
            )
            out[i] = v * (0.55 + 0.45 * mod)
        # noise bed
        noise = self._noise(dur, amp=0.05, attack=0.3, release=0.3)
        out = self._mix(out, noise)
        # soft fade at both ends for seamless loop
        fade = int(0.15 * self.RATE)
        for i in range(fade):
            g = i / fade
            out[i] *= g
            out[n - 1 - i] *= g
        return [s * 0.6 for s in out]

    # ---------- register ----------
    def _register(self, name, samples):
        path = self._write_wav(f"{name}.wav", samples)
        effect = QSoundEffect()
        effect.setSource(QUrl.fromLocalFile(path))
        effect.setVolume(self.volume)
        self._cache[name] = effect

    # ========================================================
    #                PUBLIC API
    # ========================================================
    def play(self, name):
        if not self.enabled:
            return
        effect = self._cache.get(name)
        if effect is None:
            return
        try:
            if effect.isPlaying():
                effect.stop()
            effect.setVolume(self.volume)
            effect.play()
        except Exception as e:
            print(f"[!] Sound play error ({name}): {e}")

    def play_typing(self):
        """Adaptive key click — pitch shifts with typing speed."""
        if not self.enabled:
            return
        import time
        now = time.time()
        dt = now - self._last_key_ts if self._last_key_ts else 0.0
        self._last_key_ts = now
        # Fast typing → higher pitch index
        if dt < 0.08:
            idx = 2
        elif dt < 0.22:
            idx = 1
        else:
            idx = 0
        self.play(f"key_{idx}")

    def play_error_for_attempt(self, attempt_num):
        """Escalate error sound with each failed attempt."""
        idx = max(1, min(3, attempt_num))
        self.play(f"error_{idx}")

    def play_tick(self, seconds_left, total):
        """Pick tick variant — higher pitch as countdown nears zero."""
        if seconds_left <= 1:
            self.play("tick_final")
            return
        progress = 1.0 - (seconds_left / max(1, total))   # 0..1
        idx = min(4, int(progress * 5))
        self.play(f"tick_{idx}")

    # ---------- ambient control ----------
    def start_ambient(self):
        if not AMBIENT_ENABLED:
            return
        effect = self._cache.get("ambient")
        if effect is None:
            return
        try:
            effect.setVolume(AMBIENT_VOLUME)
            effect.setLoopCount(QSoundEffect.Loop.Infinite.value
                                if hasattr(QSoundEffect, "Loop")
                                else -2)
            # PyQt6: use setLoopCount with -2 for infinite
            try:
                effect.setLoopCount(-2)
            except Exception:
                pass
            effect.play()
            self._ambient = effect
        except Exception as e:
            print(f"[!] Ambient start error: {e}")

    def stop_ambient(self):
        if self._ambient is not None:
            try:
                self._ambient.stop()
            except Exception:
                pass
            self._ambient = None

    # ---------- volume / mute ----------
    def set_volume(self, v):
        self.volume = max(0.0, min(1.0, v))
        for name, e in self._cache.items():
            if name == "ambient":
                e.setVolume(AMBIENT_VOLUME * self.volume)
            else:
                e.setVolume(self.volume)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.stop_ambient()


# Global sound engine
SOUND = None


# ============================================================
#                   LOGO LOADER
# ============================================================
def load_logo_pixmap(size=180):
    if os.path.exists(LOGO_PATH):
        try:
            pix = QPixmap(LOGO_PATH)
            if not pix.isNull():
                return pix.scaled(
                    size, size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                )
        except Exception:
            pass
        try:
            reader = QImageReader(LOGO_PATH)
            reader.setScaledSize(QSize(size, size))
            img = reader.read()
            if not img.isNull():
                return QPixmap.fromImage(img)
        except Exception:
            pass
        print("[i] Could not load SVG — using fallback shield")
    else:
        print(f"[i] Logo not found: {LOGO_PATH} — using fallback shield")
    return draw_fallback_shield(size)


def draw_fallback_shield(size=180):
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    w, h = size, size

    outer = QPolygonF([
        QPointF(w * 0.50, h * 0.04), QPointF(w * 0.92, h * 0.18),
        QPointF(w * 0.92, h * 0.52), QPointF(w * 0.50, h * 0.96),
        QPointF(w * 0.08, h * 0.52), QPointF(w * 0.08, h * 0.18),
    ])
    og = QLinearGradient(0, 0, w, h)
    og.setColorAt(0, QColor("#e8eef5"))
    og.setColorAt(0.5, QColor("#9aa8b8"))
    og.setColorAt(1, QColor("#5a6a7a"))
    p.setBrush(QBrush(og))
    p.setPen(QPen(QColor("#1a2a3a"), 2))
    p.drawPolygon(outer)

    inner = QPolygonF([
        QPointF(w * 0.50, h * 0.12), QPointF(w * 0.84, h * 0.24),
        QPointF(w * 0.84, h * 0.52), QPointF(w * 0.50, h * 0.88),
        QPointF(w * 0.16, h * 0.52), QPointF(w * 0.16, h * 0.24),
    ])
    ig = QLinearGradient(0, 0, 0, h)
    ig.setColorAt(0, QColor("#0d2a44"))
    ig.setColorAt(1, QColor("#050d18"))
    p.setBrush(QBrush(ig))
    p.setPen(QPen(QColor(COLORS["accent"]), 2.5))
    p.drawPolygon(inner)

    p.setPen(QPen(QColor(COLORS["accent"]), max(1, w * 0.008)))
    segments = [
        ((0.22, 0.34), (0.35, 0.34)), ((0.22, 0.34), (0.22, 0.42)),
        ((0.26, 0.62), (0.26, 0.52)), ((0.26, 0.52), (0.34, 0.52)),
        ((0.78, 0.34), (0.65, 0.34)), ((0.78, 0.34), (0.78, 0.42)),
        ((0.74, 0.62), (0.74, 0.52)), ((0.74, 0.52), (0.66, 0.52)),
    ]
    for (x1, y1), (x2, y2) in segments:
        p.drawLine(int(w * x1), int(h * y1), int(w * x2), int(h * y2))

    p.setBrush(QColor(COLORS["accent"]))
    p.setPen(Qt.PenStyle.NoPen)
    for px, py in [(0.22, 0.42), (0.26, 0.62), (0.78, 0.42),
                   (0.74, 0.62), (0.32, 0.68), (0.68, 0.68)]:
        p.drawEllipse(QPointF(w * px, h * py), w * 0.012, w * 0.012)

    p.setPen(QPen(QColor(COLORS["silver"]), w * 0.045,
                  Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(int(w * 0.50), int(h * 0.28), int(w * 0.50), int(h * 0.72))
    p.drawLine(int(w * 0.50), int(h * 0.28), int(w * 0.68), int(h * 0.28))
    p.drawLine(int(w * 0.50), int(h * 0.50), int(w * 0.64), int(h * 0.50))
    p.drawLine(int(w * 0.32), int(h * 0.28), int(w * 0.50), int(h * 0.28))
    p.end()
    return pix


# ============================================================
#                    ATTEMPT DOTS
# ============================================================
class AttemptDots(QWidget):
    def __init__(self, total=3):
        super().__init__()
        self.total = total
        self.remaining = total
        self.setFixedHeight(20)
        self.setFixedWidth(total * 28)

    def set_remaining(self, n):
        self.remaining = max(0, n)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = 6
        spacing = 28
        start_x = (self.width() - (self.total - 1) * spacing) / 2
        cy = self.height() / 2
        for i in range(self.total):
            cx = start_x + i * spacing
            if i < self.remaining:
                glow = QRadialGradient(cx, cy, radius * 2.5)
                glow.setColorAt(0, QColor(0, 212, 255, 120))
                glow.setColorAt(1, QColor(0, 212, 255, 0))
                p.setBrush(QBrush(glow))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(cx, cy), radius * 2.5, radius * 2.5)
                p.setBrush(QColor(COLORS["accent"]))
                p.setPen(QPen(QColor(COLORS["silver"]), 1.5))
                p.drawEllipse(QPointF(cx, cy), radius, radius)
            else:
                p.setBrush(QColor(20, 45, 70))
                p.setPen(QPen(QColor(COLORS["card_border"]), 1.5))
                p.drawEllipse(QPointF(cx, cy), radius, radius)
        p.end()


# ============================================================
#                    LOCK SCREEN WINDOW
# ============================================================
class LockScreen(QWidget):
    def __init__(self):
        super().__init__()
        self.attempts = 0
        self.authorized = False
        self.cooldown = False
        self.cooldown_left = 0
        self.password_visible = False

        self.logo_pixmap = load_logo_pixmap(200)
        self.logo_small = load_logo_pixmap(48)

        self.init_window()
        self.init_ui()
        self.block_shortcuts()

        # Lock-in sound + ambient
        QTimer.singleShot(150, lambda: SOUND and SOUND.play("lock"))
        if AMBIENT_ENABLED:
            QTimer.singleShot(600, lambda: SOUND and SOUND.start_ambient())

    # ---------- Window ----------
    def init_window(self):
        self.setWindowTitle(APP_TITLE)
        flags = (
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint
        )
        if ENV == "x11":
            flags |= Qt.WindowType.BypassWindowManagerHint
        if ENV in ("wsl", "wslg"):
            flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint

        self.setWindowFlags(flags)
        self.setCursor(Qt.CursorShape.BlankCursor)

        screen = QApplication.primaryScreen()
        self.setGeometry(screen.virtualGeometry())
        if not self.logo_small.isNull():
            self.setWindowIcon(QIcon(self.logo_small))

    # ---------- Shortcut blocking ----------
    def block_shortcuts(self):
        if ENV == "x11":
            try:
                subprocess.Popen(
                    ["xdotool", "key", "--clearmodifiers", "Escape"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
            except FileNotFoundError:
                print("[i] xdotool not installed — shortcuts not fully blocked")

    def showEvent(self, event):
        super().showEvent(event)
        self._refocus_timer = QTimer(self)
        self._refocus_timer.timeout.connect(self.keep_on_top)
        self._refocus_timer.start(500)

    def keep_on_top(self):
        if not self.authorized and self.isVisible():
            self.raise_()
            self.activateWindow()
            if ENV == "x11":
                try:
                    wid = int(self.winId())
                    subprocess.run(
                        ["xdotool", "windowactivate", "--sync", str(wid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=0.3
                    )
                except Exception:
                    pass

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.ignore(); return
        if (event.modifiers() & Qt.KeyboardModifier.AltModifier and
                event.key() == Qt.Key.Key_F4):
            event.ignore(); return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() in (Qt.Key.Key_Q, Qt.Key.Key_W, Qt.Key.Key_T):
                event.ignore(); return
        if event.key() == Qt.Key.Key_Meta:
            event.ignore(); return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if self.authorized:
            if SOUND:
                SOUND.stop_ambient()
            event.accept()
        else:
            event.ignore()
            self.shake_card()

    def changeEvent(self, event):
        if event.type() == event.Type.WindowStateChange:
            if not self.authorized:
                if ENV == "x11":
                    self.showFullScreen()
                else:
                    self.showMaximized()
        super().changeEvent(event)

    # ---------- Background ----------
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        grad = QLinearGradient(0, 0, 0, self.height())
        grad.setColorAt(0, QColor(COLORS["bg_top"]))
        grad.setColorAt(1, QColor(COLORS["bg_bottom"]))
        p.fillRect(self.rect(), QBrush(grad))

        p.setPen(QPen(QColor(0, 212, 255, 12), 1))
        for x in range(0, self.width(), 50):
            p.drawLine(x, 0, x, self.height())
        for y in range(0, self.height(), 50):
            p.drawLine(0, y, self.width(), y)

        glow = QRadialGradient(self.width() / 2, 0, 450)
        glow.setColorAt(0, QColor(0, 212, 255, 45))
        glow.setColorAt(1, QColor(0, 212, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawRect(self.rect())

        p.setPen(QPen(QColor(COLORS["accent"]), 3))
        L = 40
        m = 25
        corners = [
            (m, m, 1, 1),
            (self.width() - m, m, -1, 1),
            (m, self.height() - m, 1, -1),
            (self.width() - m, self.height() - m, -1, -1),
        ]
        for cx, cy, sx, sy in corners:
            p.drawLine(cx, cy, cx + sx * L, cy)
            p.drawLine(cx, cy, cx, cy + sy * L)
        p.end()

    # ---------- UI ----------
    def init_ui(self):
        main = QVBoxLayout()
        main.setContentsMargins(40, 40, 40, 40)
        main.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main.setSpacing(0)

        self.login_card = self.build_login_card()
        main.addWidget(self.login_card, alignment=Qt.AlignmentFlag.AlignCenter)

        self.success_card = self.build_success_card()
        self.success_card.hide()
        main.addWidget(self.success_card, alignment=Qt.AlignmentFlag.AlignCenter)

        self.cooldown_card = self.build_cooldown_card()
        self.cooldown_card.hide()
        main.addWidget(self.cooldown_card, alignment=Qt.AlignmentFlag.AlignCenter)

        self.setLayout(main)

    # ---------- Build login card ----------
    def build_login_card(self):
        card = QFrame()
        card.setFixedWidth(480)
        card.setObjectName("card")
        card.setStyleSheet(f"""
            QFrame#card {{
                background-color: {COLORS['card']};
                border: 1px solid {COLORS['card_border']};
                border-radius: 20px;
            }}
        """)
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(60)
        shadow.setColor(QColor(0, 212, 255, 80))
        shadow.setOffset(0, 10)
        card.setGraphicsEffect(shadow)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(40, 45, 40, 45)
        layout.setSpacing(18)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo = QLabel()
        logo.setPixmap(self.logo_pixmap)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("background: transparent;")
        lg = QGraphicsDropShadowEffect()
        lg.setBlurRadius(40)
        lg.setColor(QColor(0, 212, 255, 160))
        lg.setOffset(0, 0)
        logo.setGraphicsEffect(lg)
        layout.addWidget(logo, alignment=Qt.AlignmentFlag.AlignCenter)

        title = QLabel("AL-FAROOQ OS")
        title.setFont(QFont("Segoe UI", 24, QFont.Weight.Bold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            f"color: {COLORS['accent']}; background: transparent; letter-spacing: 4px;"
        )
        layout.addWidget(title)

        line = QFrame()
        line.setFixedHeight(2)
        line.setFixedWidth(200)
        line.setStyleSheet(f"""
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 transparent, stop:0.5 {COLORS['accent']}, stop:1 transparent);
        """)
        layout.addWidget(line, alignment=Qt.AlignmentFlag.AlignCenter)

        subtitle = QLabel("System Lock — Enter Password to Unlock")
        subtitle.setFont(QFont("Segoe UI", 11))
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        layout.addWidget(subtitle)
        layout.addSpacing(8)

        # --- Password input ---
        self.input_container = QFrame()
        self.input_container.setObjectName("inputContainer")
        self.input_container.setFixedHeight(54)
        self.input_container.setStyleSheet(f"""
            QFrame#inputContainer {{
                background-color: #071626;
                border: 2px solid {COLORS['card_border']};
                border-radius: 12px;
            }}
        """)
        in_layout = QHBoxLayout(self.input_container)
        in_layout.setContentsMargins(15, 0, 8, 0)
        in_layout.setSpacing(5)

        self.password_input = QLineEdit()
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("••••••••")
        self.password_input.setFont(QFont("Segoe UI", 13))
        self.password_input.setStyleSheet(f"""
            QLineEdit {{
                background: transparent; border: none;
                color: {COLORS['text']}; padding: 5px;
            }}
        """)
        self.password_input.returnPressed.connect(self.check_password)
        self.password_input.textChanged.connect(self.on_input_change)
        in_layout.addWidget(self.password_input)

        self.toggle_btn = QPushButton("👁")
        self.toggle_btn.setFixedSize(38, 38)
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none;
                color: {COLORS['text_muted']}; font-size: 18px;
            }}
            QPushButton:hover {{ color: {COLORS['accent']}; }}
        """)
        self.toggle_btn.clicked.connect(self.toggle_password_visibility)
        in_layout.addWidget(self.toggle_btn)

        layout.addWidget(self.input_container)

        self.attempt_dots = AttemptDots(MAX_ATTEMPTS)
        layout.addWidget(self.attempt_dots, alignment=Qt.AlignmentFlag.AlignCenter)

        self.status_label = QLabel(f"You have {MAX_ATTEMPTS} attempts remaining")
        self.status_label.setFont(QFont("Segoe UI", 10))
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet(
            f"color: {COLORS['warning']}; background: transparent;"
        )
        layout.addWidget(self.status_label)

        self.login_btn = QPushButton("UNLOCK  →")
        self.login_btn.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
        self.login_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.login_btn.setFixedHeight(54)
        self.login_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['accent']}, stop:1 #0077aa);
                color: {COLORS['bg_top']}; border: none;
                border-radius: 12px; font-weight: bold; letter-spacing: 2px;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #33e0ff, stop:1 #0099cc);
            }}
            QPushButton:pressed {{ background: {COLORS['accent_dim']}; }}
        """)
        self.login_btn.clicked.connect(self.check_password)

        bg = QGraphicsDropShadowEffect()
        bg.setBlurRadius(35)
        bg.setColor(QColor(0, 212, 255, 140))
        bg.setOffset(0, 5)
        self.login_btn.setGraphicsEffect(bg)

        layout.addWidget(self.login_btn)

        # --- Sound controls row ---
        sound_row = QHBoxLayout()
        sound_row.setSpacing(10)
        sound_row.setContentsMargins(0, 6, 0, 0)

        self.mute_btn = QPushButton("🔊")
        self.mute_btn.setFixedSize(34, 34)
        self.mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mute_btn.setToolTip("Toggle sound")
        self.mute_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: 1px solid {COLORS['card_border']};
                border-radius: 8px; color: {COLORS['text_muted']}; font-size: 16px;
            }}
            QPushButton:hover {{ color: {COLORS['accent']};
                                border-color: {COLORS['accent']}; }}
        """)
        self.mute_btn.clicked.connect(self.toggle_mute)
        sound_row.addWidget(self.mute_btn)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(int(SOUND_VOLUME * 100))
        self.volume_slider.setFixedHeight(28)
        self.volume_slider.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.volume_slider.setStyleSheet(f"""
            QSlider::groove:horizontal {{
                height: 4px; background: {COLORS['card_border']};
                border-radius: 2px;
            }}
            QSlider::sub-page:horizontal {{
                background: {COLORS['accent']}; border-radius: 2px;
            }}
            QSlider::handle:horizontal {{
                background: {COLORS['accent']}; width: 14px; height: 14px;
                margin: -6px 0; border-radius: 7px;
            }}
            QSlider::handle:horizontal:hover {{
                background: #33e0ff;
            }}
        """)
        self.volume_slider.valueChanged.connect(self.on_volume_change)
        sound_row.addWidget(self.volume_slider, 1)

        self.vol_label = QLabel(f"{int(SOUND_VOLUME * 100)}%")
        self.vol_label.setFont(QFont("Segoe UI", 9))
        self.vol_label.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent;"
        )
        self.vol_label.setFixedWidth(38)
        sound_row.addWidget(self.vol_label)

        layout.addLayout(sound_row)
        return card

    # ---------- Success card ----------
    def build_success_card(self):
        card = QFrame()
        card.setFixedWidth(480)
        card.setObjectName("card")
        card.setStyleSheet(f"""
            QFrame#card {{
                background-color: {COLORS['card']};
                border: 1px solid {COLORS['success']};
                border-radius: 20px;
            }}
        """)
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(60)
        shadow.setColor(QColor(0, 230, 118, 110))
        shadow.setOffset(0, 10)
        card.setGraphicsEffect(shadow)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(40, 55, 40, 55)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo = QLabel()
        logo.setPixmap(self.logo_pixmap)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo, alignment=Qt.AlignmentFlag.AlignCenter)

        check = QLabel("✓")
        check.setFixedSize(75, 75)
        check.setAlignment(Qt.AlignmentFlag.AlignCenter)
        check.setStyleSheet(f"""
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 {COLORS['success']}, stop:1 #00a854);
            border-radius: 37px; color: white;
            font-size: 42px; font-weight: bold;
        """)
        layout.addWidget(check, alignment=Qt.AlignmentFlag.AlignCenter)

        title = QLabel("ACCESS GRANTED")
        title.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            f"color: {COLORS['success']}; background: transparent; letter-spacing: 2px;"
        )
        layout.addWidget(title)

        subtitle = QLabel("Welcome to AL-FAROOQ OS\nClosing automatically...")
        subtitle.setFont(QFont("Segoe UI", 12))
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        layout.addWidget(subtitle)
        return card

    # ---------- Cooldown card ----------
    def build_cooldown_card(self):
        card = QFrame()
        card.setFixedWidth(480)
        card.setObjectName("card")
        card.setStyleSheet(f"""
            QFrame#card {{
                background-color: {COLORS['card']};
                border: 1px solid {COLORS['danger']};
                border-radius: 20px;
            }}
        """)
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(60)
        shadow.setColor(QColor(255, 59, 92, 110))
        shadow.setOffset(0, 10)
        card.setGraphicsEffect(shadow)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(40, 55, 40, 55)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo = QLabel()
        logo.setPixmap(self.logo_pixmap)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo, alignment=Qt.AlignmentFlag.AlignCenter)

        icon = QLabel("🔒")
        icon.setFixedSize(75, 75)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(f"""
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 {COLORS['danger']}, stop:1 #7a1020);
            border-radius: 37px; font-size: 36px;
        """)
        layout.addWidget(icon, alignment=Qt.AlignmentFlag.AlignCenter)

        title = QLabel("SYSTEM LOCKED")
        title.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            f"color: {COLORS['danger']}; background: transparent; letter-spacing: 2px;"
        )
        layout.addWidget(title)

        subtitle = QLabel(
            "Too many failed attempts.\n"
            "You cannot close this window.\n"
            "Please wait and try again."
        )
        subtitle.setFont(QFont("Segoe UI", 11))
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        layout.addWidget(subtitle)

        self.countdown_label = QLabel(str(COOLDOWN_SECONDS))
        self.countdown_label.setFont(QFont("Segoe UI", 40, QFont.Weight.Bold))
        self.countdown_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.countdown_label.setStyleSheet(
            f"color: {COLORS['danger']}; background: transparent;"
        )
        layout.addWidget(self.countdown_label)
        return card

    # ---------- Helpers ----------
    def on_input_change(self):
        border = COLORS['accent'] if self.password_input.text() else COLORS['card_border']
        self.input_container.setStyleSheet(f"""
            QFrame#inputContainer {{
                background-color: #071626;
                border: 2px solid {border};
                border-radius: 12px;
            }}
        """)
        if self.password_input.text():
            SOUND and SOUND.play_typing()

    def toggle_password_visibility(self):
        self.password_visible = not self.password_visible
        if self.password_visible:
            self.password_input.setEchoMode(QLineEdit.EchoMode.Normal)
            self.toggle_btn.setText("🙈")
        else:
            self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.toggle_btn.setText("👁")
        SOUND and SOUND.play("toggle")

    def toggle_mute(self):
        if SOUND is None:
            return
        if SOUND.enabled:
            SOUND.set_enabled(False)
            self.mute_btn.setText("🔇")
            self.mute_btn.setToolTip("Unmute sound")
        else:
            SOUND.set_enabled(True)
            SOUND.play("toggle")
            if AMBIENT_ENABLED:
                SOUND.start_ambient()
            self.mute_btn.setText("🔊")
            self.mute_btn.setToolTip("Mute sound")

    def on_volume_change(self, value):
        if SOUND is not None:
            SOUND.set_volume(value / 100.0)
        self.vol_label.setText(f"{value}%")

    def shake_card(self):
        anim = QPropertyAnimation(self.login_card, b"pos")
        anim.setDuration(450)
        base = self.login_card.pos()
        anim.setKeyValueAt(0.0, base)
        anim.setKeyValueAt(0.15, base + QPoint(-15, 0))
        anim.setKeyValueAt(0.30, base + QPoint(15, 0))
        anim.setKeyValueAt(0.45, base + QPoint(-10, 0))
        anim.setKeyValueAt(0.60, base + QPoint(10, 0))
        anim.setKeyValueAt(0.75, base + QPoint(-5, 0))
        anim.setKeyValueAt(1.0, base)
        anim.setEasingCurve(QEasingCurve.Type.OutElastic)
        anim.start()
        self._shake_anim = anim

    def check_password(self):
        if self.cooldown:
            return
        entered = self.password_input.text()
        if hashlib.sha256(entered.encode()).hexdigest() == PASSWORD_HASH:
            self.authorized = True
            self.show_success()
        else:
            self.attempts += 1
            remaining = MAX_ATTEMPTS - self.attempts
            self.password_input.clear()
            self.shake_card()
            self.attempt_dots.set_remaining(remaining)
            SOUND and SOUND.play_error_for_attempt(self.attempts)
            if remaining <= 0:
                self.start_cooldown()
            else:
                self.status_label.setText(
                    f"✕  Incorrect password — {remaining} attempts left"
                )
                self.status_label.setStyleSheet(
                    f"color: {COLORS['danger']}; background: transparent;"
                )

    def show_success(self):
        self.login_card.hide()
        self.success_card.show()
        SOUND and SOUND.play("granted")
        QTimer.singleShot(180, lambda: SOUND and SOUND.play("success"))
        QTimer.singleShot(SUCCESS_DELAY_MS, self.close)

    def start_cooldown(self):
        self.cooldown = True
        self.cooldown_left = COOLDOWN_SECONDS
        self.login_card.hide()
        self.cooldown_card.show()
        self.countdown_label.setText(str(self.cooldown_left))
        SOUND and SOUND.play("lock")
        QTimer.singleShot(280, lambda: SOUND and SOUND.play("warning"))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_cooldown)
        self.timer.start(1000)

    def update_cooldown(self):
        self.cooldown_left -= 1
        if self.cooldown_left <= 0:
            self.timer.stop()
            self.cooldown = False
            self.attempts = 0
            self.attempt_dots.set_remaining(MAX_ATTEMPTS)
            self.status_label.setText(f"You have {MAX_ATTEMPTS} attempts remaining")
            self.status_label.setStyleSheet(
                f"color: {COLORS['warning']}; background: transparent;"
            )
            self.cooldown_card.hide()
            self.login_card.show()
            self.password_input.clear()
            self.on_input_change()
            SOUND and SOUND.play("tick_final")
        else:
            self.countdown_label.setText(str(self.cooldown_left))
            SOUND and SOUND.play_tick(self.cooldown_left, COOLDOWN_SECONDS)


# ============================================================
#                        RUN
# ============================================================
if __name__ == "__main__":
    print(f"[i] Environment: {ENV}")
    print(f"[i] Display: {os.environ.get('DISPLAY', 'not set')}")
    print(f"[i] Wayland: {os.environ.get('WAYLAND_DISPLAY', 'not set')}")

    app = QApplication(sys.argv)
    app.setApplicationName("AL-FAROOQ OS Security")

    SOUND = SoundEngine(volume=SOUND_VOLUME)
    print(f"[i] Sound engine ready — effects: {len(SOUND._cache)}")

    window = LockScreen()
    window.showFullScreen()
    sys.exit(app.exec())
