# Сборка dist\Streamix\Streamix.exe. FFmpeg в сборку не входит.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path (Join-Path $root "models\yamnet.tflite"))) {
    throw "models\yamnet.tflite not found. See README, installation section."
}

& $python -m PyInstaller --noconfirm --clean --windowed --name Streamix `
    --icon (Join-Path $root "streamix\assets\icon.ico") `
    --paths $root `
    --add-data "$(Join-Path $root 'streamix\assets');streamix\assets" `
    --add-data "$(Join-Path $root 'models\yamnet.tflite');models" `
    --collect-all streamlink `
    --collect-all ai_edge_litert `
    --collect-data faster_whisper `
    --collect-binaries ctranslate2 `
    --distpath (Join-Path $root "dist") `
    --workpath (Join-Path $root "build") `
    --specpath (Join-Path $root "build") `
    (Join-Path $PSScriptRoot "launcher.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with code $LASTEXITCODE" }
Write-Output "Done: $(Join-Path $root 'dist\Streamix\Streamix.exe')"
