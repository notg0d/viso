# PowerShell, test-preview-ipc.ps1, Windows x64 with the .NET Framework compiler.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
$venv = Join-Path $root '.venv'
if (-not (Test-Path -LiteralPath $compiler) -or -not (Test-Path -LiteralPath (Join-Path $venv 'Scripts\python.exe'))) {
    throw 'Build and set up the x64 development checkout first.'
}
$temporary = Join-Path (Join-Path $env:LOCALAPPDATA 'Temp\opencode') ('viso-preview-ipc-' + [Guid]::NewGuid().ToString('N'))
$junction = Join-Path $temporary '.venv'
$source = Join-Path $root 'desktop\Viso'
$tests = Join-Path $root 'desktop\Tests'
$fixture = Join-Path $temporary 'backend'
New-Item -ItemType Directory -Path $fixture -Force | Out-Null
try {
    # The client expects the worker and development interpreter at fixed paths.
    New-Item -ItemType Junction -Path $junction -Target $venv | Out-Null
    Copy-Item -LiteralPath (Join-Path $tests 'preview-worker.py') -Destination (Join-Path $fixture 'run_native.py')
    $runner = Join-Path $temporary 'PreviewIpcCheck.exe'
    & $compiler /nologo /target:exe /platform:x64 /optimize+ "/out:$runner" "/reference:$framework\System.Web.Extensions.dll" "$source\AppPaths.cs" "$source\EngineClient.cs" "$tests\PreviewIpcCheck.cs"
    if ($LASTEXITCODE -ne 0) { throw 'Preview IPC test build failed.' }
    & $runner $temporary
    if ($LASTEXITCODE -ne 0) { throw 'Preview IPC regression failed.' }
} finally {
    # Delete the junction itself before cleaning the isolated fixture directory.
    if (Test-Path -LiteralPath $junction) { [IO.Directory]::Delete($junction) }
    Remove-Item -LiteralPath $temporary -Recurse -Force
}
