# Windows x64 only. All application tests use disposable profiles.
[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$Destination = 'dist',
    [switch]$Offline
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
function Invoke-BuildStep([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Build step failed ($LASTEXITCODE): $($Arguments[0])" }
}

Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$previousEncoding = $env:PYTHONUTF8
$previousBytecode = $env:PYTHONDONTWRITEBYTECODE
$previousBrowser = $env:BROWSER_EXECUTABLE
try {
    $env:PYTHONUTF8 = '1'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $dist = Join-Path $Destination 'MediaSmith-Portable-Windows-x64'
    foreach ($path in @($dist, "$dist.zip", "$dist.zip.sha256")) {
        if (Test-Path -LiteralPath $path) { throw "Output exists. Choose a new -Destination directory: $path" }
    }
    Invoke-BuildStep $Python @('-c','import sys,platform; assert sys.platform=="win32" and sys.version_info[:2]==(3,14) and platform.machine()=="AMD64" and sys.maxsize>2**32, "Python 3.14 Windows x64 required"')
    Invoke-BuildStep $Python @('-m','venv','.portable-build/tools')
    $tool = '.\.portable-build\tools\Scripts\python.exe'
    $pip = @('-m','pip','--isolated','--disable-pip-version-check')
    $locks = @('portable/requirements-portable.txt','portable/requirements-test.txt')
    if ($Offline) {
        foreach ($asset in @('python.zip','ffmpeg-gpl91.zip')) {
            if ($asset -eq 'ffmpeg-gpl91.zip' -and (Test-Path -LiteralPath '.portable-build/cache/alpha1-engines.zip')) { continue }
            if (!(Test-Path -LiteralPath ".portable-build/cache/$asset")) { throw "Missing $asset" }
        }
    } else {
        for ($i=0; $i -lt 2; $i++) {
            $cache = @('.portable-build/wheels','.portable-build/tools-wheels')[$i]
            Invoke-BuildStep $tool ($pip + @('download','--dest',$cache,'--no-deps','--only-binary=:all:',
                '--require-hashes','-r',$locks[$i]))
        }
    }
    Invoke-BuildStep $tool ($pip + @('install','--no-index','--no-deps','--no-compile','--require-hashes',
        '--find-links','.portable-build/wheels','--find-links','.portable-build/tools-wheels',
        '-r',$locks[0],'-r',$locks[1]))
    Invoke-BuildStep $tool ($pip + @('check'))
    Invoke-BuildStep $tool @('tools/update_translations.py','en','--check')
    if (!$env:BROWSER_EXECUTABLE) {
        $edge = Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'
        if (Test-Path -LiteralPath $edge) { $env:BROWSER_EXECUTABLE = $edge }
        elseif (!$Offline) { Invoke-BuildStep $tool @('-m','playwright','install','chromium') }
    }
    Invoke-BuildStep $tool @('portable/scripts/package.py','assemble',$dist)
    Invoke-BuildStep $tool @('portable/tests/server_checks.py',$dist)
    Invoke-BuildStep $tool @('portable/tests/storage_checks.py',$dist)
    Invoke-BuildStep $tool @('portable/tests/launcher.py',$dist)
    Invoke-BuildStep $tool @('portable/tests/station.py',$dist)
    Invoke-BuildStep $tool @('portable/scripts/package.py','archive',$dist)
} finally {
    $env:PYTHONUTF8 = $previousEncoding
    $env:PYTHONDONTWRITEBYTECODE = $previousBytecode
    $env:BROWSER_EXECUTABLE = $previousBrowser
    Pop-Location
}
