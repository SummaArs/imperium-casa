"""IMPERIUM — tela da Fundatio: o mesmo instalador, com uma página no lugar das perguntas do terminal.

Roda no Cloud Shell DO CLIENTE:  python3 tela.py IMPERIUMC1.<convite>
Abre um servidor só neste Cloud Shell (127.0.0.1); o "Web Preview" do Google mostra a página, e só o dono
da conta consegue abrir. A página manda as respostas para o instalar.py de sempre, pela entrada padrão
(a chave do Neon nunca vai para a linha de comando, para arquivo nem para a tela).
"""
import base64
import hmac
import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AQUI = pathlib.Path(__file__).resolve().parent
INSTALADOR = os.environ.get("TELA_INSTALADOR", str(AQUI / "instalar.py"))
GCLOUD = os.environ.get("TELA_GCLOUD", "gcloud")
NOME_RE = re.compile(r"[a-z][a-z0-9]{2,14}")
EMAIL_RE = re.compile(r"[a-z0-9._%+-]+@imcorptec\.com\.br")
PASSO_RE = re.compile(r"\[(\d{1,2})/(\d{1,2})\] (.+)")
TESSERA_RE = re.compile(r"IMPERIUM1\.[A-Za-z0-9_-]+={0,2}")
PREFIXO = "IMPERIUMC1."
CORPO_MAX = 8192
ETAPAS = ["Projeto na sua conta e faturamento", "Ligando os serviços do Google", "Banco de dados no Neon",
          "Cofre: as chaves ficam na sua conta", "Montando os programas (3–5 min)", "A Central de boas-vindas",
          "O Medicus, o médico que cuida de tudo", "Acesso restrito da IMCORPTEC", "Primeira ronda do Medicus"]


def ler_convite(codigo):
    """IMPERIUMC1.<base64url de {empresa, nome, email}> -> dict validado; qualquer desvio -> None."""
    if not isinstance(codigo, str) or not codigo.startswith(PREFIXO) or len(codigo) > 600:
        return None
    corpo = codigo[len(PREFIXO):]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", corpo):
        return None
    try:
        d = json.loads(base64.urlsafe_b64decode(corpo + "=" * (-len(corpo) % 4)))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(d, dict) or set(d) != {"empresa", "nome", "email"}:
        return None
    if not all(isinstance(v, str) for v in d.values()):
        return None
    empresa = d["empresa"].strip()
    if not 0 < len(empresa) <= 60 or not empresa.isprintable():
        return None
    if not NOME_RE.fullmatch(d["nome"]) or not EMAIL_RE.fullmatch(d["email"]):
        return None
    return {"empresa": empresa, "nome": d["nome"], "email": d["email"]}


def novo_estado():
    return {"rodando": False, "passo": 0, "total": len(ETAPAS), "linhas": [], "parou": "", "detalhe": "",
            "tessera": "", "terminou": False}


def ler_linha(est, linha):
    """Uma linha do instalador -> estado da página. Função pura (provada em prova_tela.py)."""
    linha = linha.rstrip("\r\n")[:400]
    est["linhas"] = (est["linhas"] + [linha])[-80:]
    s = linha.strip()
    m = PASSO_RE.fullmatch(s)
    if m and int(m[2]) == est["total"] and est["passo"] < int(m[1]) <= est["total"]:
        est["passo"] = int(m[1])
    elif s.startswith("✋ PAROU:"):
        est["parou"], est["detalhe"] = s[len("✋ PAROU:"):].strip(), ""
    elif s.startswith("detalhe:") and est["parou"] and not est["detalhe"]:
        est["detalhe"] = s[len("detalhe:"):].strip()
    elif TESSERA_RE.fullmatch(s):
        est["tessera"] = s
    return est


class Tela:
    def __init__(self, convite, aparelhos):
        self.trava = threading.Lock()
        self.token = secrets.token_urlsafe(24)
        self.convite = convite
        self.aparelhos = aparelhos
        self.est = novo_estado()
        self.conta_google, self.contas, self.contas_erro = "", [], ""

    def gcloud(self, *a):
        return subprocess.run([GCLOUD, *a, "--quiet"], capture_output=True, text=True)

    def conferir_contas(self):
        r = self.gcloud("billing", "accounts", "list", "--filter=open=true", "--format=json")
        try:
            contas = [{"id": c["name"].split("/")[-1], "nome": str(c.get("displayName", ""))[:80]}
                      for c in json.loads(r.stdout or "[]")] if r.returncode == 0 else []
            erro = "" if r.returncode == 0 else "o Google não deixou listar o faturamento ainda"
        except (ValueError, KeyError, TypeError, AttributeError):
            contas, erro = [], "resposta estranha do Google"
        conta = self.gcloud("config", "get-value", "account").stdout.strip()
        with self.trava:
            self.contas, self.contas_erro, self.conta_google = contas, erro, conta[:120]

    def publico(self):
        with self.trava:
            return {**self.est, "linhas": list(self.est["linhas"]), "convite": self.convite,
                    "aparelhos": self.aparelhos, "contas": self.contas, "contas_erro": self.contas_erro,
                    "conta_google": self.conta_google, "etapas": ETAPAS}

    def instalar(self, r):
        """r já validado. Devolve None se começou, ou o motivo da recusa."""
        with self.trava:
            if self.est["rodando"]:
                return "já está montando"
            if self.est["terminou"] and self.est["tessera"]:
                return "a Domus já está pronta"
            self.est = {**novo_estado(), "rodando": True}
        p = subprocess.Popen([sys.executable, "-u", INSTALADOR, "--respostas"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        p.stdin.write(json.dumps(r) + "\n")
        p.stdin.close()
        threading.Thread(target=self._acompanhar, args=(p,), daemon=True).start()
        return None

    def _acompanhar(self, p):
        for linha in p.stdout:
            print(linha, end="", flush=True)  # o terminal mostra o mesmo que a página
            with self.trava:
                ler_linha(self.est, linha)
        cod = p.wait()
        with self.trava:
            self.est["rodando"] = False
            self.est["terminou"] = cod == 0 and bool(self.est["tessera"])
            if not self.est["terminou"] and not self.est["parou"]:
                self.est["parou"] = f"o instalador parou sem explicar (código {cod})"


def validar(d, tela):
    """Corpo do POST /api/instalar -> (respostas, None) ou (None, motivo)."""
    if not isinstance(d, dict):
        return None, "pedido estranho"
    c = tela.convite or {}
    nome = c.get("nome") or str(d.get("nome", "")).strip()
    email = c.get("email") or str(d.get("email", "")).strip().lower()
    neon = d.get("neon", "")
    conta = str(d.get("conta", "")).strip()
    if not NOME_RE.fullmatch(nome):
        return None, "nome curto: só letras minúsculas e números, de 3 a 15, começando por letra"
    if not EMAIL_RE.fullmatch(email):
        return None, "o e-mail da IMCORPTEC termina em @imcorptec.com.br"
    if not isinstance(neon, str) or len(neon) > 200 or (neon and not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", neon)):
        return None, "a chave do Neon não parece inteira — copie de novo"
    if conta and conta not in {x["id"] for x in tela.contas}:
        return None, "escolha uma conta de faturamento da lista"
    if not isinstance(d.get("aparelhos"), bool):
        return None, "pedido estranho"
    return {"nome": nome, "neon": neon, "email": email, "conta": conta,
            "aparelhos": "s" if d["aparelhos"] else "n"}, None


def fabrica(tela):
    class Porteiro(BaseHTTPRequestHandler):
        server_version = "Imperium"
        sys_version = ""

        def _enviar(self, codigo, tipo, corpo):
            b = corpo.encode()
            self.send_response(codigo)
            nonce = getattr(self, "nonce", "")
            for k, v in (("Content-Type", tipo), ("Content-Length", str(len(b))), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                         ("Content-Security-Policy", f"default-src 'none'; script-src 'nonce-{nonce}'; "
                          "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                          "frame-ancestors 'none'")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def _json(self, codigo, d):
            self._enviar(codigo, "application/json; charset=utf-8", json.dumps(d, ensure_ascii=False))

        def _chave_ok(self):
            return hmac.compare_digest(self.headers.get("X-Tela", ""), tela.token)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self.nonce = secrets.token_urlsafe(16)
                return self._enviar(200, "text/html; charset=utf-8",
                                    PAGINA.replace("__NONCE__", self.nonce).replace("__TOKEN__", tela.token))
            if self.path == "/api/estado":
                if not self._chave_ok():
                    return self._json(403, {"erro": "sem chave"})
                return self._json(200, tela.publico())
            self._json(404, {"erro": "nada aqui"})

        def do_POST(self):
            if not self._chave_ok():  # cabeçalho próprio: outro site não consegue mandar (o navegador barra)
                return self._json(403, {"erro": "sem chave"})
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._json(411, {"erro": "tamanho"})
            if not 0 <= n <= CORPO_MAX:
                return self._json(413, {"erro": "grande demais"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._json(415, {"erro": "tipo"})
            try:
                d = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json(400, {"erro": "pedido estranho"})
            if self.path == "/api/contas":
                tela.conferir_contas()
                return self._json(200, tela.publico())
            if self.path == "/api/instalar":
                r, motivo = validar(d, tela)
                if motivo:
                    return self._json(422, {"erro": motivo})
                motivo = tela.instalar(r)
                return self._json(409, {"erro": motivo}) if motivo else self._json(200, tela.publico())
            self._json(404, {"erro": "nada aqui"})

        def log_message(self, *_):
            pass  # nada de registro: o corpo do POST leva a chave do Neon
    return Porteiro


def main():
    convite = None
    if sys.argv[1:]:
        convite = ler_convite(sys.argv[1])
        if not convite:
            sys.exit("Este convite não vale. Copie de novo a linha inteira da mensagem da IMCORPTEC.")
    imc = json.loads((AQUI / "imcorptec.json").read_text())
    aparelhos = [{"quem": a["quem"], "cid": a["cid"][:12]} for a in imc["aparelhos"]]
    tela = Tela(convite, aparelhos)
    print("Conferindo a sua conta Google (se aparecer \"Authorize\", clique em Authorize)…", flush=True)
    tela.conferir_contas()
    servidor = None
    for porta in range(8080, 8085):
        try:
            servidor = ThreadingHTTPServer(("127.0.0.1", porta), fabrica(tela))
            break
        except OSError:
            continue
    assert servidor, "as portas 8080–8084 estão ocupadas: feche o outro programa e rode de novo"
    r = subprocess.run(["cloudshell", "get-web-preview-url", "-p", str(porta)], capture_output=True, text=True) \
        if os.environ.get("CLOUD_SHELL") else None
    url = r.stdout.strip() if r and r.returncode == 0 and r.stdout.strip().startswith("https://") else ""
    print("\n" + "═" * 60)
    if url:
        print(f"  ABRA A TELA: clique no link abaixo (ou ⌘/Ctrl + clique)\n\n  {url}\n")
    else:
        print(f"  ABRA A TELA: no topo desta janela, clique no botão \"Web Preview\" (◱)\n"
              f"  e escolha \"Preview on port {porta}\".\n")
    print("  Deixe esta janela aberta até o fim. Para parar: Ctrl+C.\n" + "═" * 60, flush=True)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\n   tela fechada. Para abrir de novo, rode o mesmo comando.")


PAGINA = r"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sua Domus IMPERIUM</title>
<style>
:root{--fundo:#F4F5F7;--cartao:#FFF;--texto:#14161A;--suave:#5B6270;--linha:#DDE1E7;--destaque:#1F4FD1;
--verde:#17803F;--verde-f:#DDF3E5;--vermelho:#B4231B;--vermelho-f:#FBE1DE;--amarelo-f:#FCEFD2}
@media (prefers-color-scheme:dark){:root{--fundo:#0C0E11;--cartao:#171A1F;--texto:#ECEEF1;--suave:#9AA1AD;
--linha:#2A2F37;--destaque:#7FA2FF;--verde:#5DD38C;--verde-f:#123322;--vermelho:#FF8A80;--vermelho-f:#3A1715;--amarelo-f:#3A2C10}}
*{box-sizing:border-box}body{margin:0;background:var(--fundo);color:var(--texto);
font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:720px;margin:0 auto;padding:24px 16px 64px}h1{font-size:22px;margin:0 0 4px}
h2{font-size:17px;margin:0 0 8px;display:flex;gap:10px;align-items:center}
.k{color:var(--suave);font-size:14px}.c{background:var(--cartao);border:1px solid var(--linha);border-radius:14px;
padding:18px;margin:14px 0}.num{display:inline-grid;place-items:center;width:26px;height:26px;border-radius:50%;
background:var(--destaque);color:var(--cartao);font-size:14px;font-weight:700;flex:none}
.ok .num{background:var(--verde)}ol{margin:6px 0 10px;padding-left:22px}a{color:var(--destaque)}
label{display:block;font-weight:600;margin:12px 0 4px}input[type=text],input[type=password],select{width:100%;
padding:10px 12px;border:1px solid var(--linha);border-radius:10px;background:var(--fundo);color:var(--texto);font:inherit}
input[readonly]{opacity:.75}.marca{display:flex;gap:10px;align-items:flex-start;font-weight:400}
.marca input{margin-top:5px;width:18px;height:18px}button{font:inherit;font-weight:600;border:0;border-radius:10px;
padding:12px 18px;background:var(--destaque);color:var(--cartao);cursor:pointer}button:disabled{opacity:.5;cursor:default}
button.leve{background:transparent;color:var(--destaque);border:1px solid var(--linha);padding:8px 12px}
.pilula{font-size:13px;font-weight:600;padding:3px 10px;border-radius:99px;background:var(--amarelo-f)}
.pilula.v{background:var(--verde-f);color:var(--verde)}.erro{background:var(--vermelho-f);color:var(--vermelho);
border-radius:10px;padding:10px 12px;margin-top:12px}.barra{height:10px;background:var(--linha);border-radius:99px;
overflow:hidden;margin:10px 0}.barra i{display:block;height:100%;background:var(--verde);transition:width .4s}
.etapas{list-style:none;padding:0;margin:8px 0}.etapas li{padding:5px 0;color:var(--suave)}
.etapas li.feita{color:var(--texto)}.etapas li.agora{color:var(--texto);font-weight:700}
pre{white-space:pre-wrap;word-break:break-all;background:var(--fundo);border:1px solid var(--linha);border-radius:10px;
padding:10px;font-size:12px;max-height:260px;overflow:auto}.tessera{font-family:ui-monospace,Menlo,monospace;font-size:12px;
word-break:break-all;background:var(--fundo);border:1px solid var(--linha);border-radius:10px;padding:12px;max-height:140px;overflow:auto}
[hidden]{display:none!important}
</style></head><body><main>
<p class="k" style="margin:0">IMPERIUM · IMCORPTEC</p>
<h1 id="ola">Vamos montar a sua Domus</h1>
<p class="k">Em uns 10 minutos montamos, <b>na sua própria conta</b>, a casa onde o seu sistema vai morar.
Tudo fica no seu nome e é pago por você direto ao Google e ao Neon. A IMCORPTEC <b>não recebe nenhuma senha</b>.</p>

<div id="form">
<section class="c" id="c1"><h2><span class="num">1</span>Faturamento do Google <span class="pilula" id="p1">conferindo…</span></h2>
<p class="k" id="conta"></p>
<div id="semConta" hidden><p>O Google pede um cartão para cobrar o uso (normalmente poucos dólares por mês).</p>
<ol><li>Abra <a href="https://console.cloud.google.com/billing/create" target="_blank" rel="noopener">o faturamento do Google</a> e cadastre o cartão da empresa.</li>
<li>Volte aqui e clique em <b>Já cadastrei</b>.</li></ol>
<button class="leve" id="reconferir">Já cadastrei — conferir de novo</button></div>
<div id="variasContas" hidden><label for="contaSel">Qual conta de faturamento usar?</label><select id="contaSel"></select></div>
</section>

<section class="c" id="c2"><h2><span class="num">2</span>A chave do Neon (o banco de dados)</h2>
<ol><li>Abra <a href="https://console.neon.tech/signup" target="_blank" rel="noopener">console.neon.tech</a> e entre com o <b>Google da empresa</b>.</li>
<li>Clique na sua foto (canto de cima) → <b>Account settings</b> → <b>API keys</b>.</li>
<li>Clique em <b>Create new API key</b>, dê o nome <b>imperium</b> e copie a chave.</li></ol>
<label for="neon">Cole a chave aqui</label>
<input type="password" id="neon" autocomplete="off" spellcheck="false" placeholder="a chave fica escondida — é assim mesmo">
<p class="k">Ela vai direto para o cofre da <b>sua</b> conta Google. Ninguém da IMCORPTEC vê.</p></section>

<section class="c" id="c3"><h2><span class="num">3</span>Quem vai acompanhar</h2>
<label for="nome">Nome curto da empresa</label><input type="text" id="nome" maxlength="15" spellcheck="false" placeholder="ex.: padaria">
<label for="email">E-mail da IMCORPTEC que vai acompanhar</label><input type="text" id="email" spellcheck="false">
<p class="k">Esse e-mail só consegue <b>olhar</b> se está tudo bem — não lê senha nem os dados do banco.</p>
<label class="marca"><input type="checkbox" id="aparelhos"><span>Autorizo os aparelhos da IMCORPTEC abaixo a <b>pedir</b> consertos
ao Medicus (o médico da sua casa). Cada pedido exige a digital de alguém da equipe.<span class="k" id="listaAparelhos" style="display:block"></span></span></label>
</section>

<button id="montar">Montar a minha Domus</button>
<div class="erro" id="erroForm" hidden></div>
</div>

<section class="c" id="andamento" hidden><h2 id="tituloAnd">Montando a sua Domus…</h2>
<div class="barra"><i id="barra" style="width:0"></i></div><p class="k" id="contador"></p>
<ul class="etapas" id="etapas"></ul>
<p class="k">Pode deixar esta página aberta e ir tomar um café. <b>Não feche</b> a aba do Cloud Shell.</p>
<div class="erro" id="parou" hidden></div>
<button id="denovo" hidden>Tentar de novo</button>
<details style="margin-top:12px"><summary class="k">Ver os detalhes técnicos</summary><pre id="log"></pre></details>
</section>

<section class="c ok" id="pronta" hidden><h2><span class="num">✓</span>Domus pronta!</h2>
<p>O Medicus já está de ronda a cada 5 minutos. Último passo: copie a <b>Tessera</b> (o código de entrega)
e mande para a IMCORPTEC pelo WhatsApp. Ela não tem senha nenhuma — só diz onde mora o seu Medicus.</p>
<div class="tessera" id="tessera"></div><p style="margin-top:12px"><button id="copiar">Copiar a Tessera</button>
<span class="k" id="copiado"></span></p></section>
</main>
<script nonce="__NONCE__">
const T = "__TOKEN__", $ = (i) => document.getElementById(i);
let ultimo = null, preenchido = false;
async function api(caminho, corpo) {
  const r = await fetch(caminho, corpo === undefined ? {headers: {"X-Tela": T}} :
    {method: "POST", headers: {"X-Tela": T, "Content-Type": "application/json"}, body: JSON.stringify(corpo)});
  const d = await r.json().catch(() => ({erro: "a tela parou de responder — rode o comando de novo no Cloud Shell"}));
  return [r.ok, d];
}
function desenhar(e) {
  ultimo = e;
  if (!preenchido) {
    preenchido = true;
    if (e.convite) {
      $("ola").textContent = "Olá, " + e.convite.empresa + "! Vamos montar a sua Domus";
      for (const k of ["nome", "email"]) { $(k).value = e.convite[k]; $(k).readOnly = true; }
    }
    $("listaAparelhos").textContent = e.aparelhos.map((a) => a.quem + " — aparelho " + a.cid + "…").join(" · ");
  }
  const n = e.contas.length;
  $("p1").textContent = n ? "pronto" : "falta"; $("p1").className = "pilula" + (n ? " v" : "");
  $("conta").textContent = (e.conta_google ? "Você entrou como " + e.conta_google + ". " : "") +
    (n === 1 ? "Conta de faturamento: " + e.contas[0].nome : n ? "Achamos " + n + " contas de faturamento." : (e.contas_erro || ""));
  $("c1").classList.toggle("ok", n > 0); $("semConta").hidden = n > 0; $("variasContas").hidden = n < 2;
  if (n > 1 && $("contaSel").options.length !== n) {
    $("contaSel").replaceChildren(...e.contas.map((c) => { const o = document.createElement("option"); o.value = c.id; o.textContent = c.nome; return o; }));
  }
  $("montar").disabled = n === 0 || e.rodando;
  const comecou = e.rodando || e.passo > 0 || e.parou || e.tessera;
  $("andamento").hidden = !comecou || e.terminou; $("form").hidden = comecou && !e.parou;
  $("pronta").hidden = !e.terminou; $("tessera").textContent = e.tessera;
  $("barra").style.width = Math.round(100 * (e.terminou ? e.total : Math.max(0, e.passo - (e.rodando ? 0.5 : 0))) / e.total) + "%";
  $("contador").textContent = e.passo ? "Passo " + e.passo + " de " + e.total : "Começando…";
  $("etapas").replaceChildren(...e.etapas.map((t, i) => {
    const li = document.createElement("li"), feita = i + 1 < e.passo || (i + 1 === e.passo && !e.rodando && !e.parou);
    li.className = feita ? "feita" : (i + 1 === e.passo ? "agora" : "");
    li.textContent = (feita ? "✓ " : i + 1 === e.passo ? (e.parou ? "✋ " : "⏳ ") : "· ") + t; return li;
  }));
  $("tituloAnd").textContent = e.parou ? "Parou — dá para continuar de onde estava" : "Montando a sua Domus…";
  $("parou").hidden = !e.parou; $("denovo").hidden = !e.parou || e.rodando;
  $("parou").textContent = e.parou ? e.parou + (e.detalhe ? " — " + e.detalhe : "") +
    ". Corrija acima se for o caso e clique em Tentar de novo. Se parar no mesmo ponto, mande um print para a IMCORPTEC." : "";
  const log = $("log"), embaixo = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = e.linhas.join("\n"); if (embaixo) log.scrollTop = log.scrollHeight;
}
async function montar() {
  $("erroForm").hidden = true; $("montar").disabled = true;
  const [ok, d] = await api("/api/instalar", {nome: $("nome").value.trim(), email: $("email").value.trim(),
    neon: $("neon").value.trim(), aparelhos: $("aparelhos").checked,
    conta: ultimo && ultimo.contas.length > 1 ? $("contaSel").value : ""});
  if (!ok) { $("erroForm").textContent = d.erro || "não deu"; $("erroForm").hidden = false; $("montar").disabled = false; return; }
  desenhar(d);
}
$("montar").onclick = montar; $("denovo").onclick = montar;
$("reconferir").onclick = async () => { $("p1").textContent = "conferindo…"; const [, d] = await api("/api/contas", {}); if (d.contas) desenhar(d); };
$("copiar").onclick = async () => {
  try { await navigator.clipboard.writeText(ultimo.tessera); $("copiado").textContent = " copiado! Agora cole no WhatsApp da IMCORPTEC."; }
  catch { const s = getSelection(), r = document.createRange(); r.selectNodeContents($("tessera")); s.removeAllRanges(); s.addRange(r);
    $("copiado").textContent = " selecionado — aperte ⌘C (Mac) ou Ctrl+C."; }
};
async function ciclo() { const [ok, d] = await api("/api/estado"); if (ok) desenhar(d); setTimeout(ciclo, ultimo && ultimo.rodando ? 1500 : 4000); }
ciclo();
</script></body></html>"""

if __name__ == "__main__":
    main()
