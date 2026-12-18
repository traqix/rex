# Empacotamento reproduzivel do REX (ADR-026).
#
#   .\scripts\package.ps1              -> so o binario da CLI + metadados
#   .\scripts\package.ps1 -Bundle      -> tambem roda `cargo tauri build`
#
# Requisitos por plataforma:
#   Windows : WebView2 (runtime), WiX/NSIS (baixados pelo tauri-cli)
#   macOS   : Xcode Command Line Tools (codesign, hdiutil)
#   Linux   : webkit2gtk-4.1, libayatana-appindicator, rpmbuild/patchelf (appimage)
#
# Regra: nada aqui reinventa o build; so valida pre-requisito, roda o que
# existe e imprime o caminho do artefato gerado.
param(
    [switch]$Bundle,
    [string]$Target
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

function Fail([string]$msg) {
    Write-Host "[package] ERRO: $msg" -ForegroundColor Red
    exit 1
}

# 1) A versao tem de ser a mesma em todo lugar (o teste de contrato cobre isso).
$cargo = Get-Content (Join-Path $root 'Cargo.toml') -Raw
if ($cargo -notmatch '(?m)^version\s*=\s*"([^"]+)"') { Fail 'versao do workspace nao encontrada em Cargo.toml' }
$version = $Matches[1]
$confPath = Join-Path $root 'apps\rex-desktop\tauri.conf.json'
$conf = Get-Content $confPath -Raw | ConvertFrom-Json
if ($conf.version -ne $version) { Fail "tauri.conf.json diz $($conf.version) e o workspace diz $version" }

# 2) Os icones declarados no bundle precisam existir de verdade (o build so
#    falha depois de compilar tudo, o que custa minutos).
$iconDir = Join-Path $root 'apps\rex-desktop'
foreach ($rel in $conf.bundle.icon) {
    $p = Join-Path $iconDir $rel
    if (-not (Test-Path $p)) { Fail "icone declarado e ausente: $rel (rode icons\make-icons.ps1)" }
}

Write-Host "[package] REX $version - metadados conferidos" -ForegroundColor Cyan

# 3) CLI (sempre): e o artefato que existe em todas as plataformas.
$argsBuild = @('build', '--release', '-p', 'rex-cli')
if ($Target) { $argsBuild += @('--target', $Target) }
Write-Host "[package] cargo $($argsBuild -join ' ')"
& cargo @argsBuild
if ($LASTEXITCODE -ne 0) { Fail 'cargo build da CLI falhou' }

$exe = if ($IsWindows -or $env:OS -eq 'Windows_NT') { 'rex.exe' } else { 'rex' }
$cliPath = if ($Target) { "target\$Target\release\$exe" } else { "target\release\$exe" }
if (-not (Test-Path $cliPath)) { Fail "binario da CLI nao encontrado em $cliPath" }
$size = [math]::Round((Get-Item $cliPath).Length / 1MB, 2)
Write-Host "[package] CLI: $cliPath ($size MB)" -ForegroundColor Green
& $cliPath --version

if (-not $Bundle) {
    Write-Host '[package] pronto (use -Bundle para gerar instalador)' -ForegroundColor Cyan
    exit 0
}

# 4) Instalador Tauri (fora do workspace de proposito).
$appDir = Join-Path $root 'apps\rex-desktop'
Push-Location $appDir
try {
    $targs = @('tauri', 'build', '--ci')
    if ($Target) { $targs += @('--target', $Target) }
    Write-Host "[package] cargo $($targs -join ' ')"
    & cargo @targs
    if ($LASTEXITCODE -ne 0) { Fail 'cargo tauri build falhou' }
} finally {
    Pop-Location
}

# 5) Lista o que saiu.
$bundleSub = 'target\release\bundle'
if ($Target) { $bundleSub = "target\$Target\release\bundle" }
$bundleDir = Join-Path $appDir $bundleSub
if (Test-Path $bundleDir) {
    Write-Host "[package] artefatos em $bundleDir" -ForegroundColor Green
    Get-ChildItem $bundleDir -Recurse -File |
        Where-Object { $_.Extension -in '.msi', '.exe', '.dmg', '.app', '.deb', '.rpm', '.AppImage' } |
        ForEach-Object { "  {0} ({1:N1} MB)" -f $_.FullName.Replace($root, '.'), ($_.Length / 1MB) }
} else {
    Fail "diretorio de bundle ausente: $bundleDir"
}
