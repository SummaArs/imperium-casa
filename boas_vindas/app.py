"""Central de BOAS-VINDAS da Domus — a primeira Central de toda casa nova (modo Forma).

Mora atrás do porteiro Google (IAP), no MESMO modelo das Centrais da Forma: quando a IMCORPTEC entrega a Central
de verdade, o Medicus só troca a imagem. Não tem código da Forma, não guarda dado, não fala com banco.
Responde ao que o Medicus examina (/saude/*) e mostra a quem entrou que a casa está de pé.
Só a biblioteca padrão do Python.
"""
import html
import json
import os
import pathlib
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSAO = os.environ.get("VERSAO", "dev")
CENTRAL = os.environ.get("CENTRAL", "")

GUIA = (pathlib.Path(__file__).resolve().parent / "guia.html").read_text(encoding="utf-8")
FASE = re.compile(r"<!--so:(espera|entregue)-->(.*?)<!--/so:\1-->", re.S)


def montar(guia, fase, quem, versao):
    """O guia da casa (guia.html) para a FASE: 'espera' (esta Central de boas-vindas) ou 'entregue' (a Forma, em /casa).
    Fica só o trecho da fase; quem e versão vão escapados. A Forma faz o MESMO em JS (provado igual em prova_boas_vindas)."""
    assert fase in ("espera", "entregue"), fase
    texto = FASE.sub(lambda m: m.group(2) if m.group(1) == fase else "", guia)
    return texto.replace("{{quem}}", html.escape(quem)).replace("{{versao}}", html.escape(versao))


class Central(BaseHTTPRequestHandler):
    server_version = "domus"
    sys_version = ""

    def _fim(self, status, corpo, tipo="application/json"):
        b = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")  # link para fora não leva o endereço da casa
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        rotas = {"/saude/vivo": {"vivo": True}, "/saude/pronto": {"pronto": True},
                 "/saude/versao": {"versao": VERSAO, "central": CENTRAL, "limite": None},
                 "/saude/integracoes": {"integracoes": []}}
        if self.path in rotas:
            return self._fim(200, rotas[self.path])
        if self.path == "/":
            # atrás do IAP o porteiro já conferiu quem é; aqui só se mostra (nada é decidido com isso)
            quem = self.headers.get("X-Goog-Authenticated-User-Email", "").split(":")[-1] or "?"
            return self._fim(200, montar(GUIA, "espera", quem, VERSAO).encode(), "text/html; charset=utf-8")
        self._fim(404, {"erro": "não existe"})

    def log_message(self, fmt, *a):  # registro sem cabeçalho nem e-mail
        print(json.dumps({"metodo": self.command, "rota": self.path[:60], "status": a[1] if len(a) > 1 else ""}), flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Central).serve_forever()
