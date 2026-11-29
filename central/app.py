"""Central de teste do IMPERIUM — o container.

Mesmo código para todo cliente; muda só a configuração (variáveis de ambiente / cofre do cliente).
Não guarda nada: todo dado mora no banco. Pode ser destruído e recriado a qualquer hora.
"""
import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import psycopg

VERSAO = os.environ.get("VERSAO", "dev")
SEGREDO = os.environ["SEGREDO_SESSAO"].encode()
DB = os.environ["DATABASE_URL"]  # papel do app: só SELECT/INSERT, banco do próprio cliente
CAOS = os.environ.get("CAOS_CHAVE")  # só existe na central de teste: liga o "travar" de propósito
QUEBRADA = os.environ.get("QUEBRADA") == "1"  # versão ruim de propósito (teste de volta de versão)
MAX_CORPO = 10_000
travado = threading.Event()


def _hash(senha, sal):
    return hashlib.scrypt(senha.encode(), salt=sal, n=2**14, r=8, p=1)


def emitir(login, validade=3600):
    corpo = f"{login}.{int(time.time()) + validade}"
    return corpo + "." + hmac.new(SEGREDO, corpo.encode(), "sha256").hexdigest()


def validar(tok):
    partes = (tok or "").rsplit(".", 2)
    if len(partes) != 3 or not partes[1].isdigit():
        return None
    login, exp, sig = partes
    certo = hmac.new(SEGREDO, f"{login}.{exp}".encode(), "sha256").hexdigest()
    return login if hmac.compare_digest(sig, certo) and int(exp) > time.time() else None


def conectar():
    return psycopg.connect(DB, autocommit=True, connect_timeout=5)


class H(BaseHTTPRequestHandler):
    def _resp(self, codigo, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _esperar_se_travado(self):
        while travado.is_set():  # simula processo pendurado: ninguém recebe resposta
            time.sleep(1)

    def do_GET(self):
        self._esperar_se_travado()
        u = urlparse(self.path)
        if u.path == "/saude/vivo":
            return self._resp(200, {"ok": True})
        if u.path == "/saude/versao":
            return self._resp(200, {"versao": VERSAO})
        if u.path == "/saude/pronto":
            try:
                with conectar() as c:
                    c.execute("SELECT 1 FROM usuarios LIMIT 1")
                return self._resp(200, {"ok": True})
            except Exception:  # noqa: BLE001
                return self._resp(503, {"ok": False})
        if u.path == "/buscar":
            login = validar(self.headers.get("Authorization", "").removeprefix("Bearer "))
            if not login:
                return self._resp(401, {"erro": "sem sessão"})
            q = parse_qs(u.query).get("q", [""])[0][:200]
            with conectar() as c:
                linhas = c.execute("SELECT descricao, valor_centavos FROM lancamentos "
                                   "WHERE descricao LIKE '%%' || %s || '%%' ORDER BY id LIMIT 100", (q,)).fetchall()
            return self._resp(200, {"lancamentos": [{"descricao": d, "valor_centavos": v} for d, v in linhas]})
        return self._resp(404, {"erro": "não existe"})

    def do_POST(self):
        self._esperar_se_travado()
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_CORPO:
            return self._resp(413, {"erro": "grande demais"})
        try:
            corpo = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._resp(400, {"erro": "json inválido"})
        u = urlparse(self.path)
        if u.path == "/login":
            if QUEBRADA:
                return self._resp(500, {"erro": "versão quebrada"})
            login, senha = str(corpo.get("login", ""))[:100], str(corpo.get("senha", ""))[:200]
            with conectar() as c:
                r = c.execute("SELECT sal, hash FROM usuarios WHERE login = %s", (login,)).fetchone()
            if r is None:
                _hash(senha, b"\0" * 16)  # mesmo custo: não revela se o login existe
                return self._resp(401, {"erro": "login ou senha"})
            if not hmac.compare_digest(_hash(senha, bytes(r[0])), bytes(r[1])):
                return self._resp(401, {"erro": "login ou senha"})
            return self._resp(200, {"token": emitir(login)})
        if u.path == "/_caos/travar" and CAOS and hmac.compare_digest(self.headers.get("X-Caos", ""), CAOS):
            travado.set()
            return self._resp(200, {"travado": True})
        return self._resp(404, {"erro": "não existe"})

    def log_message(self, *a):  # sem log de requisição (pode carregar dado do cliente)
        pass


def servir(porta=None):
    srv = ThreadingHTTPServer(("0.0.0.0", int(porta or os.environ.get("PORT", 8080))), H)
    srv.daemon_threads = True
    return srv


if __name__ == "__main__":
    servir().serve_forever()
