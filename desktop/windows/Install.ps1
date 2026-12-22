param(
    [string]$PythonExe,
    [string]$InstallRoot,
    [string]$CatalogHome,
    [ValidateSet('codex', 'workbuddy')]
    [string]$Client = 'codex'
)

function Get-UsablePython {
    param([string]$Candidate, [string[]]$LauncherArgs = @())
    if ($Candidate -and (Test-Path -LiteralPath $Candidate -PathType Leaf)) {
        $probe = 'import ensurepip, sys, venv; assert sys.version_info >= (3, 11); print(sys.executable)'
        $executable = & $Candidate @LauncherArgs -I -c $probe 2>$null
        if ($LASTEXITCODE -eq 0) {
            return $executable
        }
    }
}

function Get-PythonCandidates {
    Get-Command python.exe,python3.exe -CommandType Application -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\Microsoft\WindowsApps\*' } |
        Select-Object -ExpandProperty Source

    $registryPaths = @(
        'HKCU:\Software\Python\*\*\InstallPath'
        'HKLM:\Software\Python\*\*\InstallPath'
        'HKLM:\Software\WOW6432Node\Python\*\*\InstallPath'
    )
    foreach ($entry in (Get-Item -Path $registryPaths -ErrorAction SilentlyContinue)) {
        $registered = $entry.GetValue('ExecutablePath')
        if ($registered) {
            $registered
        } elseif ($entry.Name -like '*\PythonCore\*' -and $entry.GetValue('')) {
            Join-Path ($entry.GetValue('')) 'python.exe'
        }
    }

    $env:CONDA_PYTHON_EXE
    $condaList = Join-Path $env:USERPROFILE '.conda\environments.txt'
    foreach ($condaEnvironment in (Get-Content -LiteralPath $condaList -Encoding UTF8 -ErrorAction SilentlyContinue)) {
        if (-not $condaEnvironment.Trim()) {
            continue
        }
        $envsDir = Split-Path -Parent $condaEnvironment
        if ((Split-Path -Leaf $envsDir) -eq 'envs') {
            Join-Path (Split-Path -Parent $envsDir) 'python.exe'
        }
        Join-Path $condaEnvironment 'python.exe'
    }
}

if ($PythonExe) {
    $selected = Get-UsablePython $PythonExe
    if (-not $selected) {
        Write-Host "This interpreter could not run Python 3.11+ with venv and ensurepip: $PythonExe"
        exit 1
    }
} else {
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($launcher) {
        $selected = Get-UsablePython $launcher.Source -LauncherArgs @('-3')
    }
    if (-not $selected) {
        foreach ($candidate in (Get-PythonCandidates | Select-Object -Unique)) {
            $selected = Get-UsablePython $candidate
            if ($selected) {
                break
            }
        }
    }
    if (-not $selected) {
        Write-Host 'Could not find a usable Python 3.11 or newer.'
        Write-Host 'If Python is installed, run Install.cmd -PythonExe "C:\path\to\python.exe".'
        Write-Host 'To install Python, visit https://www.python.org/downloads/windows/'
        exit 1
    }
}

Write-Host "Using Python at $selected"
$setupArgs = @('install', '--client', $Client)
if ($InstallRoot) {
    $setupArgs += @('--install-root', $InstallRoot)
}
if ($CatalogHome) {
    $setupArgs += @('--catalog-home', $CatalogHome)
}
& $selected -I -X utf8 (Join-Path $PSScriptRoot 'desktop_setup.py') @setupArgs
exit $LASTEXITCODE
