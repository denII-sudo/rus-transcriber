# Синтетическая проверка шага 11 install.ps1 (запускает tests/test_install_selfcheck.py).
# Функция выбора проверки берётся из install.ps1 разбором кода; вместо настоящего selfcheck.py лежит заглушка,
# поэтому тесты, сеть и папка данных не затрагиваются.
param([string]$Script, [string]$Python)
# как в install.ps1: сообщения дочерних процессов в stderr не должны прерывать проверку
$ErrorActionPreference = "Continue"
$results = @()
function Check($name, $cond) { $script:results += [pscustomobject]@{ test = $name; ok = [bool]$cond } }

# ---------- функция из install.ps1 ----------
$tokens = $null; $errs = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tokens, [ref]$errs)
Check "installer parses" (-not $errs)
$def = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] }, $false) |
    Where-Object { $_.Name -eq "Invoke-InstallSelfCheck" })
Check "Invoke-InstallSelfCheck found" ($def.Count -eq 1)
if ($def.Count -eq 1) { . ([scriptblock]::Create($def[0].Extent.Text)) }

$text = Get-Content -LiteralPath $Script -Raw -Encoding UTF8
Check "installer has -FullSelfCheck switch" ($text -match '\[switch\]\$FullSelfCheck')
Check "step 11 passes skip and full flags" ($text -match 'Invoke-InstallSelfCheck \$py \$AppDir \(\[bool\]\$SkipSelfCheck\) \(\[bool\]\$FullSelfCheck\)')
Check "failed check still ends with exit 2" ($text -match 'if \(-not \$selfCheckOk\) \{ exit 2 \}')

# ---------- заглушка selfcheck.py и окружение ----------
$base = Join-Path ([IO.Path]::GetTempPath()) ("sc-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$app = Join-Path $base "app"
New-Item -ItemType Directory $app -Force | Out-Null
$record = Join-Path $base "record.txt"
$stub = @'
import json, os, sys
record = os.environ.get("RT_STUB_RECORD")
if record:
    with open(record, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("RT_STUB_BROKEN") == "1":
    print("stub failed", file=sys.stderr)
    sys.exit(1)
if "--install-smoke" in sys.argv[1:]:
    print(json.dumps({"ok": os.environ.get("RT_STUB_OK", "1") == "1", "mode": "install-smoke",
                      "smoke": {"imports": {"ok": True}}, "runtime": {"wal_reset_fixed": True}}))
else:
    print(json.dumps({"ok": True, "tests": {"ran": 1}, "runtime": {"wal_reset_fixed": True}}))
'@
[IO.File]::WriteAllText((Join-Path $app "selfcheck.py"), $stub, (New-Object Text.UTF8Encoding $false))

function Run($skip, $full, $envExtra) {
    if (Test-Path -LiteralPath $record) { Remove-Item -LiteralPath $record -Force }
    $env:RT_STUB_RECORD = $record
    foreach ($k in $envExtra.Keys) { Set-Item -Path "env:$k" -Value $envExtra[$k] }
    try { $r = Invoke-InstallSelfCheck -Py $Python -AppDir $app -Skip $skip -Full $full }
    finally { foreach ($k in $envExtra.Keys) { Remove-Item -Path "env:$k" -ErrorAction SilentlyContinue }; Remove-Item Env:\RT_STUB_RECORD -ErrorAction SilentlyContinue }
    $r.calls = @(if (Test-Path -LiteralPath $record) { Get-Content -LiteralPath $record })
    return $r
}

try {
    $r = Run $false $false @{}
    Check "default: smoke mode and ok" ($r.mode -eq "smoke" -and $r.ok)
    Check "default: selfcheck.py called with --install-smoke" (@($r.calls).Count -eq 1 -and $r.calls[0] -match '--install-smoke')
    $r = Run $false $true @{}
    Check "full: full mode and ok" ($r.mode -eq "full" -and $r.ok)
    Check "full: selfcheck.py called without --install-smoke" (@($r.calls).Count -eq 1 -and $r.calls[0] -notmatch '--install-smoke')
    $r = Run $true $false @{}
    Check "skip: nothing is called" ($r.mode -eq "skipped" -and $r.ok -and @($r.calls).Count -eq 0)
    $r = Run $false $false @{ RT_STUB_OK = "0" }
    Check "failed smoke: not ok" ($r.mode -eq "smoke" -and -not $r.ok -and $r.result)
    $r = Run $false $false @{ RT_STUB_BROKEN = "1" }
    Check "broken selfcheck: not ok and no result" (-not $r.ok -and $null -eq $r.result)
} catch {
    Check "harness error: $_" $false
} finally {
    $results | Format-Table -AutoSize | Out-String -Width 200
    if (Test-Path -LiteralPath $base) { Remove-Item -LiteralPath $base -Recurse -Force -ErrorAction SilentlyContinue }
    $bad = @($results | Where-Object { -not $_.ok }).Count
    "FAILED: $bad"
    if ($bad) { exit 1 }
    exit 0
}
