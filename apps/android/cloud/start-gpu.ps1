param(
    [string]$Server = "sas207",
    [switch]$Install,
    [switch]$VerifyOnly
)
$ErrorActionPreference = "Stop"
$workspace = (Resolve-Path "$PSScriptRoot\..\..\..").Path
$root = Join-Path $workspace ".local\asr08\gpu"
$model = Join-Path $root "qwen"
$exe = Join-Path $root "run\Scripts\python.exe"
$revision = "7278e1e70fe206f11671096ffdd38061171dd6e5"
if ($Install) {
    New-Item -ItemType Directory -Force -Path $model | Out-Null
    if (!(Test-Path -LiteralPath $exe)) {
        python -m venv "$root\run"
        if ($LASTEXITCODE) { throw "Python 3.13 venv creation failed" }
    }
    & $exe -I -m pip install --index-url https://download.pytorch.org/whl/cu128 torch==2.8.0+cu128
    if ($LASTEXITCODE) { throw "PyTorch CUDA installation failed" }
    & $exe -I -m pip install transformers==4.57.6 accelerate==1.12.0 librosa soundfile nagisa==0.2.11 pytz
    if ($LASTEXITCODE) { throw "ASR runtime installation failed" }
    # Only use the local transformers backend. Omit the HTTP UI and serving stack.
    & $exe -I -m pip install --no-deps qwen-asr==0.0.6
    if ($LASTEXITCODE) { throw "Qwen-ASR installation failed" }
}
if (!(Test-Path -LiteralPath $exe)) { throw "Run with -Install first" }
foreach ($line in Get-Content -LiteralPath "$PSScriptRoot\gpu-model.sha256") {
    $hash, $filename = $line -split '  ', 2
    if ($filename -notmatch '^[a-z0-9_.-]+$') { throw "Invalid model manifest" }
    $dest = Join-Path $model $filename
    if ($Install -and !(Test-Path -LiteralPath $dest)) {
        curl.exe -fLsS --retry 3 "https://huggingface.co/Qwen/Qwen3-ASR-1.7B/resolve/$revision/$filename" -o "$dest.part"
        if ($LASTEXITCODE -or (Get-FileHash -LiteralPath "$dest.part").Hash -ne $hash) { throw "Download failed for $filename" }
        Rename-Item -LiteralPath "$dest.part" -NewName $filename
    }
    if ((Get-FileHash -LiteralPath $dest).Hash -ne $hash) { throw "Invalid file $filename" }
}
if ($VerifyOnly) { Write-Output "Model verified"; return }
$env:OPENBLAS_NUM_THREADS = "1"
$env:PYTHONNOUSERSITE = "1"
$env:PYTHONPATH = ""
& $exe -B "$PSScriptRoot\gpu_worker.py" $model $Server
if ($LASTEXITCODE) { throw "GPU worker terminated" }
