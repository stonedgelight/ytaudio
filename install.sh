#!/usr/bin/env bash
# Instala/atualiza o ytaudio no Linux (Ubuntu). No Windows usa o instalar.bat.
# Pode ser corrido de novo sempre que quiseres atualizar o yt-dlp
# (o YouTube muda com frequência; quando algo deixar de funcionar, o 1.º passo é atualizar).
#   ./install.sh                 # áudio, vídeo e texto por legendas
#   ./install.sh --transcricao   # + transcrição local (faster-whisper)
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TRANSCRICAO=0
[[ "${1:-}" == "--transcricao" ]] && TRANSCRICAO=1

falta=()
command -v ffmpeg >/dev/null || falta+=(ffmpeg)
python3 -c 'import ensurepip' 2>/dev/null || falta+=(python3-venv)
if ((${#falta[@]})); then
    echo "[1/3] A instalar pacotes do sistema: ${falta[*]}"
    if ! sudo -n true 2>/dev/null && [ ! -t 0 ]; then
        echo "ERRO: o sudo precisa da tua password mas não há terminal interativo." >&2
        echo "Corre isto num terminal normal (Ctrl+Alt+T):  sudo apt install -y ${falta[*]}" >&2
        exit 1
    fi
    sudo apt update && sudo apt install -y "${falta[@]}"
else
    echo "[1/3] ffmpeg e python3-venv já instalados."
fi

echo "[2/3] A instalar/atualizar o yt-dlp em $DIR/.venv …"
[ -d "$DIR/.venv" ] || python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install --quiet --upgrade pip "yt-dlp[default]"
if ((TRANSCRICAO)) || "$DIR/.venv/bin/python" -c 'import faster_whisper' 2>/dev/null; then
    echo "      + transcrição local (faster-whisper)"
    "$DIR/.venv/bin/pip" install --quiet --upgrade faster-whisper
    if command -v nvidia-smi >/dev/null; then
        "$DIR/.venv/bin/pip" install --quiet --upgrade nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
    fi
fi
echo "[3/3] A criar o comando ~/.local/bin/ytaudio"

mkdir -p "$HOME/.local/bin"
# as bibliotecas CUDA instaladas por pip têm de estar no LD_LIBRARY_PATH
cat > "$HOME/.local/bin/ytaudio" <<EOF
#!/usr/bin/env bash
NV="\$(ls -d "$DIR"/.venv/lib/python3*/site-packages/nvidia/*/lib 2>/dev/null | tr '\n' ':')"
export LD_LIBRARY_PATH="\${NV}\${LD_LIBRARY_PATH:-}"
exec "$DIR/.venv/bin/python" "$DIR/ytaudio.py" "\$@"
EOF
chmod +x "$HOME/.local/bin/ytaudio"

echo "yt-dlp $("$DIR/.venv/bin/yt-dlp" --version) instalado."
command -v deno >/dev/null || command -v node >/dev/null \
    || echo "AVISO: instala o deno (https://deno.com) ou node — o YouTube exige um runtime JavaScript."
echo "Pronto. Corre:  ytaudio      (ou  ytaudio --help, ytaudio --diagnostico)"
