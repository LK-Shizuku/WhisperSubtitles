# Third-party notices and sources

This repository's own scripts and launchers are provided as-is. The following
third-party components are downloaded at deployment time or vendored in the
repository. Their own licenses apply.

## Vendored binaries

- **whisper.cpp** — <https://github.com/ggml-org/whisper.cpp> — MIT. The Windows
  Vulkan binary is built from the official `b5907` tag by
  [ChaosG/whispercpp-vulkan-win](https://github.com/ChaosG/whispercpp-vulkan-win/releases/tag/engine-vulkan-b5907)
  (GitHub Actions workflow pinned to the official sources). License text:
  `vendor/licenses/whisper.cpp-MIT.txt`.
- **uv 0.14.0** — <https://github.com/astral-sh/uv> — dual MIT / Apache-2.0.
  License texts: `vendor/licenses/uv-MIT.txt`, `vendor/licenses/uv-APACHE.txt`.

## Models downloaded at deployment time

- **Whisper large-v3** (`ggml-large-v3.bin`) — OpenAI Whisper weights, MIT.
  Distributed via <https://huggingface.co/ggerganov/whisper.cpp>.
- **OPUS-MT ja-zh** — the original
  `Helsinki-NLP/opus-mt-ja-zh` repository has been withdrawn from Hugging Face;
  deployment downloads the community mirror
  <https://huggingface.co/shun89/opus-mt-ja-zh>. The mirror model card states
  **Apache-2.0**. The weights are SHA-256 pinned in `scripts/setup_assets.py`.
  Review the model card before redistribution or commercial use.
- **NLLB-200-distilled-600M** (optional) —
  <https://huggingface.co/facebook/nllb-200-distilled-600M> — **CC-BY-NC-4.0**
  (non-commercial). Downloaded only with `deploy.cmd -WithNllb`.

## Optional online translation

- **Google Translate** — optional runtime translation option using the
  `translate.googleapis.com` free web endpoint. This is not an official Google
  Cloud Translation API integration; it requires network access, may be rate
  limited, and sends the recognized Japanese text to Google. No Google code or
  credentials are bundled with this repository.

## Python packages

Installed from PyPI / the PyTorch CPU index at deployment time. See
`requirements.txt` and `deploy.ps1`. Key projects:

- PyTorch (BSD-3-Clause) — <https://pytorch.org/>
- Hugging Face Transformers (Apache-2.0) — <https://github.com/huggingface/transformers>
- SentencePiece (Apache-2.0) — <https://github.com/google/sentencepiece>
- SoundCard (BSD-3-Clause) — <https://github.com/bastibe/SoundCard>
- webrtcvad-wheels (see package metadata) — <https://pypi.org/project/webrtcvad-wheels/>
- imageio-ffmpeg (BSD-2-Clause) — <https://github.com/imageio/imageio-ffmpeg>
- Requests (Apache-2.0) — <https://requests.readthedocs.io/>

The Python runtime is installed by uv from python-build-standalone and is
subject to Python's PSF license.
