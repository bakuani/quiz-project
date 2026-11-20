param([switch]$OneFile)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$Python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) { throw 'Create .venv and install .[dev] first.' }
& $Python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw 'Tests failed' }
$Mode = if ($OneFile) { '--onefile' } else { '--onedir' }
& $Python -m PyInstaller --noconfirm --windowed $Mode --name AIQuizAssistant --paths src --collect-data quiz_assistant --collect-all uiautomation --hidden-import keyring.backends.Windows src/quiz_assistant/__main__.py
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
