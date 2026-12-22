"""ytaudio — janela simples. Abre-se pelo atalho «ytaudio» (ou escrevendo ytaudio sem mais nada).

Não faz downloads sozinha: monta o comando certo do ytaudio.py, corre-o e mostra o que vai acontecendo.
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

AQUI = Path(__file__).resolve().parent
SCRIPT = AQUI / "ytaudio.py"
WINDOWS = os.name == "nt"
SEM_JANELA = 0x08000000 if WINDOWS else 0          # CREATE_NO_WINDOW: sem consola preta por trás
# a janela corre no pythonw.exe (sem consola); o trabalho corre no python.exe ao lado, que tem saída de texto
PY = str(Path(sys.executable).with_name("python.exe")) if Path(sys.executable).name.lower() == "pythonw.exe" \
    else sys.executable

FORMATOS = [("original", "Original (recomendado)"), ("m4a", "M4A / AAC"), ("mp3", "MP3"),
            ("opus", "Opus"), ("flac", "FLAC"), ("wav", "WAV")]
COM_BITRATE = {"m4a", "mp3", "opus"}
ESTRATEGIAS = [
    ("auto", False, "Legendas do autor; se não houver, transcrever (recomendado)"),
    ("auto", True, "Aceitar também as legendas automáticas do YouTube (mais rápido)"),
    ("legendas", False, "Só legendas, sem transcrever"),
    ("transcrever", False, "Transcrever sempre o áudio"),
]
MOTORES = [("auto", "Automático: Groq e, quando acabar a quota, o computador"),
           ("local", "Só no computador (sem limites, mais lento)"),
           ("groq", "Só Groq (nuvem, ~8 h por dia)")]
VELOCIDADES = [("auto", "Automático: ligação direta + ProtonVPN (recomendado)"),
               ("direta", "Só a ligação direta, 2 de cada vez"),
               ("um", "Só a ligação direta, um de cada vez (o mais lento)")]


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


def tipo_link(texto: str) -> str:
    t = texto.strip()
    if not t:
        return ""
    Y = yta()
    links = Y.partir_entradas(t)
    locais = [Y.caminho_local(x) for x in links]
    n_local = sum(1 for x in locais if x)
    if len(links) > 1:
        return f"{len(links)} itens, {n_local} do computador" if n_local else f"{len(links)} links"
    if loc := locais[0]:
        if loc.is_dir():
            return "pasta do computador (com subpastas): áudio, vídeo ou texto"
        if loc.suffix.lower() in Y.EXT_MEDIA:
            return "ficheiro de áudio/vídeo do computador"
        return "esse ficheiro não é de áudio nem de vídeo"
    t = links[0]
    if re.match(r'^([a-zA-Z]:[\\/]|\\\\|/|~[\\/])', t):
        return "esse ficheiro ou pasta não existe no computador"
    if re.search(r"(youtube\.com|youtu\.be)", t):
        if re.search(r"youtube\.com/(@|channel/|c/|user/)", t) and "watch" not in t:
            return "canal do YouTube (todos os vídeos)"
        if "list=" in t and "v=" not in t:
            return "playlist do YouTube"
        if "list=" in t:
            return "vídeo do YouTube (só este vídeo; a lista/Mix do link é ignorada)"
        return "vídeo do YouTube"
    if re.search(r"(facebook\.com|fb\.watch)", t):
        return "vídeo do Facebook"
    if t.startswith("@"):
        return "canal do YouTube (todos os vídeos)"
    if re.match(r"https?://", t):
        return "link de outro site"
    return "não parece um link nem um caminho do computador (usa «Pesquisar no YouTube»)"


def tem_local(texto: str) -> bool:
    Y = yta()
    return any(Y.caminho_local(x) for x in Y.partir_entradas(texto))


ESTRATEGIAS_PASTA = [
    ("auto", False, "Legendas .srt/.vtt ao lado do ficheiro; se não houver, transcrever (recomendado)"),
    ("legendas", False, "Só legendas .srt/.vtt ao lado do ficheiro, sem transcrever"),
    ("transcrever", False, "Transcrever sempre"),
]


def yta():
    """O próprio ytaudio.py como módulo (discos, pastas, extensões): uma só fonte de verdade."""
    if str(AQUI) not in sys.path:
        sys.path.insert(0, str(AQUI))
    import ytaudio
    return ytaudio


class EscolherPasta(tk.Toplevel):
    """Navegador de pastas: começa nos discos (C:, D:, USB, rede) e atalhos, abre pasta a pasta."""

    def __init__(self, pai, inicial: str = ""):
        super().__init__(pai)
        self.title("Escolher pasta")
        self.geometry("700x540")
        self.transient(pai)
        self.resultado: str | None = None
        self.Y = yta()
        topo = ttk.Frame(self, padding=(8, 8, 8, 0))
        topo.pack(fill="x")
        ttk.Label(topo, text="Pasta:").pack(side="left")
        self.caminho = ttk.Entry(topo)
        self.caminho.pack(side="left", fill="x", expand=True, padx=6)
        self.caminho.bind("<Return>", lambda e: self._ir())
        ttk.Button(topo, text="Ir", command=self._ir).pack(side="left")
        meio = ttk.Frame(self, padding=8)
        meio.pack(fill="both", expand=True)
        self.arvore = ttk.Treeview(meio, show="tree", selectmode="browse")
        barra = ttk.Scrollbar(meio, orient="vertical", command=self.arvore.yview)
        self.arvore.configure(yscrollcommand=barra.set)
        self.arvore.pack(side="left", fill="both", expand=True)
        barra.pack(side="left", fill="y")
        self.info = ttk.Label(self, text="Abre um disco (▸) e vai entrando nas pastas. As subpastas também são incluídas.",
                              padding=(8, 0), wraplength=670)
        self.info.pack(fill="x")
        fb = ttk.Frame(self, padding=8)
        fb.pack(fill="x")
        ttk.Button(fb, text="✔  Escolher esta pasta", command=self._escolher).pack(side="left")
        ttk.Button(fb, text="Cancelar", command=self.destroy).pack(side="right")
        self.caminhos: dict[str, str] = {}
        for caminho, desc in self.Y.discos():
            no = self.arvore.insert("", "end", text=desc)
            self.caminhos[no] = caminho
            self.arvore.insert(no, "end", text="…")
        self.arvore.bind("<<TreeviewOpen>>", self._abrir_no)
        self.arvore.bind("<<TreeviewSelect>>", self._selecionado)
        self.arvore.bind("<Double-1>", lambda e: None)
        if inicial and os.path.isdir(inicial):
            self._mostrar(inicial)
        self.grab_set()
        self.focus_set()

    def _abrir_no(self, _e=None):
        no = self.arvore.focus()
        filhos = self.arvore.get_children(no)
        if len(filhos) == 1 and self.arvore.item(filhos[0], "text") == "…":
            self.arvore.delete(filhos[0])
            pasta = self.caminhos[no]
            subs = self.Y.subpastas(pasta)
            if not subs:
                self.arvore.insert(no, "end", text="(sem subpastas)")
            for nome in subs:
                f = self.arvore.insert(no, "end", text=nome)
                self.caminhos[f] = os.path.join(pasta, nome)
                self.arvore.insert(f, "end", text="…")

    def _selecionado(self, _e=None):
        no = self.arvore.focus()
        if no in self.caminhos:
            self._mostrar(self.caminhos[no])

    def _mostrar(self, pasta: str):
        self.caminho.delete(0, "end")
        self.caminho.insert(0, pasta)
        n = self.Y.contar_media(pasta)
        self.info.configure(text=f"{n} ficheiro(s) de áudio/vídeo diretamente nesta pasta "
                                 "(as subpastas também são incluídas na conversão).")

    def _ir(self):
        p = self.caminho.get().strip().strip('"')
        if os.path.isdir(p):
            self._mostrar(p)
        else:
            self.info.configure(text=f"Não encontro a pasta: {p}")

    def _escolher(self):
        p = self.caminho.get().strip().strip('"')
        if not os.path.isdir(p):
            messagebox.showinfo("ytaudio", "Escolhe primeiro uma pasta na lista (ou escreve o caminho).", parent=self)
            return
        self.resultado = p
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ytaudio")
        self.minsize(860, 640)
        self.proc: subprocess.Popen | None = None
        self.fila: queue.Queue = queue.Queue()
        self.destino_real: str | None = None
        self.resultados: list[dict] = []
        self.opcoes: list[str] = []
        self.ultimo_cmd: list[str] = []
        self.relatorio: str | None = None
        self.resumo: list[str] = []
        self.a_ler_resumo = False
        self._construir()
        self._mudou_guardar()
        self._mudou_origem()
        self.after(100, self._ler_fila)
        self.protocol("WM_DELETE_WINDOW", self._fechar)

    # ───────── construção ─────────
    def _construir(self):
        p = {"padx": 8, "pady": 4}
        raiz = ttk.Frame(self, padding=10)
        raiz.pack(fill="both", expand=True)

        # 1. origem
        f1 = ttk.LabelFrame(raiz, text="1. De onde", padding=8)
        f1.pack(fill="x", **p)
        self.origem = tk.StringVar(value="link")
        for val, txt in [("link", "Link (vídeo, playlist, canal, Facebook…)"), ("pesquisa", "Pesquisar no YouTube"),
                         ("radio", "Top 40 Rádio Nova Era"), ("pasta", "Pasta do computador")]:
            ttk.Radiobutton(f1, text=txt, value=val, variable=self.origem,
                            command=self._mudou_origem).pack(side="left", padx=6)
        f1b = ttk.Frame(raiz)
        f1b.pack(fill="x", **p)
        self.lbl_entrada = ttk.Label(f1b, text="Link:", width=10)
        self.lbl_entrada.pack(side="left")
        self.entrada = ttk.Entry(f1b)
        self.entrada.pack(side="left", fill="x", expand=True)
        self.entrada.bind("<KeyRelease>", lambda e: self._detetar())
        self.entrada.bind("<Return>", lambda e: self._pesquisar() if self.origem.get() == "pesquisa" else None)
        self.bt_colar = ttk.Button(f1b, text="Colar", command=self._colar)
        self.bt_colar.pack(side="left", padx=4)
        self.bt_pesquisar = ttk.Button(f1b, text="Pesquisar", command=self._pesquisar)
        self.bt_navegar = ttk.Button(f1b, text="Escolher pasta…", command=self._navegar)
        self.geracao = 0
        self.lbl_tipo = ttk.Label(raiz, text="", foreground="#2a6")
        self.lbl_tipo.pack(anchor="w", padx=96)
        self.f_res = ttk.Frame(raiz)
        self.lista = tk.Listbox(self.f_res, selectmode="extended", height=6, activestyle="none")
        self.lista.pack(side="left", fill="x", expand=True)
        ttk.Label(self.f_res, text="Ctrl/Shift + clique\npara escolher vários").pack(side="left", padx=6)

        # 2. o que guardar
        f2 = ttk.LabelFrame(raiz, text="2. O que guardar", padding=8)
        f2.pack(fill="x", **p)
        self.guardar = tk.StringVar(value="audio")
        self.radios_guardar = {}
        for val, txt in [("audio", "Só o áudio"), ("video", "Vídeo (mp4)"), ("texto", "Só o texto")]:
            self.radios_guardar[val] = ttk.Radiobutton(f2, text=txt, value=val, variable=self.guardar,
                                                       command=self._mudou_guardar)
            self.radios_guardar[val].pack(side="left", padx=6)

        # 3. opções (mudam conforme o que se guarda)
        self.f3 = ttk.LabelFrame(raiz, text="3. Opções", padding=8)
        self.f3.pack(fill="x", **p)
        # áudio
        self.f_audio = ttk.Frame(self.f3)
        ttk.Label(self.f_audio, text="Formato:").grid(row=0, column=0, sticky="w")
        self.formato = ttk.Combobox(self.f_audio, state="readonly", width=26, values=[d for _, d in FORMATOS])
        self.formato.current(0)
        self.formato.grid(row=0, column=1, padx=6)
        self.formato.bind("<<ComboboxSelected>>", lambda e: self._mudou_formato())
        ttk.Label(self.f_audio, text="Qualidade:").grid(row=0, column=2, sticky="w")
        self.bitrate = ttk.Combobox(self.f_audio, state="readonly", width=8,
                                    values=["128K", "160K", "192K", "256K", "320K"])
        self.bitrate.set("192K")
        self.bitrate.grid(row=0, column=3, padx=6)
        # vídeo
        self.f_video = ttk.Frame(self.f3)
        ttk.Label(self.f_video, text="Resolução máxima:").grid(row=0, column=0, sticky="w")
        self.altura = ttk.Combobox(self.f_video, state="readonly", width=8,
                                   values=["2160", "1440", "1080", "720", "480", "360"])
        self.altura.set("1080")
        self.altura.grid(row=0, column=1, padx=6)
        # texto
        self.f_texto = ttk.Frame(self.f3)
        ttk.Label(self.f_texto, text="Como:").grid(row=0, column=0, sticky="w")
        self.estrategia = ttk.Combobox(self.f_texto, state="readonly", width=66, values=[e[2] for e in ESTRATEGIAS])
        self.estrategia.current(0)
        self.estrategia.grid(row=0, column=1, columnspan=4, sticky="w", padx=6, pady=2)
        ttk.Label(self.f_texto, text="Transcrição:").grid(row=1, column=0, sticky="w")
        self.motor = ttk.Combobox(self.f_texto, state="readonly", width=66, values=[m[1] for m in MOTORES])
        self.motor.current(0)
        self.motor.grid(row=1, column=1, columnspan=4, sticky="w", padx=6, pady=2)
        self.lbl_canal = ttk.Label(self.f_texto, text="Se for canal: máx.")
        self.lbl_canal.grid(row=2, column=0, sticky="w")
        self.limite = ttk.Entry(self.f_texto, width=7)
        self.limite.grid(row=2, column=1, sticky="w", padx=6)
        self.lbl_canal2 = ttk.Label(self.f_texto, text="vídeos (vazio = todos)   desde")
        self.lbl_canal2.grid(row=2, column=2, sticky="w")
        self.desde = ttk.Entry(self.f_texto, width=12)
        self.desde.grid(row=2, column=3, sticky="w", padx=6)
        self.lbl_canal3 = ttk.Label(self.f_texto, text="AAAA-MM-DD")
        self.lbl_canal3.grid(row=2, column=4, sticky="w")
        self.srt = tk.BooleanVar(value=False)
        self.descricao = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.f_texto, text="Guardar também .srt (com tempos)",
                        variable=self.srt).grid(row=3, column=1, columnspan=2, sticky="w", padx=6)
        self.cb_descricao = ttk.Checkbutton(self.f_texto, text="Incluir a descrição do vídeo", variable=self.descricao)
        self.cb_descricao.grid(row=3, column=3, columnspan=2, sticky="w")

        # 4. destino
        f4 = ttk.Frame(raiz)
        f4.pack(fill="x", **p)
        ttk.Label(f4, text="Guardar em:", width=10).pack(side="left")
        self.saida = ttk.Entry(f4)
        self.saida.pack(side="left", fill="x", expand=True)
        ttk.Button(f4, text="Escolher…", command=self._escolher_pasta).pack(side="left", padx=4)
        self.lbl_saida = ttk.Label(raiz, text="", foreground="#777")
        self.lbl_saida.pack(anchor="w", padx=96)
        self.ao_lado = tk.BooleanVar(value=False)
        self.cb_ao_lado = ttk.Checkbutton(raiz, text="Guardar o resultado ao lado de cada ficheiro original "
                                                     "(em vez de «Guardar em»)",
                                          variable=self.ao_lado, command=self._mudou_guardar)
        self.depois_lado = self.lbl_saida

        # velocidade: por quantos IPs (vias) repartir os pedidos ao YouTube
        self.f_vel = ttk.Frame(raiz)
        self.f_vel.pack(fill="x", **p)
        ttk.Label(self.f_vel, text="Velocidade:", width=10).pack(side="left")
        self.velocidade = ttk.Combobox(self.f_vel, state="readonly", width=52, values=[v[1] for v in VELOCIDADES])
        self.velocidade.current(0)
        self.velocidade.pack(side="left")
        ttk.Button(self.f_vel, text="Testar vias", command=self._testar_vias).pack(side="left", padx=6)
        self.lbl_vias = ttk.Label(raiz, text="Cada via é um IP; o YouTube limita os pedidos por IP e cada via vai ao "
                                             "seu ritmo. «Testar vias» mostra quais aceita.", foreground="#777")
        self.lbl_vias.pack(anchor="w", padx=96)

        # botões
        fb = ttk.Frame(raiz)
        fb.pack(fill="x", **p)
        self.fb = fb
        self.bt_comecar = ttk.Button(fb, text="▶  Começar", command=self._comecar)
        self.bt_comecar.pack(side="left")
        self.bt_parar = ttk.Button(fb, text="■  Parar", command=self._parar, state="disabled")
        self.bt_parar.pack(side="left", padx=6)
        self.bt_abrir = ttk.Button(fb, text="Abrir pasta", command=self._abrir_pasta)
        self.bt_abrir.pack(side="left", padx=6)
        self.bt_erros = ttk.Button(fb, text="Ver erros", command=self._mostrar_erros, state="disabled")
        self.bt_erros.pack(side="left")
        ttk.Button(fb, text="Chave Groq…", command=self._chave_groq).pack(side="right")
        self.lbl_groq = ttk.Label(fb, text="")
        self.lbl_groq.pack(side="right", padx=6)
        self._mostrar_groq()
        ttk.Button(fb, text="Verificar instalação", command=self._diagnostico).pack(side="right", padx=6)

        # registo
        self.registo = scrolledtext.ScrolledText(raiz, height=14, wrap="word", state="disabled",
                                                 font=("Consolas", 9) if WINDOWS else ("monospace", 9))
        self.registo.pack(fill="both", expand=True, **p)
        self._escrever("Como usar:\n"
                       "  1. Cola um link (vídeo, playlist, @canal, Facebook…), escolhe «Pesquisar no YouTube»,\n"
                       "     ou «Pasta do computador» para tirar áudio, vídeo ou texto do que já tens no disco\n"
                       "     (também podes colar no campo Link o caminho de um ficheiro ou de uma pasta).\n"
                       "  2. Escolhe se queres o áudio, o vídeo ou só o texto.\n"
                       "  3. Carrega em «Começar». O progresso aparece aqui e no fim há um resumo.\n"
                       "  A «Velocidade» em Automático reparte os pedidos pela ligação direta e pelo ProtonVPN\n"
                       "     (dois IPs), cada um ao ritmo que o YouTube aceita.\n"
                       "  Os itens já feitos são saltados; se algo falhar, carrega outra vez em «Começar».\n", "ajuda")
        self.estado = ttk.Label(raiz, text="Pronto.", anchor="w")
        self.estado.pack(fill="x", padx=8)

    # ───────── reações ─────────
    def _mudou_origem(self):
        o = self.origem.get()
        self.bt_pesquisar.pack_forget()
        self.bt_navegar.pack_forget()
        self.f_res.pack_forget()
        self._modo_pasta(o == "pasta")
        if o == "pasta":
            self.entrada.configure(state="normal")
            self.lbl_entrada.configure(text="Pasta:")
            self.bt_navegar.pack(side="left", padx=4)
            self._detetar()
            return
        if o == "radio":
            self.entrada.configure(state="disabled")
            self.lbl_entrada.configure(text="")
            self.lbl_tipo.configure(text="Os 40 vídeos da semana em radionovaera.pt/40-mais")
            return
        self.entrada.configure(state="normal")
        if o == "pesquisa":
            self.lbl_entrada.configure(text="Pesquisar:")
            self.bt_pesquisar.pack(side="left", padx=4)
            self.f_res.pack(fill="x", padx=96, pady=2, after=self.lbl_tipo)
            self.lbl_tipo.configure(text="Escreve e carrega em Pesquisar; depois escolhe na lista.")
        else:
            self.lbl_entrada.configure(text="Link:")
            self._detetar()

    def _modo_pasta(self, ligado: bool):
        """Pastas do computador: áudio, vídeo ou texto como nos links; escondem-se só as opções que
        dependem do YouTube (limite e datas do canal, descrição do vídeo)."""
        mudou = getattr(self, "_pasta_ligada", None) != ligado
        self._pasta_ligada = ligado
        for w in (self.lbl_canal, self.limite, self.lbl_canal2, self.desde, self.lbl_canal3, self.cb_descricao):
            w.grid_remove() if ligado else w.grid()
        if ligado:          # ficheiros do computador: não há pedidos à internet, a velocidade não se aplica
            self.f_vel.pack_forget()
            self.lbl_vias.pack_forget()
        elif not self.f_vel.winfo_manager():
            self.f_vel.pack(fill="x", padx=8, pady=4, before=self.fb)
            self.lbl_vias.pack(anchor="w", padx=96, before=self.fb)
        if mudou:
            self.estrategia.configure(values=[e[2] for e in (ESTRATEGIAS_PASTA if ligado else ESTRATEGIAS)])
            self.estrategia.current(0)
        self._atualizar_lado()

    def _local(self) -> bool:
        """A origem é do computador (pasta escolhida, ou caminhos colados no campo Link)?"""
        o = self.origem.get()
        return o == "pasta" or (o == "link" and tem_local(self.entrada.get()))

    def _atualizar_lado(self):
        if self._local():
            self.cb_ao_lado.pack(anchor="w", padx=96, after=self.depois_lado)
        else:
            self.cb_ao_lado.pack_forget()
        self._mudou_guardar()

    def _navegar(self):
        jan = EscolherPasta(self, self.entrada.get().strip())
        self.wait_window(jan)
        if jan.resultado:
            self.entrada.delete(0, "end")
            self.entrada.insert(0, jan.resultado)
            self._detetar()

    def _contar(self, pasta: str, geracao: int):
        Y = yta()
        n, tam = 0, 0
        for d, ps, fs in os.walk(pasta, onerror=lambda e: None):
            if geracao != self.geracao:
                return
            ps[:] = [x for x in ps if x.lower() not in Y.IGNORAR_PASTAS and not x.startswith((".", "$"))]
            for f in fs:
                if os.path.splitext(f)[1].lower() in Y.EXT_MEDIA:
                    n += 1
                    try:
                        tam += os.path.getsize(os.path.join(d, f))
                    except OSError:
                        pass
                    if n % 100 == 0:
                        self.fila.put(("contagem", (geracao, n, tam, False)))
        self.fila.put(("contagem", (geracao, n, tam, True)))

    def _detetar(self):
        if self.origem.get() == "pasta":
            pasta = self.entrada.get().strip().strip('"')
            self.geracao += 1
            if not pasta:
                self.lbl_tipo.configure(text="Carrega em «Escolher pasta…» e navega a partir dos discos.")
            elif not os.path.isdir(pasta):
                self.lbl_tipo.configure(text="→ essa pasta não existe")
            else:
                self.lbl_tipo.configure(text="→ a contar os ficheiros de áudio/vídeo…")
                threading.Thread(target=self._contar, args=(pasta, self.geracao), daemon=True).start()
            return
        if self.origem.get() == "link":
            t = tipo_link(self.entrada.get())
            self.lbl_tipo.configure(text=f"→ {t}" if t else "Cola um link (vídeo, playlist, @canal, Facebook) ou o "
                                                             "caminho de um ficheiro/pasta. Vários: separa com espaços.")
            self._atualizar_lado()

    def _mudou_guardar(self):
        for f in (self.f_audio, self.f_video, self.f_texto):
            f.pack_forget()
        g = self.guardar.get()
        {"audio": self.f_audio, "video": self.f_video, "texto": self.f_texto}[g].pack(fill="x")
        self._mudou_formato()
        omissao = {"audio": "Música\\YouTube", "video": "Vídeos\\YouTube", "texto": "Documentos\\YouTube-Textos"}[g]
        if hasattr(self, "cb_ao_lado") and self.ao_lado.get() and self._local():
            self.lbl_saida.configure(text="Os ficheiros do computador ficam ao lado do original; «Guardar em» "
                                          "só conta para os links da internet.")
        else:
            self.lbl_saida.configure(text=f"Vazio = {omissao}" if WINDOWS else "Vazio = pasta por omissão")

    def _mudou_formato(self):
        chave = FORMATOS[self.formato.current()][0]
        self.bitrate.configure(state="readonly" if chave in COM_BITRATE else "disabled")

    def _colar(self):
        try:
            t = self.clipboard_get().strip()
        except tk.TclError:
            return
        self.entrada.delete(0, "end")
        self.entrada.insert(0, t)
        self._detetar()

    def _escolher_pasta(self):
        d = filedialog.askdirectory(title="Pasta de destino")
        if d:
            self.saida.delete(0, "end")
            self.saida.insert(0, d)

    # ───────── pesquisa (dentro da janela, para poder escolher) ─────────
    def _pesquisar(self):
        q = self.entrada.get().strip()
        if not q:
            return
        self.estado.configure(text=f"A pesquisar «{q}»…")
        self.lista.delete(0, "end")
        self.resultados = []

        def tarefa():
            try:
                import yt_dlp
                with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True}) as ydl:
                    info = ydl.extract_info(f"ytsearch15:{q}", download=False) or {}
                self.fila.put(("resultados", [e for e in info.get("entries") or [] if e]))
            except Exception as ex:  # noqa: BLE001
                self.fila.put(("erro_pesquisa", str(ex)))
        threading.Thread(target=tarefa, daemon=True).start()

    def _mostrar_resultados(self, res):
        self.resultados = res
        for e in res:
            d = int(e.get("duration") or 0)
            dur = f"{d // 60}:{d % 60:02d}" if d else "--:--"
            self.lista.insert("end", f"{dur:>6}  {(e.get('title') or '?')[:70]}  ·  {e.get('channel') or ''}")
        if res:
            self.lista.selection_set(0)
        self.estado.configure(text=f"{len(res)} resultados. Escolhe e carrega em Começar.")

    # ───────── execução ─────────
    def _comando(self) -> list[str] | None:
        a = [PY, "-u", str(SCRIPT)]
        o, g = self.origem.get(), self.guardar.get()
        if o == "radio":
            a += ["-r"]
        elif o == "pasta":
            pasta = self.entrada.get().strip().strip('"')
            if not os.path.isdir(pasta):
                messagebox.showinfo("ytaudio", "Escolhe primeiro uma pasta («Escolher pasta…»).")
                return None
            a += ["--pasta", pasta]
        elif o == "pesquisa":
            sel = self.lista.curselection()
            if not sel:
                messagebox.showinfo("ytaudio", "Pesquisa primeiro e escolhe pelo menos um resultado.")
                return None
            urls = [f"https://www.youtube.com/watch?v={self.resultados[i]['id']}" for i in sel]
            f = Path(tempfile.gettempdir()) / f"ytaudio-escolha-{os.getpid()}.txt"
            f.write_text("\n".join(urls) + "\n", encoding="utf-8")
            a += ["--ficheiro", str(f)]
        else:
            links = yta().partir_entradas(self.entrada.get())
            if not links:
                messagebox.showinfo("ytaudio", "Cola um link, ou o caminho de um ficheiro ou pasta, primeiro.")
                return None
            a += ["-u", *links, "--selecao", "t"]
        n_fonte = len(a)
        a += {"audio": ["--audio"], "video": ["--video"], "texto": ["--texto"]}[g]
        if self.ao_lado.get() and self._local():
            a += ["--ao-lado"]
        if g == "audio":
            fmt = FORMATOS[self.formato.current()][0]
            a += ["-f", fmt] + (["-q", self.bitrate.get()] if fmt in COM_BITRATE else [])
        elif g == "video":
            a += ["--altura", self.altura.get()]
        else:
            est, auto, _ = (ESTRATEGIAS_PASTA if o == "pasta" else ESTRATEGIAS)[self.estrategia.current()]
            a += ["--estrategia", est, "--motor", MOTORES[self.motor.current()][0]]
            if auto:
                a += ["--legendas-auto"]
            if self.srt.get():
                a += ["--srt"]
            if self.descricao.get() and o != "pasta":
                a += ["--descricao"]
            if self.limite.get().strip().isdigit():
                a += ["--limite", self.limite.get().strip()]
            if d := self.desde.get().strip():
                if not re.fullmatch(r"\d{4}-?\d{2}-?\d{2}", d):
                    messagebox.showerror("ytaudio", "A data «desde» tem de ser AAAA-MM-DD.")
                    return None
                a += ["--desde", d]
        if s := self.saida.get().strip():
            a += ["-o", s]
        if o != "pasta":
            a += {"auto": ["--vias", "auto"], "direta": ["--vias", "direta", "-j", "2"],
                  "um": ["--vias", "direta", "-j", "1"]}[VELOCIDADES[self.velocidade.current()][0]]
        self.opcoes = a[n_fonte:]          # para «Repetir os que falharam»
        self.ultimo_cmd = list(a)
        return a

    def _correr(self, args: list[str], titulo: str):
        if self.proc:
            return
        self._escrever(f"\n▶ {titulo}\n", "titulo")
        self.relatorio, self.resumo, self.a_ler_resumo = None, [], False
        self.parado = False
        self.bt_erros.configure(state="disabled")
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", HF_HUB_DISABLE_SYMLINKS_WARNING="1")
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, env=env, creationflags=SEM_JANELA)
        except OSError as ex:
            self._escrever(f"Não consegui arrancar: {ex}\n")
            return
        self.bt_comecar.configure(state="disabled")
        self.bt_parar.configure(state="normal")
        self.estado.configure(text="A trabalhar…")
        try:   # registo bruto do último trabalho (diagnóstico)
            self.log = open(Path(tempfile.gettempdir()) / "ytaudio-ultimo-registo.txt", "w", encoding="utf-8")
            self.log.write("CMD: " + repr(args) + "\n")
        except OSError:
            self.log = None
        threading.Thread(target=self._bombear, args=(self.proc,), daemon=True).start()

    def _bombear(self, proc: subprocess.Popen):
        """Lê a saída aos bocados: linhas acabadas em \\n vão para o registo; as acabadas em \\r
        (barras de progresso) só atualizam a linha de estado."""
        resto = ""
        while True:
            bloco = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
            if not bloco:
                break
            resto += bloco.decode("utf-8", "replace")
            # Windows: as linhas chegam como \r\n (ou \r\r\n); só um \r sozinho é barra de progresso
            resto = re.sub(r"\r+\n", "\n", resto)
            guardado = ""
            if resto.endswith("\r"):          # pode ser o início de um \r\n que chega no bloco seguinte
                resto, guardado = resto.rstrip("\r"), "\r"
            if getattr(self, "log", None):
                self.log.write(bloco.decode("utf-8", "replace")); self.log.flush()
            while True:
                m = re.search(r"[\r\n]", resto)
                if not m:
                    break
                linha, sep, resto = resto[:m.start()], resto[m.start()], resto[m.end():]
                if sep == "\r":
                    if linha.strip():
                        self.fila.put(("estado", linha.strip()))
                else:
                    self.fila.put(("linha", linha + "\n"))
            resto += guardado
        if resto:
            self.fila.put(("linha", resto + "\n"))
        codigo = proc.wait()
        if getattr(self, "log", None):
            self.log.write(f"\nCODIGO: {codigo}\n"); self.log.close(); self.log = None
        self.fila.put(("fim", codigo))

    def _ler_fila(self):
        try:
            while True:
                tipo, valor = self.fila.get_nowait()
                if tipo == "linha":
                    tag = "erro" if (("✗" in valor and "com erro: 0" not in valor)
                                     or valor.startswith(("Erro", "ERROR", "Traceback"))
                                     or "⚠" in valor) else "ok" if "✓" in valor else None
                    self._escrever(valor, tag)
                    if valor.startswith("RELATÓRIO"):
                        self.a_ler_resumo = True
                    if self.a_ler_resumo and not valor.startswith("═"):
                        self.resumo.append(valor.rstrip())
                    if m := re.search(r"Relatório guardado em: (.+?)\s*$", valor):
                        self.relatorio = m.group(1)
                    if m := re.match(r"VIAS: (\d+) em uso: (.+?)\s*$", valor):
                        n = int(m.group(1))
                        self.lbl_vias.configure(
                            text=f"{n} via{'s' if n > 1 else ''} em uso: {m.group(2)}"
                                 + ("" if n > 1 else "  (só uma: carrega em «Testar vias» para ver porquê)"),
                            foreground="#2a6" if n > 1 else "#c60")
                    if m := re.search(r"destino (.+?)\s*$", valor):
                        self.destino_real = (self._primeiro_local() if "ao lado de cada ficheiro" in m.group(1)
                                             else m.group(1))
                    if m := re.search(r"(?:Relatório guardado em|pasta): (.+?)(?:\s{2,}|\s*$)", valor):
                        self.destino_real = self.destino_real or str(Path(m.group(1)).parent)
                elif tipo == "estado":
                    self.estado.configure(text=valor[:150])
                elif tipo == "contagem":
                    g, n, tam, fim = valor
                    if g == self.geracao:
                        self.lbl_tipo.configure(
                            text=f"→ {n} ficheiro(s) de áudio/vídeo ({tam / 1e9:.1f} GB) nesta pasta e subpastas"
                                 + ("" if fim else " … a contar"))
                elif tipo == "resultados":
                    self._mostrar_resultados(valor)
                elif tipo == "erro_pesquisa":
                    self.estado.configure(text="A pesquisa falhou.")
                    self._escrever(f"Pesquisa falhou: {valor}\n")
                elif tipo == "fim":
                    self.proc = None
                    self.bt_comecar.configure(state="normal")
                    self.bt_parar.configure(state="disabled")
                    self._terminou(valor)
        except queue.Empty:
            pass
        self.after(100, self._ler_fila)

    def _terminou(self, codigo: int):
        if getattr(self, "parado", False):
            self.estado.configure(text="Parado. O que já tinha terminado ficou guardado.")
            self._escrever("■ Parado a pedido.\n")
            return
        if codigo == 0:
            self.estado.configure(text="Terminado sem erros.")
            return
        if self.relatorio or self.resumo:
            n = next((m.group(1) for l in self.resumo if (m := re.search(r"com erro: (\d+)", l))), "?")
            self.estado.configure(text=f"Terminado com {n} erro(s). Carrega em «Ver erros».")
            self.bt_erros.configure(state="normal")
            self._mostrar_erros()
            return
        # saiu antes de haver relatório (link inválido, falta de motor…): mostra a última mensagem
        texto = self.registo.get("1.0", "end").strip().splitlines()
        ultima = next((l for l in reversed(texto) if l.strip() and not l.startswith("▶")), "")
        self.estado.configure(text=f"Parou com erro: {ultima[:140]}" if codigo == 1 else f"Parado (código {codigo}).")
        if codigo == 1 and ultima:
            messagebox.showerror("ytaudio", f"Não foi possível continuar:\n\n{ultima}")

    def _mostrar_erros(self):
        jan = tk.Toplevel(self)
        jan.title("ytaudio: erros")
        jan.geometry("760x420")
        txt = scrolledtext.ScrolledText(jan, wrap="word", font=self.registo.cget("font"))
        txt.pack(fill="both", expand=True, padx=8, pady=8)
        txt.insert("end", "\n".join(self.resumo) or "Sem resumo.")
        txt.configure(state="disabled")
        fb = ttk.Frame(jan)
        fb.pack(fill="x", padx=8, pady=(0, 8))
        if self.relatorio and Path(self.relatorio).exists():
            ttk.Button(fb, text="Abrir o ficheiro do relatório",
                       command=lambda: self._abrir(self.relatorio)).pack(side="left")
            ttk.Button(fb, text="Repetir os que falharam", command=lambda: (jan.destroy(), self._repetir())
                       ).pack(side="left", padx=6)
        ttk.Button(fb, text="Fechar", command=jan.destroy).pack(side="right")

    def _repetir(self):
        if "--pasta" in self.ultimo_cmd:      # pastas: correr de novo a mesma pasta (os feitos são saltados)
            self._correr(self.ultimo_cmd, "A repetir os que falharam")
        elif self.relatorio:
            self._correr([PY, "-u", str(SCRIPT), "--ficheiro", self.relatorio, *self.opcoes],
                         "A repetir os que falharam")

    @staticmethod
    def _abrir(caminho: str):
        if WINDOWS:
            os.startfile(caminho)  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", caminho])

    def _escrever(self, texto: str, tag: str | None = None):
        self.registo.configure(state="normal")
        self.registo.insert("end", texto, tag or ())
        self.registo.tag_configure("titulo", foreground="#06c")
        self.registo.tag_configure("ajuda", foreground="#666")
        self.registo.tag_configure("erro", foreground="#c00")
        self.registo.tag_configure("ok", foreground="#080")
        self.registo.see("end")
        self.registo.configure(state="disabled")

    def _comecar(self):
        if args := self._comando():
            self._correr(args, "A começar")

    def _parar(self):
        if self.proc and messagebox.askyesno("ytaudio", "Parar agora? O que já terminou fica guardado, "
                                                         "e na próxima vez os itens feitos são saltados."):
            self.parado = True
            self.proc.terminate()

    def _testar_vias(self):
        if self.proc:
            messagebox.showinfo("ytaudio", "Espera que o trabalho em curso termine (ou carrega em Parar).")
            return
        self.lbl_vias.configure(text="A testar as vias…", foreground="#777")
        self._correr([PY, "-u", str(SCRIPT), "--testar-vias"], "Testar vias")

    def _diagnostico(self):
        self._correr([PY, "-u", str(SCRIPT), "--diagnostico"], "Verificar instalação")

    def _primeiro_local(self) -> str | None:
        Y = yta()
        for x in Y.partir_entradas(self.entrada.get()):
            if p := Y.caminho_local(x):
                return str(p if p.is_dir() else p.parent)
        return None

    def _abrir_pasta(self):
        alvo = self.destino_real if (self.ao_lado.get() and self._local()) else \
            (self.saida.get().strip() or self.destino_real)
        if not alvo or not Path(alvo).exists():
            messagebox.showinfo("ytaudio", "A pasta aparece depois do primeiro download (ou escolhe uma em «Guardar em»).")
            return
        if WINDOWS:
            os.startfile(alvo)  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", alvo])

    def _mostrar_groq(self):
        k = chave_groq()
        self.lbl_groq.configure(text=f"Groq: chave {mascarar(k)} ✓" if k else "Groq: sem chave",
                                foreground="#2a6" if k else "#c60")

    def _chave_groq(self):
        k_atual = chave_groq()
        atual = f"já está definida ({mascarar(k_atual)}). Para a manter, carrega em Cancelar." if k_atual \
            else "ainda não está definida."
        k = simpledialog.askstring(
            "Chave Groq", f"A chave {atual}\n\nPara pôr outra: cria-a em https://console.groq.com/keys "
                          "(gratuita, não pede cartão) e cola-a aqui:", parent=self)
        if not k or not k.strip():
            return
        os.environ["GROQ_API_KEY"] = k.strip()
        if WINDOWS:
            subprocess.run(["setx", "GROQ_API_KEY", k.strip()], capture_output=True, creationflags=SEM_JANELA)
        self._mostrar_groq()
        messagebox.showinfo("ytaudio", "Chave guardada." + ("" if WINDOWS else
                            " Neste sistema vale só até fechares a janela; define GROQ_API_KEY no ~/.bashrc."))

    def _fechar(self):
        if self.proc:
            if not messagebox.askyesno("ytaudio", "Ainda está a trabalhar. Parar e fechar?"):
                return
            self.proc.terminate()
        self.destroy()


def main():
    if WINDOWS:
        try:   # letra nítida em ecrãs com escala (125%, 150%…)
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
