"""ytaudio: ponte para o ProtonVPN (Windows).

Um proxy HTTP local, só para túneis CONNECT (HTTPS), que corre no pythonw.exe. No ProtonVPN, os python.exe
do ytaudio estão excluídos do túnel (o Groq recusa ligações pela VPN) e o pythonw.exe não: o que passa por
esta ponte sai pelo ProtonVPN, com outro IP. O ytaudio usa-a como mais uma via e reparte os pedidos ao
YouTube pelas vias, cada IP ao seu ritmo.

Uso interno (o ytaudio arranca-a e ela fecha-se sozinha quando o ytaudio termina):
    pythonw.exe ytaudio_ponte.py PORTA PID_DO_YTAUDIO
Só aceita ligações deste computador (127.0.0.1) e só abre túneis para a internet pública, portas 443 e 80.
"""
from __future__ import annotations

import ipaddress
import os
import re
import select
import socket
import sys
import threading
import time

PORTAS = {443, 80}
_PEDIDO = re.compile(r"^CONNECT\s+(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]+):(\d{1,5})\s+HTTP/1\.[01]$")


def ligar(host: str, porta: int, permitir_local: bool = False) -> socket.socket:
    """Liga ao destino (IPv4 primeiro), recusando endereços locais (localhost, rede de casa), salvo em testes."""
    erro: OSError = OSError(f"sem endereço para {host}")
    infos = sorted(socket.getaddrinfo(host, porta, type=socket.SOCK_STREAM), key=lambda i: i[0] != socket.AF_INET)
    for familia, tipo, proto, _, end in infos:
        ip = ipaddress.ip_address(end[0].split("%")[0])
        if not permitir_local and (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                   or ip.is_unspecified or ip.is_reserved):
            erro = PermissionError(f"destino local recusado: {host}")
            continue
        s = socket.socket(familia, tipo, proto)
        s.settimeout(10)
        try:
            s.connect(end)
            s.settimeout(None)
            return s
        except OSError as e:
            erro = e
            s.close()
    raise erro


def encaminhar(a: socket.socket, b: socket.socket) -> None:
    """Copia os bytes nos dois sentidos até um dos lados fechar (ou 5 min sem tráfego)."""
    try:
        while True:
            prontos, _, falhas = select.select([a, b], [], [a, b], 300)
            if falhas or not prontos:
                return
            for s in prontos:
                dados = s.recv(65536)
                if not dados:
                    return
                (b if s is a else a).sendall(dados)
    except OSError:
        return
    finally:
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass


def atender(c: socket.socket, permitir_local: bool = False) -> None:
    try:
        c.settimeout(30)
        cab = b""
        while b"\r\n\r\n" not in cab:
            pedaco = c.recv(4096)
            if not pedaco or len(cab) > 16384:
                c.close()
                return
            cab += pedaco
        linha = cab.split(b"\r\n", 1)[0].decode("latin-1").strip()
        m = _PEDIDO.match(linha)
        if not m or int(m.group(2)) not in PORTAS:
            c.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n")
            c.close()
            return
        try:
            s = ligar(m.group(1).strip("[]"), int(m.group(2)), permitir_local)
        except OSError:
            c.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            c.close()
            return
        c.settimeout(None)
        c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        resto = cab.split(b"\r\n\r\n", 1)[1]
        if resto:
            s.sendall(resto)
        encaminhar(c, s)
    except OSError:
        try:
            c.close()
        except OSError:
            pass


def vigiar(pid: int) -> None:
    """Fecha a ponte quando o ytaudio que a abriu termina (mesmo que seja parado à força)."""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        h = k32.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE
        if h:
            k32.WaitForSingleObject(h, 0xFFFFFFFF)
        os._exit(0)
    while True:
        try:
            os.kill(pid, 0)        # só fora do Windows (lá, os.kill(pid, 0) terminaria o processo)
        except OSError:
            os._exit(0)
        time.sleep(2)


def servir(porta: int, pai: int | None = None, permitir_local: bool = False, pronto=None) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", porta))
    srv.listen(128)
    if pronto:
        pronto(srv.getsockname()[1])
    if pai:
        threading.Thread(target=vigiar, args=(pai,), daemon=True).start()
    while True:
        c, _ = srv.accept()
        threading.Thread(target=atender, args=(c, permitir_local), daemon=True).start()


if __name__ == "__main__":
    servir(int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else None)
