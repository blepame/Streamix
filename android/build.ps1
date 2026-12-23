# Сборка dist\Streamix.apk без Android Studio и Gradle.
# Нужны Java (JDK) и Android SDK с "build-tools/35.0.0" и "platforms/android-35".
# Где SDK: параметр -Sdk или переменная ANDROID_HOME.
param([string]$Sdk = $env:ANDROID_HOME)
$ErrorActionPreference = "Stop"
if (-not $Sdk) { throw "Android SDK not set: pass -Sdk <folder> or set ANDROID_HOME." }

$root = Split-Path $PSScriptRoot -Parent
$tools = Join-Path $Sdk "build-tools\35.0.0"
$androidJar = Join-Path $Sdk "platforms\android-35\android.jar"
$work = Join-Path $root "build\android"
$apk = Join-Path $root "dist\Streamix.apk"

function Invoke-Tool {
    param([string]$Tool, [string[]]$Arguments)
    & $Tool @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Tool failed with code $LASTEXITCODE" }
}

if (Test-Path $work) { Remove-Item $work -Recurse -Force }
New-Item -ItemType Directory -Force "$work\res", "$work\classes", "$work\dex", (Split-Path $apk) | Out-Null
Copy-Item "$PSScriptRoot\res\*" "$work\res" -Recurse
New-Item -ItemType Directory -Force "$work\res\drawable" | Out-Null
Copy-Item (Join-Path $root "streamix\assets\icon.png") "$work\res\drawable\icon.png"

# версия та же, что у программы
$version = [regex]::Match((Get-Content (Join-Path $root "streamix\__init__.py") -Raw),
    '__version__ = "(\d+)\.(\d+)\.(\d+)"')
$name = "{0}.{1}.{2}" -f $version.Groups[1].Value, $version.Groups[2].Value, $version.Groups[3].Value
$code = [int]$version.Groups[1].Value * 10000 + [int]$version.Groups[2].Value * 100 + [int]$version.Groups[3].Value

# экран поиска компьютера оформлен теми же стилями и цветами, что и сама страница
New-Item -ItemType Directory -Force "$work\assets" | Out-Null
Copy-Item "$PSScriptRoot\assets\*" "$work\assets"
Copy-Item (Join-Path $root "streamix\assets\phone\app.css") "$work\assets"
Push-Location $root
& (Join-Path $root ".venv\Scripts\python.exe") -B -c "from streamix.ui.theme import phone_css; open(r'$work\assets\theme.css', 'w', encoding='utf-8').write(phone_css())"
if ($LASTEXITCODE -ne 0) { throw "theme.css was not created" }
Pop-Location

Invoke-Tool "$tools\aapt2.exe" @("compile", "--dir", "$work\res", "-o", "$work\res.zip")
Invoke-Tool "$tools\aapt2.exe" @("link", "-o", "$work\unsigned.apk", "-I", $androidJar,
    "--manifest", "$PSScriptRoot\AndroidManifest.xml", "-A", "$work\assets", "--min-sdk-version", "26",
    "--target-sdk-version", "35", "--version-code", "$code", "--version-name", $name, "$work\res.zip")

$sources = @(Get-ChildItem "$PSScriptRoot\src" -Recurse -Filter *.java | ForEach-Object FullName)
Invoke-Tool "javac" (@("-encoding", "utf-8", "--release", "11", "-Xlint:-options",
    "-classpath", $androidJar, "-d", "$work\classes") + $sources)
$classes = @(Get-ChildItem "$work\classes" -Recurse -Filter *.class | ForEach-Object FullName)
Invoke-Tool "$tools\d8.bat" (@("--release", "--min-api", "26", "--lib", $androidJar,
    "--output", "$work\dex") + $classes)
Push-Location "$work\dex"
Invoke-Tool "$tools\aapt.exe" @("add", "$work\unsigned.apk", "classes.dex")
Pop-Location
Invoke-Tool "$tools\zipalign.exe" @("-f", "4", "$work\unsigned.apk", "$work\aligned.apk")

# Ключ подписи — личный, в репозиторий не попадает. Без него обновление поверх не встанет.
$keys = Join-Path $env:USERPROFILE ".streamix"
$keystore = Join-Path $keys "android.keystore"
$secret = Join-Path $keys "android.keystore.pass"
if (-not (Test-Path $keystore)) {
    New-Item -ItemType Directory -Force $keys | Out-Null
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [System.IO.File]::WriteAllText($secret, [Convert]::ToBase64String($bytes))
    $javaHome = (cmd /c "java -XshowSettings:properties -version 2>&1" | Select-String "java.home").ToString().Split("=")[1].Trim()
    Invoke-Tool (Join-Path $javaHome "bin\keytool.exe") @("-genkeypair", "-keystore", $keystore, "-storepass:file", $secret,
        "-keypass:file", $secret, "-alias", "streamix", "-keyalg", "RSA", "-keysize", "3072",
        "-validity", "10000", "-dname", "CN=Streamix")
}
Invoke-Tool "$tools\apksigner.bat" @("sign", "--ks", $keystore, "--ks-pass", "file:$secret",
    "--ks-key-alias", "streamix", "--out", $apk, "$work\aligned.apk")
Invoke-Tool "$tools\apksigner.bat" @("verify", $apk)
Remove-Item "$apk.idsig" -ErrorAction SilentlyContinue
Write-Output "Done: $apk ($name)"
