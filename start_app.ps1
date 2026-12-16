param(
    [switch]$Restart,
    [switch]$RestartIfStale,
    [switch]$Stop,
    [switch]$Status,
    [switch]$Sandbox,
    [switch]$SheetsTest
)

$ErrorActionPreference = 'Stop'
if (([int]$Restart.IsPresent + [int]$Stop.IsPresent + [int]$Status.IsPresent) -gt 1) {
    throw 'Use only one of -Restart, -Stop, or -Status.'
}
if ($Sandbox -and $SheetsTest) {
    throw 'Use either -Sandbox or -SheetsTest.'
}
$taskRoot = $PSScriptRoot
$taskPython = Join-Path $taskRoot '.venv\Scripts\python.exe'
$taskLauncher = Join-Path $taskRoot 'local_server.py'
$taskPort = if ($SheetsTest) { 5002 } elseif ($Sandbox) { 5001 } else { 5000 }
$taskBaseUrl = "http://127.0.0.1:$taskPort"
$taskStatusUrl = "$taskBaseUrl/_local/status"
$taskModeArgs = @(if ($SheetsTest) { '--sheets-test' } elseif ($Sandbox) { '--sandbox' })
$taskLogName = if ($SheetsTest) { 'sheets-test-server.log' } elseif ($Sandbox) { 'sandbox-server.log' } else { 'local-server.log' }
$taskIsSandbox = $Sandbox.IsPresent -or $SheetsTest.IsPresent

if (-not (Test-Path -LiteralPath $taskPython -PathType Leaf)) {
    throw 'Create the project .venv and install requirements.txt first. See README.md.'
}

function Get-AppStatus {
    try {
        $result = Invoke-RestMethod -Uri $taskStatusUrl -TimeoutSec 2
        if ($result.application -eq 'cloud-transaction-app' -and $result.project_root -eq $taskRoot -and [bool]$result.sandbox -eq $taskIsSandbox -and [bool]$result.sheets_test -eq $SheetsTest.IsPresent) {
            return $result
        }
    } catch { }
    return $null
}

function Stop-ManagedApp {
    # Match both absolute paths and the exact script argument, not all Python processes.
    $modePattern = if ($taskModeArgs) { '\s+"?' + [regex]::Escape($taskModeArgs[0]) + '"?' } else { '' }
    $expectedCommand = '^"?' + [regex]::Escape($taskPython) + '"?\s+"?' + [regex]::Escape($taskLauncher) + '"?' + $modePattern + '\s*$'
    $processes = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -match $expectedCommand })
    foreach ($managedProcess in $processes) {
        Stop-Process -Id $managedProcess.ProcessId -ErrorAction SilentlyContinue
    }
    # Wait for the actual interpreter child to release its socket.
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $remaining = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
            Where-Object { $_.CommandLine -match $expectedCommand })
        if ($remaining.Count -eq 0) { return }
        Start-Sleep -Milliseconds 100
    }
    throw 'The managed app did not stop. No replacement server was started.'
}

if ($Restart -or $Stop) { Stop-ManagedApp }
if ($Stop) {
    Write-Output 'Managed app stopped. Other processes were left untouched.'
    exit 0
}

$expectedFingerprint = (& $taskPython $taskLauncher --fingerprint | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Could not calculate the current source fingerprint.' }
$running = Get-AppStatus
if ($running -and $running.fingerprint -ne $expectedFingerprint -and $RestartIfStale -and -not $Status) {
    Stop-ManagedApp
    $running = $null
}
if ($running) {
    if ($running.fingerprint -ne $expectedFingerprint) {
        throw 'The running app has older source files. Run .\start_app.ps1 -Restart.'
    }
    Write-Output "App ready: $taskBaseUrl [$($running.fingerprint)] PID $($running.pid)"
    exit 0
}
if ($Status) { throw "No managed app is responding on port $taskPort." }
foreach ($setting in @('BUDGET_SPREADSHEET_ID_2027', 'BUDGET_DEC_2026_CUTOVER')) {
    if (-not [Environment]::GetEnvironmentVariable($setting, 'Process')) {
        [Environment]::SetEnvironmentVariable($setting, [Environment]::GetEnvironmentVariable($setting, 'User'), 'Process')
    }
}
if (Get-NetTCPConnection -LocalPort $taskPort -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $taskPort already has a listener, but the app did not answer its status check. If this is the managed app, use .\start_app.ps1 -Restart."
}

$taskLogFolder = Join-Path $taskRoot 'logs'
New-Item -ItemType Directory -Path $taskLogFolder -Force | Out-Null
$taskLogPath = Join-Path $taskLogFolder $taskLogName
$previousSize = if (Test-Path -LiteralPath $taskLogPath) { (Get-Item -LiteralPath $taskLogPath).Length } else { 0 }
$taskProcessId = (& $taskPython $taskLauncher --start-background @taskModeArgs | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Could not launch the background server.' }
for ($attempt = 0; $attempt -lt 20; $attempt++) {
    $running = Get-AppStatus
    if ($running -and $running.fingerprint -eq $expectedFingerprint) {
        Write-Output "App ready: $taskBaseUrl [$($running.fingerprint)] PID $($running.pid)"
        exit 0
    }
    if (-not (Get-Process -Id ([int]$taskProcessId) -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 250
}
if ((Test-Path -LiteralPath $taskLogPath) -and (Get-Item -LiteralPath $taskLogPath).Length -gt $previousSize) {
    $lastLine = Get-Content -LiteralPath $taskLogPath -Tail 1
    if ($lastLine -match '^ImportError: DLL load failed while importing _rust: .*Application Control') {
        throw "Windows Application Control blocked a native Python dependency (_rust). Reinstall the project requirements in .venv and check logs/$taskLogName."
    }
}
throw "The app did not become ready. Check logs/$taskLogName."
