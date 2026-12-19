# Builds DocuGate.exe with PyInstaller and the installer with Inno Setup (run on Windows).
# Proves the result works: the packaged program and the installed copy both run a self test.
param([string]$Version = "0.0.0")
$ErrorActionPreference = "Stop"

function Invoke-SelfTest($exe) {
    $home_dir = Join-Path $env:TEMP ("docugate-selftest-" + [guid]::NewGuid().ToString("N"))
    $out = Join-Path $env:TEMP ("docugate-selftest-" + [guid]::NewGuid().ToString("N") + ".txt")
    $env:DOCUGATE_HOME = $home_dir
    Start-Process -FilePath $exe -ArgumentList "--selftest", "`"$out`"" -Wait
    Remove-Item Env:DOCUGATE_HOME
    if (-not (Test-Path $out)) { throw "Self test of $exe wrote no result" }
    Get-Content $out
    if (-not (Select-String -Path $out -Pattern "SELFTEST OK" -Quiet)) { throw "Self test of $exe failed" }
}

python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --windowed --name DocuGate --icon packaging/icon.ico --paths . `
  --add-data "docugate/assets;docugate/assets" `
  --hidden-import win32print --hidden-import win32api --hidden-import PySide6.QtPrintSupport --hidden-import PySide6.QtSvg `
  --collect-all pypdfium2 --collect-all pypdfium2_raw --exclude-module cryptography `
  packaging/launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Invoke-SelfTest "dist\DocuGate\DocuGate.exe"

$iscc = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
& $iscc "/DAppVersion=$Version" packaging\DocuGate.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

# install silently into a temporary folder and test the installed copy
$setup = (Get-ChildItem dist\DocuGate-Setup-*.exe | Select-Object -First 1).FullName
$target = Join-Path $env:RUNNER_TEMP "DocuGate-installed"
if (-not $env:RUNNER_TEMP) { $target = Join-Path $env:TEMP "DocuGate-installed" }
Start-Process -FilePath $setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR=`"$target`"" -Wait
Invoke-SelfTest (Join-Path $target "DocuGate.exe")
Get-ChildItem dist\DocuGate-Setup-*.exe
