param([string]$DistPath = 'dist')

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $package = Join-Path $DistPath 'StardewSaveSync'
    if (Test-Path -LiteralPath $package) {
        $portableData = Get-ChildItem -LiteralPath $package -Force |
            Where-Object { $_.Name -notin @('StardewSaveSync.exe', '_internal', 'README.md', 'THIRD_PARTY_NOTICES.md') }
        if ($portableData) { throw 'The output folder contains portable app data. Build to a different -DistPath.' }
    }
    $dependencies = Join-Path $PSScriptRoot '.build-deps'
    if (-not (Test-Path -LiteralPath (Join-Path $dependencies 'PyInstaller')) -or
        -not (Test-Path -LiteralPath (Join-Path $dependencies 'socksio'))) {
        python -m pip install --disable-pip-version-check --target $dependencies -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
    }

    $previousPythonPath = $env:PYTHONPATH
    $previousConfig = $env:PYINSTALLER_CONFIG_DIR
    $env:PYTHONPATH = $dependencies
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $dependencies 'pyinstaller-cache'
    try {
        python -m PyInstaller --noconfirm --onedir --windowed --name StardewSaveSync --distpath $DistPath `
            --icon stardew-sync.ico --add-data 'stardew-sync.ico:.' main.py
        if ($LASTEXITCODE -ne 0) { throw 'Windows packaging failed.' }
        Copy-Item -LiteralPath 'README.md' -Destination (Join-Path $package 'README.md') -Force
        Copy-Item -LiteralPath 'THIRD_PARTY_NOTICES.md' -Destination (Join-Path $package 'THIRD_PARTY_NOTICES.md') -Force
    } finally {
        $env:PYTHONPATH = $previousPythonPath
        $env:PYINSTALLER_CONFIG_DIR = $previousConfig
    }
} finally {
    Pop-Location
}
