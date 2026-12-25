#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WhisperSubtitles：为日语视频生成中日双语字幕。

流程：
  1. ffmpeg 提取 16 kHz 单声道 WAV
  2. whisper.cpp (Vulkan / AMD GPU) 用 large-v3 转写日语
  3. 本地 NLLB-200 / Opus-MT 离线翻译成中文；也可通过 Google 网页接口在线翻译
  4. 输出 .ja.srt / .zh.srt / 双语 .zh-ja.srt（--order ja-zh 时双语文件为 .ja-zh.srt）

注意：whisper-cli.exe 在 Windows 上遇到含中文/日文的绝对路径会崩溃，
因此本脚本总是以工具根目录为工作目录，只向它传递 ASCII 相对路径。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from google_translate import GoogleTranslateClient, map_target_lang

ROOT = Path(__file__).resolve().parents[1]
WHISPER_EXE = ROOT / "bin" / "whisper" / "whisper-cli.exe"
MODELS_DIR = ROOT / "models"
DEFAULT_MODEL = MODELS_DIR / "ggml-large-v3.bin"
NLLB_DIR = MODELS_DIR / "nllb-200-distilled-600M"
OPUS_DIR = MODELS_DIR / "opus-mt-ja-zh"
TMP_DIR = ROOT / "tmp"

MEDIA_EXTS = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".wmv", ".flv", ".ts",
    ".mpg", ".mpeg", ".m2ts", ".rmvb",
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma",
}

JA_WRAP_COLS = 60   # 约 30 个全角字符；玩家端 1080p 一般可显示
ZH_WRAP_COLS = 50   # 约 25 个汉字
BREAK_CHARS = set("、。，．！？；：!?,;:…")
NO_LINE_START = set("、。，．！？；：）」』】〉》ー…,.!?;:)]}")

HEADER_RE = re.compile(r"^\s*[\[\(（【][^\]\)）】]{1,30}[\]\)）】]\s*$")


def log(msg: str = "") -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print(f"[警告] {msg}", flush=True)


def fmt_seconds(sec: float) -> str:
    sec = max(0.0, float(sec))
    h, rem = divmod(int(round(sec)), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}小时{m}分{s}秒"
    if m:
        return f"{m}分{s}秒"
    return f"{s}秒"


def display_width(text: str) -> int:
    """CJK 全角字符按 2 列计算，西文按 1 列。"""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def wrap_display(text: str, max_cols: int) -> str:
    """按显示宽度换行，优先在标点/空格处断行。"""
    text = text.strip()
    if not text:
        return ""
    lines: list[str] = []
    while text:
        if display_width(text) <= max_cols:
            lines.append(text)
            break
        width = 0
        cut = 0
        last_break = -1
        for idx, ch in enumerate(text):
            cw = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
            if width + cw > max_cols:
                break
            width += cw
            cut = idx + 1
            if ch in BREAK_CHARS or ch == " ":
                last_break = idx + 1
        if cut <= 0:
            cut = 1
        if last_break >= max(4, cut // 2):
            cut = last_break
        # 行首不留收尾标点：把它并回上一行
        while cut < len(text) and text[cut] in NO_LINE_START:
            cut += 1
        line = text[:cut].rstrip()
        if not line:
            line, cut = text[:1], 1
        lines.append(line)
        text = text[cut:].lstrip()
    return "\n".join(lines)


def srt_time(ms: int) -> str:
    ms = max(0, int(ms))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1_000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


@dataclass
class Segment:
    start: int  # ms
    end: int    # ms
    ja: str
    zh: str = ""

    @property
    def duration(self) -> int:
        return max(0, self.end - self.start)


# --------------------------------------------------------------------------- #
# 输入 / 音频
# --------------------------------------------------------------------------- #

def collect_inputs(paths: list[str]) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            candidates = sorted(
                (f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in MEDIA_EXTS),
                key=lambda f: str(f).lower(),
            )
        elif p.is_file():
            candidates = [p]
        else:
            warn(f"找不到输入：{raw}")
            continue
        for f in candidates:
            key = str(f.resolve()).lower()
            if key not in seen:
                seen.add(key)
                result.append(f.resolve())
    return result


def extract_audio(video: Path, wav_path: Path) -> None:
    import imageio_ffmpeg  # 延迟导入，--help 时不加载

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-i", str(video), "-map", "0:a:0", "-vn",
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"ffmpeg 提取音频失败（exit {proc.returncode}）：{detail[-800:]}")


def whisper_path_arg(p: Path) -> str:
    """给 whisper-cli 的路径参数：优先 ASCII 相对路径；必要时做 ASCII 硬链接。"""
    p = p.resolve()
    try:
        rel = os.path.relpath(p, ROOT)
    except ValueError:
        rel = None
    if rel is not None and rel.isascii():
        return Path(rel).as_posix()
    if str(p).isascii():
        return str(p)
    link_dir = TMP_DIR / "links"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / f"{hashlib.sha1(str(p).encode('utf-8')).hexdigest()[:12]}{p.suffix.lower()}"
    if not link.exists():
        try:
            os.link(p, link)
        except OSError:
            shutil.copy2(p, link)
    return link.relative_to(ROOT).as_posix()


# --------------------------------------------------------------------------- #
# Whisper
# --------------------------------------------------------------------------- #

def run_whisper(wav: Path, run_dir: Path, args: argparse.Namespace) -> str:
    """调用 whisper-cli；失败时按 Vulkan -> Vulkan(无 flash attention) -> CPU 回退。"""
    model_arg = whisper_path_arg(Path(args.model))
    audio_arg = whisper_path_arg(wav)
    out_base = (run_dir / "whisper").resolve()
    out_arg = whisper_path_arg(out_base)
    json_path = run_dir / "whisper.json"

    common = [
        str(WHISPER_EXE), "-m", model_arg, "-f", audio_arg, "-l", "ja",
        "-t", str(args.threads), "-osrt", "-oj", "-of", out_arg, "-pp",
    ]
    if not args.keep_non_speech:
        common.append("-sns")

    modes: list[tuple[str, list[str]]] = []
    if args.cpu:
        modes.append(("CPU", common + ["-ng"]))
    else:
        modes.append(("Vulkan GPU", common + ["-dev", str(args.device)]))
        modes.append(("Vulkan GPU（关闭 flash attention）", common + ["-dev", str(args.device), "-nfa"]))
        modes.append(("CPU", common + ["-ng"]))

    last_code = None
    for mode, cmd in modes:
        for stale in (run_dir / "whisper.json", run_dir / "whisper.srt"):
            if stale.exists():
                stale.unlink()
        log(f"[Whisper] 转写中（{mode}）...")
        proc = subprocess.run(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL)
        last_code = proc.returncode
        if proc.returncode == 0 and json_path.exists():
            if mode == "CPU" and not args.cpu:
                warn("Vulkan 加速不可用，已回退到 CPU 转写（速度会明显变慢）。")
            return mode
        if mode != "CPU":
            warn(f"{mode} 转写失败（exit {proc.returncode}），尝试下一个模式。")
    raise RuntimeError(f"whisper-cli 转写失败（exit {last_code}）")


def parse_whisper_json(json_path: Path) -> list[Segment]:
    data = json.loads(json_path.read_text(encoding="utf-8-sig"))
    items = data.get("transcription") or []
    segments: list[Segment] = []
    for item in items:
        text = re.sub(r"\s+", " ", str(item.get("text", ""))).strip()
        if not text:
            continue
        offsets = item.get("offsets") or {}
        try:
            start = int(offsets["from"])
            end = int(offsets["to"])
        except (KeyError, TypeError, ValueError):
            stamps = item.get("timestamps") or {}
            start = parse_srt_time(stamps.get("from", "00:00:00,000"))
            end = parse_srt_time(stamps.get("to", "00:00:00,000"))
        if end <= start:
            end = start + 300
        segments.append(Segment(start, end, text))
    segments.sort(key=lambda s: s.start)
    return segments


def parse_srt_time(value: str) -> int:
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", str(value))
    if not m:
        return 0
    h, mi, s, ms = m.groups()
    return int(h) * 3_600_000 + int(mi) * 60_000 + int(s) * 1_000 + int(ms[:3].ljust(3, "0"))


def is_meaningful(text: str) -> bool:
    if HEADER_RE.match(text):
        return False
    return any(ch.isalnum() for ch in text)


def ends_sentence(text: str) -> bool:
    return text.rstrip().endswith(("。", "！", "？", "!", "?", "…", "」", "』", "）", ")"))


def clean_segments(segments: list[Segment]) -> list[Segment]:
    cleaned: list[Segment] = []
    for seg in segments:
        text = re.sub(r"[ \t\u3000]+", " ", seg.ja).strip()
        text = text.replace("♪", "").strip()
        if not text or not is_meaningful(text):
            continue
        cleaned.append(Segment(seg.start, seg.end, text))
    return cleaned


def merge_short_segments(segments: list[Segment]) -> list[Segment]:
    """把停顿很短、上句未结束的碎片合并，给翻译更多上下文。"""
    merged: list[Segment] = []
    for seg in segments:
        if merged:
            prev = merged[-1]
            gap = seg.start - prev.end
            combined = prev.ja + seg.ja
            if (
                0 <= gap <= 250
                and not ends_sentence(prev.ja)
                and (seg.end - prev.start) <= 8_000
                and display_width(combined) <= 56
            ):
                prev.ja = combined
                prev.end = seg.end
                continue
        merged.append(Segment(seg.start, seg.end, seg.ja))
    return merged


def _split_after(text: str, punct_pattern: str) -> list[str]:
    pieces = re.findall(rf"[^{punct_pattern}]*[{punct_pattern}]+[」』）)\]]*|[^{punct_pattern}]+$", text)
    return [p.strip() for p in pieces if p.strip()]


def _split_piece_by_width(text: str, max_cols: int) -> list[str]:
    pieces: list[str] = []
    while text:
        if display_width(text) <= max_cols:
            pieces.append(text)
            break
        width = 0
        cut = 0
        for idx, ch in enumerate(text):
            cw = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
            if width + cw > max_cols:
                break
            width += cw
            cut = idx + 1
        cut = max(cut, 1)
        # 日文没有空格分词，但 Whisper 常用空格分隔句子：优先在空格处断句
        last_space = -1
        for idx, ch in enumerate(text[:cut]):
            if ch.isspace():
                last_space = idx
        if last_space >= max(2, cut // 3):
            cut = last_space + 1
        while cut < len(text) and text[cut] in NO_LINE_START:
            cut += 1
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    return [p for p in pieces if p]


def split_long_segments(segments: list[Segment]) -> list[Segment]:
    """过长/过久的段落按句末标点切分，时间按字符宽度比例分配。"""
    result: list[Segment] = []
    for seg in segments:
        if seg.duration <= 10_000 and display_width(seg.ja) <= 70:
            result.append(seg)
            continue
        pieces = _split_after(seg.ja, "。！？!?…")
        if len(pieces) == 1:
            pieces = _split_after(seg.ja, "、，,;；")
        expanded: list[str] = []
        for piece in pieces:
            if display_width(piece) <= 60:
                expanded.append(piece)
                continue
            # 先尝试在逗号/分号处切，仍过长再按显示宽度硬切
            subpieces = _split_after(piece, "、，,;；")
            if len(subpieces) <= 1:
                subpieces = [piece]
            for sub in subpieces:
                if display_width(sub) > 60:
                    expanded.extend(_split_piece_by_width(sub, 56))
                else:
                    expanded.append(sub)
        if len(expanded) <= 1:
            result.append(seg)
            continue
        weights = [max(1, display_width(p)) for p in expanded]
        total = sum(weights)
        cursor = seg.start
        for i, (piece, weight) in enumerate(zip(expanded, weights)):
            if i == len(expanded) - 1:
                end = seg.end
            else:
                end = cursor + int(round(seg.duration * weight / total))
            end = max(end, cursor + 300)
            result.append(Segment(cursor, min(end, seg.end), piece))
            cursor = end
            if cursor >= seg.end:
                break
    return result


def sanitize_timeline(segments: list[Segment]) -> list[Segment]:
    prev_end = 0
    for seg in segments:
        seg.start = max(seg.start, prev_end)
        if seg.end <= seg.start:
            seg.end = seg.start + 300
        prev_end = seg.end
    return segments


# --------------------------------------------------------------------------- #
# 翻译
# --------------------------------------------------------------------------- #

def _has_weights(directory: Path) -> bool:
    return any((directory / name).exists() for name in ("model.safetensors", "pytorch_model.bin"))


def detect_translator_backend(directory: Path) -> str:
    """根据 config.json 判断是 Marian(OPUS) 还是 NLLB/M2M100 模型。"""
    config: dict = {}
    try:
        config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    model_type = str(config.get("model_type", "")).lower()
    architectures = " ".join(str(a) for a in (config.get("architectures") or [])).lower()
    if "marian" in model_type or "marian" in architectures:
        return "opus"
    if "m2m" in model_type or "nllb" in model_type or "m2m100" in architectures:
        return "nllb"
    if (directory / "source.spm").exists() and (directory / "target.spm").exists():
        return "opus"
    return "nllb"


def resolve_translator(args: argparse.Namespace) -> tuple[str, Path | None]:
    if args.translator == "google":
        if getattr(args, "translator_model", None):
            raise RuntimeError("--translator-model 不能与 --translator google 同时使用。")
        return "google", None
    if args.translator_model:
        directory = Path(args.translator_model).expanduser()
        if not directory.is_absolute() and not directory.exists():
            directory = ROOT / directory
        directory = directory.resolve()
        if not directory.is_dir() or not _has_weights(directory):
            raise RuntimeError(f"翻译模型目录无效（缺少权重文件）：{directory}")
        backend = detect_translator_backend(directory) if args.translator == "auto" else args.translator
        return backend, directory
    # 默认优先 OPUS-MT（更快、日译中更自然）；NLLB 作为可切换的后备
    if args.translator == "auto":
        if _has_weights(OPUS_DIR):
            return "opus", OPUS_DIR
        if _has_weights(NLLB_DIR):
            return "nllb", NLLB_DIR
    elif args.translator == "opus" and _has_weights(OPUS_DIR):
        return "opus", OPUS_DIR
    elif args.translator == "nllb" and _has_weights(NLLB_DIR):
        return "nllb", NLLB_DIR
    raise RuntimeError(
        "找不到本地翻译模型（models/opus-mt-ja-zh 或 models/nllb-200-distilled-600M）。\n"
        "请参考 README.md 下载翻译模型，或加上 --no-translate 只生成日语字幕。"
    )


def clean_translation(text: str) -> str:
    text = text.replace("\u3000", " ").replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    # 中文译文统一为中文标点（保留小数点、时间等数字中间的符号）
    if re.search(r"[\u3400-\u9fff]", text):
        text = re.sub(r"\.{3,}", "……", text)
        text = re.sub(r"…{2,}", "……", text)
        text = re.sub(r"(?<!\d)\.(?!\d)", "。", text)
        text = text.replace(",", "，").replace("?", "？").replace("!", "！").replace(";", "；")
        text = re.sub(r"(?<!\d):(?!\d)", "：", text)
    text = re.sub(r"\s+", " ", text).strip()
    # 标点前后不留空格
    text = re.sub(r"\s*([，。！？；：、])\s*", r"\1", text)
    # 汉字之间不留空格
    text = re.sub(r"(?<=[\u3400-\u9fff\uf900-\ufaff])\s+(?=[\u3400-\u9fff\uf900-\ufaff])", "", text)
    return text.strip()


def polish_translation(source: str, translation: str) -> str:
    """修正 OPUS-MT 偶尔把常见日语寒暄保留成英文的问题。"""
    rules = (
        (r"こんにちは", r"\b(?:hello|hi|hey)\b", "你好"),
        (r"おはよう", r"\b(?:good morning|morning)\b", "早上好"),
        (r"こんばんは", r"\bgood evening\b", "晚上好"),
        (r"さようなら|さよなら", r"\b(?:goodbye|bye)\b", "再见"),
    )
    for source_pattern, translated_pattern, replacement in rules:
        if re.search(source_pattern, source):
            translation = re.sub(translated_pattern, replacement, translation, flags=re.IGNORECASE)
    if re.search(r"ありがと", source):
        if re.search(r"谢谢", translation):
            translation = re.sub(r"\s*[，,、]\s*\b(?:thank you|thanks|thank)\b\s*", "", translation, flags=re.IGNORECASE)
            translation = re.sub(r"\b(?:thank you|thanks|thank)\b", "", translation, flags=re.IGNORECASE)
        else:
            translation = re.sub(r"\b(?:thank you|thanks|thank)\b", "谢谢", translation, flags=re.IGNORECASE)
    return clean_translation(re.sub(r"\s+", " ", translation))


class Translator:
    def __init__(self, backend: str, model_dir: Path | None, batch_size: int, beams: int,
                 target_lang: str, proxy: str | None = None):
        self.backend = backend
        self.batch_size = max(1, batch_size)
        self.beams = max(1, beams)
        self.forced_bos = None
        self.tokenizer = None
        self.model = None
        self.google = None
        if backend == "google":
            self.torch = None
            self.google = GoogleTranslateClient(map_target_lang(target_lang), proxy=proxy)
            log(
                f"[翻译] 使用 Google 翻译（在线，目标语言 {self.google.target_lang}；"
                "识别文本会发送到 Google）"
            )
            return

        if model_dir is None:
            raise RuntimeError("本地翻译后端缺少模型目录。")
        os.environ.setdefault("TORCHINDUCTOR_CACHE_DIR", str(TMP_DIR / "torchinductor"))
        import torch
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        self.torch = torch
        t0 = time.time()
        log(f"[翻译] 加载本地模型 {model_dir.name}（{backend}）...")
        torch.set_num_threads(max(1, min(os.cpu_count() or 4, 16)))
        try:
            if backend == "nllb":
                self.tokenizer = AutoTokenizer.from_pretrained(
                    str(model_dir), src_lang="jpn_Jpan", local_files_only=True
                )
                self.tokenizer.src_lang = "jpn_Jpan"
                self.model = AutoModelForSeq2SeqLM.from_pretrained(str(model_dir), local_files_only=True)
                self.forced_bos = self.tokenizer.convert_tokens_to_ids(target_lang)
                if self.forced_bos is None or self.forced_bos == self.tokenizer.unk_token_id:
                    raise RuntimeError(f"NLLB 不支持目标语言代码：{target_lang}")
            else:
                # sentencepiece 在 Windows 上无法读取含中文的绝对路径；
                # 切到模型目录后用相对路径加载 tokenizer（Marian/OPUS 模型需要）。
                old_cwd = os.getcwd()
                try:
                    os.chdir(model_dir)
                    self.tokenizer = AutoTokenizer.from_pretrained(".", local_files_only=True)
                finally:
                    os.chdir(old_cwd)
                self.model = AutoModelForSeq2SeqLM.from_pretrained(str(model_dir), local_files_only=True)
        except Exception as exc:  # 让错误信息更友好
            raise RuntimeError(f"加载翻译模型失败：{exc}") from exc
        self.model.eval()
        gen_cfg = getattr(self.model, "generation_config", None)
        if gen_cfg is not None and getattr(gen_cfg, "max_length", None) is not None:
            gen_cfg.max_length = None
        log(f"[翻译] 模型就绪（{time.time() - t0:.1f}s）")

    def translate(self, texts: list[str]) -> list[str]:
        if not texts:
            return []
        if self.google is not None:
            results: list[str] = []
            total = len(texts)
            t0 = time.time()
            for idx, text in enumerate(texts, start=1):
                results.append(clean_translation(self.google.translate(text)))
                if idx == total or idx % max(1, self.batch_size) == 0:
                    elapsed = time.time() - t0
                    pct = idx / total * 100
                    eta = elapsed / idx * (total - idx)
                    log(
                        f"[翻译] Google {idx}/{total} 段 ({pct:.0f}%)  "
                        f"已用 {fmt_seconds(elapsed)}  预计剩余 {fmt_seconds(eta)}"
                    )
            return results
        torch = self.torch
        results: list[str] = []
        total = len(texts)
        t0 = time.time()
        for start in range(0, total, self.batch_size):
            batch = texts[start:start + self.batch_size]
            encoded = self.tokenizer(
                batch, return_tensors="pt", padding=True, truncation=True, max_length=512
            )
            kwargs = {"max_new_tokens": 220, "num_beams": self.beams}
            if self.forced_bos is not None:
                kwargs["forced_bos_token_id"] = self.forced_bos
            with torch.inference_mode():
                generated = self.model.generate(**encoded, **kwargs)
            decoded = self.tokenizer.batch_decode(generated, skip_special_tokens=True)
            cleaned = [clean_translation(x) for x in decoded]
            cleaned = [polish_translation(src, dst) for src, dst in zip(batch, cleaned)]
            if any(not x for x in cleaned):
                raise RuntimeError("翻译模型返回了空结果，请检查翻译模型文件是否完整。")
            results.extend(cleaned)
            done = len(results)
            elapsed = time.time() - t0
            pct = done / total * 100 if total else 100
            eta = elapsed / done * (total - done) if done else 0
            log(f"[翻译] {done}/{total} 段 ({pct:.0f}%)  已用 {fmt_seconds(elapsed)}  预计剩余 {fmt_seconds(eta)}")
        return results


# --------------------------------------------------------------------------- #
# 字幕输出
# --------------------------------------------------------------------------- #

def write_srt(path: Path, segments: list[Segment], kind: str, order: str) -> None:
    blocks: list[str] = []
    for idx, seg in enumerate(segments, start=1):
        ja = wrap_display(seg.ja, JA_WRAP_COLS)
        zh = wrap_display(seg.zh, ZH_WRAP_COLS)
        if kind == "ja":
            body = ja
        elif kind == "zh":
            body = zh
        else:
            body = f"{zh}\n{ja}" if order == "zh-ja" else f"{ja}\n{zh}"
        blocks.append(f"{idx}\n{srt_time(seg.start)} --> {srt_time(seg.end)}\n{body}\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(blocks), encoding="utf-8-sig", newline="\n")


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="make_subtitles.py",
        description="为日语视频生成中日双语字幕（whisper.cpp Vulkan + 本地/Google 翻译）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python make_subtitles.py \"D:\\videos\\anime.mkv\"\n"
            "  python make_subtitles.py \"D:\\videos\\ep01.mp4\" \"D:\\videos\\ep02.mp4\"\n"
            "  python make_subtitles.py \"D:\\videos\" -o \"D:\\subtitles\" --no-translate\n"
            "  python make_subtitles.py \"D:\\videos\\ep01.mp4\" --cpu --order ja-zh\n"
            "  python make_subtitles.py \"D:\\videos\\ep01.mp4\" --translator google\n"
        ),
    )
    parser.add_argument("inputs", nargs="*", help="视频/音频文件或目录（目录会递归扫描）")
    parser.add_argument("-o", "--output-dir", help="字幕输出目录（默认与视频同目录）")
    parser.add_argument("--model", default=str(DEFAULT_MODEL), help="whisper.cpp ggml 模型路径")
    parser.add_argument("--no-translate", action="store_true", help="只转写日语，不翻译")
    parser.add_argument("--translator", choices=["auto", "nllb", "opus", "google"], default="auto",
                        help="翻译后端：auto（本地，优先 opus 其次 nllb）/ opus / nllb / google（在线）")
    parser.add_argument("--translator-model", help="本地翻译模型目录（仅 opus/nllb/auto 使用）")
    parser.add_argument("--target-lang", default="zho_Hans",
                        help="目标语言：NLLB 用 zho_Hans（默认）/ zho_Hant；Google 用 zho_Hans/zho_Hant 或 zh-CN/zh-TW")
    parser.add_argument("--proxy", help="仅 Google 翻译使用，例如 http://127.0.0.1:7897；默认使用系统/环境代理")
    parser.add_argument("--beams", type=int, default=4, help="翻译 beam search 宽度（默认 4）")
    parser.add_argument("--batch-size", type=int, default=8, help="翻译批大小（默认 8）")
    parser.add_argument("--order", choices=["zh-ja", "ja-zh"], default="zh-ja",
                        help="双语字幕的上下顺序：zh-ja = 中文在上（默认），ja-zh = 日文在上")
    parser.add_argument("--cpu", action="store_true", help="跳过 Vulkan，直接用 CPU 转写")
    parser.add_argument("--device", type=int, default=0, help="Vulkan GPU 设备编号（默认 0）")
    parser.add_argument("--threads", type=int, default=min(os.cpu_count() or 4, 16), help="whisper CPU 线程数")
    parser.add_argument("--keep-non-speech", action="store_true", help="保留 [音楽]/（拍手）等非语音标记")
    parser.add_argument("--keep-temp", action="store_true", help="保留临时 WAV/JSON/SRT 便于排查")
    return parser


def validate(args: argparse.Namespace) -> None:
    if not WHISPER_EXE.exists():
        raise RuntimeError(f"找不到 whisper-cli.exe：{WHISPER_EXE}")
    model_path = Path(args.model).expanduser() if args.model else None
    if model_path is not None and not model_path.is_absolute():
        in_root = ROOT / model_path
        if in_root.exists():
            model_path = in_root
    if model_path is None or not model_path.exists():
        raise RuntimeError(
            f"找不到 Whisper 模型：{args.model}\n"
            "请参考 README.md 下载 ggml-large-v3.bin 等模型到 models 目录。"
        )
    args.model = str(model_path.resolve())
    if not args.no_translate:
        resolve_translator(args)  # 提前校验，避免转写完才发现翻译模型缺失


def process_file(video: Path, args: argparse.Namespace, translator: Translator | None) -> list[Path]:
    t0 = time.time()
    log("")
    log("=" * 64)
    log(f"输入：{video}")
    work_dir = TMP_DIR / f"job-{os.getpid()}-{hashlib.sha1(str(video).encode('utf-8')).hexdigest()[:10]}"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        wav = work_dir / "audio.wav"
        log("[1/4] 提取音频 ...")
        extract_audio(video, wav)

        log("[2/4] Whisper 转写日语 ...")
        mode = run_whisper(wav, work_dir, args)
        segments = parse_whisper_json(work_dir / "whisper.json")
        segments = clean_segments(segments)
        segments = merge_short_segments(segments)
        segments = split_long_segments(segments)
        segments = sanitize_timeline(segments)
        if not segments:
            raise RuntimeError("没有识别到日语语音（音频可能没有对白）。")
        log(f"      识别到 {len(segments)} 条字幕，模式：{mode}")

        log("[3/4] 生成日语字幕 ...")
        out_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else video.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        ja_path = out_dir / f"{video.stem}.ja.srt"
        write_srt(ja_path, segments, "ja", args.order)

        written: list[Path] = [ja_path]
        if not args.no_translate:
            assert translator is not None
            if translator.backend == "google":
                log("[4/4] 在线 Google 翻译为中文 ...")
            else:
                log("[4/4] 本地离线翻译为中文 ...")
            translations = translator.translate([s.ja for s in segments])
            for seg, zh in zip(segments, translations):
                seg.zh = zh
            zh_path = out_dir / f"{video.stem}.zh.srt"
            write_srt(zh_path, segments, "zh", args.order)
            bi_path = out_dir / f"{video.stem}.{args.order}.srt"
            write_srt(bi_path, segments, "bilingual", args.order)
            written.extend([zh_path, bi_path])
        else:
            log("[4/4] 已跳过翻译（--no-translate）")

        log(f"完成，用时 {fmt_seconds(time.time() - t0)}")
        for p in written:
            log(f"  -> {p}")
        return written
    finally:
        if not args.keep_temp:
            shutil.rmtree(work_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.inputs:
        parser.print_help()
        return 2
    try:
        validate(args)
    except RuntimeError as exc:
        log(f"[错误] {exc}")
        return 2

    files = collect_inputs(args.inputs)
    if not files:
        log("[错误] 没有找到可处理的视频/音频文件。")
        return 2
    log(f"待处理 {len(files)} 个文件")

    translator: Translator | None = None
    if not args.no_translate:
        try:
            backend, model_dir = resolve_translator(args)
            if backend == "opus" and args.target_lang != "zho_Hans":
                warn("OPUS 日译中模型固定输出简体中文，--target-lang 不会生效。")
            translator = Translator(backend, model_dir, args.batch_size, args.beams,
                                    args.target_lang, args.proxy)
        except Exception as exc:
            log(f"[错误] {exc}")
            return 2

    failures = 0
    for video in files:
        try:
            process_file(video, args, translator)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            failures += 1
            log(f"[失败] {video}")
            log(f"       {exc}")
    log("")
    log("=" * 64)
    if failures:
        log(f"全部处理结束：成功 {len(files) - failures} 个，失败 {failures} 个。")
        return 1
    log(f"全部处理结束：成功 {len(files)} 个。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消。", flush=True)
        sys.exit(130)
