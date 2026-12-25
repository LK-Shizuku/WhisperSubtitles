#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
实时日译中悬浮字幕。

采集 Windows 正在播放的系统声音（WASAPI loopback），用 webrtcvad 自动断句，
通过常驻的 whisper-server（whisper.cpp Vulkan）实时识别日语，再用本地
OPUS-MT / NLLB（或可选的在线 Google 翻译）翻译成中文，在一个置顶小窗中显示
（中文为主 + 日文小字）。

无需浏览器插件；启动后只要让视频声音在本机播放即可。
"""
from __future__ import annotations

import argparse
import atexit
import io
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import wave
from collections import deque
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

TMP_DIR = ROOT / "tmp"
SERVER_EXE = ROOT / "bin" / "whisper" / "whisper-server.exe"
DEFAULT_MODEL = ROOT / "models" / "ggml-large-v3.bin"
LIVE_LOG = TMP_DIR / "live-translate.log"
SERVER_LOG = TMP_DIR / "whisper-server.log"
_instance_mutex = None

START_COLOR = "#f0c674"
READY_COLOR = "#7ee2b8"
ERROR_COLOR = "#ff8a80"
DIM_COLOR = "#8b95a5"

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def com_initialize() -> bool:
    """在当前线程初始化 COM（soundcard 在后台线程使用 WASAPI 时需要）。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        hr = ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        return hr in (0, 1)  # S_OK / S_FALSE
    except Exception:
        return False


def com_uninitialize(initialized: bool) -> None:
    if not initialized or sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.ole32.CoUninitialize()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 日志
# --------------------------------------------------------------------------- #

class _Tee:
    def __init__(self, *streams):
        self.streams = [s for s in streams if s is not None]

    def write(self, data):
        for stream in self.streams:
            try:
                stream.write(data)
            except Exception:
                pass
        return len(data)

    def flush(self):
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return "utf-8"


def setup_logging():
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if LIVE_LOG.exists() and LIVE_LOG.stat().st_size > 4 * 1024 * 1024:
            LIVE_LOG.replace(LIVE_LOG.with_name(LIVE_LOG.name + ".1"))
    except OSError:
        pass
    try:
        logf = open(LIVE_LOG, "a", encoding="utf-8", buffering=1)
    except OSError:
        logf = None
    original_out, original_err = sys.stdout, sys.stderr
    streams_out = [original_out, logf] if logf is not None else [original_out]
    streams_err = [original_err, logf] if logf is not None else [original_err]
    sys.stdout = _Tee(*streams_out)
    sys.stderr = _Tee(*streams_err)
    print(f"\n{'=' * 24} live_translate start {time.strftime('%Y-%m-%d %H:%M:%S')} {'=' * 24}", flush=True)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# --------------------------------------------------------------------------- #
# Whisper server
# --------------------------------------------------------------------------- #

class WhisperServer:
    def __init__(self, model_arg: str, port: int, threads: int, device: int):
        self.model_arg = model_arg
        self.port = port
        self.threads = threads
        self.device = device
        self.proc: subprocess.Popen | None = None
        self._logf = None
        self.mode = ""

    def start(self, mode: str, extra_args: list[str]) -> None:
        self.mode = mode
        self._logf = open(SERVER_LOG, "wb")
        cmd = [
            str(SERVER_EXE), "-m", self.model_arg, "-l", "ja",
            "-t", str(self.threads), "-dev", str(self.device),
            "--host", "127.0.0.1", "--port", str(self.port), "-sns",
        ] + extra_args
        self.proc = subprocess.Popen(
            cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL,
            stdout=self._logf, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
        )
        atexit.register(self.close)

    def wait_ready(self, timeout: float = 90.0) -> None:
        start = time.time()
        while time.time() - start < timeout:
            if self.proc is None:
                raise RuntimeError("Whisper 服务尚未启动")
            if self.proc.poll() is not None:
                raise RuntimeError(f"Whisper 服务启动失败（exit {self.proc.returncode}）：{self.log_tail()}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.3):
                    return
            except OSError:
                time.sleep(0.2)
        raise TimeoutError(f"等待 Whisper 服务就绪超时（{timeout:.0f}s）：{self.log_tail()}")

    def log_tail(self, max_bytes: int = 1200) -> str:
        try:
            if self._logf is not None:
                self._logf.flush()
            data = SERVER_LOG.read_bytes()
            return data[-max_bytes:].decode("utf-8", errors="replace").strip()
        except Exception:
            return ""

    def infer(self, wav_bytes: bytes, session) -> tuple[str, float]:
        t0 = time.time()
        resp = session.post(
            f"http://127.0.0.1:{self.port}/inference",
            files={"file": ("audio.wav", wav_bytes, "audio/wav")},
            data={"response_format": "json"},
            timeout=90,
        )
        elapsed = time.time() - t0
        if resp.status_code != 200:
            raise RuntimeError(f"Whisper 服务返回 HTTP {resp.status_code}：{resp.text[:300]}")
        obj = resp.json()
        text = (obj.get("text") or "").strip()
        return normalize_text(text), elapsed

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
            except Exception:
                pass
        if self._logf is not None:
            try:
                self._logf.close()
            except Exception:
                pass
            self._logf = None


# --------------------------------------------------------------------------- #
# VAD 断句与音频工具
# --------------------------------------------------------------------------- #

class VadSegmenter:
    def __init__(self, mode: int = 2, end_silence_ms: int = 500,
                 pre_roll_ms: int = 300, max_ms: int = 10000, min_ms: int = 200,
                 frame_ms: int = 30, sample_rate: int = 16000):
        import webrtcvad

        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.frame_samples = sample_rate * frame_ms // 1000
        self.max_frames = max(1, max_ms // frame_ms)
        self.min_ms = min_ms
        self.end_silence_ms = end_silence_ms
        self.vad = webrtcvad.Vad(mode)
        self.pre = deque(maxlen=max(1, pre_roll_ms // frame_ms))
        self.triggered = False
        self.current: list = []
        self.silence = 0
        self.speech_run = 0
        self.last_voiced = -1
        self.tail_pad_frames = 6  # 保留约 180 ms 尾音

    def _finish(self) -> list:
        import numpy as np

        out = []
        if self.current and self.last_voiced >= 0:
            keep = min(len(self.current), self.last_voiced + 1 + self.tail_pad_frames)
            segment = np.concatenate(self.current[:keep])
            if len(segment) * 1000 / self.sample_rate >= self.min_ms:
                out.append(segment)
        self.triggered = False
        self.current = []
        self.silence = 0
        self.speech_run = 0
        self.last_voiced = -1
        self.pre.clear()
        return out

    def feed(self, pcm16_frame) -> list:
        """喂入 30ms int16 单声道帧，返回已结束的语音片段列表。"""
        if len(pcm16_frame) != self.frame_samples:
            raise ValueError(f"VAD 帧长度应为 {self.frame_samples}，实际为 {len(pcm16_frame)}")
        flag = self.vad.is_speech(pcm16_frame.tobytes(), self.sample_rate)
        out = []
        if not self.triggered:
            self.pre.append(pcm16_frame)
            self.speech_run = self.speech_run + 1 if flag else 0
            if self.speech_run >= 2:
                self.triggered = True
                self.current = list(self.pre)
                self.last_voiced = len(self.current) - 1
                self.silence = 0
                self.speech_run = 0
                self.pre.clear()
            return out

        self.current.append(pcm16_frame)
        if flag:
            self.silence = 0
            self.last_voiced = len(self.current) - 1
        else:
            self.silence += self.frame_ms
        if self.silence >= self.end_silence_ms or len(self.current) >= self.max_frames:
            out = self._finish()
        return out


def make_wav_bytes(pcm16) -> bytes:
    """把 int16 单声道音频做峰值归一化并封装成 16k WAV。"""
    import numpy as np

    x = pcm16.astype(np.float32)
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak < 1e-4:
        return b""
    x = np.clip(x * (0.9 * 32767.0 / peak), -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(x.tobytes())
    return buf.getvalue()


def normalize_text(text: str) -> str:
    text = text.replace("\u3000", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_meaningful_text(text: str) -> bool:
    return bool(re.search(r"[A-Za-z0-9\u3040-\u30ff\u3400-\u9fff]", text))


# --------------------------------------------------------------------------- #
# 悬浮窗
# --------------------------------------------------------------------------- #

class SubtitleOverlay:
    def __init__(self, args: argparse.Namespace, ui_queue: queue.Queue, stop_event: threading.Event):
        import tkinter as tk

        self.tk = tk
        self.args = args
        self.ui_queue = ui_queue
        self.stop_event = stop_event
        self.closing = False
        self.history = deque(maxlen=max(1, args.history))
        self.error_text = ""
        self.placeholder = "正在启动…"
        self.ready_text = "● 正在聆听"
        self.last_ready_placeholder = "播放日语视频，字幕会自动出现在这里"

        self.root = tk.Tk()
        self.root.title("实时字幕")
        self.root.configure(bg="#0d1117")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", args.opacity)
        except Exception:
            pass

        self.screen_w = self.root.winfo_screenwidth()
        self.screen_h = self.root.winfo_screenheight()
        self.width = args.width or min(1100, max(680, int(self.screen_w * 0.62)))
        base = max(22, min(42, int(self.screen_h * 0.026)))
        self.pad = max(10, int(base * 0.45))
        self.wrap = max(300, self.width - 2 * self.pad - 12)

        bg = "#0d1117"
        border = "#2b3442"
        self.title_font = ("Microsoft YaHei UI", -max(12, int(base * 0.42)), "bold")
        self.status_font = ("Microsoft YaHei UI", -max(11, int(base * 0.38)))
        self.zh_font = ("Microsoft YaHei UI", -base, "bold")
        self.ja_font = ("Yu Gothic UI", -max(14, int(base * 0.56)))
        self.small_font = ("Microsoft YaHei UI", -max(12, int(base * 0.45)))
        self.head_font = self.title_font

        self.outer = tk.Frame(self.root, bg=bg, highlightbackground=border, highlightthickness=1)
        self.outer.pack(fill="both", expand=True)

        self.header = tk.Frame(self.outer, bg=bg)
        self.header.pack(fill="x", padx=self.pad, pady=(self.pad // 2, 0))
        self.title_label = tk.Label(self.header, text="实时字幕", bg=bg, fg="#e6edf3",
                                    font=self.title_font, anchor="w")
        self.title_label.pack(side="left")
        self.status_label = tk.Label(self.header, text="", bg=bg, fg=DIM_COLOR,
                                     font=self.status_font, anchor="w", justify="left",
                                     wraplength=max(200, self.width - 180))
        self.status_label.pack(side="left", padx=(10, 8), fill="x", expand=True)
        self.close_label = tk.Label(self.header, text="✕", bg=bg, fg=DIM_COLOR,
                                    font=self.head_font, cursor="hand2")
        self.close_label.pack(side="right")
        self.close_label.bind("<Button-1>", lambda e: self.close())

        self.content = tk.Frame(self.outer, bg=bg)
        self.content.pack(fill="both", expand=True, padx=self.pad, pady=(self.pad // 2, self.pad))

        for widget in (self.outer, self.header, self.title_label, self.status_label, self.content):
            self._bind_drag(widget)

        self._x = (self.screen_w - self.width) // 2
        self._bottom = self.screen_h - max(56, int(self.screen_h * 0.06))
        self._set_initial_geometry()
        self.set_status("正在启动…", START_COLOR)
        self._render()

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", lambda e: self.close())
        self.root.after(50, self._poll)
        self.root.after(1500, self._keep_topmost)
        if getattr(args, "auto_close", 0):
            self.root.after(int(args.auto_close * 1000), self.close)

    def _bind_drag(self, widget):
        widget.bind("<ButtonPress-1>", self._drag_start, add="+")
        widget.bind("<B1-Motion>", self._drag_move, add="+")

    def _drag_start(self, event):
        self._drag_dx = event.x_root - self.root.winfo_x()
        self._drag_dy = event.y_root - self.root.winfo_y()

    def _drag_move(self, event):
        x = event.x_root - self._drag_dx
        y = event.y_root - self._drag_dy
        self.root.geometry(f"+{x}+{y}")

    def _set_initial_geometry(self):
        height = 96
        self.root.geometry(f"{self.width}x{height}+{self._x}+{self._bottom - height}")

    def _update_geometry(self):
        self.root.update_idletasks()
        req_h = self.outer.winfo_reqheight()
        new_h = max(96, req_h)
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        cur_h = self.root.winfo_height()
        if cur_h <= 1:
            bottom = self._bottom
        else:
            bottom = y + cur_h
        new_y = max(0, min(bottom - new_h, self.screen_h - new_h))
        self.root.geometry(f"{self.width}x{new_h}+{x}+{new_y}")
        self._bottom = new_y + new_h
        self._x = x

    def _make_label(self, parent, text, font, fg, wraplength=None, pady=(0, 2), **kwargs):
        label = self.tk.Label(parent, text=text, font=font, fg=fg, bg="#0d1117",
                              justify="left", anchor="w", wraplength=wraplength or self.wrap)
        label.pack(anchor="w", fill="x", pady=pady, **kwargs)
        self._bind_drag(label)
        return label

    def _render(self):
        for child in list(self.content.winfo_children()):
            child.destroy()
        if self.error_text:
            self._make_label(self.content, "⚠ " + self.error_text, self.small_font, ERROR_COLOR, pady=(0, 6))
        if self.history:
            entries = list(self.history)
            for idx, (ja, zh) in enumerate(entries):
                newest = idx == len(entries) - 1
                zh_color = "#ffffff" if newest else DIM_COLOR
                ja_color = "#b9c3d0" if newest else DIM_COLOR
                self._make_label(self.content, zh, self.zh_font, zh_color, pady=(2, 3))
                if not self.args.zh_only:
                    self._make_label(self.content, ja, self.ja_font, ja_color, pady=(0, 8 if newest else 4))
        elif not self.error_text:
            self._make_label(self.content, self.placeholder, self.small_font, DIM_COLOR, pady=(2, 2))
        self._update_geometry()

    def set_status(self, text: str, color: str):
        text = re.sub(r"\s+", " ", text).strip()
        self.status_label.config(text=text, fg=color)
        self._update_geometry()

    def set_placeholder(self, text: str):
        self.placeholder = text
        if not self.history and not self.error_text:
            self._render()

    def set_ready(self, device_name: str, mode: str):
        name = device_name or "系统声音"
        if len(name) > 28:
            name = name[:27] + "…"
        mode_text = "" if "Vulkan" in mode else f" · {mode}"
        self.ready_text = f"● 正在聆听 · {name}{mode_text}"
        log(f"UI ready: {self.ready_text}")
        self.set_status(self.ready_text, READY_COLOR)
        self.set_placeholder(self.last_ready_placeholder)

    def add_subtitle(self, ja: str, zh: str):
        self.error_text = ""
        self.history.append((ja, zh))
        if getattr(self.args, "log_text", False):
            log(f"UI subtitle: {zh}")
        self.set_status(self.ready_text, READY_COLOR)
        self._render()

    def set_error(self, message: str):
        message = normalize_text(message)
        self.error_text = message[:260]
        log(f"UI error: {self.error_text}")
        self.set_status("⚠ 出错了", ERROR_COLOR)
        self._render()

    def _poll(self):
        try:
            while True:
                msg = self.ui_queue.get_nowait()
                kind = msg[0]
                if kind == "status":
                    self.set_status(msg[1], msg[2])
                elif kind == "ready":
                    self.set_ready(msg[1], msg[2])
                elif kind == "placeholder":
                    self.set_placeholder(msg[1])
                elif kind == "subtitle":
                    self.add_subtitle(msg[1], msg[2])
                elif kind == "error":
                    self.set_error(msg[1])
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(50, self._poll)

    def _keep_topmost(self):
        if self.closing:
            return
        try:
            self.root.attributes("-topmost", True)
        except Exception:
            pass
        self.root.after(1500, self._keep_topmost)

    def run(self):
        self.root.mainloop()

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.stop_event.set()
        try:
            self.root.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 实时应用
# --------------------------------------------------------------------------- #

class LiveApp:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.ui_queue: queue.Queue = queue.Queue()
        self.segment_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.server: WhisperServer | None = None
        self.translator = None
        self.startup_thread: threading.Thread | None = None
        self.capture_thread: threading.Thread | None = None
        self.worker_thread: threading.Thread | None = None
        self.overlay = SubtitleOverlay(args, self.ui_queue, self.stop_event)

    def run(self):
        self.startup_thread = threading.Thread(target=self._startup, daemon=True, name="startup")
        self.startup_thread.start()
        try:
            self.overlay.run()
        finally:
            self.stop_event.set()
            # 先让采集/识别线程自己停下，再关闭 server，避免请求中途被切断
            for thread in (self.capture_thread, self.worker_thread):
                if thread is not None:
                    thread.join(timeout=3)
            if self.server is not None:
                self.server.close()
            if self.startup_thread is not None:
                self.startup_thread.join(timeout=3)
            if self.server is not None:
                self.server.close()

    def _resolve_speaker(self):
        import soundcard as sc

        speakers = sc.all_speakers()
        if not speakers:
            raise RuntimeError("没有找到任何音频输出设备。")
        if self.args.audio_device:
            key = self.args.audio_device.lower()
            matches = [s for s in speakers if key in str(s.name).lower()]
            if not matches:
                names = "；".join(str(s.name) for s in speakers)
                raise RuntimeError(f"找不到音频输出设备“{self.args.audio_device}”。可用设备：{names}")
            return matches[0]
        speaker = sc.default_speaker()
        if speaker is None:
            raise RuntimeError("未找到默认音频输出设备，请确认系统有声卡/耳机输出。")
        return speaker

    def _load_translator(self):
        import make_subtitles as ms

        args = SimpleNamespace(translator=self.args.translator, translator_model=None)
        backend, model_dir = ms.resolve_translator(args)
        if backend == "opus" and self.args.target_lang != "zho_Hans":
            log("OPUS 日译中模型固定输出简体中文，--target-lang 不会生效。")
        return ms.Translator(backend, model_dir, 8, self.args.beams, self.args.target_lang,
                             getattr(self.args, "proxy", None))

    def _startup(self):
        import make_subtitles as ms

        try:
            # 校验模型路径（whisper-server 同样不能接收含中文的绝对路径）
            model_path = Path(self.args.model).expanduser()
            if not model_path.is_absolute():
                candidate = ROOT / model_path
                if candidate.exists():
                    model_path = candidate
            model_path = model_path.resolve()
            if not model_path.exists():
                raise RuntimeError(f"找不到 Whisper 模型：{model_path}")
            model_arg = ms.whisper_path_arg(model_path)

            modes: list[tuple[str, list[str]]] = []
            if self.args.cpu:
                modes.append(("CPU", ["-ng"]))
            else:
                modes.append(("Vulkan GPU", ["-dev", str(self.args.device)]))
                modes.append(("Vulkan GPU（关闭 flash attention）", ["-dev", str(self.args.device), "-nfa"]))
                modes.append(("CPU", ["-ng"]))

            translator = None
            self.ui_queue.put(("status", "正在启动模型（Whisper + 翻译）…", START_COLOR))
            self.ui_queue.put(("placeholder", "正在加载模型，请稍候…"))

            for index, (mode, extra) in enumerate(modes):
                if self.stop_event.is_set():
                    return
                self.server = WhisperServer(model_arg, self.args.port, self.args.threads, self.args.device)
                self.server.start(mode, extra)
                if translator is None:
                    # 第一次启动时，在 Whisper 加载权重的同时加载翻译模型
                    try:
                        translator = self._load_translator()
                    except Exception:
                        self.server.close()
                        raise
                    if self.stop_event.is_set():
                        self.server.close()
                        return
                try:
                    self.server.wait_ready()
                    break
                except Exception as exc:
                    log(f"Whisper 启动失败（{mode}）：{exc}")
                    self.server.close()
                    if index == len(modes) - 1:
                        raise
                    self.ui_queue.put(("status", "Whisper 启动失败，尝试备用模式…", START_COLOR))

            self.translator = translator
            log(f"whisper-server ready: mode={self.server.mode}, port={self.server.port}")
            if self.stop_event.is_set():
                self.server.close()
                return

            self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="worker")
            self.worker_thread.start()
            self.capture_thread = threading.Thread(target=self._capture_loop,
                                                   daemon=True, name="capture")
            self.capture_thread.start()
            log("startup complete")
        except Exception as exc:
            log("startup failed:\n" + traceback.format_exc())
            if self.server is not None:
                self.server.close()
            self.ui_queue.put(("error", f"启动失败：{exc}"))

    def _capture_loop(self):
        import numpy as np

        com_ok = com_initialize()
        try:
            import soundcard as sc

            speaker = self._resolve_speaker()
            loopback = sc.get_microphone(id=str(speaker.id), include_loopback=True)
            vad = VadSegmenter(mode=self.args.vad_mode, end_silence_ms=self.args.vad_silence_ms,
                               max_ms=self.args.max_segment_ms, min_ms=self.args.min_segment_ms)
            buffer_ms = max(30, min(1000, int(getattr(self.args, "capture_buffer_ms", 100))))
            buffer_frames = max(480, 16000 * buffer_ms // 1000)
            try:
                recorder = loopback.recorder(samplerate=16000, channels=1, blocksize=buffer_frames)
                log(f"capture buffer: {buffer_ms} ms ({buffer_frames} frames)")
            except Exception as exc:
                log(f"capture buffer {buffer_ms} ms unavailable, using default: {exc}")
                recorder = loopback.recorder(samplerate=16000, channels=1)
            with recorder as rec:
                self.ui_queue.put(("ready", str(loopback.name), self.server.mode))
                log(f"capture started: {loopback.name}")
                pending = np.empty(0, dtype=np.int16)
                while not self.stop_event.is_set():
                    data = rec.record(numframes=480)
                    if self.stop_event.is_set():
                        break
                    if data is None or len(data) == 0:
                        continue
                    mono = data[:, 0] if getattr(data, "ndim", 1) > 1 else data
                    frame16 = (np.clip(mono, -1.0, 1.0) * 32767.0).astype(np.int16)
                    pending = np.concatenate((pending, frame16)) if pending.size else frame16
                    while pending.size >= 480:
                        frame = pending[:480]
                        pending = pending[480:]
                        for segment in vad.feed(frame):
                            self.segment_queue.put(segment)
        except Exception as exc:
            log("capture failed:\n" + traceback.format_exc())
            self.ui_queue.put(("error", f"系统声音捕获失败：{exc}"))
        finally:
            com_uninitialize(com_ok)

    def _worker_loop(self):
        import requests

        session = requests.Session()
        session.trust_env = False
        while not self.stop_event.is_set():
            try:
                segment = self.segment_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if self.stop_event.is_set():
                break
            try:
                wav_bytes = make_wav_bytes(segment)
                if not wav_bytes:
                    continue
                ja, asr_time = self.server.infer(wav_bytes, session)
                if not is_meaningful_text(ja):
                    log(f"SKIP empty/meaningless ASR result ({asr_time:.2f}s)")
                    continue
                t0 = time.time()
                zh = self.translator.translate([ja])[0]
                mt_time = time.time() - t0
                self.ui_queue.put(("subtitle", ja, zh))
                if getattr(self.args, "log_text", False):
                    log(f"ASR {asr_time:.2f}s MT {mt_time:.2f}s | {ja} => {zh}")
                else:
                    log(f"ASR {asr_time:.2f}s MT {mt_time:.2f}s")
            except Exception as exc:
                if self.stop_event.is_set():
                    log("worker interrupted by shutdown")
                    break
                log("segment failed:\n" + traceback.format_exc())
                self.ui_queue.put(("error", f"识别/翻译失败：{exc}"))


# --------------------------------------------------------------------------- #
# 命令行
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="实时日译中悬浮字幕：捕获系统正在播放的声音，实时识别日语并翻译成中文。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  live-translate-debug.cmd --list-devices\n"
            "  live-translate-debug.cmd --audio-device \"USB Audio\"\n"
            "  live-translate-debug.cmd --history 2\n"
            "  live-translate-debug.cmd --translator google --proxy http://127.0.0.1:7897\n"
        ),
    )
    parser.add_argument("--model", default=str(DEFAULT_MODEL), help="whisper.cpp 模型（默认 large-v3）")
    parser.add_argument("--audio-device", help="音频输出设备名称的一部分，省略则使用系统默认输出")
    parser.add_argument("--list-devices", action="store_true", help="列出可捕获的音频输出设备后退出")
    parser.add_argument("--cpu", action="store_true", help="让 Whisper 使用 CPU（不使用 Vulkan GPU）")
    parser.add_argument("--device", type=int, default=0, help="Vulkan GPU 设备编号（默认 0）")
    parser.add_argument("--threads", type=int, default=min(os.cpu_count() or 4, 16), help="whisper CPU 线程数")
    parser.add_argument("--port", type=int, default=0, help="whisper-server 端口（默认自动选择空闲端口）")
    parser.add_argument("--vad-mode", type=int, choices=[0, 1, 2, 3], default=2,
                        help="WebRTC VAD 等级：0 最敏感，3 最严格（默认 2）")
    parser.add_argument("--vad-silence-ms", type=int, default=500,
                        help="说完后静音多久判定一句结束（默认 500ms，越小越快）")
    parser.add_argument("--min-segment-ms", type=int, default=200, help="最短有效语音片段（默认 200ms）")
    parser.add_argument("--max-segment-ms", type=int, default=10000, help="最长语音片段（默认 10 秒）")
    parser.add_argument("--capture-buffer-ms", type=int, default=100,
                        help="WASAPI 环形缓冲时长（毫秒，默认 100；越大越抗系统卡顿，不增加播放延迟）")
    parser.add_argument("--history", type=int, default=1, help="小窗显示最近 N 条（默认 1）")
    parser.add_argument("--zh-only", action="store_true", help="只显示中文，不显示日文原文")
    parser.add_argument("--translator", choices=["auto", "opus", "nllb", "google"], default="auto",
                        help="翻译后端：auto（本地，优先 OPUS）/ opus / nllb / google（在线）")
    parser.add_argument("--target-lang", default="zho_Hans",
                        help="目标语言：NLLB 用 zho_Hans（默认）/ zho_Hant；Google 用 zho_Hans/zho_Hant 或 zh-CN/zh-TW")
    parser.add_argument("--proxy", help="仅 Google 翻译使用，例如 http://127.0.0.1:7897；默认使用系统/环境代理")
    parser.add_argument("--beams", type=int, default=4, help="翻译 beam 数量（默认 4）")
    parser.add_argument("--opacity", type=float, default=0.88, help="悬浮窗不透明度（默认 0.88）")
    parser.add_argument("--width", type=int, default=0, help="悬浮窗宽度像素（默认自动）")
    parser.add_argument("--log-text", action="store_true",
                        help="调试用：把识别出的日文和中文译文写入日志（默认不记录字幕内容）")
    parser.add_argument("--auto-close", type=float, default=0, help="调试用：N 秒后自动退出")
    return parser


def list_devices() -> None:
    com_ok = com_initialize()
    try:
        import soundcard as sc

        print("可用的音频输出设备（默认设备会优先使用）：")
        try:
            default = sc.default_speaker()
            default_name = str(default.name) if default is not None else "<无>"
        except Exception:
            default_name = "<无>"
        for speaker in sc.all_speakers():
            mark = " [默认]" if str(speaker.name) == default_name else ""
            print(f"  {speaker.name}{mark}")
        print()
        print("可用 --audio-device 指定名称中的一部分，例如：--audio-device \"USB Audio\"")
        print(f"默认输出：{default_name}")
    finally:
        com_uninitialize(com_ok)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_devices:
        try:
            list_devices()
        except Exception as exc:
            print(f"枚举音频设备失败：{exc}")
            return 1
        return 0

    global _instance_mutex
    if sys.platform == "win32":
        try:
            import ctypes
            _instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\WhisperSubtitlesLive")
            if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                log("live_translate is already running; exiting this instance")
                return 0
        except Exception:
            log("single-instance mutex unavailable:\n" + traceback.format_exc())

    if not SERVER_EXE.exists():
        log(f"找不到 whisper-server.exe：{SERVER_EXE}")
        return 2
    if args.port <= 0:
        args.port = find_free_port()
    if args.width and args.width < 300:
        log("--width 太小，已忽略")
        args.width = 0

    log(f"model={args.model}")
    log(f"whisper-server={SERVER_EXE}")
    try:
        app = LiveApp(args)
    except Exception as exc:
        log("window create failed:\n" + traceback.format_exc())
        print(f"创建悬浮窗失败：{exc}", flush=True)
        return 1
    log("overlay window created")
    try:
        app.run()
    except KeyboardInterrupt:
        log("KeyboardInterrupt")
    finally:
        log("live_translate exit")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        try:
            log("fatal:\n" + traceback.format_exc())
        except Exception:
            pass
        raise
