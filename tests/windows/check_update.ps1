# An older SuiSheng updates itself. Run on a real Windows:
#   powershell -File tests\windows\check_update.ps1 folder-with-SuiSheng-Setup.exe-and-update.json [-Local]
# -Local: the files come from this computer, in both sizes, and one update is made to fail. Without it they come from GitHub.
param([Parameter(Mandatory)][string]$Folder, [switch]$Local)
$ErrorActionPreference = "Stop"
$home_ = "$env:LOCALAPPDATA\Programs\SuiSheng"
$log = "$env:LOCALAPPDATA\SuiSheng\logs\suisheng.log"
$code = "$home_\src\skydive_agent\app\version.py"
$version = (Get-Content "$Folder\update.json" -Raw -Encoding UTF8 | ConvertFrom-Json).version
function Check($what, $ok) { if ($ok) { Write-Host "OK    $what" } else { Trouble; throw "FAILED  $what" } }
function Trouble { Get-ChildItem "$env:LOCALAPPDATA\SuiSheng\logs" -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "--- $($_.Name)"; Get-Content $_.FullName -Encoding UTF8 -Tail 40 }; Get-ChildItem $home_ -Force | Out-Host; Get-Process | Where-Object { $_.Name -match "SuiSheng|python" } | Out-Host }
function Until($what, [scriptblock]$test, $seconds = 60) {
  $end = (Get-Date).AddSeconds($seconds); $began = Get-Date
  while ((Get-Date) -lt $end) { if (& $test) { Write-Host "OK    $what ($([math]::Round(((Get-Date) - $began).TotalSeconds, 1)) s)"; return }; Start-Sleep -Milliseconds 200 }
  Trouble; throw "FAILED  $what"
}
function Starts($which) { if (Test-Path $log) { @(Select-String -Path $log -Pattern "$([regex]::Escape($which)) starts").Count } else { 0 } }
function MakeOld($runtime) {
  Start-Process "$home_\SuiSheng.exe" "--quit" -Wait
  Remove-Item "$home_\src\skydive_agent\app\__pycache__\version.*.pyc"
  Set-Content $code 'VERSION = "0.0.1"', 'REPO = "15011529266/suisheng"' -Encoding ASCII
  if ($runtime) { Set-Content "$home_\runtime.txt" $runtime -Encoding ASCII -NoNewline }
  $script:olds = Starts "0.0.1"; $script:news = Starts $version
  Start-Process "$home_\SuiSheng.exe"
  Until "an old version is open" { (Starts "0.0.1") -gt $script:olds } 30
  Start-Sleep 3
}
function Update {
  $a = @("$PSScriptRoot\update_step.py", $home_); if ($Local) { $a += "http://127.0.0.1:8765" }
  & "$home_\python\python.exe" -E -s -X utf8 @a | Out-Host
  Check "downloaded, checked and started" ($LASTEXITCODE -eq 0)
}
function IsNew($what) {
  Until "$what`: the new version has opened by itself" { (Starts $version) -gt $script:news } 240
  Check "$what`: its files are in place" ((Get-Content $code -Raw) -match [regex]::Escape($version))
  Until "$what`: nothing is left over" { -not (Test-Path "$home_\.new") -and -not (Test-Path "$home_\.old") } 60
}

if (-not $Local) { Start-Process "$Folder\SuiSheng-Setup.exe" "/S" -Wait }
if ($Local) { $server = Start-Process python -ArgumentList "`"$PSScriptRoot\update_server.py`"", "`"$((Resolve-Path $Folder).Path)`"", "8765" -PassThru -WindowStyle Hidden; Start-Sleep 2 }
try {
  Set-Content "$home_\mine.txt" "a file of the user"
  MakeOld
  Update
  IsNew "small package"
  if ($Local) {
    MakeOld "0000000000000000"
    Update
    IsNew "full package"

    MakeOld
    $held = [IO.File]::Open("$home_\windows\look.py", "Open", "Read", "Read")
    Update
    Start-Sleep 2
    Until "a file is in use: the old version has opened again" { (Starts "0.0.1") -gt $script:olds + 1 } 90
    $held.Close()
    Check "it has all its files" ((Get-Content $code -Raw) -match "0\.0\.1" -and (Test-Path "$home_\windows\suisheng.py") -and (Test-Path "$home_\SuiSheng.exe") -and (Test-Path "$home_\runtime.txt"))
    Until "no half update is left" { -not (Test-Path "$home_\.new") -and -not (Test-Path "$home_\.old") } 30
    Update
    IsNew "the next attempt"
  }
  Check "other files stay" (Test-Path "$home_\mine.txt")
  Remove-Item "$home_\mine.txt"
} finally {
  if ($server) { Stop-Process $server -ErrorAction SilentlyContinue }
  Start-Process "$home_\SuiSheng.exe" "--quit" -Wait
}
