# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 maxlinux2000
# Instalador de mcp-rag para Windows. Doble clic en install-windows.bat, o (KASAII / catalogo):
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Target <carpeta> -NoService
# Prepara Python, Tesseract (OCR) y llama.cpp con winget (solo en modo interactivo) y ejecuta install.py.
#
#   install.ps1 [-Target <carpeta>] [-NoService] [-Yes] [-NoModels] [--no-winget] [opciones de install.py: --models
#               --with-reranker --no-reranker --no-web --service --uninstall [--purge]]
#
# Con KASAII=1 (o -Yes) no se ejecuta winget (pediria permisos de administrador): si falta algo, se avisa en el README.
#
# Sin winget solo hace falta Python >= 3.10 (https://www.python.org/downloads/windows/).
# Este fichero es ASCII a proposito: Windows PowerShell 5.1 lee mal las tildes sin BOM.
param(
    [Alias('Home')] [string]$Target = '',
    [switch]$NoService,
    [switch]$Yes,
    [switch]$NoModels,
    [Parameter(ValueFromRemainingArguments = $true)] [string[]]$More
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Info($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "xx  $m" -ForegroundColor Red; exit 1 }

# Mensajes de este script (ASCII): es/en/fr/it/de segun KASAII_LANG; sin el, ingles. install.py usa los catalogos completos.
$lang = 'en'
if ($env:KASAII_LANG) { $l = $env:KASAII_LANG.Substring(0, [Math]::Min(2, $env:KASAII_LANG.Length)).ToLower(); if ('es','en','fr','it','de' -contains $l) { $lang = $l } }
$M = @{
    nopy   = @{ es = "Falta Python >= 3.10. Instalalo desde https://www.python.org/downloads/windows/ (marca 'Add python.exe to PATH') y repite.";
                en = "Python >= 3.10 is missing. Install it from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH') and run this again.";
                fr = "Python >= 3.10 est absent. Installez-le depuis https://www.python.org/downloads/windows/ (cochez 'Add python.exe to PATH') puis relancez.";
                it = "Manca Python >= 3.10. Installalo da https://www.python.org/downloads/windows/ (spunta 'Add python.exe to PATH') e riprova.";
                de = "Python >= 3.10 fehlt. Installieren Sie es von https://www.python.org/downloads/windows/ (Haken bei 'Add python.exe to PATH') und starten Sie erneut." }
    nowg   = @{ es = "winget no esta disponible: no se instalan Python, Tesseract ni llama.cpp (ver README).";
                en = "winget is not available: Python, Tesseract and llama.cpp are not installed (see README).";
                fr = "winget n'est pas disponible : Python, Tesseract et llama.cpp ne sont pas installes (voir README).";
                it = "winget non e disponibile: Python, Tesseract e llama.cpp non vengono installati (vedi README).";
                de = "winget ist nicht verfuegbar: Python, Tesseract und llama.cpp werden nicht installiert (siehe README)." }
    skipwg = @{ es = "Modo no interactivo: sin winget. Si faltan Tesseract (OCR) o llama.cpp, instalalos a mano (ver README).";
                en = "Non-interactive mode: winget skipped. If Tesseract (OCR) or llama.cpp are missing, install them by hand (see README).";
                fr = "Mode non interactif : winget ignore. Si Tesseract (OCR) ou llama.cpp manquent, installez-les a la main (voir README).";
                it = "Modalita non interattiva: winget saltato. Se mancano Tesseract (OCR) o llama.cpp, installali a mano (vedi README).";
                de = "Nicht interaktiver Modus: winget uebersprungen. Fehlen Tesseract (OCR) oder llama.cpp, installieren Sie sie manuell (siehe README)." }
    wgfail = @{ es = "winget no pudo instalar {0}. Instalalo a mano (ver README).";
                en = "winget could not install {0}. Install it by hand (see README).";
                fr = "winget n'a pas pu installer {0}. Installez-le a la main (voir README).";
                it = "winget non e riuscito a installare {0}. Installalo a mano (vedi README).";
                de = "winget konnte {0} nicht installieren. Installieren Sie es manuell (siehe README)." }
}
function Msg($k, $a) { $t = $M[$k][$lang]; if ($a) { $t = $t -f $a }; return $t }

$noninteractive = $Yes -or ($env:KASAII -eq '1')
$useWinget = -not $noninteractive
$rest = @()
foreach ($a in $More) {
    if ($a -eq '--no-winget') { $useWinget = $false } elseif ($a -eq '-y' -or $a -eq '--yes') { $noninteractive = $true; $useWinget = $false } else { $rest += $a }
}
if ($Target) { $rest += @('--home', $Target) }
if ($NoService) { $rest += '--no-service' }
if ($NoModels) { $rest += '--no-models' }
if ($noninteractive) { $rest += '-y' }
$uninstall = $rest -contains '--uninstall'

function Refresh-Path {
    $m = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $u = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($m, $u) | Where-Object { $_ }) -join ';'
}

function Find-Python {
    # KASAII indica en KASAII_PYTHON el Python con el que crear el .venv (puede no haber ninguno instalado en el sistema)
    if ($env:KASAII_PYTHON -and (Test-Path -LiteralPath $env:KASAII_PYTHON)) {
        try {
            $o = & $env:KASAII_PYTHON -c "import sys; print(sys.executable if sys.version_info >= (3,10) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $o) { return $o.Trim() }
        } catch { }
    }
    # Rechaza el "python.exe" falso de la Microsoft Store (WindowsApps) que no ejecuta nada.
    $cands = @()
    if (Get-Command py -ErrorAction SilentlyContinue) { $cands += ,@('py', '-3') }
    foreach ($n in 'python', 'python3') {
        $c = Get-Command $n -ErrorAction SilentlyContinue
        if ($c -and $c.Source -notmatch 'WindowsApps') { $cands += ,@($c.Source) }
    }
    foreach ($c in $cands) {
        try {
            $exe = $c[0]; $pre = @(); if ($c.Count -gt 1) { $pre = $c[1..($c.Count - 1)] }
            $out = & $exe @pre -c "import sys; print(sys.executable if sys.version_info >= (3,10) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return $out.Trim() }
        } catch { }
    }
    return $null
}

function Winget-Install($id, $label) {
    Info "winget: $label ($id)"
    & winget install -e --id $id --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { Warn (Msg 'wgfail' $label) }
    Refresh-Path
}

$haveWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
if (-not $uninstall) {
    if ($noninteractive) { Warn (Msg 'skipwg' $null) }
    if ($useWinget -and -not $haveWinget) {
        Warn (Msg 'nowg' $null)
    }
    if ($useWinget -and $haveWinget) {
        if (-not (Find-Python)) { Winget-Install 'Python.Python.3.12' 'Python 3.12' }
        $tess = (Get-Command tesseract -ErrorAction SilentlyContinue) -or (Test-Path 'C:\Program Files\Tesseract-OCR\tesseract.exe')
        if (-not $tess) { Winget-Install 'UB-Mannheim.TesseractOCR' 'Tesseract OCR' }
        $llama = (Get-Command llama-server -ErrorAction SilentlyContinue) -or (Test-Path (Join-Path $HOME 'IA\llama.cpp'))
        if (-not $llama) { Winget-Install 'ggml.llamacpp' 'llama.cpp' }
        # (los idiomas de Tesseract los descarga install.py: solo los necesarios)
    }
}

$py = Find-Python
if (-not $py) { Die (Msg 'nopy' $null) }
Info "Python: $py"

& $py install.py @rest
exit $LASTEXITCODE
