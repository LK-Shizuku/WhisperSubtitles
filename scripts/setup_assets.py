#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Download and verify the engine and model assets for WhisperSubtitles.

Run this with the deployment venv's Python, after ``deploy.ps1`` has created
the environment. The whisper.cpp Vulkan bundle is vendored in the repository
and verified before extraction. Model files are downloaded from Hugging Face
in resumable chunks and checked against pinned SHA-256 hashes.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parents[1]
UA = "WhisperSubtitles-deploy/1.0"

ENGINE_ZIP_NAME = "whisper-vulkan-win-x64-b5907.zip"
ENGINE_ZIP_SHA = "417f1824456ff24c5a54483379f9b4edbf7a804917ae8aef483d845596d7db11"
ENGINE_ZIP_SIZE = 14383944
ENGINE_URL = (
    "https://github.com/ChaosG/whispercpp-vulkan-win/releases/download/"
    "engine-vulkan-b5907/whisper-vulkan-win-x64-b5907.zip"
)

WHISPER_MODEL = {
    "label": "Whisper large-v3",
    "repo": "ggerganov/whisper.cpp",
    "file": "ggml-large-v3.bin",
    "dest": "models/ggml-large-v3.bin",
    "size": 3095033483,
    "sha256": "64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2",
}

OPUS_REPO = "shun89/opus-mt-ja-zh"
OPUS_FILES = [
    {"file": "config.json", "size": 1640, "sha256": "84bd79faf353cf3233c42ed718f41060afe1ad5e2087488724c023577b7b6b31"},
    {"file": "generation_config.json", "size": 258, "sha256": "2ab60429e8730db869c88011a59c7e17fdf2abf2b63b7f98dc67e4d9206c96d5"},
    {"file": "pytorch_model.bin", "size": 310022978, "sha256": "9378b7a9f8b727fb6c501a6e6772c4634d73d8b529c5d4397689a1f7a1fed9f7"},
    {"file": "source.spm", "size": 1312134, "sha256": "25103859c8bbbe317e69b07551c55c53dc7943eebf078c56fbf5bc7f96d63289"},
    {"file": "target.spm", "size": 1312134, "sha256": "fe81460cde65383464718c26789ff8c5d818719c3f2c2c3cd36f42532579c56e"},
    {"file": "special_tokens_map.json", "size": 74, "sha256": "5e4d1f5e759d74cb1c2fe1d165cfc62b5237aa904de759380cd6f43042eec723"},
    {"file": "tokenizer_config.json", "size": 282, "sha256": "1f7fa9b99448090018e512df079726957ec5992069810c91ded13d0becda789e"},
    {"file": "vocab.json", "size": 1806212, "sha256": "c85719669d5888c2ff300bf97c33168bc2e9e1821bbf1fa52f912eea07e69e58"},
]

NLLB_REPO = "facebook/nllb-200-distilled-600M"
NLLB_FILES = [
    {"file": "config.json", "size": 846, "sha256": "f9b4081d3d108e9d06532ea8d92b932c04ed3a15ff2f87e6982f8e14db51fbc5"},
    {"file": "generation_config.json", "size": 189, "sha256": "0bb604cdb8392649176935a447ce994128f170a6908c135a17d0e3dfb8113cb2"},
    {"file": "pytorch_model.bin", "size": 2460457927, "sha256": "c266c2cfd19758b6d09c1fc31ecdf1e485509035f6b51dfe84f1ada83eefcc42"},
    {"file": "sentencepiece.bpe.model", "size": 4852054, "sha256": "14bb8dfb35c0ffdea7bc01e56cea38b9e3d5efcdcb9c251d6b40538e1aab555a"},
    {"file": "special_tokens_map.json", "size": 3548, "sha256": "992bd4ed610d644d6823081937bcc91bb8878dd556cea4ae5327f2480361330e"},
    {"file": "tokenizer.json", "size": 17331176, "sha256": "e316b82de11d0f951f370943b3c438311629547285129b0b81dadabd01bca665"},
    {"file": "tokenizer_config.json", "size": 564, "sha256": "d1aa8c3697d3e35674f97b5b7e9c99d22b010f528e80140257d97316be90d044"},
]

CHUNK_SIZE = 64 * 1024 * 1024
MAX_FAILURES = 8


def human_bytes(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MiB"


def sha256_file(path: Path, block: int = 8 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for data in iter(lambda: f.read(block), b""):
            h.update(data)
    return h.hexdigest()


def file_ok(path: Path, size: int, sha256: str) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    return sha256_file(path) == sha256


def download_file(session: requests.Session, url: str, dest: Path, size: int, sha256: str,
                  label: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    if dest.exists():
        print(f"[校验] {label}: 已有文件，正在校验 ...", flush=True)
        if file_ok(dest, size, sha256):
            print(f"[跳过] {label}: 已存在且校验通过", flush=True)
            return
        print(f"[重下] {label}: 已有文件损坏或版本不符，删除后重新下载", flush=True)
        try:
            dest.unlink()
        except OSError as exc:
            raise RuntimeError(f"无法删除旧文件 {dest}: {exc}") from exc

    if part.exists() and part.stat().st_size > size:
        part.unlink()
    if part.exists() and part.stat().st_size == size:
        print(f"[校验] {label}: 校验未完成的下载 ...", flush=True)
        if sha256_file(part) == sha256:
            part.replace(dest)
            print(f"[完成] {label}", flush=True)
            return
        part.unlink()

    print(f"[下载] {label} ({human_bytes(size)})", flush=True)
    failures = 0
    while True:
        have = part.stat().st_size if part.exists() else 0
        if have == size:
            break
        end = min(size - 1, have + CHUNK_SIZE - 1)
        before = have
        try:
            headers = {"User-Agent": UA, "Range": f"bytes={have}-{end}"}
            with session.get(url, headers=headers, stream=True, timeout=(30, 300)) as resp:
                if resp.status_code == 206:
                    content_range = resp.headers.get("Content-Range", "")
                    if not content_range.startswith(f"bytes {have}-"):
                        raise RuntimeError(
                            f"服务器返回了意外的 Content-Range: {content_range!r}（期望从 {have} 开始）")
                    mode = "ab"
                elif resp.status_code == 200:
                    # The server ignored Range (or this is the first request):
                    # restart from zero.
                    mode = "wb"
                    have = 0
                elif resp.status_code == 416:
                    # Range not satisfiable: a corrupt/oversized .part is the
                    # usual cause. Drop it and let the outer loop restart.
                    if part.exists():
                        part.unlink()
                    failures += 1
                    if failures >= MAX_FAILURES:
                        raise RuntimeError(f"下载 {label} 失败：HTTP 416")
                    time.sleep(2)
                    continue
                else:
                    resp.raise_for_status()
                    raise RuntimeError(f"下载 {label} 失败：HTTP {resp.status_code}")
                with open(part, mode) as f:
                    for block in resp.iter_content(chunk_size=1024 * 1024):
                        if not block:
                            continue
                        f.write(block)
                        have += len(block)
                        if have >= size:
                            break
            now = part.stat().st_size if part.exists() else 0
            print(f"       {human_bytes(now)} / {human_bytes(size)} ({now * 100 / size:.0f}%)", flush=True)
        except RuntimeError:
            raise
        except (requests.RequestException, OSError) as exc:
            failures += 1
            now = part.stat().st_size if part.exists() else 0
            print(f"[警告] {label}: 下载中断，{human_bytes(now)} 已保留，稍后继续 "
                  f"({failures}/{MAX_FAILURES}): {exc}", flush=True)
            if failures >= MAX_FAILURES:
                raise RuntimeError(f"下载 {label} 失败，请检查网络后重新运行部署脚本。") from exc
            time.sleep(min(15, 2 * failures))
            continue

        now = part.stat().st_size if part.exists() else 0
        if now == size:
            break
        if now <= before:
            failures += 1
            if failures >= MAX_FAILURES:
                raise RuntimeError(f"下载 {label} 失败：没有取得新的数据。")
            time.sleep(min(15, 2 * failures))
        else:
            failures = 0

    print(f"[校验] {label}: SHA-256 ...", flush=True)
    actual = sha256_file(part)
    if actual != sha256:
        try:
            part.unlink()
        except OSError:
            pass
        raise RuntimeError(
            f"{label} 的 SHA-256 不匹配（实际 {actual}，期望 {sha256}）。已删除下载的损坏文件。")
    part.replace(dest)
    print(f"[完成] {label}", flush=True)


def hf_url(endpoint: str, repo: str, filename: str) -> str:
    return f"{endpoint.rstrip('/')}/{repo}/resolve/main/{quote(filename)}"


def download_group(session: requests.Session, endpoint: str, repo: str, dest_dir: str,
                   files: list[dict], label: str) -> None:
    target = ROOT / dest_dir
    for item in files:
        download_file(
            session,
            hf_url(endpoint, repo, item["file"]),
            target / item["file"],
            int(item["size"]),
            item["sha256"],
            f"{label}: {item['file']}",
        )


def ensure_engine(session: requests.Session) -> None:
    target = ROOT / "bin" / "whisper"
    if (target / "whisper-cli.exe").is_file() and (target / "whisper-server.exe").is_file():
        print("[跳过] Whisper 引擎: bin\\whisper 已存在", flush=True)
        return

    vendor_zip = ROOT / "vendor" / ENGINE_ZIP_NAME
    work_zip = vendor_zip
    if vendor_zip.is_file() and file_ok(vendor_zip, ENGINE_ZIP_SIZE, ENGINE_ZIP_SHA):
        print("[校验] Whisper 引擎压缩包（vendored）...", flush=True)
    else:
        print("[警告] 仓库自带的 whisper.cpp Vulkan 压缩包缺失或校验失败，尝试从上游下载。", flush=True)
        work_zip = ROOT / "tmp" / "downloads" / ENGINE_ZIP_NAME
        download_file(session, ENGINE_URL, work_zip, ENGINE_ZIP_SIZE, ENGINE_ZIP_SHA,
                      "whisper.cpp Vulkan 构建压缩包")

    target.mkdir(parents=True, exist_ok=True)
    print("[安装] 解压 whisper.cpp Vulkan 引擎 ...", flush=True)
    with zipfile.ZipFile(work_zip) as zf:
        for info in zf.infolist():
            parts = Path(info.filename).parts
            if info.filename.startswith(("/", "\\")) or ".." in parts:
                raise RuntimeError(f"拒绝解压不安全的压缩包路径: {info.filename!r}")
        zf.extractall(target)

    if not (target / "whisper-cli.exe").is_file() or not (target / "whisper-server.exe").is_file():
        raise RuntimeError("Whisper 引擎解压后缺少 whisper-cli.exe 或 whisper-server.exe。")
    print("[完成] Whisper 引擎已安装到 bin\\whisper", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="下载并校验 WhisperSubtitles 的模型与识别引擎。")
    parser.add_argument("--hf-endpoint", default="https://huggingface.co",
                        help="Hugging Face 端点；可改为镜像，例如 https://hf-mirror.com")
    parser.add_argument("--with-nllb", action="store_true",
                        help="额外下载 NLLB-200-distilled-600M（约 2.3 GiB，CC-BY-NC-4.0）")
    args = parser.parse_args(argv)

    endpoint = args.hf_endpoint.strip().rstrip("/")
    if not endpoint.startswith(("http://", "https://")):
        print("错误：--hf-endpoint 必须以 http:// 或 https:// 开头", flush=True)
        return 2

    print("=" * 60, flush=True)
    print("WhisperSubtitles 资源安装", flush=True)
    print(f"工程目录: {ROOT}", flush=True)
    print(f"Hugging Face 端点: {endpoint}", flush=True)
    print("=" * 60, flush=True)

    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    try:
        ensure_engine(session)
        download_file(
            session,
            hf_url(endpoint, WHISPER_MODEL["repo"], WHISPER_MODEL["file"]),
            ROOT / WHISPER_MODEL["dest"],
            int(WHISPER_MODEL["size"]),
            WHISPER_MODEL["sha256"],
            WHISPER_MODEL["label"],
        )
        download_group(session, endpoint, OPUS_REPO, "models/opus-mt-ja-zh", OPUS_FILES, "OPUS-MT ja-zh")
        if args.with_nllb:
            download_group(session, endpoint, NLLB_REPO, "models/nllb-200-distilled-600M",
                           NLLB_FILES, "NLLB-200-distilled-600M")
        else:
            print("[提示] 未下载 NLLB-200；需要时用 deploy.cmd -WithNllb 重新运行一次部署脚本。", flush=True)
    except Exception as exc:
        print(f"\n[失败] {exc}", flush=True)
        return 1

    print("\n全部资源已就绪。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
