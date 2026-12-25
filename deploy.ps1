[CmdletBinding()]
param(
    [string]$Proxy = "",
    [string]$HfEndpoint = "https://huggingface.co",
    [switch]$WithNllb
)

$ErrorActionPreference = "Continue"
$root = $PSScriptRoot
$UvZipName = "uv-x86_64-pc-windows-msvc-0.14.0.zip"
$UvSha256 = "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"

function Step([string]$text) {
    Write-Host ""
    Write-Host "=== $text ===" -ForegroundColor Cyan
}

function Invoke-Uv([string[]]$UvArgs) {
    # Windows PowerShell 5.1 turns native stderr into error records.  Redirect
    # uv's progress output to a log and judge success by the exit code only.
    & $uvExe @UvArgs 2>> $uvLog
    if ($LASTEXITCODE -ne 0) {
        Write-Host "uv failed (exit $LASTEXITCODE). Last lines of $uvLog :" -ForegroundColor Red
        try { Get-Content -LiteralPath $uvLog -Tail 15 | ForEach-Object { Write-Host $_ } } catch { }
        throw "uv command failed: $($UvArgs -join ' ')"
    }
}

try {
    if (-not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
        throw "A 64-bit Windows PowerShell is required."
    }
    if (-not $HfEndpoint.StartsWith("http://") -and -not $HfEndpoint.StartsWith("https://")) {
        throw "HfEndpoint must start with http:// or https://"
    }
    Set-Location -LiteralPath $root

    if ($Proxy) {
        $env:HTTP_PROXY = $Proxy
        $env:HTTPS_PROXY = $Proxy
        $env:ALL_PROXY = $Proxy
        $env:NO_PROXY = "127.0.0.1,localhost"
        Write-Host "Using proxy: $Proxy"
    }
    $env:UV_CACHE_DIR = Join-Path $root "cache\uv"
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $root "tools\python"
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"

    $venvDir = Join-Path $root "venv"
    $py = Join-Path $venvDir "Scripts\python.exe"
    $toolsDir = Join-Path $root "tools"
    $uvExe = Join-Path $toolsDir "uv.exe"
    $uvZip = Join-Path $root ("vendor\" + $UvZipName)
    $requirements = Join-Path $root "requirements.txt"
    $assetScript = Join-Path $root "scripts\setup_assets.py"
    $tmpDir = Join-Path $root "tmp"
    $uvLog = Join-Path $tmpDir "deploy-uv.log"
    New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
    Set-Content -LiteralPath $uvLog -Value "" -Encoding ASCII

    if (-not (Test-Path -LiteralPath $requirements)) { throw "requirements.txt is missing." }
    if (-not (Test-Path -LiteralPath $assetScript)) { throw "scripts\setup_assets.py is missing." }

    Step "1/5 Preparing uv"
    New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
    if (-not (Test-Path -LiteralPath $uvExe)) {
        if (-not (Test-Path -LiteralPath $uvZip)) {
            throw "Vendored uv archive not found: $uvZip"
        }
        $actual = (Get-FileHash -LiteralPath $uvZip -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $UvSha256) {
            throw "uv archive SHA-256 mismatch: got $actual"
        }
        Expand-Archive -LiteralPath $uvZip -DestinationPath $toolsDir -Force
    }
    if (-not (Test-Path -LiteralPath $uvExe)) {
        $found = Get-ChildItem -LiteralPath $toolsDir -Recurse -File -Filter "uv.exe" -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($found) {
            Copy-Item -LiteralPath $found.FullName -Destination $uvExe -Force
        }
    }
    if (-not (Test-Path -LiteralPath $uvExe)) { throw "uv.exe was not found after extraction." }
    & $uvExe --version
    if ($LASTEXITCODE -ne 0) { throw "uv is not working (exit $LASTEXITCODE)." }

    Step "2/5 Preparing Python 3.12 and the virtual environment"
    if (-not (Test-Path -LiteralPath $py)) {
        Write-Host "Installing Python 3.12 (may take a minute) ..."
        Invoke-Uv @("python", "install", "3.12")
        if (Test-Path -LiteralPath $venvDir) {
            Invoke-Uv @("venv", "--python", "3.12", "--clear", $venvDir)
        } else {
            Invoke-Uv @("venv", "--python", "3.12", $venvDir)
        }
    }
    if (-not (Test-Path -LiteralPath $py)) { throw "venv python.exe is missing." }
    & $py --version
    if ($LASTEXITCODE -ne 0) { throw "The venv Python is not usable." }

    Step "3/5 Installing PyTorch (CPU)"
    Write-Host "This can take a few minutes ..."
    Invoke-Uv @("pip", "install", "--python", $py, "torch==2.16.0+cpu", "--index-url", "https://download.pytorch.org/whl/cpu")

    Step "4/5 Installing runtime dependencies"
    Invoke-Uv @("pip", "install", "--python", $py, "-r", $requirements)
    & $py -c "import torch, transformers, sentencepiece, imageio_ffmpeg, soundcard, webrtcvad, requests; print('torch', torch.__version__); print('transformers', transformers.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "Python import check failed." }

    Step "5/5 Downloading the engine and models (this can take several minutes)"
    Write-Host "Whisper large-v3 and OPUS-MT ja-zh are about 3.5 GB in total."
    if ($WithNllb) {
        Write-Host "NLLB-200-distilled-600M is also requested (about 2.3 GiB more)."
    }
    $assetArgs = @($assetScript, "--hf-endpoint", $HfEndpoint)
    if ($WithNllb) { $assetArgs += "--with-nllb" }
    & $py @assetArgs
    if ($LASTEXITCODE -ne 0) { throw "Asset download or verification failed (exit $LASTEXITCODE)." }

    $required = @(
        "bin\whisper\whisper-cli.exe",
        "bin\whisper\whisper-server.exe",
        "models\ggml-large-v3.bin",
        "models\opus-mt-ja-zh\pytorch_model.bin"
    )
    foreach ($relative in $required) {
        if (-not (Test-Path -LiteralPath (Join-Path $root $relative))) {
            throw "Deployment verification failed: missing $relative"
        }
    }

    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host " Deployment complete." -ForegroundColor Green
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host " Live subtitles:  double-click live-translate.cmd"
    Write-Host " Offline SRT:     drag a video onto make-subtitles.cmd"
    Write-Host ""
    Write-Host " Wait for the small window to show the 'listening' status,"
    Write-Host " then start playing a Japanese video with sound on this PC."
    Write-Host ""
} catch {
    Write-Host ""
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
