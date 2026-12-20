# Creates the "Apex Dash" desktop shortcut (hidden launch via pythonw). Run once:
#   powershell -ExecutionPolicy Bypass -File make-shortcut.ps1
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = Join-Path $here ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) { Write-Host "Run start.bat once first (creates .venv)."; exit 1 }
$lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "Apex Dash.lnk"
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = '"' + (Join-Path $here "launcher.pyw") + '"'
$s.WorkingDirectory = $here
$s.IconLocation = (Join-Path $here "apex.ico") + ",0"
$s.Description = "Apex Dynamics Flight Dash"
$s.Save()
Write-Host "Created $lnk"
