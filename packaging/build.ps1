# 打包成一个安装程序：dist\StarNexus-Setup-x.y.z.exe
# 本机和 GitHub Actions 用的是同一个脚本。需要 Python 和 Node。
param([int]$Build = 0)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
Set-Location $root
function Test-Exit($what) { if ($LASTEXITCODE) { throw "$what 失败，退出码 $LASTEXITCODE" } }

$env:PYTHONUTF8 = "1"
$info = (python -c "from tribody import __version__ as v; from tribody.config import EDITION as e; print(v + '|' + e)") -split "\|"
Test-Exit "读取版本"
$version = ($info[0] -split "\.")[0..1] -join "."
$version = "$version.$Build"
$advisor = $info[1] -eq "advisor"
$name = if ($advisor) { "StarNexus-Advisor" } else { "StarNexus" }

New-Item -ItemType Directory -Force build | Out-Null
[IO.File]::WriteAllText("$root\build\version.txt", $version)
if (-not (Test-Path build\venv)) { python -m venv build\venv; Test-Exit "建虚拟环境" }
& build\venv\Scripts\python -m pip install -q --disable-pip-version-check pyinstaller==6.22.3; Test-Exit "安装 PyInstaller"
& build\venv\Scripts\python -m PyInstaller --noconfirm --clean --log-level WARN --windowed --onedir --name starnexus-server `
    --distpath build\backend --workpath build\work --specpath build `
    --add-data "$root\web;web" --add-data "$root\tribody\convert.ps1;tribody" --add-data "$root\build\version.txt;." `
    --hidden-import tkinter.filedialog packaging\entry.py
Test-Exit "打包后台"

$appId = if ($advisor) { "local.starnexus.advisor" } else { "local.starnexus" }
$title = if ($advisor) { "星枢 顾问版" } else { "星枢" }
$pkg = Get-Content desktop\package.json -Raw -Encoding UTF8 | ConvertFrom-Json
$electron = $pkg.devDependencies.electron
$shell = "build\shell"
New-Item -ItemType Directory -Force $shell | Out-Null
Copy-Item desktop\main.js, desktop\preload.js, desktop\icon.png $shell -Force
$config = [ordered]@{
    name = $name.ToLower(); productName = $title; version = $version; description = "Claude, GPT and Gemini desktop workspace"; author = "WindLessRuotian"
    main = "main.js"; edition = $info[1]
    build = [ordered]@{
        appId = $appId; electronVersion = $electron; asar = $true; npmRebuild = $false
        directories = @{ output = "$root\dist" }
        files = @("main.js", "preload.js", "icon.png", "package.json")
        extraResources = @(@{ from = "$root\build\backend\starnexus-server"; to = "backend" })
        electronLanguages = @("zh-CN", "en-US")
        win = @{ target = @("nsis"); icon = "icon.png"; executableName = $name }
        nsis = @{ oneClick = $false; perMachine = $false; allowToChangeInstallationDirectory = $true; shortcutName = $title
                  artifactName = "$name-Setup-`${version}.`${ext}"; language = "2052"; installerLanguages = @("zh_CN"); deleteAppDataOnUninstall = $false }
    }
}
[IO.File]::WriteAllText("$root\$shell\package.json", ($config | ConvertTo-Json -Depth 8))
$env:CSC_IDENTITY_AUTO_DISCOVERY = "false"
Push-Location $shell
try { npx.cmd --yes electron-builder@26.18.0 --win --x64 --publish never; Test-Exit "打包安装程序" } finally { Pop-Location }
Get-Item "dist\$name-Setup-$version.exe" | ForEach-Object { "{0}  {1:N0} MB" -f $_.FullName, ($_.Length / 1MB) }
