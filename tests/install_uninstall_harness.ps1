# Штатное удаление должно отказаться от непроверенной папки до изменения любых файлов.
param([string]$Script)
$ErrorActionPreference = "Stop"
$base = Join-Path ([IO.Path]::GetTempPath()) ("uninstall-" + [guid]::NewGuid().ToString("N").Substring(0,8))
$target = Join-Path $base "target"
$data = Join-Path $base "data"
New-Item -ItemType Directory -Path $base, $target, $data | Out-Null
$code = Join-Path $target "server.py"
$recording = Join-Path $data "audio.wav"
[IO.File]::WriteAllText($code, "unknown installation")
[IO.File]::WriteAllText($recording, "test bytes")
try {
    $output = & $Script -Uninstall -Yes -Target $target -DataDir $data -SkipClaudeConfig 6>&1
    if ($LASTEXITCODE -ne 1 -or ($output -join " ") -notmatch "нет паспорта") { throw "Unknown target was not refused" }
    if ([IO.File]::ReadAllText($code) -ne "unknown installation") { throw "Target changed" }
    if ([IO.File]::ReadAllText($recording) -ne "test bytes") { throw "Data changed" }
    [IO.File]::WriteAllText((Join-Path $target "build-info.json"), "{")
    $null = & $Script -Uninstall -Yes -Target $target -DataDir $data -SkipClaudeConfig
    if ($LASTEXITCODE -ne 1 -or -not (Test-Path -LiteralPath $code)) { throw "Damaged passport was accepted" }
    "FAILED: 0"
    $resolved = (Resolve-Path -LiteralPath $base).Path
    if ($resolved -eq $base -and (Split-Path -Parent $resolved) -eq ([IO.Path]::GetTempPath()).TrimEnd("\") -and
        -not ((Get-Item -LiteralPath $resolved).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
} catch {
    $_ | Out-String
    "FAILED: 1"
    exit 1
}
