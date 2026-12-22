# ytaudio

> Descarrega o áudio, o vídeo ou só o texto de vídeos do YouTube e de outros sites, e faz o mesmo com ficheiros que já estão no disco, a partir de uma janela simples ou da linha de comandos.

**English summary:** ytaudio is a Python tool (CLI plus a small Tkinter window) built on yt-dlp and ffmpeg. It saves audio, video or just the spoken text of YouTube videos, playlists and whole channels, using the author's subtitles when they exist and Whisper transcription (Groq API or local faster-whisper) when they do not. It runs on Windows and Linux, treats local media folders the same way as links, and paces requests per outgoing IP to stay inside YouTube's rate limits.

## Porquê

O projeto nasceu em novembro de 2026 num PC com Ubuntu, com um pedido simples: indicar um género musical, o nome de uma música ou uma playlist e ficar só com o áudio, no formato e bitrate escolhidos, gastando o mínimo de dados (a ligação à internet de casa é o hotspot de um telemóvel).

Três situações reais foram alargando o âmbito:

- **Música para o carro.** A primeira coleção foi gravada numa pen USB e o autorrádio original de um Dacia Sandero II só tocava uma música em 575. As outras 574 estavam em Opus, o formato que o YouTube entrega quando se pede "o melhor áudio", e o rádio ignora-o sem dar erro. A única que tocava era um `.m4a` (AAC). Daí a escolha explícita de formato e a tabela "qual escolher" mais abaixo.
- **Texto de canais inteiros.** O objetivo seguinte foi ler em vez de ver: passar a texto, em português, todos os vídeos de um canal, para pesquisa e para alimentar outras ferramentas. Isto obrigou a portar o script para Windows, a ir buscar legendas e a transcrever o que não as tem.
- **Usar sem saber comandos.** A versão de linha de comandos resolvia o problema mas não cumpria um requisito inicial: uma interface mínima, utilizável sem conhecer parâmetros. O programa passou a abrir uma janela quando é chamado sem argumentos.

## O que faz

- **Origens:** pesquisa de uma música, género musical (playlists ou faixas soltas), playlist, canal completo do YouTube, links de qualquer site suportado pelo yt-dlp (Facebook, Instagram, Vimeo, TikTok e outros), o top 40 da Rádio Nova Era (lido da página `radionovaera.pt/40-mais`), um ficheiro com links, e ficheiros ou pastas do computador (com subpastas).
- **Saídas:** só o áudio (original sem reconversão, Opus, M4A, MP3, FLAC ou WAV), vídeo MP4 (H.264/AAC até uma altura máxima) ou só o texto.
- **Texto com três fontes, por esta ordem:** legendas do autor em português; opcionalmente, legendas automáticas do YouTube na língua original do vídeo; transcrição do áudio. Grava um `.txt` por vídeo, um `.srt` opcional e um índice `_textos.jsonl` por canal.
- **Dois motores de transcrição:** Groq (Whisper large-v3 na nuvem, com chave gratuita) e faster-whisper local (GPU NVIDIA ou CPU). Em modo automático usa o Groq e passa ao motor local quando a quota acaba ou quando a rede recusa o pedido.
- **Ficheiros locais tratados como links:** extrai ou converte áudio, cria MP4 compatível e transcreve, com cópia direta sempre que o codec já serve.
- **Ritmo por IP ("vias"):** limita o número de pedidos por endereço de saída, faz pausa quando o YouTube responde com limite de pedidos e pode repartir o trabalho por mais do que um IP (ligação direta, VPN, proxies indicados).
- **Não repete trabalho:** histórico de downloads, reconhecimento do que já foi transcrito e ficheiros locais já convertidos são saltados.
- **Relatório de erros:** no fim agrupa as falhas por causa provável, com uma sugestão para cada uma, e grava um ficheiro que serve de entrada para repetir só o que falhou.
- **Janela simples:** três passos (de onde, o que guardar, começar), com deteção do que foi colado, pesquisa com escolha de resultados, navegador de pastas a partir dos discos, registo colorido e botão para repetir os que falharam.
- **Diagnóstico:** `ytaudio --diagnostico` mostra versões instaladas, GPU, e testa a chave Groq distinguindo chave inválida de bloqueio de rede.

## Como funciona

```mermaid
flowchart LR
    GUI["ytaudio_gui.pyw<br>janela Tkinter"] -->|monta o comando, lê a saída| CLI["ytaudio.py"]
    CLI --> L["Origem transformada em itens<br>música, género, playlist, canal,<br>link, rádio, ficheiro, pasta"]
    L --> E["Executor<br>fila, paralelo e vias"]
    E -->|links| Y["yt-dlp"]
    E -->|ficheiros locais| F["ffmpeg e ffprobe"]
    E -->|modo texto| T["legendas ou transcrição<br>Groq ou faster-whisper"]
    E --> R["relatório final<br>e ficheiro para repetir"]
    E -.->|via VPN, só Windows| P["ytaudio_ponte.py"]
```

**Um motor, duas caras.** Toda a lógica está em `ytaudio.py`. A janela (`ytaudio_gui.pyw`) não descarrega nada: monta o comando equivalente, corre-o como processo separado e mostra a saída. Linhas terminadas em mudança de linha vão para o registo; as barras de progresso (terminadas em retorno de carro) só atualizam a linha de estado. A janela importa o próprio `ytaudio.py` para saber que discos, pastas e extensões existem, para haver uma só fonte de verdade.

**Primeiro a lista, depois o trabalho.** Cada modo começa por resolver a origem numa lista de itens individuais (pedidos "flat" ao yt-dlp, só metadados, poucos KB). Só depois se descarrega, o que permite paralelo, seleção (`1-20`, `1,5,9`, `t`), repetição de falhas e relatório por item.

**Poupar dados.** No áudio pede-se só a stream de áudio. Para transcrever descarrega-se um áudio pequeno (Opus até cerca de 80 kbps), suficiente porque o modelo trabalha a 16 kHz mono. Para o Groq o áudio é reconvertido para Opus mono 16 kHz a 32 kbps e cortado em partes quando passa o limite de tamanho por pedido.

**Texto.** Para cada vídeo: (1) legendas do autor em pt-PT, pt ou pt-BR; (2) se permitido, legendas automáticas, mas só as da língua original do vídeo (as outras são traduções automáticas); (3) transcrição. Se o pedido de legendas for recusado por limite de pedidos, o item tenta outra via ou passa à transcrição. Os segmentos são limpos de frases que o Whisper costuma inventar em silêncio (créditos de legendagem, "obrigado por assistir") e juntos em parágrafos por pausas e pontuação.

**Transcrição local.** O áudio é descodificado com o ffmpeg para PCM 16 kHz e entregue ao faster-whisper já em memória. No CPU usa `large-v3-turbo` em int8 com filtro de voz (VAD); com GPU NVIDIA usa `large-v3` em float16 e inferência em lote. No Windows, as bibliotecas CUDA instaladas por pip são acrescentadas ao caminho de DLL em tempo de execução.

**Vias.** O limite que conta no YouTube é por IP. Cada via (um IP de saída) tem dois lugares em simultâneo e um "balde de fichas": 15 itens de seguida e depois um a cada 12 segundos (300 por hora). Se uma via recebe um erro de limite de pedidos, fica 15 minutos em pausa e volta mais lenta. Se recebe o pedido de verificação anti-bot, deixa de ser usada nesse trabalho (não há tentativa de contornar a verificação). O item afetado volta à fila e segue por outra via, até três tentativas.

**Ponte para a VPN (Windows).** `ytaudio_ponte.py` é um proxy HTTP local com cerca de 140 linhas, só para túneis CONNECT. Existe por causa de um conflito concreto: com a VPN sempre ligada (ProtonVPN, no caso do autor; é com esse nome que a via aparece na janela), o Groq recusa os pedidos (403), por isso o `python.exe` do programa fica excluído do túnel no split tunneling da VPN. O `pythonw.exe` não fica excluído. O ytaudio arranca a ponte no `pythonw.exe`, e tudo o que passa por ela sai pela VPN, com outro IP: uma segunda via sem instalar nada. A ponte só escuta em `127.0.0.1`, numa porta livre escolhida no arranque, só abre túneis para as portas 443 e 80, recusa destinos em redes privadas e termina sozinha quando o processo que a lançou acaba.

**Ficheiros locais.** O `ffprobe` diz que codecs existem. Áudio: se o codec já serve para o formato pedido é cópia direta (sem perdas e quase instantânea), senão converte. Vídeo: se já for H.264 dentro da altura máxima copia a imagem e só converte o som; senão reconverte com libx264. A conversão escreve num ficheiro temporário e só no fim lhe dá o nome final, para um corte a meio não deixar um ficheiro com ar de terminado.

**Lançador em Windows.** Um `ytaudio.cmd` partia os links do YouTube no `&` (por exemplo `watch?v=ID&t=227s`). O instalador gera um pequeno pacote Python com pontos de entrada e deixa o pip criar executáveis verdadeiros (`ytaudio.exe` e `ytaudio-gui.exe`).

## Hardware e requisitos

Onde foi feito e usado:

- PC com Ubuntu (versão "resolute", Python 3.14 do sistema), onde nasceu a versão só de áudio.
- PC com Windows 11, sem placa NVIDIA. No primeiro diagnóstico: Python 3.12.10, yt-dlp 2026.11.23, ffmpeg 8.1, Node como motor de JavaScript, faster-whisper 1.2.1 em CPU.
- Ligação à internet por hotspot de telemóvel, e VPN comercial com split tunneling no Windows.
- Autorrádio original de um Dacia Sandero II como destino da música (lê MP3 e AAC em `.m4a`, não lê Opus).

Dependências:

| Componente | Para quê | Notas |
|---|---|---|
| Python 3.10 ou superior | tudo | o instalador de Windows procura 3.10 a 3.13 e instala o 3.12 se faltar |
| yt-dlp | listagens, downloads, legendas | instalado e atualizado pelo instalador (`yt-dlp[default]`) |
| ffmpeg e ffprobe | conversões, sondagem, áudio para transcrever | no PATH |
| deno ou node | o YouTube exige um motor de JavaScript | o instalador de Windows instala o deno |
| faster-whisper | transcrição local | opcional; cerca de 300 MB mais o modelo (1,6 GB em CPU, 3 GB em GPU) |
| nvidia-cublas-cu12 e nvidia-cudnn-cu12 9.x | transcrição em GPU NVIDIA | opcional |
| Chave Groq | transcrição na nuvem | opcional, gratuita, variável `GROQ_API_KEY` |
| Tkinter | janela | vem com o Python em Windows; em Ubuntu é o pacote `python3-tk` |

## Instalação

### Windows 10 e 11

```bat
git clone https://github.com/stonedgelight/ytaudio.git
cd ytaudio
instalar.bat
```

`instalar.bat` corre o `install.ps1`, que faz cinco passos:

1. Procura um Python 3.10 a 3.13 que funcione (evitando o atalho falso da Microsoft Store) e, se não houver, instala o 3.12 com o `winget`.
2. Instala o ffmpeg e o deno com o `winget`, se faltarem.
3. Cria o ambiente virtual em `%LOCALAPPDATA%\ytaudio\venv` (fora de pastas sincronizadas com a nuvem, para não sincronizar gigabytes de bibliotecas) e instala ou atualiza o yt-dlp.
4. Pergunta se instala a transcrição local. Se detetar uma placa NVIDIA, pergunta pelo suporte de GPU. Pode descarregar já o modelo.
5. Cria os executáveis `ytaudio.exe` e `ytaudio-gui.exe` em `%LOCALAPPDATA%\ytaudio\bin`, acrescenta essa pasta ao PATH do utilizador, cria atalhos no Ambiente de Trabalho e no menu Iniciar, pergunta por uma chave Groq (opcional, guardada na variável de utilizador `GROQ_API_KEY`) e corre o diagnóstico.

Opções sem perguntas: `instalar.bat -Transcricao -GPU`, `instalar.bat -SemTranscricao`, `-SemGPU`. Com `-Nightly` instala a versão de teste do yt-dlp, onde as correções para mudanças do YouTube chegam primeiro.

Os executáveis apontam para a pasta de onde o instalador foi corrido. Se a pasta do projeto mudar de sítio, correr o instalador outra vez.

### Linux (Ubuntu)

```bash
git clone https://github.com/stonedgelight/ytaudio.git
cd ytaudio
./install.sh                 # áudio, vídeo e texto por legendas
./install.sh --transcricao   # acrescenta a transcrição local
```

O `install.sh` instala `ffmpeg` e `python3-venv` com o `apt` se faltarem (pede a password do `sudo` e avisa quando não há terminal interativo para a pedir), cria o ambiente em `.venv` dentro da pasta do projeto, instala o yt-dlp e cria o comando `~/.local/bin/ytaudio`. Com `--transcricao` instala o faster-whisper e, se existir `nvidia-smi`, as bibliotecas CUDA (o comando criado acerta o `LD_LIBRARY_PATH`). Avisa se não houver deno nem node.

Para a janela em Linux é preciso o Tkinter (`sudo apt install python3-tk`). Sem ele, `ytaudio` abre o menu em texto.

### Atualizar e desinstalar

Correr outra vez o instalador sempre que algo deixar de funcionar: o YouTube e o Facebook mudam muitas vezes e o yt-dlp acompanha. Os ficheiros descarregados e o histórico não são tocados.

Para desinstalar em Windows: apagar `%LOCALAPPDATA%\ytaudio` e retirar `...\ytaudio\bin` do PATH do utilizador. O modelo de transcrição fica em `%USERPROFILE%\.cache\huggingface`.

## Utilização

### Janela

Abrir o atalho **ytaudio**, ou escrever `ytaudio` sem argumentos.

1. **De onde:** colar um link (vídeo, playlist, `@canal`, Facebook, vários links separados por espaços) ou o caminho de um ficheiro ou pasta; pesquisar no YouTube e escolher nos resultados; top 40 da rádio; ou escolher uma pasta do computador num navegador que começa nos discos. A janela diz o que reconheceu.
2. **O que guardar:** só o áudio, vídeo (mp4) ou só o texto. As opções de cada escolha aparecem por baixo.
3. **Começar.** O progresso aparece no registo e no fim há um resumo. "Parar" interrompe; o que já terminou fica guardado e é saltado na vez seguinte.

O que a janela acrescenta à linha de comandos: deteção do tipo de entrada enquanto se escreve, escolha de vários resultados de pesquisa, navegador de pastas com contagem de ficheiros e tamanho, janela de erros com "Abrir o ficheiro do relatório" e "Repetir os que falharam", "Testar vias", "Verificar instalação", e um diálogo para guardar a chave Groq (mostrada sempre mascarada).

O que só existe na linha de comandos: modo género, seleção de faixas de uma playlist, SponsorBlock, cookies de browser, proxies, escolha de modelo, dispositivo, língua e vocabulário da transcrição.

### Linha de comandos

```bat
ytaudio                                         :: abre a janela
ytaudio --menu                                  :: menu em texto, sem janela
ytaudio -m "Amália Rodrigues Barco Negro"       :: pesquisa e escolha do resultado
ytaudio -g "bossa nova"                         :: género: playlist ou faixas soltas
ytaudio -p "https://www.youtube.com/playlist?list=..." -f mp3 -q 192K
ytaudio -r                                      :: top 40 da rádio
ytaudio -c @NomeDoCanal --texto --selecao t     :: texto de todos os vídeos de um canal
ytaudio -u "https://www.facebook.com/watch/?v=..." --video
ytaudio --pasta "D:\Aulas" --audio -f mp3       :: tirar o som de uma pasta de vídeos
ytaudio --ficheiro "caminho\relatorio-....txt"  :: repetir só os que falharam
ytaudio --diagnostico
ytaudio --testar-vias
```

**Modos (um de cada vez):**

| Opção | O que faz |
|---|---|
| `-m`, `--musica` | nome (pesquisa e escolha) ou link de uma música ou vídeo |
| `-g`, `--genero` | género musical: escolher uma playlist desse género ou as faixas mais relevantes (entre 1,5 e 10 minutos) |
| `-p`, `--playlist` | link de uma playlist, com seleção de faixas; um "Mix" automático é limitado às primeiras 50 |
| `-c`, `--canal` | canal do YouTube (`@nome`, nome ou link) |
| `-u`, `--url` | um ou mais links de qualquer site suportado, ou ficheiros e pastas do computador |
| `-r`, `--radio` | vídeos do top 40 publicados na página da Rádio Nova Era |
| `--ficheiro` | ficheiro com um link ou caminho por linha (por exemplo um relatório de erros) |
| `--pasta` | pasta do computador, com subpastas |
| `--diagnostico` | mostra o que está instalado e testa a chave Groq |
| `--testar-vias` | mostra os IPs de saída disponíveis e se o YouTube os aceita |
| `--menu` | menu interativo no terminal |

**O que guardar:** `--audio` (omissão nas músicas), `--video`, `-t` ou `--texto`. Nos modos canal, link e pasta, se nada for indicado, o programa pergunta.

**Opções gerais:**

| Opção | Significado |
|---|---|
| `-f`, `--formato` | `original`, `opus`, `m4a`, `mp3`, `flac`, `wav` |
| `-q`, `--qualidade` | bitrate (`128K` a `320K`) ou `0` para VBR máximo |
| `--altura` | altura máxima do vídeo (omissão 1080) |
| `-o`, `--saida` | pasta de destino |
| `-n`, `--resultados` | número de resultados nas pesquisas (omissão 10) |
| `--limite`, `--abas`, `--selecao`, `--desde` | canal: máximo de vídeos, abas a ler (`videos,shorts,streams`), seleção sem perguntar, só a partir de uma data (modo texto) |
| `-j`, `--paralelo` | itens em simultâneo (1 a 12) |
| `--vias direta\|auto` | `auto` reparte os pedidos pelos IPs disponíveis |
| `--proxy URL` | proxy ou túnel (`socks5h://`, `socks5://`, `http://`); repetível, cada um é uma via |
| `--sponsorblock` | corta partes não musicais dos videoclipes com dados do SponsorBlock |
| `--cookies BROWSER` | usa a sessão de um browser (em Windows, na prática só Firefox) |
| `--repetir` | ignora o histórico |
| `--ao-lado` | ficheiros locais: guarda o resultado junto do original |
| `--debug` | mostra o registo completo do yt-dlp |

**Opções do modo texto:**

| Opção | Significado |
|---|---|
| `--estrategia auto\|legendas\|transcrever` | legendas e depois transcrição (omissão); só legendas; só transcrição |
| `--legendas-auto` | aceita também as legendas automáticas do YouTube na língua original |
| `--lingua` | língua do texto (omissão `pt`; `auto` para detetar) |
| `--motor auto\|local\|groq` | motor de transcrição |
| `--modelo`, `--dispositivo`, `--precisao`, `--lote` | modelo local, `cpu` ou `cuda`, tipo de cálculo, tamanho do lote em GPU |
| `--groq-modelo` | `whisper-large-v3` ou `whisper-large-v3-turbo` |
| `--prompt` | vocabulário para ajudar na grafia de nomes e termos técnicos |
| `--srt`, `--descricao`, `--manter-audio` | grava também `.srt`; inclui a descrição do vídeo no `.txt`; guarda o áudio usado |

### Canal completo em texto, em duas passagens

A forma mais económica em dados é uma passagem só com legendas e outra a transcrever o que sobrou:

```bat
ytaudio -c @NomeDoCanal --texto --estrategia legendas --legendas-auto --selecao t
ytaudio --ficheiro "Documentos\YouTube-Textos\relatorio-....txt" --texto --estrategia transcrever
```

Resultado:

```
YouTube-Textos\
  Nome do Canal\
    2026-03-04 - Título do vídeo [ID].txt    cabeçalho (título, canal, data, duração, link, fonte) e texto em parágrafos
    2026-03-04 - Título do vídeo [ID].srt    só com --srt
    _textos.jsonl                            uma linha JSON por vídeo, com o texto completo e a descrição
```

O `_textos.jsonl` é o ficheiro para levar para outras ferramentas (pesquisa, resumo, base de conhecimento).

### Ficheiros e pastas do computador

| Guardar | Resultado |
|---|---|
| Só o áudio | Tira o som no formato escolhido. Em "original", e sempre que o som já está no formato pedido, é cópia direta. Os ficheiros que já são áudio nesse formato são saltados. |
| Vídeo (mp4) | MP4 H.264/AAC até à altura máxima. Copia a imagem quando já é H.264 dentro do limite. Os MP4 já compatíveis e os ficheiros só de áudio são saltados. |
| Só o texto | Usa as legendas ao lado do ficheiro com o mesmo nome (`aula.srt`, `aula.pt.vtt`); se não houver, transcreve. |

Por omissão o resultado vai para a pasta de destino, dentro de uma pasta com o nome da pasta de origem e com as mesmas subpastas. Com `--ao-lado` fica junto de cada original. Pastas de sistema, pastas escondidas e o que o próprio ytaudio já guardou são ignorados.

### Formatos de áudio: qual escolher

O YouTube serve o áudio com cerca de 160 kbps em Opus ou 128 kbps em AAC. Converter para um bitrate maior não melhora a qualidade, só o tamanho.

| Formato | Quando usar |
|---|---|
| `original` | cópia exata da melhor stream, sem perdas extra; quase sempre Opus |
| `m4a` | compatível com quase tudo, incluindo carros, e continua a ser cópia direta |
| `mp3` | leitores antigos que não aceitam outra coisa; 192K chega |
| `flac`, `wav` | só se um programa de edição o exigir |

### Resolução de problemas

- **Algo deixou de funcionar de um dia para o outro:** correr o instalador para atualizar o yt-dlp; se o YouTube continuar a responder 403, `instalar.bat -Nightly`.
- **"Sign in to confirm you're not a bot" ou erro 429:** demasiados pedidos a partir do mesmo IP. Esperar, ou usar `--vias auto`.
- **O Groq responde 403 "check your network settings":** é a ligação (VPN, proxy, país), não a chave. `ytaudio --diagnostico` compara a chave verdadeira com uma chave falsa para tirar a dúvida. Em modo automático o programa passa ao motor local.
- **Vídeos privados ou com restrição de idade:** `--cookies firefox`, com os riscos descritos em "Segurança e privacidade".

## Estrutura do repositório

```
ytaudio/
├── ytaudio.py          motor e linha de comandos (cerca de 2470 linhas)
├── ytaudio_gui.pyw     janela Tkinter; monta e corre comandos do ytaudio.py
├── ytaudio_ponte.py    ponte HTTP CONNECT local para a via da VPN (Windows)
├── install.ps1         instalador e atualizador para Windows
├── instalar.bat        duplo clique que corre o install.ps1
├── install.sh          instalador e atualizador para Linux
├── README.md
├── LICENSE
├── .gitattributes      fins de linha por tipo de ficheiro
└── .gitignore
```

## Objetivos e decisões

**Evolução em quatro versões:**

| Versão | Data | O que mudou | Porquê |
|---|---|---|---|
| 1. Linux, só áudio | 8 nov. 2026 | Menu e opções para música, género, playlist e top 40 da rádio; formato e bitrate; histórico; depois, no mesmo dia, paralelo (`-j`), `--proxy`, relatório de erros e `--ficheiro` | Pedido inicial: só o áudio, com poucos dados; depois, vontade de acelerar sem ser bloqueado |
| 2. Windows, janela e texto | 24 a 30 nov. 2026 | Instalador para Windows, pastas conhecidas do sistema, vídeo MP4, links de outros sites, canal completo, modo texto (legendas e transcrição com Groq ou local), diagnóstico, janela Tkinter, pasta local só para texto | Passar canais inteiros a texto num PC com Windows; requisito de interface mínima |
| 3. Ficheiros locais iguais a links | 5 dez. 2026 (manhã) | Pastas e ficheiros locais com as três saídas (áudio e vídeo com ffmpeg), caminhos colados no campo do link, listas mistas, "ao lado do original", diagnóstico do Groq que separa chave de rede | A pasta local só dava transcrição e colar um caminho dava erro, porque era tratado como link |
| 4. Vias | 5 dez. 2026 (tarde) | Ritmo por IP, teste de vias, ponte para a VPN, `--vias auto`, `--testar-vias`, itens que voltam à fila, `-j` até 12 | Tirar partido de uma VPN sempre ligada sem perder o Groq |

**Decisões que vale a pena conhecer:**

- **Sem conta do YouTube por omissão.** Usar a sessão de um browser só ajuda em conteúdo com restrição de idade ou privado, e traz risco para a conta.
- **Pesquisa no YouTube normal e não no YouTube Music.** A pesquisa do YouTube Music não trazia artista nem duração, e várias versões da mesma música ficavam impossíveis de distinguir.
- **Paralelo ganha pouco; o que demora são as pausas.** As pausas entre itens estão lá de propósito. Mais itens em simultâneo pelo mesmo IP só aproximam o bloqueio. Por isso a versão 4 mudou a pergunta de "quantos em simultâneo" para "quantos por IP e a que ritmo".
- **Legendas antes de transcrever.** São mais fiéis, instantâneas e não gastam dados. As legendas automáticas só contam na língua original.
- **Whisper com filtro de voz.** As notas de decisão do projeto registam que, em português europeu, o filtro de voz reduz bastante o erro, e que um modelo alternativo muito mais rápido foi descartado por errar mais em português.
- **Descodificar com o ffmpeg em vez do descodificador interno do faster-whisper.** O interno deixou de funcionar com uma versão nova de uma dependência (erro `unexpected keyword argument 'metadata_errors'`). Os testes iniciais tinham simulado o motor e não apanharam o erro; ficou a lição de testar o caminho real.
- **Três tentativas para obter o áudio a transcrever.** Quando o YouTube recusa a stream (403), tenta com a informação já extraída, com extração nova e com outro cliente e um formato de baixa resolução que costuma ser aceite.
- **A VPN como via é oportunista.** No teste feito no dia da implementação, o IP partilhado da VPN foi aceite só por momentos: bateu no limite logo nos primeiros pedidos e minutos depois já recebia o pedido de verificação anti-bot. Os itens voltaram à fila e foram concluídos pela ligação direta. O ganho certo é a ligação direta com dois itens em simultâneo e ritmo controlado. Usar vários IPs da VPN ao mesmo tempo foi avaliado e não implementado.

## Estado e limitações

Em uso pelo autor em Windows 11. Sem número de versão formal (o código identifica-se como `ytaudio/2`).

- Em uso real passou a texto cerca de 150 vídeos de três canais (a maioria por legendas automáticas na língua original, os restantes por legendas do autor ou transcrição) e uma pasta local com 69 ficheiros de áudio e vídeo.
- A ponte e a via da VPN só existem em Windows e pressupõem uma VPN com split tunneling por aplicação. Foram testadas com um único fornecedor.
- A transcrição em GPU está implementada mas o PC do autor não tem placa NVIDIA: esse caminho não foi exercitado em uso real.
- Em CPU a transcrição local é lenta (0,2 vezes o tempo real no único registo guardado, com clipes curtos). Medir com um vídeo antes de lançar um canal inteiro; o programa mostra a velocidade durante a transcrição.
- A janela em Linux foi testada num servidor gráfico virtual durante o desenvolvimento, não em uso diário.
- O extrator do Facebook é dos mais instáveis do yt-dlp. Não há listagem de "todos os vídeos de uma página".
- O modo da rádio depende da estrutura atual da página (dados embutidos num atributo `data-page`); se o site mudar, deixa de encontrar os vídeos.
- Não há testes automáticos no repositório.
- Os textos da interface e das mensagens estão em português.

## Próximos passos

- Evitar a primeira tentativa falhada de obter o áudio em cada vídeo, que gasta pedidos sem necessidade (identificado nas notas de decisão da versão 4).

## Uso responsável

O ytaudio é uma ferramenta de uso pessoal. Quem o usa é responsável pelo que descarrega e pelo que faz com o resultado.

- Os termos de utilização do YouTube, do Facebook e de outros sites limitam o descarregamento de conteúdo aos casos que eles próprios autorizam.
- Vídeos, músicas e legendas têm direitos de autor. Usar com conteúdo próprio, com conteúdo cuja licença o permita ou com autorização de quem o publicou.
- O texto transcrito de um vídeo continua a ser obra de quem o criou. Serve para consulta e estudo; não é para republicar.
- O controlo de ritmo existe para ficar dentro dos limites do serviço, não para os contornar: quando um IP recebe um pedido de verificação, o programa deixa de o usar.

O repositório não inclui nem distribui conteúdo de terceiros.

## Segurança e privacidade

- **Rede:** o programa fala com os sites de origem (através do yt-dlp), com a API do Groq quando esse motor é usado (o áudio a transcrever é enviado para os servidores do Groq) e, no teste de vias, com um serviço público de consulta de IP para saber por onde sai cada via.
- **Chave Groq:** fica na variável de ambiente `GROQ_API_KEY` do utilizador, nunca em ficheiros do projeto. É mostrada sempre mascarada.
- **Cookies:** `--cookies` lê a sessão de um browser. Só é necessário para conteúdo com restrição e há risco de a conta ser sinalizada; usar uma conta secundária.
- **Ponte local:** só aceita ligações de `127.0.0.1`, só abre túneis para as portas 443 e 80 e recusa destinos em redes privadas.
- **Instalador de Windows:** corre com `-ExecutionPolicy Bypass`, usa o `winget` (que pode pedir confirmação ao instalar programas), altera o PATH do utilizador e cria atalhos. Não precisa de ser corrido como administrador.
- **Fora do repositório, de propósito:** registos de execução, relatórios, histórico de downloads, textos transcritos, ficheiros de media e cópias de versões anteriores.

## Como foi feito

Desenvolvido pelo autor em sessões de trabalho com o Claude (Claude Code e claude.ai), a partir de necessidades concretas e testado com downloads e transcrições reais em Ubuntu e Windows 11.

## Licença

MIT. Dependências de terceiros (yt-dlp, ffmpeg, faster-whisper, deno e outras) mantêm as suas licenças e não são distribuídas neste repositório.

---
André Carmo · andrecarmo.pt
