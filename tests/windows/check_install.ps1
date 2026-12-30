# Installs SuiSheng-Setup.exe without questions, opens it, and removes it again. Run on a real Windows:
#   powershell -File tests\windows\check_install.ps1 path\to\SuiSheng-Setup.exe
param([Parameter(Mandatory)][string]$Setup, [string]$Out = "dist\real")
$ErrorActionPreference = "Stop"
$home_ = "$env:LOCALAPPDATA\Programs\SuiSheng"
$data = "$env:LOCALAPPDATA\SuiSheng"
$log = "$data\logs\suisheng.log"
New-Item -ItemType Directory -Force $Out | Out-Null
function Check($what, $ok) { if ($ok) { Write-Host "OK    $what" } else { throw "FAILED  $what" } }
function Until($what, [scriptblock]$test, $seconds = 60) {
  $end = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $end) { if (& $test) { Write-Host "OK    $what"; return }; Start-Sleep -Milliseconds 200 }
  if (Test-Path $log) { Get-Content $log -Encoding UTF8 -Tail 40 }
  Get-ChildItem "$data\logs" -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "--- $($_.Name)"; Get-Content $_.FullName -Encoding UTF8 -Tail 60 }
  throw "FAILED  $what"
}
function Setup($seconds) {
  $t = Measure-Command { $script:p = Start-Process $Setup "/S" -PassThru -Wait }
  Check "installed in $([int]$t.TotalSeconds) s, code $($script:p.ExitCode)" ($script:p.ExitCode -eq 0)
}

Setup
Check "program" (Test-Path "$home_\SuiSheng.exe")
Check "shortcut" (Test-Path "$([Environment]::GetFolderPath('Desktop'))\随声.lnk")
Check "in the list of programs" ((Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SuiSheng").DisplayName -eq "随声")

# Nothing may be downloaded: every package source leads nowhere for this program.
$env:PIP_INDEX_URL = $env:UV_DEFAULT_INDEX = $env:HF_ENDPOINT = "http://127.0.0.1:9"
$start = Get-Date
$app = Start-Process "$home_\SuiSheng.exe" -PassThru
Until "speech model loaded" { (Test-Path $log) -and (Select-String -Path $log -Pattern "Loaded local profile" -Quiet) }
Write-Host "      ready after $([int]((Get-Date) - $start).TotalMilliseconds) ms"
Get-Content $log -Encoding UTF8
Check "still open" (-not $app.HasExited)
Check "no crash" (-not ((Test-Path "$data\logs\crash.log") -and (Get-Item "$data\logs\crash.log").Length -gt 0))
$again = Start-Process "$home_\SuiSheng.exe" -PassThru -Wait
Check "a second start only shows the first" ($again.ExitCode -eq 0 -and -not $app.HasExited)

Setup   # an update while it is open: it has to close itself first
Until "closed for the update" { $app.HasExited } 5
Check "closed in order" ($app.ExitCode -eq 0)

# From inside the program: the small package, all of it, and one that fails.
& "$PSScriptRoot\check_update.ps1" (Split-Path $Setup) -Local
Check "updates from inside the program" $?

$run = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
Set-ItemProperty $run "SuiSheng" "`"$home_\SuiSheng.exe`" --quiet"
$quiet = Start-Process "$home_\SuiSheng.exe" "--quiet" -PassThru   # as Windows does it
Start-Sleep 5
Check "opened quietly" (-not $quiet.HasExited)
$quit = Start-Process "$home_\SuiSheng.exe" "--quit" -PassThru -Wait
Check "closes when asked" ($quit.ExitCode -eq 0)
Set-Content "$home_\mine.txt" "a file of the user"
Start-Process "$home_\Uninstall.exe" "/S" -Wait
Until "removed" { -not (Test-Path "$home_\python") -and -not (Test-Path "$home_\SuiSheng.exe") } 60
Check "no longer opened together with Windows" ($null -eq (Get-ItemProperty $run).SuiSheng)
Check "other files stay" (Test-Path "$home_\mine.txt")
Check "settings stay" (Test-Path "$data\logs")
Check "shortcut gone" (-not (Test-Path "$([Environment]::GetFolderPath('Desktop'))\随声.lnk"))
