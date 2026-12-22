<#
  ytaudio - instalação / atualização no Windows 10 e 11.

  Mais simples: duplo clique no instalar.bat (que corre este ficheiro).
  Ou numa janela do PowerShell, na pasta do projeto:
      powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Transcricao] [-SemTranscricao] [-GPU] [-SemGPU] [-Nightly]

  -Nightly instala a versão de teste do yt-dlp (correções do YouTube chegam lá dias antes).

  Volta a correr sempre que algo deixar de funcionar: o YouTube e o Facebook mudam muitas vezes
  e o yt-dlp acompanha. Os teus ficheiros e o histórico não são tocados.

  O que faz:
    1. Python 3.12, ffmpeg e deno (via winget, só se faltarem)
    2. Ambiente Python em %LOCALAPPDATA%\ytaudio\venv (fora do OneDrive, para não sincronizar GBs)
    3. yt-dlp (sempre atualizado)
    4. Opcional: transcrição local (faster-whisper) e, se houver placa NVIDIA, as bibliotecas CUDA
    5. Comando "ytaudio" disponível em qualquer janela + chave Groq opcional
#>
param([switch]$Transcricao, [switch]$SemTranscricao, [switch]$GPU, [switch]$SemGPU, [switch]$Nightly)

$ErrorActionPreference = "Stop"
$Pasta = $PSScriptRoot
$Base  = Join-Path $env:LOCALAPPDATA "ytaudio"
$Venv  = Join-Path $Base "venv"
$Bin   = Join-Path $Base "bin"
$Py    = Join-Path $Venv "Scripts\python.exe"

function Atualizar-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}
function Tem($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Pergunta-SN($texto, $omissao) {
    $sufixo = "s/N"; if ($omissao) { $sufixo = "S/n" }
    $r = Read-Host "$texto ($sufixo)"
    if ([string]::IsNullOrWhiteSpace($r)) { return $omissao }
    return $r.Trim().ToLower().StartsWith("s")
}
function Winget-Instalar($id, $nome) {
    if (-not (Tem "winget")) {
        throw "Não encontrei o winget. Instala o 'Instalador de Aplicações' (App Installer) da Microsoft Store e volta a correr."
    }
    Write-Host "      a instalar $nome ($id) com o winget..."
    winget install -e --id $id --source winget
    Atualizar-Path
}
function Encontrar-Python {
    # devolve @(exe, argumentos...) de um Python 3.10-3.13 que funcione (evita o atalho falso da Store)
    $candidatos = @(@("py", "-3.12"), @("py", "-3.13"), @("py", "-3.11"), @("py", "-3.10"), @("python"))
    foreach ($c in $candidatos) {
        $exe = $c[0]
        $resto = @()
        if ($c.Count -gt 1) { $resto = $c[1..($c.Count - 1)] }
        if (-not (Tem $exe)) { continue }
        try {
            $v = & $exe @resto -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and "$v" -match '^3\.1[0-3]$') { return ,$c }
        } catch { }
    }
    return $null
}

Write-Host ""
Write-Host "=== ytaudio: instalação para Windows ===" -ForegroundColor Cyan
Write-Host "Projeto:   $Pasta"
Write-Host "Ambiente:  $Venv"
Write-Host ""

# ---------- 1. Python ----------
Write-Host "[1/5] Python" -ForegroundColor Yellow
$PyBase = Encontrar-Python
if (-not $PyBase) {
    Winget-Instalar "Python.Python.3.12" "Python 3.12"
    $PyBase = Encontrar-Python
    if (-not $PyBase) { throw "O Python 3.12 foi instalado mas esta janela ainda não o vê. Fecha-a e volta a correr o instalar.bat." }
}
$PyExe = $PyBase[0]
$PyArgs = @()
if ($PyBase.Count -gt 1) { $PyArgs = $PyBase[1..($PyBase.Count - 1)] }
Write-Host ("      ok: " + (& $PyExe @PyArgs --version))

# ---------- 2. ffmpeg e deno ----------
Write-Host "[2/5] ffmpeg e deno (o YouTube exige um motor de JavaScript)" -ForegroundColor Yellow
if (-not (Tem "ffmpeg")) { Winget-Instalar "Gyan.FFmpeg" "ffmpeg" }
# o deno é o motor recomendado pelo yt-dlp (o node também serve, mas versões antigas falham nos desafios do YouTube)
if (-not (Tem "deno")) { Winget-Instalar "DenoLand.Deno" "deno" }
if (-not (Tem "ffmpeg")) { throw "O ffmpeg ainda não aparece no PATH. Fecha esta janela e volta a correr o instalar.bat." }
Write-Host "      ok: ffmpeg e JavaScript presentes"

# ---------- 3. ambiente + yt-dlp ----------
Write-Host "[3/5] yt-dlp" -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $Base | Out-Null
if (-not (Test-Path $Py)) { & $PyExe @PyArgs -m venv $Venv }
& $Py -m pip install --quiet --upgrade pip
$pre = @()
if ($Nightly) { $pre = @("--pre"); Write-Host "      versão de teste (nightly)" }
& $Py -m pip install --quiet --upgrade @pre "yt-dlp[default]"
if ($LASTEXITCODE -ne 0) { throw "O pip falhou ao instalar o yt-dlp." }
Write-Host ("      ok: yt-dlp " + (& $Py -m yt_dlp --version))

# ---------- 4. transcrição local ----------
Write-Host "[4/5] Transcrição local (faster-whisper, funciona sem internet e sem limites)" -ForegroundColor Yellow
$temFW = (& $Py -c "import importlib.util as u; print(bool(u.find_spec('faster_whisper')))") -eq "True"
$querFW = $Transcricao -or $temFW
if (-not $Transcricao -and -not $SemTranscricao -and -not $temFW) {
    Write-Host "      Ocupa ~300 MB, mais o modelo (1,6 GB no CPU ou 3 GB na GPU) descarregado na 1.ª utilização."
    $querFW = Pergunta-SN "      Instalar a transcrição local?" $true
}
if ($SemTranscricao) { $querFW = $false }
if ($querFW) {
    & $Py -m pip install --quiet --upgrade faster-whisper
    if ($LASTEXITCODE -ne 0) { throw "O pip falhou ao instalar o faster-whisper." }
    $nvidia = @(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match "NVIDIA" })
    $querGPU = $false
    if ($nvidia.Count -gt 0 -and -not $SemGPU) {
        Write-Host ("      Placa NVIDIA detetada: " + $nvidia[0].Name)
        $querGPU = $GPU
        if (-not $GPU) {
            Write-Host "      As bibliotecas CUDA (cuBLAS + cuDNN 9) ocupam ~1,5 GB e tornam a transcrição 10 a 50x mais rápida."
            $querGPU = Pergunta-SN "      Instalar o suporte de GPU?" $true
        }
    } elseif ($GPU) {
        Write-Host "      Não encontrei placa NVIDIA: a transcrição vai usar o CPU."
    }
    if ($querGPU) {
        & $Py -m pip install --quiet --upgrade nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
        if ($LASTEXITCODE -ne 0) { Write-Host "      AVISO: falhou a instalação das bibliotecas CUDA; vai usar o CPU." -ForegroundColor Red }
    }
    $modelo = "large-v3-turbo"
    if ($querGPU) { $modelo = "large-v3" }
    if (Pergunta-SN "      Descarregar já o modelo $modelo (evita a espera na 1.ª transcrição)?" $true) {
        $env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
        & $Py -c "from faster_whisper import download_model; download_model('$modelo'); print('      ok: modelo pronto')"
    }
    Write-Host "      ok: faster-whisper instalado"
} else {
    Write-Host "      saltado (podes usar só legendas, ou o Groq na nuvem)"
}

# ---------- 5. comando ytaudio + Groq ----------
Write-Host "[5/5] Comando 'ytaudio'" -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$script = Join-Path $Pasta "ytaudio.py"
# Lançador .exe verdadeiro (gerado pelo pip). Um .cmd não serve: o cmd parte os links do YouTube no "&"
# (ex: ...watch?v=ID&t=227s) mesmo entre aspas, porque o PowerShell tira as aspas antes de o chamar.
$Lanc = Join-Path $Base "lancador"
New-Item -ItemType Directory -Force -Path $Lanc | Out-Null
$utf8 = New-Object Text.UTF8Encoding $false
$pyproject = "[build-system]`nrequires = [`"setuptools>=61`"]`nbuild-backend = `"setuptools.build_meta`"`n`n" +
             "[project]`nname = `"ytaudio-lancador`"`nversion = `"1.0.0`"`n`n" +
             "[project.scripts]`nytaudio = `"ytaudio_lancador:main`"`n`n" +
             "[project.gui-scripts]`nytaudio-gui = `"ytaudio_lancador:gui`"`n`n" +
             "[tool.setuptools]`npy-modules = [`"ytaudio_lancador`"]`n"
$gui = Join-Path $Pasta "ytaudio_gui.pyw"
$modulo = "import os, runpy, sys`n`nSCRIPT = r'$script'`nGUI = r'$gui'`n`n`ndef main():`n" +
          "    os.environ.setdefault('HF_HUB_DISABLE_SYMLINKS_WARNING', '1')`n" +
          "    sys.argv[0] = SCRIPT`n    runpy.run_path(SCRIPT, run_name='__main__')`n`n`n" +
          "def gui():`n    os.environ.setdefault('HF_HUB_DISABLE_SYMLINKS_WARNING', '1')`n" +
          "    sys.argv = [GUI]`n    runpy.run_path(GUI, run_name='__main__')`n"
[IO.File]::WriteAllText((Join-Path $Lanc "pyproject.toml"), $pyproject, $utf8)
[IO.File]::WriteAllText((Join-Path $Lanc "ytaudio_lancador.py"), $modulo, $utf8)
& $Py -m pip install --quiet --force-reinstall --no-deps $Lanc
if ($LASTEXITCODE -ne 0) { throw "O pip falhou ao criar o lançador ytaudio.exe." }
Copy-Item (Join-Path $Venv "Scripts\ytaudio.exe") (Join-Path $Bin "ytaudio.exe") -Force
Copy-Item (Join-Path $Venv "Scripts\ytaudio-gui.exe") (Join-Path $Bin "ytaudio-gui.exe") -Force
Remove-Item (Join-Path $Bin "ytaudio.cmd") -ErrorAction SilentlyContinue   # lançador antigo
# atalhos com duplo clique: Ambiente de Trabalho e menu Iniciar (abrem a janela, sem consola)
$shell = New-Object -ComObject WScript.Shell
$pastasAtalho = @([Environment]::GetFolderPath("Desktop"), (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))
foreach ($d in $pastasAtalho) {
    if (-not $d -or -not (Test-Path $d)) { continue }
    $lnk = $shell.CreateShortcut((Join-Path $d "ytaudio.lnk"))
    $lnk.TargetPath = Join-Path $Bin "ytaudio-gui.exe"
    $lnk.WorkingDirectory = $Pasta
    $lnk.Description = "Descarregar áudio, vídeo ou texto do YouTube e do Facebook"
    $lnk.Save()
}
Write-Host "      atalho «ytaudio» criado no Ambiente de Trabalho e no menu Iniciar"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
if (($userPath -split ";") -notcontains $Bin) {
    [Environment]::SetEnvironmentVariable("Path", (($userPath.TrimEnd(";") + ";" + $Bin).TrimStart(";")), "User")
    Write-Host "      adicionado ao PATH: $Bin (abre uma janela nova para o comando ficar ativo)"
}
Atualizar-Path

if (-not [Environment]::GetEnvironmentVariable("GROQ_API_KEY", "User")) {
    Write-Host ""
    Write-Host "      (Opcional) Groq: transcrição na nuvem, gratuita, ~8 h de áudio por dia, muito rápida."
    Write-Host "      Cria uma chave em https://console.groq.com/keys (não pede cartão)."
    $k = Read-Host "      Cola a chave aqui (Enter para saltar)"
    if ($k -and $k.Trim()) {
        [Environment]::SetEnvironmentVariable("GROQ_API_KEY", $k.Trim(), "User")
        $env:GROQ_API_KEY = $k.Trim()
        Write-Host "      chave guardada na variável de utilizador GROQ_API_KEY"
    }
}

Write-Host ""
Write-Host "=== Estado ===" -ForegroundColor Cyan
& (Join-Path $Bin "ytaudio.exe") --diagnostico
if ($LASTEXITCODE -ne 0) { Write-Host "AVISO: o ytaudio.exe não arrancou; usa:  `"$Py`" `"$script`"" -ForegroundColor Red }
Write-Host ""
Write-Host "Pronto. Abre o atalho «ytaudio» no Ambiente de Trabalho (ou no menu Iniciar)." -ForegroundColor Green
Write-Host "No terminal: ytaudio abre a mesma janela; ytaudio --menu dá o menu em texto; ytaudio --help mostra os comandos."
