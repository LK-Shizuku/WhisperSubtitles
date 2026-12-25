# Vendored dependencies

These small binaries are committed so that a fresh deployment does not depend on
external binary releases staying online. They are verified by `setup_assets.py`
and `deploy.ps1` before use.

| File | Version / source | SHA-256 |
| --- | --- | --- |
| `whisper-vulkan-win-x64-b5907.zip` | whisper.cpp Vulkan build, [ChaosG/whispercpp-vulkan-win](https://github.com/ChaosG/whispercpp-vulkan-win/releases/tag/engine-vulkan-b5907), built from official [whisper.cpp](https://github.com/ggml-org/whisper.cpp) tag `b5907` | `417f1824456ff24c5a54483379f9b4edbf7a804917ae8aef483d845596d7db11` |
| `uv-x86_64-pc-windows-msvc-0.14.0.zip` | [uv 0.14.0](https://github.com/astral-sh/uv/releases/tag/0.14.0), Windows x64 | `4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f` |

The respective license texts are in `licenses/`.

The whisper.cpp Vulkan build is a community GitHub Actions build from the
official whisper.cpp sources (the upstream project does not publish a Vulkan
Windows binary). See `scripts/setup_assets.py` for the exact pinned URL and
checksum.
