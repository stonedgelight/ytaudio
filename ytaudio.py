#!/usr/bin/env python3
"""ytaudio — descarrega áudio, vídeo ou só o TEXTO de vídeos do YouTube, Facebook e outros sites.

Usa o yt-dlp como motor. Funciona em Windows e Linux.

Exemplos:
    ytaudio                                   # modo interativo
    ytaudio -m "Daft Punk Get Lucky"          # música específica (pesquisa)
    ytaudio -g "bossa nova"                   # género musical
    ytaudio -r                                # top 40 da Rádio Nova Era
    ytaudio -p "https://www.youtube.com/playlist?list=..." -j 3
    ytaudio -c @canal --texto                 # texto de todos os vídeos de um canal
    ytaudio -u "https://www.facebook.com/watch/?v=..." --video
    ytaudio --ficheiro relatorio-....txt      # repetir os que falharam
    ytaudio --diagnostico                     # ver o que está instalado
"""
from __future__ import annotations

import argparse
import atexit
import copy
import html
import importlib.util
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, urlparse
from urllib.request import Request, urlopen

WINDOWS = os.name == "nt"

try:
    import yt_dlp
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError
except ImportError:
    # corrido com o python do sistema: relança com o python do ambiente virtual
    _aqui = Path(__file__).resolve()
    _cands = [_aqui.parent / ".venv" / "bin" / "python", _aqui.parent / ".venv" / "Scripts" / "python.exe"]
    if WINDOWS:
        _cands.insert(0, Path(os.environ.get("LOCALAPPDATA", "")) / "ytaudio" / "venv" / "Scripts" / "python.exe")
    for _py in _cands:
        if _py.exists() and Path(sys.executable).resolve() != _py.resolve():
            if WINDOWS:   # no Windows o execv não substitui o processo de forma limpa
                sys.exit(subprocess.call([str(_py), str(_aqui), *sys.argv[1:]]))
            os.execv(str(_py), [str(_py), str(_aqui), *sys.argv[1:]])
    sys.exit("Falta o yt-dlp. Corre primeiro o instalar.bat (Windows) ou ./install.sh (Linux).")

# chave -> (audio-format do yt-dlp, seletor de formato, descrição, aceita bitrate)
FORMATOS = {
    "original": ("best", "bestaudio/best",
                 "Original, sem reconversão (Opus ~130-160 kbps ou AAC 128 kbps) — RECOMENDADO", False),
    "opus": ("opus", "bestaudio[acodec=opus]/bestaudio/best",
             "Opus (.opus) — normalmente é cópia direta da fonte, sem perdas extra", True),
    "m4a": ("m4a", "bestaudio[ext=m4a]/bestaudio/best",
            "AAC (.m4a) — cópia direta da faixa AAC 128 kbps do YouTube", True),
    "mp3": ("mp3", "bestaudio/best",
            "MP3 — máxima compatibilidade (carros, leitores antigos); implica reconversão", True),
    "flac": ("flac", "bestaudio/best",
             "FLAC — sem perdas *a partir da fonte*; ficheiros grandes, não melhora a qualidade", False),
    "wav": ("wav", "bestaudio/best",
            "WAV — não comprimido; enorme, sem metadados/capa", False),
}
BITRATES = ["128K", "160K", "192K", "256K", "320K", "0"]  # "0" = VBR máxima qualidade

YT_PLAYLISTS = "https://www.youtube.com/results?search_query={q}&sp=EgIQAw%3D%3D"  # filtro: playlists
NOME = "%(artist&{} - |)s%(track,title)s.%(ext)s"
NOME_VIDEO = "%(upload_date>%Y-%m-%d|sem data)s - %(title).120s [%(id)s].%(ext)s"
HISTORICO = ".ytaudio-historico.txt"
INDICE = "_textos.jsonl"
RADIO_URL = "https://radionovaera.pt/40-mais"   # lista completa (a home só mostra 12)
MAX_PARALELO = 12
# vias = IPs de saída. O YouTube limita os pedidos por IP/sessão; o yt-dlp indica ~300 vídeos/hora sem conta.
POR_VIA = 2                  # itens em simultâneo por IP
VIA_INTERVALO = 12.0         # s entre itens por IP em ritmo contínuo (3600/12 = 300 por hora)
VIA_RAJADA = 15              # itens que cada IP pode fazer de seguida antes de entrar nesse ritmo
VIA_PAUSA = 15 * 60          # pausa de um IP depois de um limite (429) do YouTube
VIA_MINIMO = 3               # com menos itens da internet do que isto não vale a pena abrir mais vias
VIA_TESTE = "https://www.youtube.com/watch?v=jNQXAC9IVRw"   # vídeo estável (2005) para ver se o YouTube aceita um IP
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_LIMITE = 24 * 1024 * 1024        # o plano gratuito aceita até 25 MB por pedido
# áudio pequeno chega para transcrever (o modelo trabalha a 16 kHz mono)
SELETOR_TRANSCRICAO = "ba[abr<=80][acodec=opus]/ba[abr<=80]/wa/ba/b"
# frases que o Whisper "inventa" em silêncio (aprendidas de legendas da internet)
ALUCINACOES = re.compile(
    r"^\W*(legendas? (pela comunidade|por) .*amara\.org.*|legendado por .*|"
    r"obrigad[oa] por (assistir|verem?)\W*|inscreva-se no canal\W*)\W*$", re.I)

# padrão da mensagem de erro → explicação/sugestão (a primeira que coincidir ganha)
DIAGNOSTICOS = [
    (r"GROQ_REDE", "O Groq recusou esta ligação à internet (403 «check your network settings»): costuma ser VPN, "
                   "proxy ou país bloqueado. Desliga a VPN e repete, ou escolhe «Só no computador» na transcrição."),
    (r"GROQ_SEM_RESPOSTA", "O pedido ao Groq não teve resposta (rede lenta ou cortada a meio do envio). "
                           "Confirma em «Verificar instalação» e repete; em «Automático» passa ao motor local."),
    (r"GROQ_QUOTA", "Quota diária gratuita do Groq esgotada: repete mais tarde com --ficheiro, ou usa --motor local."),
    (r"Chave Groq", "Chave Groq inválida ou em falta (variável GROQ_API_KEY)."),
    (r"SEM_LEGENDAS", "Sem legendas, e a transcrição estava desligada ou indisponível. Escolhe «Transcrever» "
                      "(na janela) ou --estrategia transcrever; confirma o motor em «Verificar instalação»."),
    (r"SEM_MOTOR", "Não há motor de transcrição: corre o instalar.bat com transcrição local, ou define GROQ_API_KEY."),
    (r"DPAPI|app.?bound|Could not copy Chrome cookie|Failed to decrypt",
     "No Windows o Chrome/Edge não deixam ler os cookies: usa --cookies firefox."),
    (r"SEM_VIAS", "Todas as vias (IPs) ficaram bloqueadas pelo YouTube neste trabalho. Repete mais tarde; "
                  "«Testar vias» mostra quando voltam a ser aceites (no ProtonVPN, outro servidor dá outro IP)."),
    (r"confirm you.?re not a bot",
     "Bloqueio anti-bot do YouTube a este IP. Espera algumas horas e repete; «Testar vias» mostra que IPs o "
     "YouTube aceita (no ProtonVPN, outro servidor dá outro IP)."),
    (r"HTTP Error 429|Too Many Requests|content isn.t available, try again later",
     "Demasiados pedidos a partir deste IP (o YouTube aceita ~300 vídeos/hora por IP). Repete mais tarde; "
     "em «Velocidade: Automático» os pedidos são repartidos pelas vias, cada uma ao seu ritmo."),
    (r"Unable to connect to proxy|ProxyError|Tunnel connection failed|SOCKS",
     "Falha numa via (ProtonVPN, proxy ou túnel): confirma em «Testar vias»."),
    (r"Private video", "Vídeo privado."),
    (r"members-only|Join this channel", "Exclusivo para membros do canal."),
    (r"confirm your age|age-restricted|inappropriate",
     "Restrição de idade: precisa de --cookies firefox (sessão iniciada no browser)."),
    (r"available in your country|blocked it in your country|geo",
     "Bloqueado no teu país: um --proxy noutro país pode resolver."),
    (r"facebook.*(Cannot parse|login|log in)|Cannot parse data",
     "Facebook: vídeo privado/de grupo (usa --cookies firefox) ou o site mudou (atualiza com o instalar.bat)."),
    (r"video (is )?(no longer )?unavailable|has been removed|account .* terminated|"
     r"video is not available|Incomplete YouTube ID|not a valid URL|Unsupported URL",
     "Vídeo removido, indisponível ou link não suportado."),
    (r"Premieres? in|live event will begin|is live|This live event",
     "Direto/estreia ainda não disponível."),
    (r"HTTP Error 403|Forbidden",
     "O YouTube recusou a stream (403). Tenta: instalar.bat -Nightly; --cookies firefox; outra rede ou --proxy. "
     "Para ver a causa: repete com --debug."),
    (r"nsig|n challenge|signature|Requested format is not available",
     "Provável mudança do YouTube: atualiza o yt-dlp (instalar.bat ou ./install.sh) e tenta de novo."),
    (r"cudnn|cublas|CUDA",
     "Problema com a GPU/CUDA: usa --dispositivo cpu, ou reinstala com a opção GPU."),
    (r"SEM_AUDIO", "O ficheiro não tem faixa de som: não há áudio nem texto para tirar."),
    (r"ffmpeg|Postprocessing|Conversion failed|ERROR: Preprocessing",
     "Falha na conversão (ffmpeg): ficheiro danificado ou incompleto, ou formato que o ffmpeg não lê."),
    (r"timed out|Connection reset|Network is unreachable|getaddrinfo|Temporary failure|Errno",
     "Problema de rede: tenta de novo."),
]


# ───────────────────────────── utilitários de consola ─────────────────────────────

def perguntar(texto: str, omissao: str | None = None) -> str:
    sufixo = f" [{omissao}]" if omissao else ""
    try:
        r = input(f"{texto}{sufixo}: ").strip()
    except EOFError:
        r = ""
    return r or (omissao or "")


def menu(titulo: str, opcoes: list[tuple[str, str]], omissao: int = 1) -> str:
    print(f"\n{titulo}")
    for i, (_, desc) in enumerate(opcoes, 1):
        print(f"  {i}) {desc}")
    while True:
        r = perguntar("Escolha", str(omissao))
        if r.isdigit() and 1 <= int(r) <= len(opcoes):
            return opcoes[int(r) - 1][0]
        print("  Opção inválida.")


def sim_nao(texto: str, omissao: bool = False) -> bool:
    r = perguntar(f"{texto} (s/n)", "s" if omissao else "n").lower()
    return r.startswith(("s", "y"))


def duracao(seg) -> str:
    if not seg:
        return "  --:--"
    seg = int(seg)
    h, r = divmod(seg, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:4d}:{s:02d}"


def parse_selecao(txt: str, n: int) -> list[int]:
    """'1,3,5-7' -> [0,2,4,5,6];  't'/'todos' -> todos."""
    txt = txt.strip().lower()
    if txt in ("t", "todos", "a", "all", "*"):
        return list(range(n))
    idx: set[int] = set()
    for parte in txt.replace(" ", ",").split(","):
        if not parte:
            continue
        try:
            if "-" in parte:
                a, b = parte.split("-", 1)
                idx.update(range(int(a) - 1, int(b)))
            else:
                idx.add(int(parte) - 1)
        except ValueError:
            continue
    return sorted(i for i in idx if 0 <= i < n)


# ───────────────────────────── pastas e nomes ─────────────────────────────

_GUIDS = {  # pastas conhecidas do Windows (seguem o redirecionamento do OneDrive)
    "MUSIC": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "VIDEOS": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "DOCUMENTS": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
}
_INGLES = {"MUSIC": "Music", "VIDEOS": "Videos", "DOCUMENTS": "Documents"}


def pasta_conhecida(tipo: str) -> Path:
    if WINDOWS:
        try:
            import ctypes

            class GUID(ctypes.Structure):
                _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort),
                            ("d4", ctypes.c_ubyte * 8)]

            g = GUID.from_buffer_copy(uuid.UUID(_GUIDS[tipo]).bytes_le)
            ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(ptr)) == 0:
                caminho = ptr.value
                ctypes.windll.ole32.CoTaskMemFree(ptr)
                if caminho:
                    return Path(caminho)
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            p = subprocess.run(["xdg-user-dir", tipo], capture_output=True, text=True, errors="replace").stdout.strip()
            if p and p != str(Path.home()):
                return Path(p)
        except FileNotFoundError:
            pass
    return Path.home() / _INGLES[tipo]


def pasta_omissao(obter: str) -> Path:
    if obter == "video":
        return pasta_conhecida("VIDEOS") / "YouTube"
    if obter == "texto":
        return pasta_conhecida("DOCUMENTS") / "YouTube-Textos"
    return pasta_conhecida("MUSIC") / "YouTube"


def e_url(s: str) -> bool:
    return s.startswith(("http://", "https://", "www.", "youtube.com", "youtu.be", "music.youtube.com",
                         "m.youtube.com", "facebook.com", "m.facebook.com", "fb.watch", "instagram.com"))


def caminho_local(s: str) -> Path | None:
    """Ficheiro ou pasta do computador que existe (aceita aspas, ~ e file:///)."""
    s = (s or "").strip().strip('"').strip("'")
    if s.lower().startswith("file:///"):
        from urllib.parse import unquote
        s = unquote(s[8:] if WINDOWS else s[7:])
    if not s or re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
        return None
    p = Path(os.path.expanduser(s))
    if not p.is_absolute():          # «musica» escrito no campo não é confundido com uma pasta relativa
        return None
    try:
        return p if p.exists() else None
    except OSError:
        return None


def partir_entradas(texto: str) -> list[str]:
    """Texto com um ou vários links/caminhos → lista. Caminhos com espaços funcionam inteiros
    (uma linha, ou entre aspas como o Windows os copia com «Copiar como caminho»)."""
    texto = (texto or "").strip()
    if not texto:
        return []
    if caminho_local(texto):
        return [texto.strip('"').strip("'")]
    saida = []
    for linha in texto.splitlines():
        if caminho_local(linha):
            saida.append(linha.strip().strip('"').strip("'"))
            continue
        saida += [m.group(1) or m.group(2) for m in re.finditer(r'"([^"]+)"|(\S+)', linha)]
    return saida


def e_youtube(url: str) -> bool:
    return bool(re.search(r"(^|[/.])(youtube\.com|youtu\.be)(/|$)", url))


def seguro(nome: str, molde: bool = True) -> str:
    """Texto livre → nome de pasta/ficheiro válido no Windows e no Linux.
    Com molde=True escapa o '%' para poder ir dentro de um molde do yt-dlp."""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", (nome or "").strip())
    s = re.sub(r"\s+", " ", s).strip().rstrip(" .")[:100].rstrip(" .") or "Sem nome"
    return s.replace("%", "%%") if molde else s


# ───────────────────────────── yt-dlp ─────────────────────────────

def args_js_runtime() -> list[str]:
    """O YouTube exige resolver desafios em JavaScript: o yt-dlp precisa de deno ou node."""
    if p := shutil.which("deno"):
        return ["--js-runtimes", f"deno:{p}"]
    if p := shutil.which("node"):
        return ["--js-runtimes", f"node:{p}"]
    return []


def opcoes_base(extra: list[str], cookies: str | None, proxy: str | None = None) -> dict:
    argv = ["--ignore-config", *args_js_runtime(), *extra]
    if cookies:
        argv += ["--cookies-from-browser", cookies]
    if proxy:
        argv += ["--proxy", proxy]
    return yt_dlp.parse_options(argv).ydl_opts


def listar(url: str, limite: int | None, a) -> tuple[dict, list[dict]]:
    """Lista resultados sem descarregar nada (pedido 'flat', só metadados — poucos KB)."""
    extra = ["--flat-playlist", "--quiet", "--no-warnings"]
    if limite:
        extra += ["--playlist-end", str(limite)]
    opts = opcoes_base(extra, a.cookies, a.proxy[0] if a.proxy else None)
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except DownloadError as ex:
        sys.exit(f"\nErro ao obter a lista: {ex}\n→ {diagnostico(str(ex))}")
    return info, [e for e in info.get("entries") or [] if e]


def url_video(e: dict) -> str:
    if e.get("id") and e.get("ie_key") in (None, "Youtube"):
        return f"https://www.youtube.com/watch?v={e['id']}"
    return e.get("url") or e.get("webpage_url")


def pesquisar_musicas(consulta: str, limite: int, a) -> list[dict]:
    """Pesquisa no YouTube (traz canal e duração, ao contrário da pesquisa do YouTube Music)."""
    return listar(f"ytsearch{limite}:{consulta}", limite, a)[1]


def mostrar(entradas: list[dict], playlists: bool = False) -> None:
    for i, e in enumerate(entradas, 1):
        titulo = (e.get("title") or "?")[:70]
        canal = e.get("channel") or e.get("uploader") or ""
        if playlists:
            print(f"  {i:2d}) {titulo:<70}  {canal[:25]}")
        else:
            print(f"  {i:2d}) {duracao(e.get('duration'))}  {titulo:<70}  {canal[:30]}")


# ───────────────────────────── o que descarregar ─────────────────────────────

@dataclass
class Item:
    url: str
    titulo: str
    molde: str                       # molde do nome do ficheiro (relativo à pasta de saída)
    id: str | None = None
    estado: str = "pendente"         # ok | existia | ignorado | erro
    erros: list[str] = field(default_factory=list)
    ficheiro: str | None = None
    via: str | None = None           # proxy usado (None = ligação direta)
    via_nome: str | None = None      # nome da via: direta, ProtonVPN, proxy 1…
    trocas: int = 0                  # vezes que voltou à fila por bloqueio/limite da via
    fonte: str | None = None         # de onde veio o texto (modo texto)
    local: bool = False              # ficheiro do computador (url = caminho)
    raiz: Path | None = None         # pasta escolhida (para manter as subpastas no destino)
    nota: str | None = None          # explicação curta para «já existia» / «ignorado»


def de_entrada(e: dict, molde: str) -> Item:
    return Item(url_video(e), e.get("title") or e.get("id") or "?", molde, e.get("id"))


def expandir_playlist(url: str, selecao: str, limite: int | None, a, pasta: str = "") -> list[Item]:
    """Lista a playlist e transforma-a em itens individuais (permite descarregar em paralelo)."""
    print("A ler a playlist…")
    info, entradas = listar(url, limite, a)
    titulo = seguro(info.get("title") or "Playlist")
    print(f"  «{info.get('title')}»: {len(entradas)} faixas")
    idx = parse_selecao(selecao, len(entradas)) if selecao else range(len(entradas))
    return [de_entrada(entradas[i], f"{pasta}{titulo}/{i + 1:03d} - {NOME}") for i in idx]


def modo_musica(consulta: str, a) -> list[Item]:
    if e_url(consulta):
        if not e_youtube(consulta):
            return modo_url([consulta], a)
        q = parse_qs(urlparse(consulta if "://" in consulta else "https://" + consulta).query)
        if "list" in q and "v" in q and sim_nao("O link tem uma playlist. Descarregar a playlist inteira?"):
            return modo_playlist(consulta, a)
        return [Item(consulta, consulta, f"Singles/{NOME}")]

    print(f"\nA pesquisar «{consulta}»…")
    res = pesquisar_musicas(consulta, a.resultados, a)
    if not res:
        sys.exit("Sem resultados.")
    mostrar(res)
    sel = parse_selecao(perguntar("Quais descarregar? (ex: 1  ou  1,3  ou  2-4  ou  t=todos)", "1"), len(res))
    return [de_entrada(res[i], f"Singles/{NOME}") for i in sel]


def modo_genero(genero: str, a) -> list[Item]:
    pasta_g = seguro(genero.title())
    tipo = menu(f"Género «{genero}» — o que queres?", [
        ("playlist", "Escolher uma playlist desse género (curada por alguém)"),
        ("soltas", "As músicas mais relevantes desse género (faixas soltas)"),
    ])

    if tipo == "playlist":
        print(f"\nA procurar playlists de «{genero}»…")
        _, res = listar(YT_PLAYLISTS.format(q=quote_plus(genero + " music")), 15, a)
        if not res:
            sys.exit("Sem playlists encontradas.")
        mostrar(res, playlists=True)
        sel = parse_selecao(perguntar("Qual playlist? (ex: 1  ou  1,4)", "1"), len(res))
        maximo = perguntar("Máximo de músicas por playlist (vazio = todas)", "30")
        itens: list[Item] = []
        for i in sel:
            itens += expandir_playlist(res[i]["url"], "", int(maximo) if maximo.isdigit() else None,
                                       a, f"{pasta_g}/")
        return itens

    n = perguntar("Quantas músicas?", "20")
    n = int(n) if n.isdigit() and int(n) > 0 else 20
    print(f"\nA pesquisar músicas de «{genero}»…")
    res = pesquisar_musicas(genero, n * 2, a)
    # descarta compilações/"mixes" de 1 hora e coisas muito curtas
    res = [e for e in res if not e.get("duration") or 90 <= e["duration"] <= 600][:n]
    if not res:
        sys.exit("Sem resultados.")
    mostrar(res)
    sel = parse_selecao(perguntar("Quais descarregar?", "t"), len(res))
    return [de_entrada(res[i], f"{pasta_g}/{NOME}") for i in sel]


def modo_playlist(url: str, a) -> list[Item]:
    itens = perguntar("Que músicas da playlist? (ex: 1-20, 1,5,9 — vazio = todas)", "")
    limite = None
    if not itens and "list=RD" in url:  # "Mix" do YouTube: é praticamente infinito
        limite = 50
        print("  (Mix automático do YouTube: limitado às primeiras 50)")
    return expandir_playlist(url, itens, limite, a)


def url_canal(v: str) -> str:
    v = v.strip()
    if v.startswith("@"):
        base = f"https://www.youtube.com/{v}"
    elif not e_url(v):
        base = f"https://www.youtube.com/@{v}"
    else:
        base = v if "://" in v else "https://" + v
    base = base.split("?")[0].rstrip("/")
    return re.sub(r"/(videos|shorts|streams|featured|playlists|about|community|podcasts|releases)$", "", base)


def modo_canal(valor: str, a) -> list[Item]:
    """Todos os vídeos de um canal (aba Vídeos; --abas para incluir shorts/diretos)."""
    base = url_canal(valor)
    abas = [x.strip() for x in a.abas.split(",") if x.strip()]
    entradas, vistos, nome = [], set(), None
    for aba in abas:
        print(f"A ler {base}/{aba} …")
        info, lista = listar(f"{base}/{aba}", a.limite, a)
        nome = nome or info.get("channel") or info.get("uploader") or re.sub(r" - \w+$", "", info.get("title") or "")
        for e in lista:
            if e.get("id") and e["id"] not in vistos:
                vistos.add(e["id"])
                entradas.append(e)
    if not entradas:
        sys.exit("O canal não tem vídeos nessas abas (ou o link está errado).")
    nome = nome or base.rsplit("/", 1)[-1]
    total = sum(e.get("duration") or 0 for e in entradas)
    print(f"\n  Canal «{nome}»: {len(entradas)} vídeos"
          + (f", ~{total / 3600:.1f} h no total" if total else "") + " (do mais recente para o mais antigo)")
    mostrar(entradas[:10])
    if len(entradas) > 10:
        print(f"  … e mais {len(entradas) - 10}")
    sel = parse_selecao(a.selecao or perguntar("Que vídeos? (ex: 1-50, 1,5,9 — t = todos)", "t"), len(entradas))
    pasta = seguro(nome)
    return [de_entrada(entradas[i], f"{pasta}/{NOME_VIDEO}") for i in sel]


def modo_url(links: list[str], a) -> list[Item]:
    """Links de qualquer site suportado pelo yt-dlp (Facebook, Instagram, Vimeo, TikTok, X…)
    e também ficheiros ou pastas do computador (as pastas incluem as subpastas)."""
    itens = []
    for link in links:
        if local := caminho_local(link):
            if local.is_dir():
                itens += itens_pasta(local)
            elif local.suffix.lower() in EXT_MEDIA:
                local = Path(os.path.abspath(local))
                itens.append(Item(str(local), local.name, "", local=True, raiz=local.parent))
            else:
                print(f"  ⚠ Não é um ficheiro de áudio/vídeo, ignorado: {local}")
            continue
        if re.match(r'^([a-zA-Z]:[\\/]|\\\\|/|~[\\/])', link):
            print(f"  ⚠ Não encontro esse ficheiro/pasta no computador: {link}")
            continue
        if link.startswith("@") or re.fullmatch(r"(www\.)?youtube\.com/@\S+", link):
            itens += modo_canal(link, a)          # @nome de um canal do YouTube (sem link completo)
            continue
        link = link if "://" in link else "https://" + link
        if e_youtube(link) and re.search(r"/(@|channel/|c/|user/)", link) and "watch" not in link:
            itens += modo_canal(link, a)
            continue
        if e_youtube(link) and "list=" in link and "v=" not in link:
            itens += expandir_playlist(link, "", None, a)
            continue
        itens.append(Item(link, link, f"%(extractor_key)s/{NOME_VIDEO}"))
    return itens


def musicas_radio(url: str = RADIO_URL) -> list[dict]:
    """Scrape do site: o Inertia.js embute os dados da página em <div data-page="{json}">.
    Percorre o JSON à procura de qualquer objeto com 'youtubeId' (o 'top da semana')."""
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urlopen(req, timeout=20) as r:
            pagina = r.read().decode("utf-8", "replace")
    except (URLError, TimeoutError, OSError) as ex:
        sys.exit(f"Não consegui abrir {url}: {ex}")

    encontradas: list[dict] = []
    vistos: set[str] = set()

    def juntar(yid: str, artista: str = "", musica: str = "") -> None:
        if re.fullmatch(r"[\w-]{11}", yid or "") and yid not in vistos:
            vistos.add(yid)
            encontradas.append({"id": yid, "artist": artista.strip(), "music": musica.strip()})

    def percorrer(o) -> None:
        if isinstance(o, dict):
            if o.get("youtubeId"):
                juntar(o["youtubeId"], o.get("artist") or "", o.get("music") or o.get("title") or "")
            for v in o.values():
                percorrer(v)
        elif isinstance(o, list):
            for v in o:
                percorrer(v)

    if m := re.search(r'data-page="([^"]*)"', pagina):
        try:
            percorrer(json.loads(html.unescape(m.group(1))))
        except ValueError:
            pass
    # plano B: iframes/links do YouTube no HTML (sem artista/título)
    for yid in re.findall(r"(?:youtube(?:-nocookie)?\.com/embed/|youtu\.be/)([\w-]{11})", pagina):
        juntar(yid)
    return encontradas


def modo_radio(a) -> list[Item]:
    print(f"\nA ler {RADIO_URL} …")
    faixas = musicas_radio()
    if not faixas:
        sys.exit("Não encontrei vídeos do YouTube na página (o site pode ter mudado).")
    print(f"  {len(faixas)} vídeos embutidos:\n")
    for i, f in enumerate(faixas, 1):
        print(f"  {i:2d}) {(f['artist'] or '?')[:40]:<40}  {f['music'] or f['id']}")
    sel = parse_selecao(perguntar("Quais descarregar? (ex: 1,3  ou  2-4  ou  t=todos)", "t"), len(faixas))
    itens = []
    for i in sel:
        f = faixas[i]
        if f["artist"] and f["music"]:
            nome = seguro(f"{f['artist'].title().replace('/', ', ')} - {f['music'].title()}")
            molde = f"Radio Nova Era/{nome}.%(ext)s"
            titulo = f"{f['artist']} - {f['music']}"
        else:
            molde, titulo = f"Radio Nova Era/{NOME}", f["id"]
        itens.append(Item(f"https://www.youtube.com/watch?v={f['id']}", titulo, molde, f["id"]))
    return itens


def modo_ficheiro(caminho: Path) -> list[Item]:
    """Um link (ou caminho de um ficheiro do computador) por linha. Serve para o relatório de erros:
    só contam as linhas que são só um link/caminho; «Origem: pasta» mantém as subpastas no destino."""
    vistos, itens = set(), []
    linhas = caminho.read_text(encoding="utf-8-sig").splitlines()
    origens = [Path(l.split(":", 1)[1].strip()) for l in linhas if l.startswith("Origem:")]
    for linha in linhas:
        linha = linha.strip()
        if linha in vistos:
            continue
        local = caminho_local(linha) if not linha.startswith(("http://", "https://")) else None
        if local and local.is_file() and local.suffix.lower() in EXT_MEDIA:
            vistos.add(linha)
            local = Path(os.path.abspath(local))
            raiz = max((o for o in origens if o in local.parents), key=lambda o: len(str(o)), default=local.parent)
            itens.append(Item(str(local), str(local.relative_to(raiz)), "", local=True, raiz=raiz))
            continue
        if linha.startswith(("http://", "https://")) and " " not in linha:
            vistos.add(linha)
            molde = f"Singles/{NOME}" if e_youtube(linha) else f"%(extractor_key)s/{NOME_VIDEO}"
            itens.append(Item(linha, linha, molde))
    if not itens:
        sys.exit(f"Nenhum link encontrado em {caminho}")
    return itens


# ───────────────────────────── execução (paralelo + vias) ─────────────────────────────

class YDL(YoutubeDL):
    """YoutubeDL que guarda as mensagens de erro para o relatório final."""

    def __init__(self, params, silenciar: bool):
        super().__init__(params)
        self.erros: list[str] = []
        self.silenciar = silenciar

    def report_error(self, message, *args, **kwargs):
        self.erros.append(re.sub(r"\x1b\[[0-9;]*m", "", str(message)))
        if self.silenciar:          # em paralelo: só a linha-resumo do ytaudio, sem duplicar
            self._download_retcode = 1
            return
        super().report_error(message, *args, **kwargs)


def diagnostico(msg: str) -> str:
    for padrao, texto in DIAGNOSTICOS:
        if re.search(padrao, msg, re.I):
            return texto
    return "Erro não classificado (ver mensagem)."


def ler_historico(saida: Path) -> set[str]:
    try:
        return set((saida / HISTORICO).read_text(encoding="utf-8").split("\n"))
    except FileNotFoundError:
        return set()


SAIDA_LOCK = threading.Lock()


# ───────────────────────────── vias: os IPs por onde saem os pedidos ─────────────────────────────
# O YouTube conta os pedidos por IP/sessão (o yt-dlp indica ~300 vídeos/hora sem conta). Mais itens em
# simultâneo pelo mesmo IP só aproximam o bloqueio; o que acelera é repartir por vários IPs ("vias"),
# cada um ao seu ritmo: a ligação direta, o ProtonVPN (pela ponte, no Windows) e os --proxy indicados.

PONTE = Path(__file__).resolve().parent / "ytaudio_ponte.py"
_ponte: subprocess.Popen | None = None


@dataclass
class Via:
    nome: str
    proxy: str | None = None          # None = ligação direta
    ip: str = ""
    rede: str = ""
    sitio: str = ""
    youtube: str = ""                 # resultado do teste ao YouTube
    ativa: bool = True
    motivo: str = ""                  # porque não é usada
    fichas: float = float(VIA_RAJADA)
    ultima: float = field(default_factory=time.monotonic)
    intervalo: float = VIA_INTERVALO
    pausa_ate: float = 0.0
    ocupada: int = 0
    feitos: int = 0
    falhas_ligacao: int = 0
    bots: int = 0


class TrocarVia(Exception):
    """O problema é do IP (bloqueio, limite), não do vídeo: o item volta à fila e segue por outra via."""

    def __init__(self, problema: str, detalhe: str = ""):
        super().__init__(detalhe or problema)
        self.problema = problema


def problema_de_via(erros: list[str]) -> str | None:
    """'bot', 'limite' ou 'ligacao' quando a falha vem da via; None quando vem do vídeo (ou do Groq)."""
    t = " ".join(e for e in erros if "GROQ_" not in e)
    if re.search(r"confirm you.?re not a bot", t, re.I):
        return "bot"
    if re.search(r"HTTP Error 429|Too Many Requests|content isn.t available, try again later", t, re.I):
        return "limite"
    if re.search(r"Unable to connect to proxy|ProxyError|Tunnel connection failed|SOCKS", t, re.I):
        return "ligacao"
    return None


class GestorVias:
    """Dá a cada item uma via com lugar (POR_VIA por IP) e com ritmo disponível: fichas que se repõem a uma
    por VIA_INTERVALO segundos, até VIA_RAJADA. Pausa as vias que batem no limite e larga as bloqueadas."""

    def __init__(self, vias: list[Via], por_via: int = POR_VIA):
        self.vias = vias
        self.por_via = por_via
        self.cond = threading.Condition()
        self.cancelado = False
        self._avisou = 0.0

    def ativas(self) -> list[Via]:
        return [v for v in self.vias if v.ativa]

    def ha_outra(self, nome: str | None) -> bool:
        return any(v.ativa and v.nome != nome for v in self.vias)

    def cancelar(self) -> None:
        with self.cond:
            self.cancelado = True
            self.cond.notify_all()

    def obter(self, evitar: set[str] | None = None) -> Via | None:
        """Espera por uma via livre. None = já não há vias (todas bloqueadas) ou o trabalho foi cancelado."""
        with self.cond:
            while not self.cancelado:
                agora = time.monotonic()
                ativas = self.ativas()
                if not ativas:
                    return None
                cands = [v for v in ativas if v.nome not in (evitar or set())] or ativas
                melhor, espera = None, 5.0
                for v in cands:
                    v.fichas = min(float(VIA_RAJADA), v.fichas + (agora - v.ultima) / v.intervalo)
                    v.ultima = agora
                    if v.pausa_ate > agora:
                        espera = min(espera, v.pausa_ate - agora)
                    elif v.ocupada < self.por_via:
                        if v.fichas >= 1:
                            if melhor is None or (v.ocupada, -v.fichas) < (melhor.ocupada, -melhor.fichas):
                                melhor = v
                        else:
                            espera = min(espera, (1 - v.fichas) * v.intervalo)
                if melhor:
                    melhor.fichas -= 1
                    melhor.ocupada += 1
                    return melhor
                if all(v.pausa_ate > agora for v in cands) and agora - self._avisou > 60:
                    self._avisou = agora
                    volta = time.localtime(time.time() + min(v.pausa_ate for v in cands) - agora)
                    passo(f"todas as vias em pausa pelo limite do YouTube; retomo às {time.strftime('%H:%M', volta)}")
                self.cond.wait(timeout=max(0.2, espera))
            return None

    def devolver(self, v: Via, problema: str | None) -> str | None:
        """Liberta a via. Devolve uma frase para o registo quando a via muda de estado."""
        with self.cond:
            v.ocupada -= 1
            msg = None
            agora = time.monotonic()
            if problema is None:
                v.feitos += 1
                v.falhas_ligacao = v.bots = 0
            elif problema == "bot" and v.ativa:
                v.bots += 1
                if v.proxy or v.bots >= 2:      # a direta só sai de uso à segunda vez seguida
                    v.ativa, v.motivo = False, "o YouTube pediu verificação anti-bot a este IP"
                    msg = f"via {v.nome}: {v.motivo}; deixa de ser usada neste trabalho"
            elif problema == "limite" and v.pausa_ate <= agora:
                v.pausa_ate = agora + VIA_PAUSA
                v.intervalo = min(v.intervalo * 1.5, 60.0)
                v.fichas = 0.0
                msg = (f"via {v.nome}: limite de pedidos do YouTube; pausa de {VIA_PAUSA // 60} min "
                       f"e depois 1 item a cada {v.intervalo:.0f} s")
            elif problema == "ligacao":
                v.falhas_ligacao += 1
                if v.falhas_ligacao >= 2 and v.ativa:
                    v.ativa, v.motivo = False, "a ligação por esta via falhou duas vezes seguidas"
                    msg = f"via {v.nome}: {v.motivo}; deixa de ser usada"
            self.cond.notify_all()
            return msg


def iniciar_ponte() -> str | None:
    """Windows: arranca a ponte (ytaudio_ponte.py) no pythonw.exe e devolve o URL do proxy local.
    No ProtonVPN o python.exe está excluído do túnel (o Groq recusa a VPN) e o pythonw.exe não:
    o que passa pela ponte sai pelo ProtonVPN, com outro IP."""
    global _ponte
    if not WINDOWS or not PONTE.exists():
        return None
    base = Path(getattr(sys, "_base_executable", "") or sys.executable)
    pyw = next((p for p in (base.with_name("pythonw.exe"), Path(sys.executable).with_name("pythonw.exe"))
                if p.exists()), None)
    if not pyw:
        return None
    for _ in range(2):              # a porta livre pode ser apanhada por outro programa entretanto
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            porta = s.getsockname()[1]
        try:
            _ponte = subprocess.Popen([str(pyw), str(PONTE), str(porta), str(os.getpid())],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, creationflags=0x08000000)
        except OSError:
            return None
        atexit.register(parar_ponte)
        for _ in range(60):
            if _ponte.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", porta), timeout=0.3).close()
                return f"http://127.0.0.1:{porta}"
            except OSError:
                time.sleep(0.1)
        parar_ponte()
    return None


def parar_ponte() -> None:
    global _ponte
    if _ponte and _ponte.poll() is None:
        _ponte.terminate()
    _ponte = None


def testar_vias(vias: list[Via], youtube: bool = True) -> None:
    """Primeiro o IP de saída de cada via (ipinfo.io); depois, só nas vias com IP diferente, se o YouTube aceita
    um pedido por ela. Cada fase corre em paralelo."""
    def ip(v: Via) -> None:
        for url in ("https://ipinfo.io/json", "https://api.ipify.org?format=json"):
            try:
                with YoutubeDL({"quiet": True, "no_warnings": True, "proxy": v.proxy or "",
                                "socket_timeout": 15}) as y:
                    d = json.loads(y.urlopen(url).read().decode("utf-8", "replace"))
                v.ip = d.get("ip", "")
                v.rede = re.sub(r"^AS\d+\s+", "", d.get("org") or "")
                v.sitio = ", ".join(x for x in (d.get("city"), d.get("country")) if x)
                return
            except Exception as ex:  # noqa: BLE001
                curto = " ".join(str(ex).split())[:90]
                v.motivo = f"sem ligação à internet por esta via ({curto})"
        v.ativa = False

    def yt(v: Via) -> None:
        t0 = time.time()
        try:
            with YDL(opcoes_base(["--skip-download", "--quiet", "--no-warnings", "--no-playlist",
                                   "--socket-timeout", "20"], None, v.proxy), True) as ydl:
                info = ydl.extract_info(VIA_TESTE, download=False)
                erros = list(ydl.erros)
        except Exception as ex:  # noqa: BLE001
            info, erros = None, [str(ex)]
        p = problema_de_via(erros)
        if info and not erros:
            v.youtube = f"aceita ({time.time() - t0:.1f} s)"
        elif p == "bot":
            v.youtube = "pede verificação anti-bot"
            v.ativa, v.motivo = False, "o YouTube pede verificação anti-bot a este IP"
        elif p == "limite":
            v.youtube = "limite de pedidos atingido (em pausa)"
            v.pausa_ate = time.monotonic() + VIA_PAUSA
        else:
            v.youtube = "erro: " + " ".join((erros or ["?"])[0].replace("ERROR: ", "").split())[:90]

    def em_paralelo(funcao, lista: list[Via]) -> None:
        fios = [threading.Thread(target=funcao, args=(v,), daemon=True) for v in lista]
        for f in fios:
            f.start()
        for f in fios:
            f.join(120)

    em_paralelo(ip, vias)
    vistos: dict[str, str] = {}
    for v in vias:
        if v.ativa and v.ip in vistos:
            v.ativa = False
            v.motivo = f"sai pelo mesmo IP da via {vistos[v.ip]}" + (
                " (o ProtonVPN está desligado, ou o pythonw.exe também está excluído no split tunneling)"
                if v.nome == "ProtonVPN" else "")
        elif v.ativa and v.ip:
            vistos[v.ip] = v.nome
    if youtube:
        em_paralelo(yt, [v for v in vias if v.ativa])
    if not any(v.ativa for v in vias):
        vias[0].ativa = True        # fica a ligação direta; o relatório explica o que falhar


def imprimir_vias(vias: list[Via]) -> None:
    for v in vias:
        onde = " · ".join(x for x in (v.ip, v.rede, v.sitio) if x) or "IP desconhecido"
        yt = f" · YouTube: {v.youtube}" if v.youtube else ""
        fora = f"\n      não usada: {v.motivo}" if not v.ativa else (f"\n      aviso: {v.motivo}" if not v.ip and v.motivo else "")
        print(f"  {'✓' if v.ativa else '✗'} {v.nome:<10} {onde}{yt}{fora}", flush=True)
    ativas = [v.nome for v in vias if v.ativa]
    print(f"VIAS: {len(ativas)} em uso: {', '.join(ativas)}", flush=True)


def lista_vias(a, com_ponte: bool) -> list[Via]:
    vias = [Via("direta")] + [Via(f"proxy {k}", p) for k, p in enumerate(a.proxy or [], 1)]
    if com_ponte and (p := iniciar_ponte()):
        vias.append(Via("ProtonVPN", p))
    return vias


def preparar_vias(a, itens: list[Item]) -> GestorVias:
    """Escolhe as vias deste trabalho e, se -j não foi indicado, quantos itens em simultâneo."""
    rede = [it for it in itens if not it.local]
    vias = lista_vias(a, com_ponte=WINDOWS and a.vias == "auto" and len(rede) >= VIA_MINIMO)
    if len(vias) > 1:
        print("A testar as vias (cada via sai por um IP; o YouTube limita os pedidos por IP)…", flush=True)
        testar_vias(vias, youtube=any(e_youtube(it.url) for it in rede))
        imprimir_vias(vias)
    if not a.paralelo:
        a.paralelo = POR_VIA * len([v for v in vias if v.ativa]) if (a.vias == "auto" and rede) else 1
    return GestorVias(vias)


def mostrar_vias(a) -> int:
    """--testar-vias: que IPs há, e se o YouTube os aceita."""
    vias = lista_vias(a, com_ponte=WINDOWS)
    if WINDOWS and not any(v.nome == "ProtonVPN" for v in vias):
        print("  (não consegui arrancar a ponte para o ProtonVPN: falta o pythonw.exe ou o ytaudio_ponte.py)")
    print("A testar as vias: o IP de saída de cada uma e se o YouTube a aceita…\n", flush=True)
    testar_vias(vias)
    imprimir_vias(vias)
    n = len([v for v in vias if v.ativa])
    por_hora = int(3600 / VIA_INTERVALO)
    print(f"\nEm «Velocidade: Automático»: até {POR_VIA * n} itens em simultâneo e, em listas grandes, "
          f"até ~{n * por_hora} vídeos por hora ({por_hora} por via).")
    proton = next((v for v in vias if v.nome == "ProtonVPN"), None)
    if proton and not proton.ativa:
        if "mesmo IP" in proton.motivo:
            print("Para teres a via ProtonVPN: liga o ProtonVPN e, no Split tunneling, deixa excluídos só os "
                  "python.exe do ytaudio (o pythonw.exe fica dentro da VPN).")
        elif "anti-bot" in proton.motivo:
            print("O YouTube recusa o IP deste servidor do ProtonVPN: liga-te a outro servidor (outra cidade ou "
                  "país) e carrega outra vez em «Testar vias».")
    return 0


def executar(itens: list[Item], a, trabalho) -> None:
    """Corre trabalho(item, silenciar) para cada item, em paralelo e repartido pelas vias (IPs), e imprime uma
    linha por item. Um item que falhe por causa da via (bloqueio, limite) volta à fila e segue por outra."""
    n = len(itens)
    gestor: GestorVias = getattr(a, "gestor", None) or GestorVias([Via("direta")])
    paralelo = max(1, min(a.paralelo or 1, MAX_PARALELO, n))
    silenciar = paralelo > 1
    varias = len(gestor.vias) > 1
    ja_feito = getattr(trabalho, "ja_feito", None) or (lambda it: False)
    fila = deque(itens)
    cond = threading.Condition()
    parar = threading.Event()
    contador = iter(range(1, n + 1))
    tentadas: dict[int, list[str]] = {}
    em_curso = 0

    def linha(it: Item) -> None:
        with SAIDA_LOCK:
            i = next(contador)
            simbolo = {"ok": "✓", "existia": "↷", "ignorado": "·", "erro": "✗"}[it.estado]
            nota = {"existia": "  (já feito antes)", "ignorado": "  (fora do intervalo de datas)",
                    "erro": f"  → {diagnostico(' '.join(it.erros))}",
                    "ok": f"  [{it.fonte}]" if it.fonte else ""}
            if it.nota and it.estado in ("existia", "ignorado", "ok"):
                nota[it.estado] = f"  ({it.nota})"
            via = f"  [via {it.via_nome}]" if varias and it.via_nome else ""
            print(f"[{i}/{n}] {simbolo} {it.titulo[:70]}{nota.get(it.estado, '')}{via}", flush=True)

    def um(it: Item) -> None:
        via = None
        if not it.local and not ja_feito(it):
            via = gestor.obter(set(tentadas.get(id(it), [])))
            if via is None:
                if not gestor.cancelado:        # já não há vias: fica no relatório para repetir mais tarde
                    it.erros.append("SEM_VIAS")
                    it.estado = "erro"
                    linha(it)
                return
            it.via, it.via_nome = via.proxy, via.nome
        problema = None
        try:
            trabalho(it, silenciar)
        except TrocarVia as tv:
            problema = tv.problema
            it.erros.append(str(tv))
        except Exception as ex:  # noqa: BLE001 — qualquer falha vai para o relatório
            it.erros.append(f"{type(ex).__name__}: {ex}")
            it.estado = "erro"
        if via:
            if problema is None and it.estado not in ("ok", "existia", "ignorado") and it.erros:
                problema = problema_de_via(it.erros)
                if problema == "ligacao" and via.proxy is None:
                    problema = None
            if msg := gestor.devolver(via, problema):
                passo(f"⚠ {msg}")
            feitas = tentadas.setdefault(id(it), [])
            feitas.append(via.nome)
            if problema and len(feitas) < 3 and not parar.is_set() and gestor.ativas():
                causa = {"bot": "verificação anti-bot", "limite": "limite do YouTube",
                         "ligacao": "falha de ligação"}[problema]
                if "legendas" in " ".join(it.erros):
                    causa += " nas legendas"
                with SAIDA_LOCK:
                    por = "outra via" if gestor.ha_outra(via.nome) else f"{via.nome}, depois da pausa"
                    print(f"    ↻ «{it.titulo[:55]}»: {causa} na via {via.nome}; segue por {por}", flush=True)
                it.erros, it.estado, it.via, it.via_nome = [], "pendente", None, None
                it.trocas += 1
                with cond:
                    fila.appendleft(it)
                    cond.notify_all()
                return
        if it.estado == "pendente":
            it.estado = "erro" if it.erros else "existia"
        linha(it)

    def trabalhador() -> None:
        nonlocal em_curso
        while True:
            with cond:
                while not fila and em_curso and not parar.is_set():
                    cond.wait(0.5)
                if parar.is_set() or not fila:
                    return
                it = fila.popleft()
                em_curso += 1
            try:
                um(it)
            finally:
                with cond:
                    em_curso -= 1
                    cond.notify_all()

    fios = [threading.Thread(target=trabalhador, daemon=True) for _ in range(paralelo)]
    for f in fios:
        f.start()
    try:
        for f in fios:
            while f.is_alive():
                f.join(0.2)
    except KeyboardInterrupt:
        parar.set()
        gestor.cancelar()
        print("\nA cancelar… (a terminar os itens em curso)")
        for f in fios:
            f.join()


def trabalho_ficheiro(argv: list[str], a):
    """Descarregar áudio ou vídeo (o comportamento original do ytaudio)."""
    historico = set() if a.repetir else ler_historico(a.saida)

    def trabalho(it: Item, silenciar: bool) -> None:
        if it.id and f"youtube {it.id}" in historico:
            it.estado = "existia"
            return
        extra = ["-o", it.molde] + (["--verbose"] if a.debug else
                                    ["--quiet", "--no-progress", "--no-warnings"] if silenciar else [])
        ficheiros: list[str] = []
        with YDL(opcoes_base(argv + extra, a.cookies, it.via), silenciar) as ydl:
            ydl.add_post_hook(ficheiros.append)
            if it.titulo == it.url:   # veio de um link solto: aproveita o título real
                ydl.add_progress_hook(
                    lambda d: setattr(it, "titulo", d.get("info_dict", {}).get("title") or it.titulo))
            ydl.download([it.url])
            it.erros = ydl.erros
        if it.erros:
            it.estado = "erro"
        elif ficheiros:
            it.estado, it.ficheiro = "ok", ficheiros[-1]
        else:
            it.estado = "existia"   # o yt-dlp saltou-o (já no histórico de outro terminal)

    trabalho.ja_feito = lambda it: bool(it.id) and f"youtube {it.id}" in historico
    return trabalho


# ───────────────────────────── texto: legendas ─────────────────────────────

_TEMPO = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")


def _seg(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def ler_legendas(caminho: Path, automaticas: bool = False) -> list[tuple[float, float, str]]:
    """VTT/SRT → [(início, fim, texto)]. Remove etiquetas e as linhas repetidas das legendas
    automáticas do YouTube (que 'rolam': cada bloco repete a linha anterior)."""
    bruto = caminho.read_text(encoding="utf-8-sig", errors="replace").replace("\r", "")
    blocos = []
    for bloco in re.split(r"\n\s*\n", bruto):
        linhas = bloco.split("\n")
        for k, linha in enumerate(linhas):
            if m := _TEMPO.search(linha):
                g = m.groups()
                texto = [html.unescape(re.sub(r"<[^>]+>", "", t)).strip() for t in linhas[k + 1:]]
                blocos.append((_seg(*g[:4]), _seg(*g[4:]), [t for t in texto if t]))
                break
    segs, recentes = [], []
    for ini, fim, linhas in blocos:
        for t in linhas:
            if automaticas:
                t = re.sub(r"\[[^\]]{1,30}\]", "", t).strip()   # [Música], [Aplausos]…
            if not t or t in recentes:
                continue
            recentes = (recentes + [t])[-3:]
            segs.append((ini, fim, t))
    return segs


def escolher_legenda(info: dict, lingua: str, aceitar_auto: bool) -> tuple[str, bool] | None:
    """Escolhe a melhor faixa de legendas: primeiro as do autor, depois (se permitido) as automáticas
    na língua ORIGINAL do vídeo (as que o YouTube marca com '-orig'; as outras são traduções)."""
    lingua = (lingua or "").lower()
    if lingua in ("", "auto"):
        lingua = (info.get("language") or "").split("-")[0].lower()
    manuais = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    pref = ["pt-pt", "pt", "pt-br"] if lingua == "pt" else [lingua]
    for p in pref:
        for k in manuais:
            if k.lower() == p:
                return k, False
    for k in manuais:
        if lingua and k.lower().split("-")[0] == lingua:
            return k, False
    if aceitar_auto:
        auto = info.get("automatic_captions") or {}
        for k in auto:
            if k.lower().endswith("-orig") and k.lower().split("-")[0] == lingua:
                return k, True
        if (info.get("language") or "").lower().split("-")[0] == lingua:
            for k in auto:
                if k.lower() in (lingua, f"{lingua}-pt"):
                    return k, True
    return None


# ───────────────────────────── texto: transcrição ─────────────────────────────

def chave_groq() -> str:
    """GROQ_API_KEY do ambiente; no Windows, se faltar (processo aberto antes de a chave existir),
    lê-a diretamente das variáveis do utilizador no registo (HKCU\\Environment), onde o instalador a guarda."""
    k = os.environ.get("GROQ_API_KEY", "").strip()
    if not k and WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as chave:
                k = str(winreg.QueryValueEx(chave, "GROQ_API_KEY")[0]).strip()
        except OSError:
            k = ""
        if k:
            os.environ["GROQ_API_KEY"] = k   # passa também para os processos filhos
    return k


def mascarar(k: str) -> str:
    return f"{k[:4]}…{k[-4:]}" if len(k) > 12 else "definida"


class CotaEsgotada(Exception):
    def __init__(self, espera: float, detalhe: str = ""):
        super().__init__(f"GROQ_QUOTA: espera {int(espera)} s. {detalhe}")
        self.espera = espera


_DLLS: list = []   # manter as referências vivas


def preparar_dlls_nvidia() -> None:
    """Windows: as bibliotecas CUDA instaladas por pip (nvidia-cublas-cu12, nvidia-cudnn-cu12)
    ficam em site-packages/nvidia/*/bin, que o Windows não procura sozinho."""
    if not WINDOWS:
        return
    base = Path(sysconfig.get_paths()["purelib"]) / "nvidia"
    for pasta in base.glob("*/bin"):
        try:
            _DLLS.append(os.add_dll_directory(str(pasta)))
        except (OSError, AttributeError):
            pass
        os.environ["PATH"] = str(pasta) + os.pathsep + os.environ.get("PATH", "")


def libs_cuda_presentes() -> bool:
    if not WINDOWS:
        return True
    pastas = os.environ.get("PATH", "").split(os.pathsep)
    pastas += [str(p) for p in (Path(sysconfig.get_paths()["purelib"]) / "nvidia").glob("*/bin")]
    tem = lambda padrao: any(list(Path(d).glob(padrao)) for d in pastas if d and Path(d).is_dir())  # noqa: E731
    return tem("cudnn_ops64_9.dll") and tem("cublas64_12.dll")


def ffmpeg_cmd() -> str:
    return shutil.which("ffmpeg") or "ffmpeg"


def duracao_ficheiro(caminho: Path) -> float | None:
    sonda = shutil.which("ffprobe")
    if not sonda:
        return None
    try:
        r = subprocess.run([sonda, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                            str(caminho)], capture_output=True, text=True, errors="replace", timeout=60)
        return float(r.stdout.strip())
    except (ValueError, subprocess.SubprocessError, OSError):
        return None


def audio_16k(caminho: Path):
    """Descodifica com o ffmpeg para PCM float32 mono 16 kHz (o que o Whisper usa).
    Evita o descodificador interno do faster-whisper, que depende da API do PyAV e partiu no PyAV 19
    (TypeError: open() got an unexpected keyword argument 'metadata_errors'). ~230 MB de RAM por hora de áudio."""
    import numpy as np
    r = subprocess.run([ffmpeg_cmd(), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(caminho),
                        "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("ffmpeg não conseguiu ler o áudio: " + r.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def multipart(campos: dict, caminho: Path) -> tuple[bytes, str]:
    fronteira = uuid.uuid4().hex
    partes = [f'--{fronteira}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
              for k, v in campos.items()]
    partes.append(f'--{fronteira}\r\nContent-Disposition: form-data; name="file"; filename="{caminho.name}"\r\n'
                  f"Content-Type: application/octet-stream\r\n\r\n".encode() + caminho.read_bytes() + b"\r\n")
    partes.append(f"--{fronteira}--\r\n".encode())
    return b"".join(partes), f"multipart/form-data; boundary={fronteira}"


class Transcritor:
    """Motor 'local' (faster-whisper, offline) e/ou 'groq' (API gratuita com quota diária).
    Em 'auto' usa o Groq se houver chave e passa ao local quando a quota acaba."""

    def __init__(self, a):
        self.a = a
        self.chave = chave_groq()
        self.lock_local = threading.Lock()
        self.lock_groq = threading.Lock()
        self.modelo = None
        self.lote = None
        self.desc_local = "local"
        self.groq_pausa_ate = 0.0

    @staticmethod
    def local_instalado() -> bool:
        return importlib.util.find_spec("faster_whisper") is not None

    def problema(self) -> str | None:
        m = self.a.motor
        if m == "groq" and not self.chave:
            return "Chave Groq em falta: define a variável GROQ_API_KEY (ver README)."
        if m == "local" and not self.local_instalado():
            return "faster-whisper não instalado: corre o instalar.bat e escolhe a transcrição local."
        if m == "auto" and not self.chave and not self.local_instalado():
            return ("SEM_MOTOR: instala a transcrição local (instalar.bat) ou define GROQ_API_KEY "
                    "(chave gratuita em console.groq.com).")
        return None

    def resumo(self) -> str:
        m = self.a.motor
        groq = f"Groq {self.a.groq_modelo} (gratuito, ~8 h de áudio/dia)"
        local = f"faster-whisper local ({self.a.modelo or 'modelo automático'})"
        if m == "groq" or (m == "auto" and self.chave and not self.local_instalado()):
            return groq
        if m == "local" or not self.chave:
            return local
        return f"{groq}; quando a quota acabar, {local}"

    def transcrever(self, audio: Path, dur: float | None, titulo: str, silenciar: bool):
        m = self.a.motor
        if m in ("auto", "groq") and self.chave:
            if time.time() >= self.groq_pausa_ate:
                try:
                    return self._groq(audio, dur, titulo)
                except CotaEsgotada as ce:
                    self.groq_pausa_ate = time.time() + ce.espera
                    if m == "groq" or not self.local_instalado():
                        raise
                    with SAIDA_LOCK:
                        print("  ⚠ O Groq recusou a ligação (VPN/rede?). A usar o motor local." if "GROQ_REDE" in str(ce)
                              else f"  ⚠ Quota Groq esgotada (~{int(ce.espera // 60)} min). A usar o motor local.")
            elif m == "groq" or not self.local_instalado():
                raise CotaEsgotada(self.groq_pausa_ate - time.time(), "(em pausa)")
        return self._local(audio, dur, titulo, silenciar)

    # ── local: faster-whisper ──
    def _carregar(self) -> None:
        preparar_dlls_nvidia()
        import ctranslate2
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        a = self.a
        disp = a.dispositivo
        if disp == "auto":
            disp = "cpu"
            if ctranslate2.get_cuda_device_count() > 0:
                if libs_cuda_presentes():
                    disp = "cuda"
                else:
                    print("  ⚠ GPU NVIDIA detetada, mas faltam as bibliotecas cuBLAS/cuDNN 9 "
                          "(reinstala com a opção GPU). A usar o CPU.")
        modelo = a.modelo or ("large-v3" if disp == "cuda" else "large-v3-turbo")
        precisao = a.precisao or ("float16" if disp == "cuda" else "int8")
        print(f"  A carregar o modelo {modelo} ({disp}, {precisao}); na 1.ª vez descarrega 1,5-3 GB…",
              flush=True)
        try:
            m = WhisperModel(modelo, device=disp, compute_type=precisao,
                             cpu_threads=(os.cpu_count() or 4) if disp == "cpu" else 0)
        except Exception as ex:  # noqa: BLE001
            if disp != "cuda":
                raise
            print(f"  ⚠ A GPU falhou ({ex}). A usar o CPU.")
            disp, modelo, precisao = "cpu", a.modelo or "large-v3-turbo", "int8"
            m = WhisperModel(modelo, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
        self.modelo = m
        self.lote = BatchedInferencePipeline(m) if disp == "cuda" else None
        self.desc_local = f"faster-whisper {modelo} ({disp})"

    def _local(self, audio: Path, dur: float | None, titulo: str, silenciar: bool):
        if not self.local_instalado():
            raise RuntimeError("SEM_MOTOR: faster-whisper não está instalado.")
        with self.lock_local:   # um modelo, uma transcrição de cada vez (CPU/GPU são o gargalo)
            if self.modelo is None:
                self._carregar()
            a = self.a
            kw = {"language": None if a.lingua == "auto" else a.lingua, "initial_prompt": a.prompt or None,
                  "beam_size": 5}
            with SAIDA_LOCK:
                print(f"    ⋯ a transcrever «{titulo[:60]}» ({duracao(dur).strip()}) com {self.desc_local}",
                      flush=True)
            amostras = audio_16k(audio)
            dur = dur or len(amostras) / 16000
            if self.lote:
                segs, _ = self.lote.transcribe(amostras, batch_size=a.lote, **kw)
            else:
                segs, _ = self.modelo.transcribe(
                    amostras, vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
                    condition_on_previous_text=False, **kw)
            out, t0, aviso = [], time.time(), time.time()
            for s in segs:
                out.append((s.start, s.end, s.text.strip()))
                if dur and time.time() - aviso > 20:
                    aviso = time.time()
                    pct = min(99, int(s.end * 100 / dur))
                    vel = s.end / max(1, time.time() - t0)
                    with SAIDA_LOCK:
                        print(f"      {pct:3d}%  ({vel:.1f}x tempo real)", end="\n" if silenciar else "\r",
                              flush=True)
            return out, self.desc_local

    # ── Groq ──
    def _groq(self, audio: Path, dur: float | None, titulo: str):
        with self.lock_groq, tempfile.TemporaryDirectory(prefix="ytaudio-", ignore_cleanup_errors=True) as td:
            partes = self._partir(audio, Path(td), dur)
            with SAIDA_LOCK:
                print(f"    ⋯ a transcrever «{titulo[:60]}» ({duracao(dur).strip()}) no Groq"
                      + (f", {len(partes)} partes" if len(partes) > 1 else ""), flush=True)
            segs = []
            for caminho, inicio in partes:
                r = self._groq_pedido(caminho)
                lista = r.get("segments") or []
                for s in lista:
                    segs.append((s["start"] + inicio, s["end"] + inicio, (s.get("text") or "").strip()))
                if not lista and r.get("text"):
                    segs.append((inicio, inicio, r["text"].strip()))
            return segs, f"Groq {self.a.groq_modelo}"

    @staticmethod
    def _partir(audio: Path, td: Path, dur: float | None) -> list[tuple[Path, float]]:
        """Converte para Opus mono 16 kHz 32 kbps (~0,24 MB/min: ~100 min por pedido de 25 MB).
        Se ainda assim passar do limite, corta em partes iguais."""
        alvo = td / "audio.ogg"
        base = [ffmpeg_cmd(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio), "-vn", "-ac", "1",
                "-ar", "16000"]
        r = subprocess.run(base + ["-c:a", "libopus", "-b:a", "32k", "-application", "voip", str(alvo)],
                           capture_output=True, text=True, errors="replace")
        if r.returncode != 0:
            alvo = td / "audio.mp3"
            r = subprocess.run(base + ["-c:a", "libmp3lame", "-b:a", "48k", str(alvo)], capture_output=True, text=True, errors="replace")
            if r.returncode != 0:
                raise RuntimeError(f"ffmpeg: {r.stderr.strip()[-300:]}")
        tamanho = alvo.stat().st_size
        if tamanho <= GROQ_LIMITE:
            return [(alvo, 0.0)]
        dur = dur or duracao_ficheiro(alvo)
        if not dur:
            raise RuntimeError("Ficheiro grande demais para o Groq e sem duração conhecida.")
        n = math.ceil(tamanho / (GROQ_LIMITE * 0.9))
        passo = dur / n
        partes = []
        for i in range(n):
            p = td / f"parte{i:02d}{alvo.suffix}"
            subprocess.run([ffmpeg_cmd(), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{i * passo:.2f}",
                            "-t", f"{passo:.2f}", "-i", str(alvo), "-c", "copy", str(p)], check=True)
            partes.append((p, i * passo))
        return partes

    def _groq_pedido(self, caminho: Path) -> dict:
        a = self.a
        campos = {"model": a.groq_modelo, "response_format": "verbose_json", "temperature": "0"}
        if a.lingua != "auto":
            campos["language"] = a.lingua
        if a.prompt:
            campos["prompt"] = a.prompt
        corpo, tipo = multipart(campos, caminho)
        espera_max = 120 + len(corpo) // 40_000          # ~40 KB/s no pior caso + tempo de resposta
        tentativas = 4
        for tentativa in range(tentativas):
            if tentativa:
                with SAIDA_LOCK:
                    print(f"    ↻ Groq: nova tentativa {tentativa + 1}/{tentativas}", flush=True)
            req = Request(GROQ_URL, data=corpo, method="POST", headers={
                "Authorization": f"Bearer {self.chave}", "Content-Type": tipo, "User-Agent": "ytaudio/2"})
            try:
                t0 = time.time()
                with urlopen(req, timeout=espera_max) as r:
                    resposta = json.loads(r.read().decode("utf-8"))
                with SAIDA_LOCK:
                    print(f"      Groq respondeu em {time.time() - t0:.0f} s ({len(corpo) / 1e6:.1f} MB enviados)",
                          flush=True)
                return resposta
            except HTTPError as e:
                detalhe = e.read().decode("utf-8", "replace")[:300]
                if e.code == 429:
                    try:
                        espera = float(e.headers.get("retry-after") or 60)
                    except ValueError:
                        espera = 3600.0
                    if espera <= 90:
                        time.sleep(espera + 1)
                        continue
                    raise CotaEsgotada(espera, detalhe) from None
                if e.code == 403 and re.search(r"network|access denied", detalhe, re.I):
                    # bloqueio da ligação (VPN, proxy, país), não da chave: pausa o Groq e, em «auto», passa ao local
                    raise CotaEsgotada(3600, "GROQ_REDE " + detalhe) from None
                if e.code in (401, 403):
                    raise RuntimeError(f"Chave Groq recusada (HTTP {e.code}): {detalhe}") from None
                if e.code >= 500:
                    time.sleep(5 * (tentativa + 1))
                    continue
                raise RuntimeError(f"Groq HTTP {e.code}: {detalhe}") from None
            except (URLError, TimeoutError, OSError) as ex:
                with SAIDA_LOCK:
                    print(f"    ⚠ Groq sem resposta ({type(ex).__name__}: {str(ex)[:80]})", flush=True)
                time.sleep(5 * (tentativa + 1))
        raise RuntimeError("GROQ_SEM_RESPOSTA: o Groq não respondeu após várias tentativas.")


# ───────────────────────────── texto: escrita ─────────────────────────────

def limpar_segmentos(segs):
    return [(i, f, t) for i, f, t in segs if t and not ALUCINACOES.match(t)]


def paragrafos(segs) -> str:
    """Junta os segmentos em parágrafos: pausa > 2 s, ou texto longo a acabar numa frase."""
    saida, atual, tam, fim_ant = [], [], 0, None
    for ini, fim, t in segs:
        if atual and ((fim_ant is not None and ini - fim_ant > 2.0)
                      or (tam > 700 and atual[-1][-1:] in ".!?…") or tam > 1500):
            saida.append(" ".join(atual))
            atual, tam = [], 0
        atual.append(t)
        tam += len(t)
        fim_ant = fim
    if atual:
        saida.append(" ".join(atual))
    return "\n\n".join(saida)


def srt(segs) -> str:
    def ts(x: float) -> str:
        ms = int(round(x * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return "\n".join(f"{n}\n{ts(i)} --> {ts(max(f, i + 0.5))}\n{t}\n" for n, (i, f, t) in enumerate(segs, 1))


def ids_feitos(saida: Path) -> set[str]:
    if not saida.exists():
        return set()
    return {m.group(1) for p in saida.rglob("*].txt") if (m := re.search(r"\[([\w-]{5,})\]\.txt$", p.name))}


def baixar_audio_transcricao(info: dict, it: Item, a, td: Path, base_args: list[str]):
    """Descarrega o áudio para transcrever, com tentativas alternativas quando o YouTube recusa (403):
    1) reutiliza a informação já extraída; 2) extração nova; 3) cliente 'android', formato 18
    (mp4 360p com som AAC, chega para transcrever e costuma escapar às exigências de PO Token)."""
    url = info.get("webpage_url") or it.url
    tentativas = [("info", None, SELETOR_TRANSCRICAO), ("extração nova", None, SELETOR_TRANSCRICAO)]
    if e_youtube(url):
        tentativas.append(("cliente android (formato 18)", "youtube:player_client=android", "18/b"))
    erros: list[str] = []
    for nome, extractor_args, seletor in tentativas:
        for p in td.iterdir():          # restos de uma tentativa anterior (pasta temporária nossa)
            p.unlink(missing_ok=True)
        args = base_args + ["-f", seletor, "-o", "%(id)s.%(ext)s", "-P", str(td),
                            "--retries", "10", "--fragment-retries", "10"]
        if extractor_args:
            args += ["--extractor-args", extractor_args]
        ficheiros: list[str] = []
        try:
            with YDL(opcoes_base(args, a.cookies, it.via), True) as ydl:
                ydl.add_post_hook(ficheiros.append)
                if nome == "info":
                    ydl.process_ie_result(copy.deepcopy(info), download=True)
                else:
                    ydl.download([url])
                falhas = list(ydl.erros)
        except Exception as ex:  # noqa: BLE001
            falhas = [str(ex)]
        audio = Path(ficheiros[-1]) if ficheiros else next(
            (p for p in td.iterdir() if p.suffix not in (".part", ".ytdl", ".vtt", ".srt")), None)
        if not falhas and audio and audio.exists():
            return audio, erros, nome
        erros += [f"[{nome}] {m}" for m in falhas or ["sem ficheiro de áudio"]]
        if not re.search(r"403|Forbidden|Requested format|PO Token|not a bot|sem ficheiro", " ".join(falhas or ["sem ficheiro"]), re.I):
            break                       # erro que outra tentativa não resolve (privado, removido…)
    return None, erros, None


def passo(msg: str) -> None:
    """Uma linha de andamento no registo (para a janela nunca parecer parada sem razão)."""
    with SAIDA_LOCK:
        print(f"    ⋯ {msg}", flush=True)


def trabalho_texto(a, transcritor: Transcritor | None):
    """Para cada vídeo: legendas (se houver e for permitido) → senão áudio pequeno + transcrição."""
    feitos = set() if a.repetir else ids_feitos(a.saida)
    lock_indice = threading.Lock()
    pausas = ["--sleep-requests", "1", "--sleep-subtitles", "3"] if a.n_itens > 1 else []

    def trabalho(it: Item, silenciar: bool) -> None:
        if it.id and it.id in feitos:
            it.estado = "existia"
            return
        base_args = (["--verbose"] if a.debug else ["--quiet", "--no-warnings", "--no-progress"]) + [
            "--ignore-no-formats-error", "--no-playlist", *pausas]
        passo(f"a ler a informação de {it.titulo[:80]}")
        with YDL(opcoes_base(base_args + ["--skip-download"], a.cookies, it.via), True) as ydl:
            info = ydl.extract_info(it.url, download=False)
            if not info or ydl.erros:
                it.erros += ydl.erros or ["sem informação do vídeo"]
                return
        if info.get("_type") == "playlist":
            info = next((e for e in info.get("entries") or [] if e), None)
            if not info:
                it.erros.append("Link de lista sem vídeos.")
                return
        it.titulo = info.get("title") or it.titulo
        vid = info.get("id") or it.id or uuid.uuid4().hex[:8]
        if vid in feitos:
            it.estado = "existia"
            return
        data = info.get("upload_date") or ""
        if a.desde and data and data < a.desde:
            it.estado = "ignorado"
            return
        canal = info.get("channel") or info.get("uploader") or info.get("extractor_key") or "Outros"
        pasta = a.saida / seguro(canal, molde=False)
        data_txt = f"{data[:4]}-{data[4:6]}-{data[6:]}" if len(data) == 8 else "sem data"
        nome = f"{data_txt} - {seguro(it.titulo, molde=False)[:90]} [{vid}]"

        segs, fonte, notas = None, None, []
        with tempfile.TemporaryDirectory(prefix="ytaudio-", ignore_cleanup_errors=True) as td:
            td = Path(td)
            # 1) legendas
            if a.estrategia != "transcrever":
                esc = escolher_legenda(info, a.lingua, a.legendas_auto or a.estrategia == "legendas")
                if esc:
                    chave, auto = esc
                    args = base_args + ["--skip-download", "--write-auto-subs" if auto else "--write-subs",
                                        "--sub-langs", re.escape(chave), "--sub-format", "vtt/srt/best",
                                        "-o", "%(id)s.%(ext)s", "-P", str(td)]
                    erros_leg: list[str] = []
                    try:   # o YouTube limita muito os pedidos de legendas (HTTP 429): se falhar, transcreve
                        with YDL(opcoes_base(args, a.cookies, it.via), True) as ydl:
                            ydl.process_ie_result(copy.deepcopy(info), download=True)
                            erros_leg = ydl.erros
                        ficheiro = next((p for p in td.iterdir() if p.suffix.lower() in (".vtt", ".srt")), None)
                        if ficheiro:
                            segs = ler_legendas(ficheiro, automaticas=auto)
                            fonte = f"legendas {'automáticas do YouTube' if auto else 'do autor'} ({chave})"
                    except Exception as ex:  # noqa: BLE001
                        erros_leg.append(str(ex))
                    if not segs:
                        gestor = getattr(a, "gestor", None)
                        if (problema_de_via(erros_leg) == "limite" and gestor and not it.trocas
                                and gestor.ha_outra(it.via_nome)):
                            # legendas recusadas por limite deste IP: melhor tentar por outra via do que transcrever
                            raise TrocarVia("limite", f"legendas recusadas nesta via: {' '.join(erros_leg)[:120]}")
                        notas.append(f"legendas {chave} falharam: {' '.join(erros_leg)[:150] or 'vazias'}")
                        segs = None
            # 2) transcrição
            if segs is None:
                if a.estrategia == "legendas":
                    it.erros.append("SEM_LEGENDAS " + "; ".join(notas))
                    return
                if transcritor is None or (p := transcritor.problema()):
                    it.erros.append(p if transcritor else "SEM_MOTOR")
                    return
                passo(f"a descarregar o áudio de «{it.titulo[:60]}»")
                audio, erros_audio, via = baixar_audio_transcricao(info, it, a, td, base_args)
                if not audio:
                    it.erros += erros_audio or ["O áudio não foi descarregado."]
                    return
                if via != "info":
                    with SAIDA_LOCK:
                        print(f"    ↻ áudio obtido à {via}", flush=True)
                segs, fonte = transcritor.transcrever(audio, info.get("duration"), it.titulo, silenciar)
                if a.manter_audio:
                    pasta.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(audio), str(pasta / f"{nome}{audio.suffix}"))

        segs = limpar_segmentos(segs)
        texto = paragrafos(segs)
        if not texto.strip():
            it.erros.append("Texto vazio (vídeo sem fala?).")
            return
        pasta.mkdir(parents=True, exist_ok=True)
        url = info.get("webpage_url") or it.url
        cabecalho = [f"Título: {it.titulo}", f"Canal: {canal}", f"Data: {data_txt}",
                     f"Duração: {duracao(info.get('duration')).strip()}", f"Link: {url}", f"Fonte do texto: {fonte}"]
        if a.descricao and info.get("description"):
            cabecalho += ["", "Descrição:", info["description"].strip()]
        destino = pasta / f"{nome}.txt"
        destino.write_text("\n".join(cabecalho) + "\n\n---\n\n" + texto + "\n", encoding="utf-8")
        if a.srt:
            (pasta / f"{nome}.srt").write_text(srt(segs), encoding="utf-8")
        registo = {"id": vid, "titulo": it.titulo, "canal": canal, "data": data_txt,
                   "duracao_s": info.get("duration"), "url": url, "fonte": fonte,
                   "ficheiro": str(destino), "descricao": info.get("description") or "", "texto": texto}
        with lock_indice:
            with open(pasta / INDICE, "a", encoding="utf-8") as f:
                f.write(json.dumps(registo, ensure_ascii=False) + "\n")
            feitos.add(vid)
        it.estado, it.ficheiro, it.fonte = "ok", str(destino), fonte.split(" (")[0]

    trabalho.ja_feito = lambda it: bool(it.id) and it.id in feitos
    return trabalho


# ───────────────────────────── pasta local (com subpastas) ─────────────────────────────

EXT_MEDIA = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".oga", ".opus", ".wma", ".amr", ".aiff", ".aif",
             ".mp4", ".mkv", ".webm", ".avi", ".mov", ".wmv", ".flv", ".m4v", ".3gp", ".mpg", ".mpeg", ".ts",
             ".mts", ".m2ts"}
IGNORAR_PASTAS = {"$recycle.bin", "system volume information", "windows", "program files", "program files (x86)",
                  "programdata", "appdata", "node_modules", ".git", "__pycache__"}


def discos() -> list[tuple[str, str]]:
    """[(caminho, descrição)] dos discos e de atalhos úteis (pasta pessoal, Documentos, Transferências…)."""
    lista = []
    if WINDOWS:
        letras = [d for d in getattr(os, "listdrives", lambda: [])()] or \
                 [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]
        tipos = {2: "amovível/USB", 3: "disco", 4: "rede", 5: "CD/DVD", 6: "RAM"}
        for d in letras:
            nome, tipo = "", ""
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(261)
                if ctypes.windll.kernel32.GetVolumeInformationW(d, buf, 261, None, None, None, None, 0):
                    nome = buf.value
                tipo = tipos.get(ctypes.windll.kernel32.GetDriveTypeW(d), "")
            except Exception:  # noqa: BLE001
                pass
            lista.append((d, f"{d}  {nome}".rstrip() + (f"  ({tipo})" if tipo else "")))
    else:
        lista.append(("/", "/  (raiz)"))
        for base in ("/media", "/mnt", f"/media/{os.environ.get('USER', '')}"):
            if os.path.isdir(base):
                lista += [(e.path, e.path) for e in os.scandir(base) if e.is_dir()]
    casa = Path.home()
    for rotulo, caminho in [("Pasta pessoal", casa), ("Ambiente de trabalho", casa / "Desktop"),
                            ("Documentos", pasta_conhecida("DOCUMENTS")), ("Transferências", casa / "Downloads"),
                            ("Música", pasta_conhecida("MUSIC")), ("Vídeos", pasta_conhecida("VIDEOS"))]:
        if caminho.is_dir():
            lista.append((str(caminho), f"{rotulo}  ({caminho})"))
    return lista


def subpastas(pasta: str) -> list[str]:
    try:
        return sorted((e.name for e in os.scandir(pasta)
                       if e.is_dir(follow_symlinks=False) and not e.name.startswith((".", "$"))
                       and e.name.lower() != "system volume information"), key=str.lower)
    except OSError:
        return []


def contar_media(pasta: str) -> int:
    try:
        return sum(1 for e in os.scandir(pasta) if e.is_file() and os.path.splitext(e.name)[1].lower() in EXT_MEDIA)
    except OSError:
        return 0


def navegar_terminal() -> Path | None:
    """Menu navegável no terminal: discos → pastas. Devolve a pasta escolhida."""
    while True:
        raizes = discos()
        print("\nDiscos e atalhos:")
        for i, (_, desc) in enumerate(raizes, 1):
            print(f"  {i:2d}) {desc}")
        r = perguntar("Número, ou escreve/cola um caminho (vazio = cancelar)", "")
        if not r:
            return None
        atual = raizes[int(r) - 1][0] if r.isdigit() and 1 <= int(r) <= len(raizes) else r.strip('"')
        while True:
            if not os.path.isdir(atual):
                print(f"  Não encontro a pasta: {atual}")
                break
            filhas = subpastas(atual)
            print(f"\n📁 {atual}   ({contar_media(atual)} ficheiros de áudio/vídeo aqui; as subpastas também contam)")
            for i, n in enumerate(filhas[:60], 1):
                print(f"  {i:2d}) {n}")
            if len(filhas) > 60:
                print(f"  … e mais {len(filhas) - 60} (escreve o nome)")
            r = perguntar("Número = entrar · 0 = ESCOLHER ESTA PASTA · .. = voltar · d = discos", "0")
            if r == "0":
                return Path(atual)
            if r.lower() == "d":
                break
            if r == "..":
                pai = os.path.dirname(atual.rstrip("\\/")) or atual
                if pai == atual or (WINDOWS and len(atual) <= 3):
                    break
                atual = pai if not (WINDOWS and len(pai) == 2) else pai + "\\"
            elif r.isdigit() and 1 <= int(r) <= len(filhas):
                atual = os.path.join(atual, filhas[int(r) - 1])
            elif r in filhas:
                atual = os.path.join(atual, r)
            elif os.path.isdir(r.strip('"')):
                atual = r.strip('"')


def itens_pasta(raiz: Path) -> list[Item]:
    """Todos os ficheiros de áudio/vídeo de uma pasta e das subpastas (sem pastas de sistema nem escondidas)."""
    raiz = Path(os.path.abspath(raiz))
    print(f"A procurar áudio e vídeo em {raiz} (com subpastas)…")
    achados = []
    for d, pastas, ficheiros in os.walk(raiz, onerror=lambda e: None):
        pastas[:] = sorted(p for p in pastas if p.lower() not in IGNORAR_PASTAS and not p.startswith((".", "$")))
        achados += [Path(d) / f for f in sorted(ficheiros)
                    if Path(f).suffix.lower() in EXT_MEDIA and TEMP_LOCAL not in f]
    if not achados:
        print(f"  ⚠ Não há ficheiros de áudio ou vídeo em {raiz} nem nas subpastas.")
        return []
    total = sum(p.stat().st_size for p in achados if p.exists()) / 1e9
    print(f"  {len(achados)} ficheiros ({total:.1f} GB) em {len({p.parent for p in achados})} pasta(s)")
    return [Item(str(p), str(p.relative_to(raiz)), "", local=True, raiz=raiz) for p in achados]


def modo_pasta(raiz: Path, a) -> list[Item]:
    """Pasta do computador (com subpastas): áudio, vídeo ou texto, como nos links."""
    raiz = Path(os.path.abspath(raiz))
    if not raiz.is_dir():
        sys.exit(f"A pasta não existe: {raiz}")
    itens = itens_pasta(raiz)
    if not itens:
        sys.exit(f"Não há ficheiros de áudio ou vídeo em {raiz} nem nas subpastas.")
    return itens


def espelho(raiz: Path, a) -> Path:
    """Destino de uma pasta do computador: <pasta de destino>/<nome da pasta>/, com as mesmas subpastas."""
    return a.saida / seguro(raiz.name or f"Disco {raiz.drive.rstrip(':') or 'raiz'}", molde=False)


def destino_local(ficheiro: Path, raiz: Path, a, nome: str) -> Path:
    if a.ao_lado:
        return ficheiro.with_name(nome)
    try:
        rel = ficheiro.parent.relative_to(raiz)
    except ValueError:
        rel = Path()
    return espelho(raiz, a) / rel / nome


def tirar_proprios(itens: list[Item], a) -> list[Item]:
    """Não reprocessar o que o próprio ytaudio já guardou (quando o destino fica dentro da pasta de origem)."""
    def proprio(it: Item) -> bool:
        if not it.local:
            return False
        esp = espelho(it.raiz, a)
        if esp == it.raiz or esp in it.raiz.parents:   # o destino é a própria pasta de origem: nada a excluir
            return False
        return esp in Path(it.url).parents
    return [it for it in itens if not proprio(it)]


def legenda_ao_lado(ficheiro: Path, lingua: str) -> Path | None:
    """Legendas .srt/.vtt com o mesmo nome do vídeo (aula.srt, aula.pt.srt, aula.pt-PT.vtt…)."""
    cands = [p for p in ficheiro.parent.glob(f"{glob_escape(ficheiro.stem)}*")
             if p.suffix.lower() in (".srt", ".vtt") and p.is_file()
             and not p.name.lower().startswith(ficheiro.name.lower() + ".")]   # «aula.mp4.srt» = feito pelo ytaudio
    if not cands:
        return None
    lingua = (lingua or "pt").lower()
    cands.sort(key=lambda p: (f".{lingua}" not in p.name.lower(), len(p.name)))
    return cands[0]


def glob_escape(t: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", t)


def trabalho_pasta(a, transcritor: "Transcritor | None"):
    """Texto de um ficheiro do computador: legendas ao lado do ficheiro, senão transcrição."""
    lock_indice = threading.Lock()

    def trabalho(it: Item, silenciar: bool) -> None:
        f = Path(it.url)
        destino = destino_local(f, it.raiz, a, f.name + ".txt")
        if destino.exists() and not a.repetir:
            it.estado = "existia"
            return
        info = sondar(f)
        if info["sondado"] and not info["audio"]:
            it.estado, it.nota = "ignorado", "não tem som"
            return
        dur = info["dur"]
        segs, fonte = None, None
        if a.estrategia != "transcrever" and (leg := legenda_ao_lado(f, a.lingua)):
            segs = ler_legendas(leg) or None
            fonte = f"legendas ao lado do ficheiro ({leg.name})"
        if segs is None:
            if a.estrategia == "legendas":
                it.erros.append("SEM_LEGENDAS (não há .srt/.vtt ao lado do ficheiro)")
                return
            if transcritor is None or (p := transcritor.problema()):
                it.erros.append(p if transcritor else "SEM_MOTOR")
                return
            segs, fonte = transcritor.transcrever(f, dur, it.titulo, silenciar)
        segs = limpar_segmentos(segs)
        texto = paragrafos(segs)
        if not texto.strip():
            it.erros.append("Texto vazio (ficheiro sem fala?).")
            return
        destino.parent.mkdir(parents=True, exist_ok=True)
        cabecalho = [f"Ficheiro: {f}", f"Duração: {duracao(dur).strip()}", f"Fonte do texto: {fonte}"]
        destino.write_text("\n".join(cabecalho) + "\n\n---\n\n" + texto + "\n", encoding="utf-8")
        if a.srt:
            destino.with_name(f.name + ".srt").write_text(srt(segs), encoding="utf-8")
        registo = {"ficheiro_origem": str(f), "caminho_relativo": it.titulo, "duracao_s": dur, "fonte": fonte,
                   "ficheiro": str(destino), "texto": texto}
        indice = (it.raiz if a.ao_lado else espelho(it.raiz, a)) / INDICE
        with lock_indice:
            indice.parent.mkdir(parents=True, exist_ok=True)
            with open(indice, "a", encoding="utf-8") as fi:
                fi.write(json.dumps(registo, ensure_ascii=False) + "\n")
        it.estado, it.ficheiro, it.fonte = "ok", str(destino), fonte.split(" (")[0]

    return trabalho


# ───────────────────────────── pasta local: áudio e vídeo (ffmpeg) ─────────────────────────────

TEMP_LOCAL = ".ytaudio-tmp"
CAPAS = {"mjpeg", "png", "bmp", "gif", "webp"}      # imagem de capa dentro de um ficheiro de áudio
# codec de áudio → contentor onde cabe sem reconversão (formato «original»)
CONTENTOR = {"aac": ".m4a", "alac": ".m4a", "mp3": ".mp3", "opus": ".opus", "vorbis": ".ogg", "flac": ".flac",
             "wmav1": ".wma", "wmav2": ".wma", "wmapro": ".wma", "ac3": ".ac3", "amr_nb": ".amr", "amr_wb": ".amr"}
# formato pedido → (extensão, codec que já serve tal e qual, codificador do ffmpeg)
ALVO_AUDIO = {"m4a": (".m4a", "aac", "aac"), "mp3": (".mp3", "mp3", "libmp3lame"),
              "opus": (".opus", "opus", "libopus"), "flac": (".flac", "flac", "flac"),
              "wav": (".wav", "pcm_s16le", "pcm_s16le")}
MESMA_EXT = [{".ogg", ".oga", ".opus"}, {".m4a", ".m4b", ".aac"}, {".aif", ".aiff"}]


def sondar(caminho: Path) -> dict:
    """ffprobe → duração, codec de áudio, codec e altura do vídeo (ignorando capas), título."""
    r = {"dur": None, "audio": None, "video": None, "altura": None, "titulo": None, "sondado": False}
    sonda = shutil.which("ffprobe")
    if not sonda:
        return r
    try:
        p = subprocess.run([sonda, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                            str(caminho)], capture_output=True, text=True, errors="replace", timeout=120)
        j = json.loads(p.stdout or "{}")
    except (ValueError, subprocess.SubprocessError, OSError):
        return r
    r["sondado"] = bool(j)
    fmt = j.get("format") or {}
    try:
        r["dur"] = float(fmt.get("duration"))
    except (TypeError, ValueError):
        pass
    r["titulo"] = next((v for k, v in (fmt.get("tags") or {}).items() if k.lower() == "title" and v), None)
    for s in j.get("streams") or []:
        tipo, codec = s.get("codec_type"), s.get("codec_name")
        if tipo == "audio" and not r["audio"]:
            r["audio"] = codec
        elif (tipo == "video" and not r["video"] and codec not in CAPAS
              and not (s.get("disposition") or {}).get("attached_pic")):
            r["video"], r["altura"] = codec, s.get("height")
    return r


def mesma_extensao(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return a == b or any(a in g and b in g for g in MESMA_EXT)


def args_audio(fmt: str, qual: str | None, codec: str | None) -> tuple[str, list[str], bool]:
    """→ (extensão, argumentos do ffmpeg para o áudio, é cópia sem reconversão?)."""
    if fmt == "original":
        if codec and codec.startswith("pcm_"):
            return ".wav", ["-c:a", "copy"], True
        return CONTENTOR.get(codec or "", ".mka"), ["-c:a", "copy"], True
    ext, igual, codificador = ALVO_AUDIO[fmt]
    if codec == igual or (fmt == "wav" and codec and codec.startswith("pcm_")):
        return ext, ["-c:a", "copy"], True
    args = ["-c:a", codificador]
    if fmt == "mp3":
        args += ["-q:a", "0"] if qual == "0" else ["-b:a", qual or "192K"]
    elif fmt == "m4a":
        args += ["-b:a", "256K" if qual == "0" else qual or "192K"]
    elif fmt == "opus":
        args += ["-b:a", "160K" if qual == "0" else qual or "128K"]
    return ext, args, False


def correr_ffmpeg(origem: Path, args: list[str], destino: Path, dur: float | None, silenciar: bool) -> None:
    """Converte para um ficheiro temporário e só no fim lhe dá o nome final (um corte a meio não fica
    com ar de terminado). Mostra a percentagem nas conversões demoradas."""
    tmp = destino.with_name(destino.stem + TEMP_LOCAL + destino.suffix)
    cmd = [ffmpeg_cmd(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-i", str(origem), *args,
           "-progress", "pipe:1", "-nostats", str(tmp)]
    with tempfile.TemporaryFile() as erros:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=erros,
                                creationflags=0x08000000 if WINDOWS else 0)
        aviso = time.time()
        for linha in proc.stdout:
            if dur and linha.startswith(b"out_time_us=") and time.time() - aviso > 15:
                aviso = time.time()
                try:
                    pct = min(99, int(int(linha.split(b"=")[1]) / 1e6 * 100 / dur))
                except ValueError:
                    continue
                with SAIDA_LOCK:
                    print(f"      {pct:3d}%", end="\n" if silenciar else "\r", flush=True)
        codigo = proc.wait()
        if codigo != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            erros.seek(0)
            msg = erros.read().decode("utf-8", "replace").strip().splitlines()
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise RuntimeError(f"ffmpeg: {' '.join(msg[-3:])[-300:] or f'código {codigo}'}")
    os.replace(tmp, destino)


def trabalho_local(a, obter: str, fmt: str | None = None, qual: str | None = None):
    """Áudio ou vídeo a partir de ficheiros do computador, com as mesmas escolhas dos links:
    áudio no formato/qualidade pedidos (cópia direta sempre que o codec já serve) e vídeo mp4 H.264/AAC
    até à resolução máxima (cópia direta quando já é compatível, senão reconverte)."""
    reservados: set[Path] = set()
    lock = threading.Lock()

    def trabalho(it: Item, silenciar: bool) -> None:
        f = Path(it.url)
        if not f.is_file():
            it.erros.append("O ficheiro já não existe.")
            return
        info = sondar(f)
        meta = ["-map_metadata", "0"] + ([] if info["titulo"] else ["-metadata", f"title={f.stem}"])
        if obter == "video":
            if info["sondado"] and not info["video"]:
                it.estado, it.nota = "ignorado", "só tem áudio, não há vídeo para guardar"
                return
            vcopia = info["video"] == "h264" and (not info["altura"] or info["altura"] <= a.altura)
            acopia = info["audio"] in (None, "aac")
            if f.suffix.lower() in (".mp4", ".m4v") and vcopia and acopia:
                it.estado, it.nota = "ignorado", "já é mp4 compatível, nada a converter"
                return
            ext = ".mp4"
            args = ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
            if vcopia:
                args += ["-c:v", "copy"]
            else:
                args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]
                if info["altura"] and info["altura"] > a.altura:
                    args += ["-vf", f"scale=-2:{a.altura}"]
            args += (["-c:a", "copy"] if acopia else ["-c:a", "aac", "-b:a", "192K"]) + ["-movflags", "+faststart"]
            copia = vcopia and acopia
            lento = not vcopia
            tipo = "cópia direta" if copia else "vídeo copiado, som convertido" if vcopia else "reconversão"
        else:
            if info["sondado"] and not info["audio"]:
                it.estado, it.nota = "ignorado", "não tem som"
                return
            ext, args, copia = args_audio(fmt or "original", qual, info["audio"])
            lento, tipo = False, "cópia direta" if copia else "reconversão"
            if copia and not info["video"] and info["sondado"] and mesma_extensao(f.suffix, ext):
                it.estado, it.nota = "ignorado", "já é áudio nesse formato, nada a extrair"
                return
            args = ["-map", "0:a:0", "-vn", "-sn", "-dn", *args] + (["-id3v2_version", "3"] if ext == ".mp3" else [])
        destino = destino_local(f, it.raiz, a, f.stem + ext)
        with lock:   # dois originais com o mesmo nome (aula.mp4 e aula.mov) não podem ir para o mesmo ficheiro
            if destino == f or destino in reservados:
                destino = destino_local(f, it.raiz, a, f.name + ext)
            reservados.add(destino)
        if destino.exists() and not a.repetir:
            it.estado, it.ficheiro = "existia", str(destino)
            return
        destino.parent.mkdir(parents=True, exist_ok=True)
        if lento or (info["dur"] or 0) > 600:
            with SAIDA_LOCK:
                print(f"    ⋯ a converter «{it.titulo[:60]}» ({duracao(info['dur']).strip()}) para {ext[1:]}",
                      flush=True)
        correr_ffmpeg(f, args + meta, destino, info["dur"], silenciar)
        it.estado, it.ficheiro = "ok", str(destino)
        it.fonte = tipo

    return trabalho


def por_origem(da_internet, do_computador):
    """Um só trabalho para listas mistas: links e ficheiros do computador."""
    def trabalho(it: Item, silenciar: bool) -> None:
        (do_computador if it.local else da_internet)(it, silenciar)
    feito = getattr(da_internet, "ja_feito", None)
    trabalho.ja_feito = lambda it: bool(feito and not it.local and feito(it))
    return trabalho


# ───────────────────────────── relatório ─────────────────────────────

def relatorio(itens: list[Item], a, inicio: float) -> int:
    ok = [i for i in itens if i.estado == "ok"]
    existia = [i for i in itens if i.estado == "existia"]
    ignorado = [i for i in itens if i.estado == "ignorado"]
    erro = [i for i in itens if i.estado == "erro"]
    falta = [i for i in itens if i.estado == "pendente"]
    dur = time.time() - inicio

    print("\n" + "═" * 70)
    print(f"RELATÓRIO  ·  {len(itens)} pedidos em {int(dur // 3600)}h{int(dur % 3600 // 60):02d}m{int(dur % 60):02d}s")
    print(f"  ✓ feitos: {len(ok)}    ↷ já existiam: {len(existia)}    ✗ com erro: {len(erro)}"
          + (f"    · saltados: {len(ignorado)}" if ignorado else "")
          + (f"    ⏸ cancelados: {len(falta)}" if falta else ""))
    fontes: dict[str, int] = {}
    for it in ok:
        if it.fonte:
            fontes[it.fonte] = fontes.get(it.fonte, 0) + 1
    if fontes:
        print(("  texto: " if a.obter == "texto" else "  ") + " · ".join(f"{n} {f}" for f, n in fontes.items()))
        print(f"  pasta: {'ao lado de cada ficheiro' if getattr(a, 'so_ao_lado', False) else a.saida}"
              + (f"   (índice: {INDICE})" if a.obter == "texto" else ""))
    if not erro and not falta:
        print("═" * 70)
        return 0

    linhas = [f"Relatório ytaudio — {time.strftime('%Y-%m-%d %H:%M:%S')}",
              f"Pasta: {a.saida}",
              *sorted({f"Origem: {it.raiz}" for it in erro + falta if it.local and it.raiz}), ""]
    grupos: dict[str, list[Item]] = {}
    for it in erro:
        grupos.setdefault(diagnostico(" ".join(it.erros)), []).append(it)
    for causa, lista in grupos.items():
        print(f"\n  {causa}  ({len(lista)})")
        linhas.append(f"### {causa} ({len(lista)})")
        for it in lista:
            msg = (it.erros[-1] if it.erros else "").replace("ERROR: ", "")
            print(f"    ✗ {it.titulo[:60]}\n        {msg[:150]}")
            linhas += [f"- {it.titulo}", f"    link: {it.url}",
                       *(f"    erro: {m}" for m in it.erros),
                       *([f"    via: {it.via_nome or it.via}"] if (it.via_nome or it.via) else []), ""]
    if falta:
        linhas.append(f"### Cancelados antes de começar ({len(falta)})")
        linhas += [f"- {it.titulo}\n    link: {it.url}" for it in falta] + [""]

    linhas += ["### Links para repetir (ytaudio --ficheiro ESTE_FICHEIRO)",
               *(it.url for it in erro + falta)]
    a.saida.mkdir(parents=True, exist_ok=True)
    nome = a.saida / f"relatorio-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.txt"
    nome.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    print(f"\n  Relatório guardado em: {nome}")
    if getattr(a, "pasta", None):
        print("  Repetir só os que falharam: volta a correr a mesma pasta (os já feitos são saltados).")
    else:
        print(f"  Repetir só os que falharam:  ytaudio --ficheiro \"{nome}\""
              + {"texto": " --texto", "video": " --video"}.get(a.obter, "") + (" --ao-lado" if a.ao_lado else ""))
    print("═" * 70)
    return 1


# ───────────────────────────── principal ─────────────────────────────

def escolher_formato(a) -> tuple[str, str | None]:
    fmt = a.formato or menu("Formato de gravação:",
                            [(k, f"{k:<8} {v[2]}") for k, v in FORMATOS.items()])
    if not FORMATOS[fmt][3]:
        return fmt, None
    if a.qualidade:
        return fmt, a.qualidade
    if fmt in ("opus", "m4a"):
        print("  Nota: se a fonte já for desse codec é copiada tal e qual e o bitrate é ignorado.")
    print("  Nota: a fonte do YouTube tem ~128-160 kbps; acima de ~192K só aumenta o ficheiro.")
    q = menu("Bitrate:", [(b, "VBR máxima qualidade (MP3 ≈ V0 ~245 kbps)" if b == "0" else b)
                          for b in BITRATES], omissao=3)
    return fmt, q


def proxy_valido(p: str) -> str:
    if not re.match(r"^(socks5h?|socks4a?|https?)://[^\s/]+:\d+/?$", p):
        raise argparse.ArgumentTypeError(
            f"proxy inválido: {p!r} (ex: socks5h://127.0.0.1:1080 ou http://host:3128)")
    return p


def data_valida(d: str) -> str:
    d = d.replace("-", "")
    if not re.fullmatch(r"\d{8}", d):
        raise argparse.ArgumentTypeError("data no formato AAAAMMDD ou AAAA-MM-DD")
    return d


def diagnostico_ambiente() -> None:
    def ver(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=20).stdout.splitlines()[0]
        except Exception:  # noqa: BLE001
            return None
    print(f"Python      {sys.version.split()[0]}  ({sys.executable})")
    print(f"yt-dlp      {yt_dlp.version.__version__}")
    print(f"ffmpeg      {ver([shutil.which('ffmpeg') or 'ffmpeg', '-version']) or 'EM FALTA'}")
    js = args_js_runtime()
    if js:
        nome, caminho = js[1].split(":", 1)
        print(f"JavaScript  {nome} {ver([caminho, '--version']) or '?'}  ({caminho})")
    else:
        print("JavaScript  EM FALTA (instala o deno)")
    if Transcritor.local_instalado():
        preparar_dlls_nvidia()
        import ctranslate2
        import faster_whisper
        gpus = ctranslate2.get_cuda_device_count()
        print(f"Transcrição local  faster-whisper {faster_whisper.__version__}, "
              f"GPU CUDA: {gpus}{'' if not gpus else ', bibliotecas ' + ('OK' if libs_cuda_presentes() else 'EM FALTA')}")
    else:
        print("Transcrição local  não instalada")
    k = chave_groq()
    print(f"Groq        {'chave definida (' + mascarar(k) + ')' if k else 'sem chave (GROQ_API_KEY)'}")
    if k:
        testar_groq(k)


def testar_groq(k: str) -> None:
    """Pedido real ao Groq (lista de modelos, não gasta quota) para separar problema da chave de bloqueio da rede."""
    origem = "variável do processo" if os.environ.get("GROQ_API_KEY") else "?"
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as ch:
                reg = str(winreg.QueryValueEx(ch, "GROQ_API_KEY")[0])
            origem += f"; registo do Windows {'igual' if reg.strip() == k else 'DIFERENTE: ' + mascarar(reg.strip())}"
        except OSError:
            origem += "; não existe no registo do Windows"
    estranho = [c for c in k if not (c.isalnum() or c in "_-")]
    print(f"  chave: {len(k)} caracteres, começa por {k[:4]!r}, {('caracteres estranhos: ' + repr(estranho)) if estranho else 'sem espaços/aspas'}; {origem}")

    def pedido(chave: str, ua: str) -> str:
        req = Request("https://api.groq.com/openai/v1/models",
                      headers={"Authorization": f"Bearer {chave}", "User-Agent": ua})
        try:
            with urlopen(req, timeout=30) as r:
                return f"HTTP {r.status} OK"
        except HTTPError as e:
            return f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:160]}"
        except (URLError, TimeoutError, OSError) as e:
            return f"sem ligação: {e}"

    for nome, chave, ua in [("a tua chave", k, "ytaudio/2"), ("chave falsa", "gsk_" + "x" * 52, "ytaudio/2"),
                            ("a tua chave, outro programa", k, "curl/8.9.1")]:
        print(f"  {nome:<28} → {pedido(chave, ua)}")
    # o mesmo pedido que a transcrição faz (envio de áudio), com 3 s de som gerado aqui
    with tempfile.TemporaryDirectory(prefix="ytaudio-") as td:
        som = Path(td) / "teste.ogg"
        r = subprocess.run([ffmpeg_cmd(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=3", "-ac", "1", "-ar", "16000", "-c:a", "libopus",
                            "-b:a", "32k", str(som)], capture_output=True)
        if r.returncode != 0 or not som.exists():
            print("  transcrição de teste        → não consegui gerar o som de teste (ffmpeg)")
            return
        corpo, tipo = multipart({"model": "whisper-large-v3", "response_format": "json", "language": "pt"}, som)
        req = Request(GROQ_URL, data=corpo, method="POST",
                      headers={"Authorization": f"Bearer {k}", "Content-Type": tipo, "User-Agent": "ytaudio/2"})
        t0 = time.time()
        try:
            with urlopen(req, timeout=60) as resp:
                print(f"  transcrição de teste (3 s)  → HTTP {resp.status} OK em {time.time() - t0:.1f} s")
        except HTTPError as e:
            print(f"  transcrição de teste (3 s)  → HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:160]}")
        except (URLError, TimeoutError, OSError) as e:
            print(f"  transcrição de teste (3 s)  → sem resposta em {time.time() - t0:.0f} s: {e}")


def abrir_gui() -> bool:
    """Sem argumentos abre a janela (ytaudio_gui.pyw), separada do terminal. Devolve False se não der."""
    gui = Path(__file__).resolve().parent / "ytaudio_gui.pyw"
    if not gui.exists() or importlib.util.find_spec("tkinter") is None:
        return False
    if not WINDOWS and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    py = Path(sys.executable)
    if WINDOWS and (pw := py.with_name("pythonw.exe")).exists():
        py = pw
    kw = {"creationflags": 0x00000008 | 0x00000200} if WINDOWS else {"start_new_session": True}
    subprocess.Popen([str(py), str(gui)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, **kw)
    print("A abrir a janela do ytaudio…  (menu no terminal: ytaudio --menu · comandos: ytaudio --help)")
    return True


def main() -> None:
    if len(sys.argv) == 1 and abrir_gui():
        return
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(description="Descarrega áudio, vídeo ou texto do YouTube, Facebook e outros.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("-m", "--musica", help="nome ou link de uma música/vídeo")
    g.add_argument("-g", "--genero", help="género musical (ex: 'jazz', 'fado', 'deep house')")
    g.add_argument("-p", "--playlist", help="link de uma playlist")
    g.add_argument("-c", "--canal", help="canal do YouTube: @nome, nome ou link")
    g.add_argument("-u", "--url", nargs="+", metavar="LINK",
                   help="link(s) de qualquer site suportado (Facebook, Instagram, Vimeo, TikTok, YouTube…) "
                        "ou ficheiros/pastas do computador")
    g.add_argument("-r", "--radio", action="store_true",
                   help="vídeos embutidos em radionovaera.pt/40-mais (top 40)")
    g.add_argument("--ficheiro", type=Path, help="ficheiro com links (1 por linha), ex: um relatório de erros")
    g.add_argument("--pasta", type=Path,
                   help="pasta do computador (com subpastas): áudio, vídeo ou texto do que lá houver")
    g.add_argument("--diagnostico", action="store_true", help="mostra o que está instalado e sai")
    g.add_argument("--testar-vias", action="store_true",
                   help="mostra os IPs por onde o ytaudio pode sair (direta, ProtonVPN, --proxy) e se o YouTube os aceita")
    ap.add_argument("--menu", action="store_true", help="menu no terminal em vez da janela")

    o = ap.add_mutually_exclusive_group()
    o.add_argument("--video", dest="obter", action="store_const", const="video", help="guardar o vídeo (mp4)")
    o.add_argument("-t", "--texto", dest="obter", action="store_const", const="texto",
                   help="guardar só o texto (legendas ou transcrição)")
    o.add_argument("--audio", dest="obter", action="store_const", const="audio", help="guardar só o áudio")

    ap.add_argument("-f", "--formato", choices=FORMATOS, help="formato de áudio")
    ap.add_argument("-q", "--qualidade", help="bitrate, ex: 192K, 320K, ou 0 (VBR máx.)")
    ap.add_argument("--altura", type=int, default=1080, help="resolução máxima do vídeo (omissão 1080)")
    ap.add_argument("-o", "--saida", type=Path, help="pasta de destino")
    ap.add_argument("-n", "--resultados", type=int, default=10, help="nº de resultados nas pesquisas")
    ap.add_argument("--limite", type=int, help="canal: no máximo N vídeos (os mais recentes)")
    ap.add_argument("--abas", default="videos",
                    help="canal: abas a ler, separadas por vírgula: videos,shorts,streams (omissão: videos)")
    ap.add_argument("--selecao", help="canal: que vídeos, sem perguntar (ex: 't', '1-100')")
    ap.add_argument("--desde", type=data_valida, help="só vídeos publicados a partir de AAAAMMDD (modo texto)")
    ap.add_argument("-j", "--paralelo", type=int,
                    help=f"itens em simultâneo (1-{MAX_PARALELO}); omissão: 1, ou {POR_VIA} por via com --vias auto")
    ap.add_argument("--vias", choices=["direta", "auto"], default="direta",
                    help="auto: reparte os pedidos pelos IPs disponíveis (ligação direta, ProtonVPN no Windows, "
                         "--proxy), cada um ao ritmo que o YouTube aceita; é o «Automático» da janela")
    ap.add_argument("--proxy", action="append", type=proxy_valido, metavar="URL",
                    help="proxy/túnel (socks5h://127.0.0.1:1080, http://host:porta); cada um é uma via. Repetível")
    ap.add_argument("--sponsorblock", action="store_true",
                    help="cortar partes não-musicais (intros/falas de videoclipes) via SponsorBlock")
    ap.add_argument("--cookies", metavar="BROWSER",
                    help="usar a sessão de um browser (no Windows só funciona bem com 'firefox')")
    ap.add_argument("--repetir", action="store_true",
                    help="ignora o histórico e volta a fazer o que já foi feito")

    t = ap.add_argument_group("modo texto")
    t.add_argument("--estrategia", choices=["auto", "legendas", "transcrever"],
                   help="auto: legendas do autor, senão transcreve (omissão) · legendas: nunca transcreve · "
                        "transcrever: ignora as legendas")
    t.add_argument("--legendas-auto", action="store_true",
                   help="em 'auto', aceitar também as legendas automáticas do YouTube antes de transcrever")
    t.add_argument("--lingua", default="pt", help="língua do texto (omissão: pt; 'auto' para detetar)")
    t.add_argument("--motor", choices=["auto", "local", "groq"], default="auto",
                   help="transcrição: local (faster-whisper), groq (API gratuita) ou auto (groq, depois local)")
    t.add_argument("--modelo", help="modelo local: large-v3, large-v3-turbo, medium, small… "
                                    "(omissão: large-v3 na GPU, large-v3-turbo no CPU)")
    t.add_argument("--dispositivo", choices=["auto", "cpu", "cuda"], default="auto")
    t.add_argument("--precisao", help="compute_type do faster-whisper (int8, float16, int8_float16…)")
    t.add_argument("--lote", type=int, default=8, help="tamanho do lote na GPU (omissão 8; baixa se faltar VRAM)")
    t.add_argument("--groq-modelo", default="whisper-large-v3",
                   choices=["whisper-large-v3", "whisper-large-v3-turbo"])
    t.add_argument("--prompt", help="vocabulário/estilo para a transcrição (nomes próprios, marcas, termos técnicos)")
    t.add_argument("--srt", action="store_true", help="guardar também um .srt com tempos")
    t.add_argument("--descricao", action="store_true", help="incluir a descrição do vídeo no .txt")
    t.add_argument("--manter-audio", action="store_true", help="guardar o áudio usado na transcrição")
    t.add_argument("--ao-lado", action="store_true",
                   help="ficheiros do computador: guardar o resultado ao lado do original (omissão: na pasta "
                        "de destino, com a mesma estrutura de subpastas)")
    ap.add_argument("--debug", action="store_true", help="mostrar todo o registo do yt-dlp (para diagnosticar erros)")
    a = ap.parse_args()

    if a.diagnostico:
        diagnostico_ambiente()
        return
    if a.testar_vias:
        sys.exit(mostrar_vias(a))
    if not shutil.which("ffmpeg"):
        sys.exit("Falta o ffmpeg: " + ("winget install Gyan.FFmpeg (ou corre o instalar.bat)" if WINDOWS
                                       else "sudo apt install ffmpeg"))
    if not args_js_runtime():
        print("AVISO: não há deno nem node instalado; o YouTube pode recusar downloads.")
    if (a.paralelo or 0) > POR_VIA and a.vias == "direta" and not a.proxy:
        print(f"AVISO: {a.paralelo} itens em simultâneo pelo mesmo IP aumentam o risco de bloqueio.")

    interativo = not (a.musica or a.genero or a.playlist or a.ficheiro or a.radio or a.canal or a.url or a.pasta)
    modo = None
    if a.pasta:
        modo, itens = "pasta", modo_pasta(a.pasta, a)
    elif a.ficheiro:
        itens = modo_ficheiro(a.ficheiro)
    elif a.radio:
        itens = modo_radio(a)
    elif a.canal:
        modo, itens = "canal", modo_canal(a.canal, a)
    elif a.url:
        modo, itens = "url", modo_url(a.url, a)
    else:
        if a.musica:
            modo, valor = "musica", a.musica
        elif a.genero:
            modo, valor = "genero", a.genero
        elif a.playlist:
            modo, valor = "playlist", a.playlist
        else:
            modo = menu("O que queres descarregar?", [
                ("radio", "Vídeos do site Rádio Nova Era (radionovaera.pt/40-mais — top 40 da semana)"),
                ("musica", "Uma música específica (nome ou link)"),
                ("genero", "Um género musical"),
                ("playlist", "Uma playlist (link)"),
                ("canal", "Um canal do YouTube completo (áudio, vídeo ou só o texto)"),
                ("url", "Link(s) de outro site (Facebook, Instagram, Vimeo, TikTok…) ou ficheiro(s) do computador"),
                ("pasta", "Uma pasta do computador (com subpastas): áudio, vídeo ou texto"),
            ])
            if modo == "pasta":
                escolhida = navegar_terminal()
                if not escolhida:
                    sys.exit("Nada escolhido.")
                a.pasta = escolhida
            valor = "" if modo in ("radio", "pasta") else perguntar({
                "musica": "Nome ou link da música", "genero": "Género musical", "playlist": "Link da playlist",
                "canal": "Canal (@nome ou link)", "url": "Link(s) ou caminho(s), separados por espaço"}[modo])
            if not valor and modo not in ("radio", "pasta"):
                sys.exit("Nada indicado.")
        itens = (modo_radio(a) if modo == "radio" else
                 modo_pasta(a.pasta, a) if modo == "pasta" else
                 modo_url(partir_entradas(valor), a) if modo == "url" else
                 {"musica": modo_musica, "genero": modo_genero, "playlist": modo_playlist,
                  "canal": modo_canal}[modo](valor, a))
    if not itens:
        sys.exit("Nada selecionado.")

    if not a.obter:
        if interativo or modo in ("canal", "url", "pasta"):
            a.obter = menu("O que queres guardar?", [
                ("audio", "Só o áudio"),
                ("video", f"O vídeo (mp4, até {a.altura}p)"),
                ("texto", "Só o texto (legendas do vídeo ou transcrição automática do áudio)"),
            ], omissao={"canal": 3, "url": 2, "pasta": 3}.get(modo, 1))
        else:
            a.obter = "audio"
    a.saida = a.saida or pasta_omissao(a.obter)
    a.saida.mkdir(parents=True, exist_ok=True)
    itens = tirar_proprios(itens, a)
    if not itens:
        sys.exit("Só há ficheiros que o próprio ytaudio já criou: nada a fazer.")
    locais = sum(it.local for it in itens)
    if a.ao_lado and not locais:
        a.ao_lado = False
    a.so_ao_lado = bool(a.ao_lado and locais == len(itens))
    destino_txt = ("ao lado de cada ficheiro" if a.so_ao_lado
                   else f"{a.saida}" + ("\n  (os ficheiros do computador ficam ao lado do original)" if a.ao_lado else ""))
    a.n_itens = len(itens)
    a.gestor = preparar_vias(a, itens)
    paralelo = max(1, min(a.paralelo, MAX_PARALELO, len(itens)))
    n_vias = len(a.gestor.ativas())
    vias_txt = f" por {n_vias} vias" if n_vias > 1 else ""

    if a.obter == "texto":
        if not a.estrategia and locais == len(itens) and (interativo or modo == "pasta"):
            a.estrategia = menu("Como obter o texto?", [
                ("auto", "Usar legendas .srt/.vtt ao lado do ficheiro se existirem, senão transcrever (RECOMENDADO)"),
                ("transcrever", "Transcrever sempre"),
            ])
        if not a.estrategia:
            if interativo or modo in ("canal", "url", "pasta"):
                escolha = menu("Como obter o texto?", [
                    ("auto", "Legendas do autor quando existirem, senão transcrever o áudio (RECOMENDADO)"),
                    ("auto+yt", "Igual, mas aceitar antes as legendas automáticas do YouTube "
                                "(mais rápido, pouca pontuação)"),
                    ("legendas", "Só legendas, sem transcrever (os vídeos sem legendas ficam no relatório)"),
                    ("transcrever", "Transcrever sempre o áudio (ignora as legendas)"),
                ])
                a.estrategia, a.legendas_auto = (("auto", True) if escolha == "auto+yt"
                                                 else (escolha, a.legendas_auto))
            else:
                a.estrategia = "auto"
        transcritor = None
        if a.estrategia != "legendas":
            transcritor = Transcritor(a)
            if p := transcritor.problema():
                print(f"\n⚠ {p.replace('SEM_MOTOR: ', '')}")
                if a.estrategia == "transcrever" or not sim_nao("Continuar só com as legendas?", True):
                    sys.exit(1)
                a.estrategia, transcritor = "legendas", None
        motor = transcritor.resumo() if transcritor else "nenhum (só legendas)"
        print(f"\n→ {len(itens)} {'ficheiro(s)' if locais == len(itens) else 'item(s)'} · texto em «{a.lingua}» · "
              f"estratégia {a.estrategia}{' + legendas automáticas' if a.legendas_auto else ''} · transcrição: {motor} · "
              f"{paralelo} em simultâneo{vias_txt} · destino {destino_txt}\n")
        inicio = time.time()
        executar(itens, a, por_origem(trabalho_texto(a, transcritor), trabalho_pasta(a, transcritor)))
        sys.exit(relatorio(itens, a, inicio))

    comum = ["-P", str(a.saida), "--embed-metadata", "--no-playlist", "--ignore-errors", "--no-overwrites",
             "--retries", "10", "--fragment-retries", "10"]
    if WINDOWS:
        comum += ["--trim-filenames", "180"]       # caminhos longos no Windows
    if not a.repetir:
        comum += ["--download-archive", str(a.saida / HISTORICO)]
    if len(itens) > 1:
        # pausas entre itens: evita o bloqueio "Sign in to confirm you're not a bot"
        comum += ["--sleep-interval", "3", "--max-sleep-interval", "8", "--sleep-requests", "1"]

    if a.obter == "video":
        argv = ["-f", "bv*+ba/b", "-S", f"res:{a.altura},vcodec:h264,acodec:aac,ext:mp4:m4a",
                "--merge-output-format", "mp4", "--embed-thumbnail", "--convert-thumbnails", "jpg", *comum]
        descricao = f"vídeo mp4 até {a.altura}p"
        local = trabalho_local(a, "video")
    else:
        fmt, qual = escolher_formato(a)
        audio_fmt, seletor, _, _ = FORMATOS[fmt]
        sponsor = a.sponsorblock or (interativo and modo in ("musica", "genero", "playlist", "radio") and sim_nao(
            "Cortar intros/falas não-musicais dos videoclipes (SponsorBlock)?"))
        argv = [
            "-f", seletor,                       # só a stream de áudio → poupa dados
            "-x", "--audio-format", audio_fmt,
            # se o YouTube não indicar o artista, extrai-o de títulos "Artista - Música"
            "--parse-metadata",
            r"%(artist&TEM|NAO)s~%(title)s:^(?:NAO~(?P<artist>.+?) - (?P<title>.+)|TEM~.*|NAO~.*)$",
            *comum,
        ]
        if qual:
            argv += ["--audio-quality", qual]
        if fmt != "wav":
            argv += ["--embed-thumbnail", "--convert-thumbnails", "jpg"]
        if sponsor:
            argv += ["--sponsorblock-remove", "music_offtopic"]
        descricao = f"áudio {fmt}{' ' + qual if qual else ''}"
        local = trabalho_local(a, "audio", fmt, qual)

    print(f"\n→ {len(itens)} item(s) · {descricao} · {paralelo} em simultâneo{vias_txt}"
          f" · destino {destino_txt}\n")
    inicio = time.time()
    executar(itens, a, por_origem(trabalho_ficheiro(argv, a), local))
    sys.exit(relatorio(itens, a, inicio))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nCancelado.")
