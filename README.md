# WhisperSubtitles

Windows 本地的日语视频字幕工具（默认离线，可选 Google 在线翻译），提供两种模式：

| 模式 | 入口 | 用途 |
| --- | --- | --- |
| **实时悬浮字幕** | `live-translate.cmd` | 在浏览器看日语视频时，屏幕下方出现置顶小窗，按句显示中文（大字）+ 日文原文（小字） |
| 离线字幕文件 | `make-subtitles.cmd` | 预先为视频生成 `.srt` 字幕文件，之后用播放器加载 |

- 语音识别：**whisper.cpp**，默认 **Whisper large-v3**，在 Windows 上通过 **Vulkan** 使用 AMD / Intel / NVIDIA 显卡；也可以回退到 CPU。
- 翻译：默认本地 **OPUS-MT ja-zh**（77.5M，离线）；可选本地 **NLLB-200-distilled-600M**，或在线 **Google 翻译**。
- 实时模式不需要浏览器插件，不限制浏览器；它捕获的是**系统正在播放的声音**。
- 使用本地翻译时**运行时不需要联网**；选择 Google 翻译时，识别出的日文文本会发送给 Google。不需要管理员权限，不依赖 CUDA。

> 首次部署需要联网下载约 4 GB 的模型和 Python 依赖；磁盘占用约 6.6 GB。
> 模型体积大，不放在 Git 仓库里，由一键部署脚本下载并校验 SHA-256。

---

## 一键部署

### 环境要求

- Windows 10 / 11，64 位的 x64 CPU（随仓库提供的 whisper.cpp 构建要求 AVX2）
- 建议支持 Vulkan 的显卡（AMD / NVIDIA / Intel）；CPU 也可以运行，但识别会慢很多
- 本机要有可用的音频输出设备
- 首次部署能够访问 GitHub / PyPI / Hugging Face（或者配置代理 / 镜像）
- 不需要预先安装 Git、Python、Conda 或 Visual Studio

### 步骤

1. 下载本仓库（Code → Download ZIP）并解压，或 `git clone`；进入仓库目录。
2. **双击 `deploy.cmd`**。
3. 等待窗口显示 `Deployment complete.`。
4. 双击 `live-translate.cmd` 开始实时字幕；需要 Google 翻译时用 `live-translate-google.cmd`；`make-subtitles.cmd` 用于离线生成字幕。

`deploy.cmd` 会自动完成：

- 解压仓库自带的 `uv` 和 whisper.cpp Vulkan 构建；
- 用 `uv` 安装便携 Python 3.12 并创建 `venv`；
- 安装 PyTorch（CPU 版）和 `requirements.txt` 中的依赖；
- 下载并校验 **Whisper large-v3** 与 **OPUS-MT ja-zh**；
- 解压 whisper.cpp 引擎到 `bin\whisper` 并做最后检查。

脚本幂等，可重复运行；下载中断后重新运行会从断点继续。

### 部署参数

`deploy.cmd` 会把参数转发给 `deploy.ps1`：

```bat
rem 使用代理（例如本机 Clash）
deploy.cmd -Proxy http://127.0.0.1:7897

rem 模型使用 Hugging Face 镜像
deploy.cmd -HfEndpoint https://hf-mirror.com

rem 额外安装 NLLB-200-distilled-600M（约 2.3 GiB，CC-BY-NC-4.0）
deploy.cmd -WithNllb

rem 组合使用
deploy.cmd -Proxy http://127.0.0.1:7897 -HfEndpoint https://hf-mirror.com -WithNllb
```

- 默认只下载运行所需的 **Whisper large-v3 + OPUS-MT ja-zh**。
- `-WithNllb` 安装的可选翻译模型仅用于 `--translator nllb`；它的许可是 **CC-BY-NC-4.0（非商业）**。
- 需要自动化时可直接调用：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy.ps1 -Proxy http://127.0.0.1:7897
  ```
- 如果只需要重新下载模型，可单独运行：
  ```bat
  venv\Scripts\python.exe scripts\setup_assets.py --hf-endpoint https://huggingface.co
  ```

---

## 实时悬浮字幕

**双击 `live-translate.cmd` 启动（默认本地 OPUS 翻译）。如需 Google 翻译，双击 `live-translate-google.cmd`。**

> Google 翻译模式需要联网（默认可使用系统代理）；识别出的日文文本会发送到 Google，音频不会上传。详见下文“Google 翻译（可选，在线）”。

### 使用方法

1. 先在浏览器里打开（可暂停）要看的日语视频。
2. 双击 `live-translate.cmd`；屏幕下方会出现小窗，状态从“正在启动…”变成 **“● 正在聆听”**（加载模型约 10 秒）。
3. 播放视频。**声音必须在这台电脑上播放**（耳机/扬声器均可，不能静音或音量过低）。
4. 小窗按句显示中文（大字）和日文原文（小字）；始终置顶。按住任意文字/空白处可拖动；点击右上角 **✕** 退出。
5. 关闭小窗会同时结束后台的 Whisper 服务；重复启动不会创建第二个实例。

默认使用本地翻译时，全部处理都在本机完成，声音和字幕不会上传网络；使用 `--translator google` 时，仅识别出的日文文本会发送到 Google，音频不会上传。

> 如果视频在模型加载期间就已经在播放，开头几秒可能没有字幕；等状态变成“正在聆听”后倒回或重新播放即可。
> 捕获的是**整个系统声音**，通知和其他应用的声音也会被一起识别。

### 选项

使用 `live-translate.cmd` 或 `live-translate-debug.cmd` 时，参数加在后面：

| 参数 | 说明 |
| --- | --- |
| `--audio-device NAME` | 指定音频输出设备（设备名的一部分）；默认使用系统默认输出 |
| `--list-devices` | 列出可用音频输出设备（建议用 `live-translate-debug.cmd --list-devices`，因为正常启动没有控制台） |
| `--history N` | 小窗保留最近 N 句（默认 1） |
| `--zh-only` | 只显示中文，不显示日文原文 |
| `--translator auto` / `opus` / `nllb` / `google` | 翻译后端；默认 `auto`（本地 OPUS，其次 NLLB）；`nllb` 需先用 `-WithNllb` 部署；`google` 为在线 Google 翻译（识别文本会发送给 Google） |
| `--target-lang zho_Hans` / `zho_Hant` | NLLB 目标语言（默认 `zho_Hans`）；Google 也支持 `zh-CN` / `zh-TW`；OPUS 固定简体 |
| `--proxy URL` | 仅 Google 翻译使用，例如 `http://127.0.0.1:7897`；省略时使用系统/环境代理 |
| `--beams N` | 本地翻译 beam 数量（默认 4；Google 不使用此参数） |
| `--vad-silence-ms MS` | 静音多久判定一句话结束（默认 500；越小越快，太小可能切碎） |
| `--vad-mode 0..3` | VAD 灵敏度：0 最敏感，3 最严格（默认 2） |
| `--capture-buffer-ms MS` | WASAPI 环形缓冲时长（默认 100；越大越抗系统卡顿，过小可能继续丢音频） |
| `--max-segment-ms MS` | 最长语音片段（默认 10000） |
| `--model PATH` | 换用其他 ggml 模型（例如 turbo） |
| `--cpu` | Whisper 使用 CPU（较慢，备用） |
| `--width N` / `--opacity X` | 悬浮窗宽度 / 不透明度 |
| `--log-text` | 调试用：把识别/翻译文本写入日志（默认不记录字幕文本） |
| `--auto-close N` | 调试用：N 秒后自动退出 |

示例：

```bat
rem 查看音频设备
live-translate-debug.cmd --list-devices

rem 指定音频输出设备（名称中的一部分）
live-translate.cmd --audio-device "USB Audio"

rem 显示最近两句
live-translate.cmd --history 2

rem 只显示中文
live-translate.cmd --zh-only

rem Google 翻译（使用系统代理时不需要 --proxy）
live-translate-google.cmd

rem Google 翻译 + 显式代理 + 繁体
live-translate.cmd --translator google --proxy http://127.0.0.1:7897 --target-lang zho_Hant
```

- 正常启动器用 `pythonw.exe`，没有控制台；`live-translate-debug.cmd` 会显示控制台并暂停，适合排查问题。
- 默认日志在 `tmp\live-translate.log`，Whisper 服务日志在 `tmp\whisper-server.log`。**默认不记录字幕文本**；需要调试文本时加 `--log-text`。`tmp\` 可随时清空。
- 默认捕获系统默认输出设备；如果中途切换了输出设备，关闭小窗后重新启动即可。
- 如果浏览器某种独占全屏方式导致小窗看不到，把浏览器切到窗口化/无边框窗口再试。

### 延迟与实测

在 Windows 11、AMD Radeon RX 6750 GRE 10GB、Xeon E5-2666 v3、32 GB 内存上测试：

- 启动约 **10 秒**（Whisper 服务加载与翻译模型加载并行）。
- 10 秒日语测试语音自动切成 4 句，全部识别并翻译成功。
- 句子结束后通常 **1.5–2.5 秒**出现译文：VAD 静音判定 0.5 秒 + 识别约 0.7–0.9 秒 + 翻译约 0.3–0.4 秒。
- 按句显示，不是逐词流式；连续说话超过 10 秒会被强制切段。
- Whisper 使用 Vulkan GPU；翻译（OPUS-MT）在 CPU 上运行。实际速度取决于显卡、CPU、视频语速和背景音乐。

### 识别率调优

最近一次日志里可以看到两类现象：Whisper 服务一直在产出结果，但很多片段只有约 0.4–2.0 秒；同时 `soundcard` 反复报告 `data discontinuity in recording`（采集到的音频不连续）。短片段和丢音频都会明显拉低识别率，这通常比翻译模型更关键。

- 本版本把 WASAPI 环形缓冲时长从 `soundcard` 默认的约 10ms 提高到 **100ms**（`--capture-buffer-ms`，默认 100）。系统短暂卡顿时，旧版本可能直接丢掉真实音频；扩大环形缓冲可以减少这种丢帧，而每次读取的音频块不变，不影响正常播放流程。
- 如果日志里仍频繁出现 discontinuity，可试 `--capture-buffer-ms 200`，或换一个输出设备（例如从 USB 耳机换到显示器音频）对比。
- 如果字幕被切得很碎，可试 `--vad-silence-ms 700` 或 `800`；背景音乐/噪声多时试 `--vad-mode 3`（更严格，代价是可能漏掉轻声）。
- 加 `--log-text` 后用 `live-translate-debug.cmd` 查看日志，可以区分“日语识别错了”和“中文翻译错了”。
- 确认播放器没有使用独占模式——独占模式可能绕过系统混音，导致回环捕获不到声音或录音断续。
- 如果主要问题是识别准确率且希望换个方案，优先试试下面的 **LiveCaptions-Translator**（Windows 自带 Live Captions 作为识别引擎）。

### 实时模式常见问题

- **一直“正在启动…”**：首次加载约 10 秒；查看 `tmp\live-translate.log`、`tmp\whisper-server.log`，或用 `live-translate-debug.cmd` 看控制台。
- **“正在聆听”但没有字幕**：确认声音确实从本机输出、没有静音、音量不是极低；确认播放的是日语音轨；用 `live-translate-debug.cmd --list-devices` 检查设备。
- **字幕切得碎 / 等很久**：用 `--vad-silence-ms 700` 让断句更完整；用 `--vad-mode 1` 提高对轻声的敏感度；`--beams` 影响翻译质量与速度。
- **翻译很慢**：默认 OPUS 很快；若用了 `--translator nllb`，可加 `--beams 1`。
- **Google 翻译失败 / 每句报错**：确认能访问 Google；系统代理未生效时在命令行加 `--proxy http://127.0.0.1:7897`；免费网页接口可能限流，稍后重试或切回本地 `--translator opus`。
- **日志里大量 `data discontinuity`**：见上面的“识别率调优”；默认缓冲已提高到 100ms，仍出现可试 200ms 或更换输出设备。
- **想更快 / 更省显存**：可以下载 `ggml-large-v3-turbo.bin` 后用 `--model models\ggml-large-v3-turbo.bin`；见下文“模型选择”。
- **强制结束进程后还残留 `whisper-server.exe`**：在任务管理器里结束它；正常点击 ✕ 退出会自动清理。

---

## 离线字幕文件模式

### 最简单：拖放

把视频/音频文件（或整个文件夹）拖到 **`make-subtitles.cmd`** 上。需要 Google 翻译时，把它拖到 **`make-subtitles-google.cmd`** 上。结束后在视频所在目录生成：

| 文件 | 内容 |
| --- | --- |
| `视频名.zh-ja.srt` | 中文在上、日文在下的双语字幕（默认） |
| `视频名.zh.srt` | 仅中文 |
| `视频名.ja.srt` | 仅日文 |

在播放器中手动加载 `.zh-ja.srt`；想让它自动加载，可把它复制/重命名为 `视频名.srt`。`--order ja-zh` 会改为日文在上、中文在下，此时双语文件名为 `.ja-zh.srt`。

### 命令行

```bat
make-subtitles-cli.cmd "D:\anime\ep01.mp4"
make-subtitles-cli.cmd "D:\anime" -o "D:\subtitles"
make-subtitles-cli.cmd "D:\anime\ep01.mp4" --order ja-zh
make-subtitles-cli.cmd "D:\anime\ep01.mp4" --no-translate
make-subtitles-cli.cmd "D:\anime\ep01.mp4" --model models\ggml-large-v3-turbo.bin
make-subtitles-cli.cmd "D:\anime\ep01.mp4" --translator google
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--order zh-ja` / `ja-zh` | 双语字幕上下顺序（默认 zh-ja） |
| `--no-translate` | 只生成日语字幕 |
| `-o DIR` / `--output-dir DIR` | 输出目录；默认与视频同目录 |
| `--model PATH` | 换用其他 ggml 模型 |
| `--cpu` | 禁用 Vulkan，使用 CPU |
| `--translator auto` / `opus` / `nllb` / `google` | 翻译后端；默认本地 `auto`（优先 OPUS）；`nllb` 需先用 `-WithNllb` 部署；`google` 为在线 Google 翻译 |
| `--proxy URL` | 仅 Google 翻译使用，例如 `http://127.0.0.1:7897` |
| `--target-lang zho_Hans` / `zho_Hant` | 目标语言；NLLB/Google 支持简繁；OPUS 固定简体 |
| `--beams N` / `--batch-size N` | 本地翻译质量/速度与批大小（Google 不使用 beam/batch 参数） |
| `--keep-temp` / `--keep-non-speech` | 保留中间文件 / 非语音标记 |

- 默认使用**第一条音轨**；多音轨视频需修改 `scripts\make_subtitles.py` 中的 `-map 0:a:0`。
- 支持常见视频/音频，目录会递归扫描；本地翻译会复用同一个翻译模型。
- 默认本地翻译；`--translator google` 会把每句识别出的日文发送到 Google，逐句网络请求，长视频或大量文件可能被限流。
- 该模式实测：25.2 秒视频（18.6 秒音频）完整流程约 18 秒；其中 Whisper 约 7.4 秒（含模型加载），翻译约 1 秒。

---

## 模型选择

部署时下载的是：

- `models\ggml-large-v3.bin` — Whisper large-v3，质量最好，约 2.95 GiB。
- `models\opus-mt-ja-zh\` — OPUS-MT ja-zh，速度快，约 296 MiB。
- 可选 `models\nllb-200-distilled-600M\` — 官方 NLLB，用 `deploy.cmd -WithNllb` 安装。
- `bin\whisper\` — whisper.cpp Vulkan 引擎，由仓库自带的压缩包解压得到。

如果觉得 large-v3 太慢，可以下载更小的模型（仓库默认不会自动下载）：

```bat
rem 使用代理时加 -x http://127.0.0.1:7897
curl.exe -L -x http://127.0.0.1:7897 -o models\ggml-large-v3-turbo.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
```

然后对两种模式加 `--model models\ggml-large-v3-turbo.bin`。

- 实时模式默认使用 OPUS-MT；也可切换 `--translator nllb`（需要 NLLB 已部署；它的译文不一定更准确，且更慢），或使用在线 `--translator google`。
- NLLB 的许可为 **CC-BY-NC-4.0（仅限非商业）**；OPUS-MT 镜像标注 **Apache-2.0**，原 Helsinki-NLP 仓库已下架，商用/再分发前请自行确认许可。

### Google 翻译（可选，在线）

- 实时：双击 `live-translate-google.cmd`，或命令行 `live-translate.cmd --translator google`。
- 批量：拖到 `make-subtitles-google.cmd`，或 `make-subtitles-cli.cmd "video.mp4" --translator google`。
- 使用 Google Translate 的免费网页接口，不需要模型或 API key；它是**非官方接口**，可能限流、被拦截或调整，需联网。
- 会发送识别出的**日文文本**到 Google，不发送音频；默认的本地翻译不会联网。
- 默认使用系统/环境代理；如果系统代理没有生效，加 `--proxy http://127.0.0.1:7897`。
- 批量模式会逐句请求；很长的视频可能较慢或触发限流，建议先拿一小段测试。译文通常比 OPUS-MT 更自然，但延迟更高。

---

## 故障排查

### 部署失败

- 检查网络；使用代理或镜像：
  ```bat
  deploy.cmd -Proxy http://127.0.0.1:7897 -HfEndpoint https://hf-mirror.com
  ```
- 重新运行 `deploy.cmd`：会跳过已完成项，并从 `.part` 文件继续未完成的模型下载。
- `uv` 下载 Python 或依赖失败时，确认代理能访问 GitHub、PyPI 和下载 PyTorch CPU 包的站点。
- 模型文件下载后都做 SHA-256 校验；校验失败会自动删除损坏的 `.part` 并重新下载。

### GPU 是否生效？

whisper.cpp 日志中会显示所使用的后端。`whisper-cli` / `whisper-server` 启动时如果识别不到 Vulkan 设备，会回退到 CPU。确认显卡驱动支持 Vulkan，或者安装官方显卡驱动后重试。

### whisper-cli 崩溃 / 路径问题

whisper.cpp 的 Windows 构建对非 ASCII 的**绝对路径**可能异常。仓库内的启动器会自动把路径转换为相对路径；如果手动调用 `bin\whisper\whisper-cli.exe`，请先切到仓库根目录并使用相对路径。

### 其他

- 视频没有音轨或第一条音轨不是日语时，不会识别出预期字幕；可先用播放器确认音轨。
- 移动仓库文件夹后 `venv` 的 Python 路径可能失效；建议删除旧 `venv` 后在**新位置重新运行 `deploy.cmd`**。
- 如果强制结束实时字幕进程，可能残留 `whisper-server.exe`；正常点击小窗 ✕ 退出会自动清理。
- 字幕/翻译是本地小模型生成的，专有名词、惯用语和漏译可能需要人工校对。

---

## 目录结构

```text
WhisperSubtitles/
├─ deploy.cmd                    # 一键部署入口
├─ deploy.ps1                    # PowerShell 部署脚本
├─ live-translate.cmd            # 实时悬浮字幕（本地翻译，无控制台）
├─ live-translate-google.cmd     # 实时悬浮字幕（Google 翻译）
├─ live-translate-debug.cmd      # 实时悬浮字幕（有控制台，便于排查）
├─ make-subtitles.cmd            # 离线字幕：拖放（本地翻译）
├─ make-subtitles-google.cmd     # 离线字幕：拖放（Google 翻译）
├─ make-subtitles-cli.cmd        # 离线字幕：命令行
├─ requirements.txt
├─ scripts/
│  ├─ live_translate.py          # 实时：声音回环 → VAD → Whisper → 翻译 → 小窗
│  ├─ make_subtitles.py          # 离线：提取音频 → Whisper → 翻译 → SRT
│  ├─ google_translate.py        # 可选在线 Google 翻译客户端
│  └─ setup_assets.py            # 下载/校验引擎与模型
├─ vendor/                       # 随仓库提供的 uv 与 whisper.cpp Vulkan 压缩包
│  ├─ uv-x86_64-pc-windows-msvc-0.14.0.zip
│  ├─ whisper-vulkan-win-x64-b5907.zip
│  └─ licenses/
├─ README.md
└─ THIRD_PARTY_NOTICES.md
```

部署后会生成（已在 `.gitignore` 中排除）：`venv/`、`tools/`、`models/`、`bin/`、`cache/`、`tmp/`。

---

## 可参考的现成方案

以下是调研到的相近项目，我没有在本机逐一联调；安装、语言和许可请以项目 README 为准。

| 项目 | 识别 | 翻译 | 适合 / 注意 |
| --- | --- | --- | --- |
| [LiveCaptions-Translator](https://github.com/SakiRinn/LiveCaptions-Translator) | Windows 11 自带 Live Captions | Google Translate、DeepL、LLM 等 | 调研时约 4.2k stars、Apache-2.0、维护活跃；识别改用 Windows Live Captions，通常比短片段 Whisper 更稳；需要 Windows 11 22H2+、.NET 8，并安装/启用日语 Live Captions 语言包 |
| [whisper-live-subs](https://github.com/harlyvibes/whisper-live-subs) | faster-whisper 流式识别 | 仅英语 | 专为日语直播设计：逐词更新、二次纠错、幻觉过滤、防重复；但未内置中文翻译，GPU 加速主要面向 NVIDIA |
| [TransSubtitle](https://github.com/Aboiemt/TransSubtitle) | 本地 faster-whisper | OpenAI 兼容 API / 本地 Sakura | 日语↔中文、悬浮窗，有 Windows 便携版；没有 Google 翻译；默认使用 base 模型和 CPU，项目较新（调研时 0 stars） |
| [Babel](https://github.com/akhkim/babel) | faster-whisper | Google Translate | 功能方向最接近；但配置更依赖 Stereo Mix/虚拟声卡，仓库 2025-07 后未见更新，需自行确认稳定性和许可 |

如果主要目标是“识别更准、最省事”，优先试 **LiveCaptions-Translator**；如果想继续用 Whisper 的本地 GPU，可参考 whisper-live-subs 的逐词更新、二次纠错和幻觉过滤设计。关于流式 VAD 切分对短句/边界识别的影响，也可参考 whisper.cpp 的 issue [#3951](https://github.com/ggml-org/whisper.cpp/issues/3951)。

---

## 来源与许可

- 引擎：**whisper.cpp b5907**，使用社区 GitHub Actions 构建的 Vulkan Windows 二进制；源码为 MIT 许可。Vulkan 压缩包和 `uv` 压缩包都随仓库提供，SHA-256 见 `vendor/README.md`。
- 模型：
  - Whisper large-v3：OpenAI Whisper 权重，MIT，来源 <https://huggingface.co/ggerganov/whisper.cpp>。
  - OPUS-MT ja-zh：原 `Helsinki-NLP/opus-mt-ja-zh` 已下架，使用社区镜像 <https://huggingface.co/shun89/opus-mt-ja-zh>（镜像标注 Apache-2.0）。
  - NLLB-200-distilled-600M（可选）：<https://huggingface.co/facebook/nllb-200-distilled-600M>，**CC-BY-NC-4.0**。
- Google 翻译（可选，在线）：调用 `translate.googleapis.com` 的免费网页接口，不随仓库分发代码/密钥；识别文本由 Google 处理。它是非官方接口，可能受限流或地区网络影响。
- 完整第三方组件与许可文本见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

本项目内的脚本和文档用于本地日语字幕/翻译用途；第三方组件遵循各自的许可。模型文件不随仓库分发。

---

## 已知限制

- 实时模式按句输出，不是逐词实时；延迟约 1.5–2.5 秒，长句最多 10 秒切段；本版本将采集缓冲默认提高到 100ms，但复杂音频/VAD 条件下仍可能出现短片段或漏句。
- 捕获整个系统声音，不隔离某个浏览器标签页；需要静音的通知/其他应用也会被识别。
- 默认仅支持日语 → 中文；本地翻译质量受小模型限制，Google 翻译质量更高但需要联网，且免费接口可能限流或不可用。
- 不支持说话人分离、字幕样式（ASS 样式）或界面内编辑；输出为 UTF-8 SRT。
- 无管理员权限安装；不支持 Windows 之外的系统。
