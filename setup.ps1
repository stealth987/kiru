# Fetches everything Kiru needs into this folder. Safe to run again: finished downloads are kept, and Kiru.exe is updated.
#   setup.cmd            Kiru itself (about 120 MB of ffmpeg, and Python packages for the app)
#   setup.cmd -Build     the same, but builds Kiru.exe from the source with Rust instead of downloading it
#   setup-ai.cmd         the optional local AI, Qwen 4 (about 44 GB)
param([switch]$Build, [switch]$AI, [switch]$Yes)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = 'https://github.com/stealth987/kiru'

function Stop-Setup($why) { Write-Host "`n$why" -ForegroundColor Yellow; exit 1 }
function Confirm-Step($question) { $Yes -or (Read-Host "$question (y/n)") -match '^\s*y' }
function Test-Hash($file, $sha) { (Test-Path $file) -and (Get-FileHash $file -Algorithm SHA256).Hash -eq $sha }

# Download to <file>.part, check it, then give it its name. A stopped download carries on where it was.
function Get-Download($url, $file, $sha) {
    $name = Split-Path $file -Leaf
    if ($sha -and (Test-Hash $file $sha)) { Write-Host "  $name is already here"; return }
    if (-not ($sha -and (Test-Hash "$file.part" $sha))) {
        Write-Host "  downloading $name"
        $resume = if ($sha) { '-C', '-' } else { @() }
        & curl.exe -L --fail --retry 5 --progress-bar @resume -o "$file.part" $url
        if ($LASTEXITCODE) { Stop-Setup "Couldn't download $name (curl error $LASTEXITCODE). Check the internet connection and run this again." }
        if ($sha -and -not (Test-Hash "$file.part" $sha)) {
            Remove-Item "$file.part"
            Stop-Setup "$name didn't arrive intact, so it was deleted. Run this again."
        }
    }
    Move-Item -Force "$file.part" $file
}

function Install-Ai {
    $dir = "$here\ai"
    $gpu = try { [int](& nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | Select-Object -First 1) } catch { 0 }
    $ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
    $free = [math]::Round((Get-Item $here).PSDrive.Free / 1GB)
    Write-Host "Qwen 4 was set up for an NVIDIA card with 12 GB, 32 GB of RAM and 50 GB of free disk space."
    Write-Host "This PC has $([math]::Round($gpu / 1024)) GB on the card, $ram GB of RAM and $free GB free."
    if ($gpu -lt 11500 -or $ram -lt 31) { Write-Host "That is less than it was tested with. It may be very slow or not start." -ForegroundColor Yellow }
    if (-not (Confirm-Step 'Download about 44 GB?')) { Stop-Setup 'Nothing was downloaded. Kiru works without the AI.' }
    New-Item -ItemType Directory -Force "$dir\models", "$dir\llama.cpp" | Out-Null
    $llama = 'https://github.com/ggml-org/llama.cpp/releases/download/b13368'
    foreach ($z in @(
            @('llama-b13368-bin-win-cuda-13.5-x64.zip', '587ec596e095bfdfa796197e47a8cd7116e580bf654d853f46fa5dd6e4efe70e'),
            @('cudart-llama-bin-win-cuda-13.5-x64.zip', 'c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba'))) {
        Get-Download "$llama/$($z[0])" "$dir\$($z[0])" $z[1]
        Expand-Archive -Force "$dir\$($z[0])" "$dir\llama.cpp"
    }
    $model = 'https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/3260a77d6f04ad2a5b227b1915b6a1d148140fad'
    foreach ($m in @(
            @('mmproj-F16.gguf', '3805de49141d2695d7d399ec67766b9f9d9b5f7b00050c1f3e78b3793be77ac6'),
            @('UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf', '9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832'),
            @('engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file', '0d6fdae2bf06db3dc0275cc307f147b2b4f74d0c1406f22713a6ee45ce4e31ec'))) {
        Get-Download "$model/$($m[0])" "$dir\models\$(Split-Path $m[0] -Leaf)" $m[1]
    }
    Write-Host "`nThe AI is ready. Kiru starts it by itself when it needs it." -ForegroundColor Green
}

function Find-Python {
    foreach ($try in 'py -3', 'python', "`"$env:LOCALAPPDATA\Programs\Python\Python312\python.exe`"") {
        $found = cmd /c "$try -c ""import sys; print(sys.executable if sys.version_info >= (3, 11) else '')"" 2>nul"
        if ($found) { return $found }
    }
}

if ($AI) { Install-Ai; exit 0 }

$open = Get-Process Kiru, kiru-cli -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$here\*" }
if ($open) { Stop-Setup 'Kiru is running. Right-click its icon near the clock, choose Quit Kiru, then run this again.' }

Write-Host "1. Kiru"
if ($Build) {
    Push-Location $here
    try { & cargo build --release } finally { Pop-Location }
    if ($LASTEXITCODE) { Stop-Setup "The build failed, see above." }
    Move-Item -Force "$here\target\release\Kiru.exe", "$here\target\release\kiru-cli.exe" $here
}
else {
    foreach ($exe in 'Kiru.exe', 'kiru-cli.exe') { Get-Download "$repo/releases/latest/download/$exe" "$here\$exe" }
}

Write-Host "2. ffmpeg, which does the video work"
if (-not ((Test-Path "$here\ffmpeg.exe") -and (Test-Path "$here\ffprobe.exe"))) {
    $zip = "$here\ffmpeg-9.0.2-essentials_build.zip"
    Get-Download 'https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-essentials_build.zip' $zip '60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba'
    Expand-Archive -Force $zip "$here\ffmpeg-unpacked"
    $in = "$here\ffmpeg-unpacked\ffmpeg-9.0.2-essentials_build"
    Copy-Item "$in\LICENSE" "$here\ffmpeg-LICENSE.txt"
    Move-Item -Force "$in\bin\ffmpeg.exe", "$in\bin\ffprobe.exe" $here
    Remove-Item -Recurse "$here\ffmpeg-unpacked", $zip
}

Write-Host "3. The Kiru window (clips, settings and the cutting buttons), which needs Python"
$python = Find-Python
if (-not $python -and (Confirm-Step 'Python 3.11 or newer is not installed. Install Python 3.12 with winget?')) {
    & winget install --id Python.Python.3.12 --exact --scope user
    $python = Find-Python
}
if ($python) {
    if (-not (Test-Path "$here\.venv\Scripts\python.exe")) { & $python -m venv "$here\.venv" }
    & "$here\.venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r "$here\requirements.txt"
    if ($LASTEXITCODE) { Stop-Setup "Python's packages didn't install, see above. Kiru.exe still works, with its simpler built-in windows." }
}
else { Write-Host "  Skipped. Kiru will use its simpler built-in windows, without Edit down, Clip and Montage." -ForegroundColor Yellow }

# the Start menu entry is also where Windows gets the name for the window's taskbar button, which would say Python
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Programs'))\Kiru.lnk")
$shortcut.TargetPath = "$here\Kiru.exe"
$shortcut.WorkingDirectory = $here
$shortcut.Save()

if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
    Write-Host "`nNo NVIDIA card was found. See 'AMD and Intel cards' in README.md before starting Kiru." -ForegroundColor Yellow
}
Write-Host "`nDone. Double-click Kiru.exe to start it, or find Kiru in the Start menu." -ForegroundColor Green
