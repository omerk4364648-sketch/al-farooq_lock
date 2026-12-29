#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AL-FAROOQ OS — CLI Lock Screen for WSL
=======================================
- يعمل بالكامل داخل الطرفية (بدون PyQt / X11 / Wayland)
- نفس منطق القفل: كلمة المرور، 3 محاولات، تهدئة 15 ثانية
- محرك صوت احترافي procedural (WAV) يُشغَّل عبر aplay/paplay/ffplay
- يعمل على WSL1/WSL2 (مع أو بدون WSLg)
- لا يمكن الخروج بـ Ctrl+C أو Ctrl+D أو Ctrl+Z
"""

import sys
import os
import hashlib
import struct
import wave
import math
import random
import tempfile
import atexit
import shutil
import subprocess
import time
import signal
import termios
import tty
import select

# ============================================================
#                        SETTINGS
# ============================================================
PASSWORD_HASH = hashlib.sha256(b"sh1522001").hexdigest()
MAX_ATTEMPTS = 3
COOLDOWN_SECONDS = 15
SOUND_ENABLED = True
SOUND_VOLUME = 0.75
AMBIENT_ENABLED = True
AMBIENT_VOLUME = 0.18

# ============================================================
#                   PLAYER DETECTION
# ============================================================
def find_player():
    """ابحث عن مشغل صوت متاح داخل WSL."""
    for cmd in (
        ["paplay"],
        ["aplay", "-q"],
        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"],
        ["play", "-q"],
    ):
        if shutil.which(cmd[0]):
            return cmd
    return None

PLAYER = find_player()

# ============================================================
#                   PRO SOUND ENGINE (CLI)
# ============================================================
class SoundEngine:
    """محرك صوت procedural — يكتب WAV ويشغّلها عبر مشغل النظام."""

    RATE = 44100

    def __init__(self, volume=SOUND_VOLUME):
        self.temp_dir = tempfile.mkdtemp(prefix="alfarooq_snd_")
        atexit.register(self._cleanup)
        self.volume = volume
        self.enabled = SOUND_ENABLED
        self._files = {}
        self._ambient_proc = None
        self._last_key_ts = 0.0
        self._build_all()

    def _cleanup(self):
        try:
            self.stop_ambient()
            shutil.rmtree(self.temp_dir, ignore_errors=True)
        except Exception:
            pass

    # ---------- WAV writer ----------
    def _write_wav(self, filename, samples):
        path = os.path.join(self.temp_dir, filename)
        with wave.open(path, "w") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            frames = bytearray()
            for s in samples:
                s = max(-1.0, min(1.0, s)) * self.volume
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

    def _sine(self, freq, dur, amp=0.5, attack=0.01, release=0.05):
        n = int(dur * self.RATE)
        env = self._envelope(n, attack, release)
        return [amp * env[i] * math.sin(2 * math.pi * freq * i / self.RATE)
                for i in range(n)]

    def _square(self, freq, dur, amp=0.35, attack=0.005, release=0.03, duty=0.5):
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
            freq = (f_start * ((f_end / f_start) ** t) if curve == "exp"
                    else f_start + (f_end - f_start) * t)
            out.append(amp * env[i] * math.sin(2 * math.pi * freq * i / self.RATE))
        return out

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

    def _reverb(self, samples, decay=0.35, taps=(0.06, 0.11, 0.17, 0.23), wet=0.35):
        if not samples:
            return samples
        tail = int(max(taps) * self.RATE) + 1
        total = len(samples) + tail
        out = [0.0] * total
        for i, s in enumerate(samples):
            out[i] += s * (1 - wet)
        for k, tap in enumerate(taps):
            d = int(tap * self.RATE)
            g = wet * (decay ** k)
            for i, s in enumerate(samples):
                if i + d < total:
                    out[i + d] += s * g
        return [max(-1.0, min(1.0, s)) for s in out]

    def _chord(self, freqs, dur, wave_fn=None, amp=0.22):
        wave_fn = wave_fn or self._sine
        per = amp / max(1, len(freqs)) * 2.0
        return self._mix(*[wave_fn(f, dur, amp=per) for f in freqs])

    def _arpeggio(self, freqs, step=0.09, wave_fn=None, amp=0.28):
        wave_fn = wave_fn or self._triangle
        out = []
        for f in freqs:
            out.extend(wave_fn(f, step, amp=amp))
            out.extend(self._silence(0.015))
        return out

    # ---------- build all ----------
    def _build_all(self):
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

        e1 = self._mix(self._square(220, 0.13, amp=0.28, duty=0.4),
                       self._square(110, 0.13, amp=0.16, duty=0.4))
        e2 = self._mix(self._square(185, 0.18, amp=0.28, duty=0.4),
                       self._square(92, 0.18, amp=0.16, duty=0.4))
        self._register("error_1", self._reverb(
            self._concat(e1, self._silence(0.03), e2), decay=0.25, wet=0.20))

        e1 = self._mix(self._square(196, 0.16, amp=0.32, duty=0.3),
                       self._saw(98, 0.16, amp=0.16))
        e2 = self._mix(self._square(147, 0.22, amp=0.32, duty=0.3),
                       self._saw(73.5, 0.22, amp=0.18))
        self._register("error_2", self._reverb(self._concat(
            e1, self._silence(0.04), e2, self._silence(0.04),
            self._mix(self._square(110, 0.24, amp=0.30, duty=0.3),
                      self._saw(55, 0.24, amp=0.20)),
        ), decay=0.35, wet=0.28))

        burst = self._mix(self._square(330, 0.10, amp=0.30, duty=0.3),
                          self._saw(165, 0.10, amp=0.18))
        drop = self._freq_sweep(220, 55, 0.50, amp=0.42)
        self._register("error_3", self._reverb(self._concat(
            burst, self._silence(0.04), burst, self._silence(0.04),
            burst, self._silence(0.05), drop,
        ), decay=0.40, wet=0.35))

        c1 = self._sine(880, 0.16, amp=0.30, release=0.10)
        c2 = self._sine(1318.5, 0.26, amp=0.26, release=0.20)
        c3 = self._sine(1760, 0.34, amp=0.20, release=0.26)
        self._register("granted", self._reverb(self._mix(
            self._delay(c1, 0.00), self._delay(c2, 0.06), self._delay(c3, 0.12),
        ), decay=0.55, taps=(0.08, 0.15, 0.24, 0.33), wet=0.40))

        chord = self._chord([523.25, 659.25, 783.99, 1046.50, 1318.5],
                            dur=0.55, wave_fn=self._triangle, amp=0.38)
        arp = self._arpeggio([523.25, 659.25, 783.99, 1046.50, 1318.5],
                             step=0.085, wave_fn=self._triangle, amp=0.28)
        shimmer = self._mix(self._sine(2093, 0.60, amp=0.06, release=0.40),
                            self._sine(2637, 0.50, amp=0.04, release=0.35))
        self._register("success", self._reverb(
            self._mix(arp, self._delay(chord, 0.10), self._delay(shimmer, 0.20)),
            decay=0.55, taps=(0.09, 0.17, 0.27, 0.37), wet=0.42))

        boom = self._freq_sweep(180, 45, 0.60, amp=0.55, curve="exp")
        metal = self._mix(self._sine(740, 0.35, amp=0.14, release=0.25),
                          self._sine(1110, 0.30, amp=0.08, release=0.22))
        tail = self._sine(60, 0.45, amp=0.22, release=0.35)
        self._register("lock", self._reverb(
            self._mix(boom, self._delay(metal, 0.08), self._delay(tail, 0.25)),
            decay=0.55, taps=(0.11, 0.22, 0.33), wet=0.42))

        w1 = self._triangle(660, 0.12, amp=0.26)
        w2 = self._triangle(880, 0.12, amp=0.26)
        w3 = self._triangle(1100, 0.16, amp=0.24)
        self._register("warning", self._reverb(
            self._concat(w1, self._silence(0.05), w2, self._silence(0.05), w3),
            decay=0.30, wet=0.25))

        self._register("toggle", self._mix(
            self._sine(1200, 0.05, amp=0.18, release=0.03),
            self._sine(2400, 0.04, amp=0.06, release=0.02)))

        for idx, f in enumerate([720, 780, 840, 900, 960]):
            self._register(f"tick_{idx}", self._mix(
                self._sine(f, 0.045, amp=0.20, release=0.02),
                self._sine(f * 2, 0.030, amp=0.06, release=0.015),
                self._noise(0.010, amp=0.03, attack=0.001, release=0.008)))

        self._register("tick_final", self._reverb(self._mix(
            self._sine(1200, 0.16, amp=0.30, release=0.10),
            self._sine(1800, 0.14, amp=0.18, release=0.09),
            self._freq_sweep(1200, 600, 0.25, amp=0.16),
        ), decay=0.35, wet=0.28))

        self._register("ambient", self._build_ambient())

    def _build_ambient(self):
        dur = 3.0
        n = int(dur * self.RATE)
        f1, f2, f3 = 55.0, 82.5, 110.0
        out = [0.0] * n
        for i in range(n):
            t = i / self.RATE
            mod = 0.5 + 0.5 * math.sin(2 * math.pi * 0.25 * t)
            v = (0.55 * math.sin(2 * math.pi * f1 * t) +
                 0.25 * math.sin(2 * math.pi * f2 * t + 0.3) +
                 0.20 * math.sin(2 * math.pi * f3 * t + 0.7))
            out[i] = v * (0.55 + 0.45 * mod)
        noise = self._noise(dur, amp=0.05, attack=0.3, release=0.3)
        out = self._mix(out, noise)
        fade = int(0.15 * self.RATE)
        for i in range(fade):
            g = i / fade
            out[i] *= g
            out[n - 1 - i] *= g
        return [s * 0.6 for s in out]

    def _register(self, name, samples):
        self._files[name] = self._write_wav(f"{name}.wav", samples)

    # ---------- playback ----------
    def play(self, name):
        if not self.enabled or PLAYER is None:
            return
        path = self._files.get(name)
        if not path:
            return
        try:
            subprocess.Popen(PLAYER + [path],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except Exception as e:
            print(f"[!] Sound play error ({name}): {e}")

    def play_typing(self):
        if not self.enabled:
            return
        now = time.time()
        dt = now - self._last_key_ts if self._last_key_ts else 0.0
        self._last_key_ts = now
        idx = 2 if dt < 0.08 else (1 if dt < 0.22 else 0)
        self.play(f"key_{idx}")

    def play_error_for_attempt(self, attempt_num):
        self.play(f"error_{max(1, min(3, attempt_num))}")

    def play_tick(self, seconds_left, total):
        if seconds_left <= 1:
            self.play("tick_final")
            return
        progress = 1.0 - (seconds_left / max(1, total))
        idx = min(4, int(progress * 5))
        self.play(f"tick_{idx}")

    def start_ambient(self):
        if not AMBIENT_ENABLED or not self.enabled or PLAYER is None:
            return
        path = self._files.get("ambient")
        if not path or self._ambient_proc is not None:
            return
        try:
            # loop عبر ffplay/play إن أمكن، وإلا تكرار يدوي
            if PLAYER[0] == "ffplay":
                self._ambient_proc = subprocess.Popen(
                    PLAYER + ["-loop", "0", path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif PLAYER[0] == "play":
                self._ambient_proc = subprocess.Popen(
                    PLAYER + ["--volume", str(int(AMBIENT_VOLUME * 100)), path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                self._ambient_proc = subprocess.Popen(
                    PLAYER + [path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            self._ambient_proc = None

    def stop_ambient(self):
        if self._ambient_proc is not None:
            try:
                self._ambient_proc.terminate()
            except Exception:
                pass
            self._ambient_proc = None

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.stop_ambient()


SOUND = None

# ============================================================
#                   TERMINAL HELPERS
# ============================================================
# ANSI colors
C_RESET = "\033[0m"
C_BOLD = "\033[1m"
C_DIM = "\033[2m"
C_CYAN = "\033[38;5;51m"
C_BLUE = "\033[38;5;39m"
C_SILVER = "\033[38;5;250m"
C_GREEN = "\033[38;5;46m"
C_RED = "\033[38;5;203m"
C_YELLOW = "\033[38;5;214m"
C_GRAY = "\033[38;5;245m"

CLEAR = "\033[2J\033[H"
HIDE_CURSOR = "\033[?25l"
SHOW_CURSOR = "\033[?25h"

def term_size():
    try:
        cols, rows = shutil.get_terminal_size((80, 24))
        return cols, rows
    except Exception:
        return 80, 24

def center_text(text, width=None):
    cols, _ = term_size()
    width = width or cols
    # إزالة ANSI لحساب الطول الفعلي
    import re
    visible = re.sub(r"\033\[[0-9;]*m", "", text)
    pad = max(0, (width - len(visible)) // 2)
    return " " * pad + text

def render_logo(width=48):
    """شعار ASCII مبسّط."""
    return [
        "        ╔══════════════════════════════════╗        ",
        "        ║     ▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄     ║        ",
        "        ║   ▄█▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀█▄   ║        ",
        "        ║  ██  ┌──────────────────┐  ██  ║        ",
        "        ║  ██  │  █  █  █  █  █  │  ██  ║        ",
        "        ║  ██  │  █  █  █  █  █  │  ██  ║        ",
        "        ║  ██  │  █  █  █  █  █  │  ██  ║        ",
        "        ║   ██ └──────────────────┘ ██   ║        ",
        "        ║     ▀█▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄█▀     ║        ",
        "        ╚══════════════════════════════════╝        ",
    ]

def draw_dots(remaining, total=3):
    """نقاط المحاولات."""
    parts = []
    for i in range(total):
        if i < remaining:
            parts.append(f"{C_CYAN}●{C_RESET}")
        else:
            parts.append(f"{C_GRAY}○{C_RESET}")
    return "  ".join(parts)

def draw_box(lines, width=66):
    """رسم صندوق حول النص."""
    out = [f"{C_BLUE}╔{'═' * (width - 2)}╗{C_RESET}"]
    for line in lines:
        import re
        visible = re.sub(r"\033\[[0-9;]*m", "", line)
        pad = max(0, (width - 2 - len(visible)) // 2)
        out.append(f"{C_BLUE}║{C_RESET}{' ' * pad}{line}"
                   f"{' ' * max(0, width - 2 - len(visible) - pad)}{C_BLUE}║{C_RESET}")
    out.append(f"{C_BLUE}╚{'═' * (width - 2)}╝{C_RESET}")
    return "\n".join(out)

def read_password(prompt="Password: "):
    """قراءة كلمة مرور مع إخفائها وصد Ctrl+C."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    pw = ""
    try:
        tty.setraw(fd)
        while True:
            r, _, _ = select.select([fd], [], [], 0.1)
            if not r:
                continue
            ch = os.read(fd, 1)
            if ch in (b"\r", b"\n"):
                break
            if ch == b"\x03":  # Ctrl+C
                continue
            if ch == b"\x04":  # Ctrl+D
                continue
            if ch == b"\x1a":  # Ctrl+Z
                continue
            if ch == b"\x7f":  # Backspace
                if pw:
                    pw = pw[:-1]
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch == b"\x1b":  # Escape sequence — تجاهل
                continue
            try:
                c = ch.decode("utf-8")
            except Exception:
                continue
            if c.isprintable():
                pw += c
                sys.stdout.write("*")
                sys.stdout.flush()
                SOUND and SOUND.play_typing()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\n")
        sys.stdout.flush()
    return pw

def block_signals():
    """صد Ctrl+C / Ctrl+Z / SIGTERM."""
    for sig in (signal.SIGINT, signal.SIGTSTP, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *a: None)
        except Exception:
            pass
    # SIGQUIT إن وُجد
    if hasattr(signal, "SIGQUIT"):
        try:
            signal.signal(signal.SIGQUIT, lambda *a: None)
        except Exception:
            pass

# ============================================================
#                   SCREENS
# ============================================================
def clear_screen():
    sys.stdout.write(CLEAR + HIDE_CURSOR)
    sys.stdout.flush()

def draw_login_screen(attempts_left, status_msg=None, status_color=None):
    clear_screen()
    cols, rows = term_size()
    print()
    for line in render_logo():
        print(f"{C_CYAN}{center_text(line)}{C_RESET}")
    print()
    title = f"{C_BOLD}{C_CYAN}AL-FAROOQ OS{C_RESET}"
    print(center_text(title))
    print(center_text(f"{C_GRAY}{'─' * 42}{C_RESET}"))
    print(center_text(f"{C_SILVER}System Lock — Enter Password to Unlock{C_RESET}"))
    print()
    dots = draw_dots(attempts_left, MAX_ATTEMPTS)
    print(center_text(dots))
    if status_msg:
        color = status_color or C_YELLOW
        print(center_text(f"{color}{status_msg}{C_RESET}"))
    else:
        print(center_text(
            f"{C_YELLOW}You have {attempts_left} attempts remaining{C_RESET}"))
    print()

def draw_success_screen():
    clear_screen()
    print("\n" * 3)
    print(center_text(f"{C_GREEN}{C_BOLD}╔══════════════════════════════════════╗{C_RESET}"))
    print(center_text(f"{C_GREEN}{C_BOLD}║        ACCESS GRANTED  ✓             ║{C_RESET}"))
    print(center_text(f"{C_GREEN}{C_BOLD}╚══════════════════════════════════════╝{C_RESET}"))
    print()
    print(center_text(f"{C_SILVER}Welcome to AL-FAROOQ OS{C_RESET}"))
    print(center_text(f"{C_GRAY}Closing automatically...{C_RESET}"))

def draw_cooldown_screen(seconds_left):
    clear_screen()
    print("\n" * 3)
    print(center_text(f"{C_RED}{C_BOLD}╔══════════════════════════════════════╗{C_RESET}"))
    print(center_text(f"{C_RED}{C_BOLD}║        SYSTEM LOCKED  🔒            ║{C_RESET}"))
    print(center_text(f"{C_RED}{C_BOLD}╚══════════════════════════════════════╝{C_RESET}"))
    print()
    print(center_text(f"{C_GRAY}Too many failed attempts.{C_RESET}"))
    print(center_text(f"{C_GRAY}You cannot close this terminal.{C_RESET}"))
    print()
    print(center_text(f"{C_RED}{C_BOLD}{seconds_left}{C_RESET}"))
    print()
    print(center_text(f"{C_GRAY}Please wait and try again...{C_RESET}"))

# ============================================================
#                   MAIN LOOP
# ============================================================
def main():
    global SOUND
    block_signals()

    print(f"{C_DIM}[i] Environment: WSL (CLI mode){C_RESET}")
    print(f"{C_DIM}[i] Audio player: {PLAYER[0] if PLAYER else 'none (silent)'}{C_RESET}")

    SOUND = SoundEngine(volume=SOUND_VOLUME)
    print(f"{C_DIM}[i] Sound engine ready — effects: {len(SOUND._files)}{C_RESET}")
    time.sleep(1.0)

    SOUND.play("lock")
    if AMBIENT_ENABLED:
        time.sleep(0.6)
        SOUND.start_ambient()

    attempts = 0
    cooldown = False

    try:
        while True:
            attempts_left = MAX_ATTEMPTS - attempts
            draw_login_screen(attempts_left)

            pw = read_password(center_text(f"{C_CYAN}Password: {C_RESET}"))
            entered_hash = hashlib.sha256(pw.encode()).hexdigest()

            if entered_hash == PASSWORD_HASH:
                draw_success_screen()
                SOUND.play("granted")
                time.sleep(0.18)
                SOUND.play("success")
                time.sleep(2.0)
                SOUND.stop_ambient()
                clear_screen()
                sys.stdout.write(SHOW_CURSOR)
                sys.stdout.flush()
                print(f"{C_GREEN}[✓] Unlocked successfully.{C_RESET}")
                return 0
            else:
                attempts += 1
                remaining = MAX_ATTEMPTS - attempts
                SOUND.play_error_for_attempt(attempts)

                if remaining <= 0:
                    # cooldown
                    cooldown = True
                    cooldown_left = COOLDOWN_SECONDS
                    draw_cooldown_screen(cooldown_left)
                    SOUND.play("lock")
                    time.sleep(0.28)
                    SOUND.play("warning")

                    while cooldown_left > 0:
                        time.sleep(1.0)
                        cooldown_left -= 1
                        if cooldown_left <= 0:
                            break
                        draw_cooldown_screen(cooldown_left)
                        SOUND.play_tick(cooldown_left, COOLDOWN_SECONDS)

                    SOUND.play("tick_final")
                    attempts = 0
                    cooldown = False
                else:
                    draw_login_screen(
                        remaining,
                        status_msg=f"✕  Incorrect password — {remaining} attempts left",
                        status_color=C_RED,
                    )
                    time.sleep(1.2)
    except KeyboardInterrupt:
        # لن يصل هنا بسبب block_signals، لكن احتياط
        return main()
    finally:
        if SOUND:
            SOUND.stop_ambient()
        sys.stdout.write(SHOW_CURSOR)
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        print(f"\n{C_RED}[!] Fatal error: {e}{C_RESET}")
        sys.stdout.write(SHOW_CURSOR)
        sys.stdout.flush()
        sys.exit(1)
