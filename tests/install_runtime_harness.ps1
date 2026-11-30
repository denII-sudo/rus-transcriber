# Синтетическая проверка частного Python и SQLite в install.ps1 (запускает tests/test_install_runtime.py).
# Помощники берутся из install.ps1 разбором кода. Сеть не используется: «скачивание» идёт с file:// из папки
# $Fixtures, которую готовит тест (копия Python этого компьютера в виде пакета, архив с её sqlite3.dll и хэши).
# Установщик не запускается; настоящие папки программы и данных не затрагиваются.
param([string]$Script, [string]$Fixtures)
$ErrorActionPreference = "Continue"
$results = @()
function Check($name, $cond) { $script:results += [pscustomobject]@{ test = $name; ok = [bool]$cond } }
function Throws([scriptblock]$block) { try { & $block | Out-Null; return $false } catch { return $true } }

$base = Join-Path ([IO.Path]::GetTempPath()) ("rt-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory $base | Out-Null

# ---------- помощники и закреплённая таблица из install.ps1 ----------
$tokens = $null; $errs = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tokens, [ref]$errs)
Check "installer parses" (-not $errs)
$wanted = @("WriteUtf8NoBom", "Test-FileHash", "Get-WebFile", "Get-VerifiedFile", "Expand-ZipEntries", "Get-RuntimeFacts",
            "Test-RuntimeOk", "Remove-DirNoFollow", "Build-PrivateRuntime", "Get-VenvState", "Get-FreezePins",
            "Move-ToBackup", "Restore-FromBackup", "Add-Rollback", "Invoke-Rollbacks", "Test-PythonRuns", "Fail")
$defs = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] }, $true) |
    Where-Object { $wanted -contains $_.Name })
Check "helpers found" ($defs.Count -eq $wanted.Count)
$script:Rollbacks = New-Object System.Collections.ArrayList
foreach ($d in $defs) { . ([scriptblock]::Create($d.Extent.Text)) }
$specStmt = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$RuntimeSpec' }, $true))
Check "runtime spec found" ($specStmt.Count -eq 1)
$RealSpec = $null
if ($specStmt.Count -eq 1) { $RealSpec = Invoke-Expression ($specStmt[0].Right.Extent.Text) }

# ---------- закреплённые значения: формат, источники, согласованность ----------
if ($RealSpec) {
    Check "pin: python sha512 is 128 hex" ($RealSpec.PythonSha512 -match '^[0-9a-f]{128}$')
    foreach ($k in @("SqliteZipSha256", "SqliteZipSha3", "SqliteDllSha256")) { Check "pin: $k is 64 hex" ($RealSpec[$k] -match '^[0-9a-f]{64}$') }
    Check "pin: python version is 3.13.x" ($RealSpec.PythonVersion -match '^3\.13\.\d+$')
    $pu = [Uri]$RealSpec.PythonUrl; $su = [Uri]$RealSpec.SqliteUrl
    Check "pin: sources are https on api.nuget.org and sqlite.org only" ($pu.Scheme -eq "https" -and $pu.Host -eq "api.nuget.org" -and $su.Scheme -eq "https" -and $su.Host -eq "sqlite.org")
    Check "pin: python url names the pinned version" ($pu.AbsolutePath -like "*/python/$($RealSpec.PythonVersion)/python.$($RealSpec.PythonVersion).nupkg")
    $sv = [int[]]($RealSpec.SqliteVersion -split '\.')
    $code = "{0}{1:00}{2:00}00" -f $sv[0], $sv[1], $sv[2]
    Check "pin: sqlite url names the pinned version" ($su.AbsolutePath -like "*/sqlite-dll-win-x64-$code.zip")
}

# ---------- хэши и скачивание ----------
$d1 = Join-Path $base "hash"; New-Item -ItemType Directory $d1 | Out-Null
$f = Join-Path $d1 "a.bin"; [IO.File]::WriteAllBytes($f, [byte[]](1..200))
$h256 = (Get-FileHash $f -Algorithm SHA256).Hash
Check "hash: match, any case" ((Test-FileHash $f "SHA256" $h256) -and (Test-FileHash $f "SHA256" $h256.ToLower()))
Check "hash: mismatch and missing file are false" (-not (Test-FileHash $f "SHA256" ("0" * 64)) -and -not (Test-FileHash (Join-Path $d1 "none") "SHA256" $h256))
$dest = Join-Path $d1 "got\b.bin"; $uri = ([Uri]$f).AbsoluteUri
Get-VerifiedFile $uri $dest "SHA256" $h256
Check "download: file arrives with the right hash" (Test-FileHash $dest "SHA256" $h256)
Remove-Item $f -Force
Get-VerifiedFile $uri $dest "SHA256" $h256
Check "download: a good file already there is not fetched again" (Test-FileHash $dest "SHA256" $h256)
[IO.File]::WriteAllBytes($f, [byte[]](5..99))
$dest2 = Join-Path $d1 "got\c.bin"
Check "download: wrong hash throws" (Throws { Get-VerifiedFile $uri $dest2 "SHA256" $h256 })
Check "download: wrong file is not left behind (no file, no .part)" (-not (Test-Path $dest2) -and -not (Test-Path "$dest2.part"))

# ---------- безопасная распаковка ----------
Add-Type -AssemblyName System.IO.Compression
function New-TestZip([string]$Path, [string[]]$Names) {
    $fs = [IO.File]::Create($Path); $za = New-Object IO.Compression.ZipArchive($fs, [IO.Compression.ZipArchiveMode]::Create)
    foreach ($n in $Names) {
        $e = $za.CreateEntry($n); $w = New-Object IO.StreamWriter($e.Open()); $w.Write("x " + $n); $w.Dispose()
    }
    $za.Dispose(); $fs.Dispose()
}
$z1 = Join-Path $base "ok.zip"; $x1 = Join-Path $base "x1"
New-TestZip $z1 @("tools/python.exe", "tools/DLLs/a.dll", "tools/Lib/pkg/m.py", "other/skip.txt", "tools/", "readme.txt")
$n = Expand-ZipEntries $z1 $x1 "tools/"
Check "unzip: only entries under the prefix, nested folders created" ($n -eq 3 -and (Test-Path "$x1\python.exe") -and (Test-Path "$x1\DLLs\a.dll") -and (Test-Path "$x1\Lib\pkg\m.py") -and -not (Test-Path "$x1\skip.txt") -and -not (Test-Path "$x1\readme.txt"))
$x1b = Join-Path $base "x1b"
Check "unzip: empty prefix takes everything" ((Expand-ZipEntries $z1 $x1b "") -eq 5)
foreach ($bad in @("tools/../../evil.txt", "tools/..\..\evil2.txt", "tools//abs.txt", "tools/C:/evil3.txt", "tools/a:stream.txt")) {
    $zb = Join-Path $base "bad.zip"; Remove-Item $zb -Force -ErrorAction SilentlyContinue
    New-TestZip $zb @("tools/fine.txt", $bad)
    $xb = Join-Path $base ("xb" + [guid]::NewGuid().ToString("N").Substring(0, 6))
    Check "unzip: refuses unsafe name $bad" (Throws { Expand-ZipEntries $zb $xb "tools/" })
}
Check "unzip: nothing written outside the destination" (-not (Test-Path (Join-Path $base "evil.txt")) -and -not (Test-Path (Join-Path $base "evil2.txt")) -and -not (Test-Path "C:\evil3.txt"))

# ---------- что видит Python ----------
$fix = Get-Content (Join-Path $Fixtures "spec.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$pyReal = [string]$fix.python_exe
$facts = Get-RuntimeFacts $pyReal
Check "facts: real python answers (version, 64 bit, sqlite, own dll)" ($facts -and $facts.python -match '^\d+\.\d+\.\d+$' -and [int]$facts.bits -eq 64 -and $facts.sqlite -and [bool]$facts.dll_ok)
Check "facts: missing python gives null" ($null -eq (Get-RuntimeFacts (Join-Path $base "none\python.exe")))
$fake = Join-Path $base "fake\python.exe"; New-Item -ItemType Directory (Split-Path $fake) | Out-Null; Set-Content $fake "not an exe"
Check "facts: file that is not python gives null" ($null -eq (Get-RuntimeFacts $fake))

# ---------- сборка runtime из файлов fixtures (file://) ----------
$spec = @{
    PythonVersion = [string]$fix.python_version; PythonUrl = [string]$fix.python_url; PythonSha512 = [string]$fix.python_sha512
    SqliteVersion = [string]$fix.sqlite_version; SqliteUrl = [string]$fix.sqlite_url; SqliteZipSha256 = [string]$fix.sqlite_zip_sha256
    SqliteZipSha3 = [string]$fix.sqlite_zip_sha3; SqliteDllSha256 = [string]$fix.sqlite_dll_sha256
}
function Copy-Spec($s, $over) { $c = @{}; foreach ($k in $s.Keys) { $c[$k] = $s[$k] }; foreach ($k in $over.Keys) { $c[$k] = $over[$k] }; return $c }
$rt = Join-Path $base "rt1"; $dl = Join-Path $base "dl1"
$built = $true
try { Build-PrivateRuntime "$rt.new" $dl $spec } catch { $built = $false; $buildErr = $_.Exception.Message }
Check "build: runtime assembled from the pinned package and sqlite archive" $built
if (-not $built) { $global:Diag = "build error: $buildErr" }
Check "build: result passes Test-RuntimeOk (version, sqlite, own dll, dll hash)" (Test-RuntimeOk "$rt.new" $spec)
Check "build: native dll kept next to the new one" (Test-Path "$rt.new\DLLs\sqlite3.dll.cpython-$($spec.PythonVersion)-orig")
$info = $null; try { $info = Get-Content "$rt.new\runtime-info.json" -Raw -Encoding UTF8 | ConvertFrom-Json } catch { }
Check "build: runtime-info.json says what was installed" ($info -and $info.python -eq $spec.PythonVersion -and $info.sqlite -eq $spec.SqliteVersion -and $info.sqlite_dll_sha256 -eq $spec.SqliteDllSha256 -and $info.by -eq "install.ps1")
Check "build: Test-RuntimeOk is false for another sqlite version" (-not (Test-RuntimeOk "$rt.new" (Copy-Spec $spec @{ SqliteVersion = "0.0.1" })))
Check "build: Test-RuntimeOk is false when the dll hash is not the pinned one" (-not (Test-RuntimeOk "$rt.new" (Copy-Spec $spec @{ SqliteDllSha256 = ("0" * 64) })))
Check "build: Test-RuntimeOk is false for an empty folder" (-not (Test-RuntimeOk (Join-Path $base "nothing") $spec))

$neg = @(
    @{ n = "wrong package hash"; over = @{ PythonSha512 = ("0" * 128) } },
    @{ n = "wrong archive sha256"; over = @{ SqliteZipSha256 = ("0" * 64) } },
    @{ n = "wrong archive sha3-256"; over = @{ SqliteZipSha3 = ("0" * 64) } },
    @{ n = "wrong dll sha256"; over = @{ SqliteDllSha256 = ("0" * 64) } }
)
$i = 0
foreach ($c in $neg) {
    $i++; $nd = Join-Path $base "neg$i"
    $bs = Copy-Spec $spec $c.over
    $threw = Throws { Build-PrivateRuntime "$nd.new" (Join-Path $base "dl-neg$i") $bs }
    Check "build: $($c.n) is refused and leaves no runtime.new" ($threw -and -not (Test-Path "$nd.new"))
}
$left = Join-Path $base "left.new"; New-Item -ItemType Directory $left | Out-Null; Set-Content (Join-Path $left "mine.txt") "keep"
Check "build: an existing runtime.new is refused and not touched" ((Throws { Build-PrivateRuntime $left (Join-Path $base "dl-left") $spec }) -and (Test-Path (Join-Path $left "mine.txt")))

# ---------- .venv: чья она ----------
function New-FakeVenv([string]$Dir, [string]$PyHome, [string]$Ver, [bool]$WithPython = $true) {
    New-Item -ItemType Directory (Join-Path $Dir "Scripts") -Force | Out-Null
    if ($WithPython) { Set-Content (Join-Path $Dir "Scripts\python.exe") "x" }
    Set-Content (Join-Path $Dir "pyvenv.cfg") ("home = $PyHome`r`ninclude-system-site-packages = false`r`nversion = $Ver`r`n") -Encoding UTF8
}
$runtime = Join-Path $base "prog\runtime"
Check "venv: no folder is missing" ((Get-VenvState (Join-Path $base "prog\.venv") $runtime "3.13.17") -eq "missing")
$v1 = Join-Path $base "v1"; New-FakeVenv $v1 $runtime "3.13.17"
Check "venv: built on this runtime and version is ok" ((Get-VenvState $v1 $runtime "3.13.17") -eq "ok")
Check "venv: home with trailing slash and other case is ok" ((Get-VenvState $v1 ($runtime.ToUpper() + "\") "3.13.17") -eq "ok")
$v2 = Join-Path $base "v2"; New-FakeVenv $v2 "C:\Program Files\Python312" "3.12.10"
Check "venv: built on a system python is foreign" ((Get-VenvState $v2 $runtime "3.13.17") -eq "foreign")
$v3 = Join-Path $base "v3"; New-FakeVenv $v3 $runtime "3.13.16"
Check "venv: same runtime folder but another python version is foreign" ((Get-VenvState $v3 $runtime "3.13.17") -eq "foreign")
$v4 = Join-Path $base "v4"; New-FakeVenv $v4 $runtime "3.13.17" $false
Check "venv: no python.exe in it is foreign" ((Get-VenvState $v4 $runtime "3.13.17") -eq "foreign")
$v5 = Join-Path $base "v5"; New-Item -ItemType Directory $v5 | Out-Null
Check "venv: folder without pyvenv.cfg is foreign" ((Get-VenvState $v5 $runtime "3.13.17") -eq "foreign")

# ---------- версии пакетов прежнего окружения ----------
$pins = Get-FreezePins @("pip==26.2.2", "setuptools==80.0.0", "Wheel==0.46.0", "numpy==2.3.5", "torch==2.15.0+cpu", "Some_Pkg==1.0",
    "gigaam @ https://example.invalid/main.zip#sha256=abc", "mcp @ file:///C:/x/mcp.whl", "-e git+https://example.invalid/x#egg=x", "# comment", "", "antlr4-python3-runtime==4.9.3")
$cons = @($pins.constraints)
Check "pins: pinned versions are kept (including local +cpu)" (($cons -contains "numpy==2.3.5") -and ($cons -contains "torch==2.15.0+cpu") -and ($cons -contains "Some_Pkg==1.0") -and ($cons -contains "antlr4-python3-runtime==4.9.3"))
Check "pins: pip, setuptools and wheel are not pinned" (-not ($cons | Where-Object { $_ -match '^(pip|setuptools|wheel)==' -or $_ -match '^Wheel==' }))
Check "pins: url and editable lines are not constraints" ($cons.Count -eq 4)
Check "pins: gigaam url line is returned as it is" ($pins.gigaam -eq "gigaam @ https://example.invalid/main.zip#sha256=abc")
$none = Get-FreezePins @()
Check "pins: empty freeze gives nothing" (@($none.constraints).Count -eq 0 -and -not $none.gigaam)

# ---------- резерв и откат ----------
$prog = Join-Path $base "prog2"; New-Item -ItemType Directory $prog | Out-Null
$venv = Join-Path $prog ".venv"; New-Item -ItemType Directory $venv | Out-Null; Set-Content (Join-Path $venv "old.txt") "old"
$bak = Move-ToBackup $venv "20261130-120000"
Check "backup: renamed, not copied or removed" ((Split-Path $bak -Leaf) -eq ".venv.bak-20261130-120000" -and -not (Test-Path $venv) -and (Test-Path (Join-Path $bak "old.txt")))
New-Item -ItemType Directory $venv | Out-Null; Set-Content (Join-Path $venv "new.txt") "new"
Check "backup: second backup with the same stamp is refused" (Throws { Move-ToBackup $venv "20261130-120000" })
Restore-FromBackup $venv $bak
Check "restore: new folder removed, old one back with its files" ((Test-Path (Join-Path $venv "old.txt")) -and -not (Test-Path (Join-Path $venv "new.txt")) -and -not (Test-Path $bak))
$junction = Join-Path $prog "linked"; $target = Join-Path $base "linktarget"; New-Item -ItemType Directory $target | Out-Null; Set-Content (Join-Path $target "keep.txt") "k"
cmd /c mklink /J "$junction" "$target" | Out-Null
Check "backup: a junction is refused and its target untouched" ((Throws { Move-ToBackup $junction "20261130-120001" }) -and (Test-Path (Join-Path $target "keep.txt")) -and (Test-Path $junction))
# откат из двух замен в обратном порядке; сбой одного не мешает другому
$p1 = Join-Path $prog "A"; $p2 = Join-Path $prog "B"
foreach ($p in @($p1, $p2)) { New-Item -ItemType Directory "$p.bak-1" | Out-Null; Set-Content "$p.bak-1\old.txt" "old"; New-Item -ItemType Directory $p | Out-Null }
$script:Rollbacks.Clear()
Add-Rollback "A" $p1 "$p1.bak-1"
Add-Rollback "missing" (Join-Path $prog "C") (Join-Path $prog "C.bak-none")
Add-Rollback "B" $p2 "$p2.bak-1"
$done = @(Invoke-Rollbacks)
Check "rollbacks: all that can be restored are restored, the failing one is skipped" (($done -join ",") -eq "B,A" -and (Test-Path "$p1\old.txt") -and (Test-Path "$p2\old.txt") -and $script:Rollbacks.Count -eq 0)

# после отката проверяется, что вернувшееся окружение запускается
Check "runs: real python runs" (Test-PythonRuns $pyReal)
Check "runs: missing file and a file that is not python do not" (-not (Test-PythonRuns (Join-Path $base "none\python.exe")) -and -not (Test-PythonRuns $fake))
$rv = Join-Path $base "rbvenv"; New-Item -ItemType Directory "$rv.bak-1\Scripts" -Force | Out-Null; Set-Content "$rv.bak-1\Scripts\python.exe" "not python"
$script:Rollbacks.Clear(); Add-Rollback ".venv" $rv "$rv.bak-1"
$rbOut = (Invoke-Rollbacks 6>&1 | Out-String)
Check "rollback of .venv says that the restored python does not run" ($rbOut -match "запускается: НЕТ")
$rv2 = Join-Path $base "rbvenv2"; & $pyReal -m venv --without-pip "$rv2.bak-1"
$script:Rollbacks.Clear(); Add-Rollback ".venv" $rv2 "$rv2.bak-1"
$rbOut2 = (Invoke-Rollbacks 6>&1 | Out-String)
Check "rollback of .venv reports a restored python that runs" ($rbOut2 -match "запускается: да")

# ---------- Fail возвращает прежнее состояние до выхода ----------
$q = Join-Path $base "failcase"; New-Item -ItemType Directory $q | Out-Null
$qa = Join-Path $q ".venv"; New-Item -ItemType Directory "$qa.bak-1" | Out-Null; Set-Content "$qa.bak-1\old.txt" "old"; New-Item -ItemType Directory $qa | Out-Null
$child = Join-Path $q "child.ps1"
$funcs = ($defs | Where-Object { @("Fail", "Restore-FromBackup", "Add-Rollback", "Invoke-Rollbacks") -contains $_.Name } | ForEach-Object { $_.Extent.Text }) -join "`n"
Set-Content $child ('$script:Rollbacks = New-Object System.Collections.ArrayList' + "`n" + $funcs + "`n" + 'Add-Rollback ".venv" "' + $qa + '" "' + $qa + '.bak-1"' + "`n" + 'Fail "test failure"' + "`n" + 'exit 0') -Encoding UTF8
$shell = (Get-Process -Id $PID).Path
$null = & $shell -NoProfile -ExecutionPolicy Bypass -File $child 2>&1
Check "Fail: exits with 1 and puts the old folder back first" ($LASTEXITCODE -eq 1 -and (Test-Path "$qa\old.txt") -and -not (Test-Path "$qa.bak-1"))

$results | Format-Table -AutoSize | Out-String -Width 200
if ($global:Diag) { $global:Diag }
if (Test-Path -LiteralPath $junction) { cmd /c rmdir "$junction" | Out-Null }
if (Test-Path -LiteralPath $base) { Remove-Item -LiteralPath $base -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path -LiteralPath $base) { "не удалось удалить временную папку: $base" }
$bad = @($results | Where-Object { -not $_.ok }).Count
"FAILED: $bad"
if ($bad) { exit 1 }
exit 0
