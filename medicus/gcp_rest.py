"""Porta para o Google Cloud SEM gcloud (roda dentro do job, na conta do cliente).

Identidade = conta de serviço do próprio job (token do servidor de metadados). Nenhuma chave guardada.
Prisão de fornecedor isolada aqui: outro provedor = outro arquivo com as mesmas funções.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

PROJETO = os.environ.get("PROJETO", "imperium-cliente-teste")
REGIAO = os.environ.get("REGIAO", "us-central1")
_tok = {"v": None, "exp": 0}


def token():
    if os.environ.get("TOKEN_TESTE"):  # só em teste local
        return os.environ["TOKEN_TESTE"]
    if time.time() > _tok["exp"] - 60:
        r = urllib.request.Request("http://metadata.google.internal/computeMetadata/v1/instance/"
                                   "service-accounts/default/token", headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            d = json.loads(resp.read())
        _tok.update(v=d["access_token"], exp=time.time() + d["expires_in"])
    return _tok["v"]


_jwt_iap = {}


def jwt_iap(url_base):
    """JWT assinado pela PRÓPRIA conta do Medicus (API IAM Credentials signJwt), com aud = URL/* — o método que a
    doc do IAP descreve para conta de serviço (iap/docs/authentication-howto). Validade 1 h; renova antes."""
    cache = _jwt_iap.get(url_base)
    if cache and time.time() < cache["exp"] - 300:
        return cache["v"]
    r = urllib.request.Request("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/email",
                               headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(r, timeout=10) as resp:
        sa = resp.read().decode()
    agora = int(time.time())
    carga = {"iss": sa, "sub": sa, "aud": url_base.rstrip("/") + "/*", "iat": agora, "exp": agora + 3600}
    d = req("POST", f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{sa}:signJwt",
            {"payload": json.dumps(carga)})
    _jwt_iap[url_base] = {"v": d["signedJwt"], "exp": agora + 3600}
    return d["signedJwt"]


def id_token(audiencia):
    """Token de identidade para chamar o serviço do cliente (IAM do Cloud Run)."""
    q = urllib.parse.urlencode({"audience": audiencia, "format": "full"})
    r = urllib.request.Request("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/"
                               f"default/identity?{q}", headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(r, timeout=10) as resp:
        return resp.read().decode()


class ErroGcp(Exception):
    def __init__(self, status, corpo):
        super().__init__(f"HTTP {status}: {corpo[:200]}")
        self.status = status


def req(metodo, url, corpo=None, cab=None, bruto=None):
    dados = bruto if bruto is not None else (None if corpo is None else json.dumps(corpo).encode())
    for i in range(4):
        r = urllib.request.Request(url, data=dados, method=metodo, headers={
            "Authorization": f"Bearer {token()}", "Content-Type": "application/json", **(cab or {})})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                txt = resp.read()
                return json.loads(txt) if txt else {}
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="replace")
            if e.code in (429, 500, 502, 503, 504) and i < 3:
                time.sleep(2 * (i + 1))
                continue
            raise ErroGcp(e.code, txt) from None


# ───────── Secret Manager ─────────
SM = "https://secretmanager.googleapis.com/v1"


def segredo(nome):
    d = req("GET", f"{SM}/projects/{PROJETO}/secrets/{nome}/versions/latest:access")
    return base64.b64decode(d["payload"]["data"]).decode()


def segredo_novo(nome, valor):
    req("POST", f"{SM}/projects/{PROJETO}/secrets/{nome}:addVersion",
        {"payload": {"data": base64.b64encode(valor.encode()).decode()}})
    vers = req("GET", f"{SM}/projects/{PROJETO}/secrets/{nome}/versions?filter=state%3AENABLED").get("versions", [])
    for v in sorted(vers, key=lambda v: v["createTime"])[:-1]:  # cota grátis: poucas versões ativas
        req("POST", f"{SM}/{v['name']}:destroy", {})


# ───────── Cloud Run (serviço do cliente) ─────────
RUN = "https://run.googleapis.com/v2"


def servico(nome):
    try:
        return req("GET", f"{RUN}/projects/{PROJETO}/locations/{REGIAO}/services/{nome}")
    except ErroGcp as e:
        if e.status == 404:
            return None
        raise


def _esperar(op):
    while not op.get("done"):
        time.sleep(3)
        op = req("GET", f"{RUN}/{op['name']}")
    if "error" in op:
        raise ErroGcp(op["error"].get("code", 0), json.dumps(op["error"]))
    return op


def implantar(nome, modelo, extra_env=None):
    """Cria ou atualiza o serviço a partir do MODELO (arquivo do cliente) e manda 100% do tráfego para a nova revisão."""
    t = json.loads(json.dumps(modelo))
    if extra_env:
        t["template"]["containers"][0].setdefault("env", []).extend(
            {"name": k, "value": v} for k, v in extra_env.items())
    t["traffic"] = [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": 100}]
    base = f"{RUN}/projects/{PROJETO}/locations/{REGIAO}/services"
    if servico(nome) is None:
        return _esperar(req("POST", f"{base}?serviceId={nome}", t))
    return _esperar(req("PATCH", f"{base}/{nome}", t))


def trafego_para(nome, revisao):
    # SÓ o tráfego (updateMask): reenviar o serviço inteiro levaria junto o modelo da versão quebrada e o Google
    # recusaria a volta (achado no ensaio 30/11: o comando de voltar falhou pela mesma imagem que não subia)
    s = servico(nome)
    alvo = [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION", "revision": revisao, "percent": 100}]
    return _esperar(req("PATCH", f"{RUN}/{s['name']}?updateMask=traffic", {"traffic": alvo}))


def revisao_servindo(nome):
    s = servico(nome)
    for t in (s or {}).get("trafficStatuses", []):
        if t.get("percent") == 100:
            return t.get("revision") or s.get("latestReadyRevision", "").rsplit("/", 1)[-1]
    return None


# ───────── Cloud Storage: memória que sobrevive à volta no tempo do banco ─────────
GCS = "https://storage.googleapis.com"


def criar_se_novo(bucket, obj, dados):
    """True se criou; False se já existia. Atômico (ifGenerationMatch=0): é o UNIQUE do armazenamento."""
    q = urllib.parse.urlencode({"uploadType": "media", "name": obj, "ifGenerationMatch": "0"})
    try:
        req("POST", f"{GCS}/upload/storage/v1/b/{bucket}/o?{q}", bruto=dados,
            cab={"Content-Type": "application/octet-stream"})
        return True
    except ErroGcp as e:
        if e.status == 412:
            return False
        raise


def ler(bucket, obj):
    """(dados, geração) ou (None, 0)."""
    try:
        meta = req("GET", f"{GCS}/storage/v1/b/{bucket}/o/{urllib.parse.quote(obj, safe='')}")
    except ErroGcp as e:
        if e.status == 404:
            return None, 0
        raise
    r = urllib.request.Request(meta["mediaLink"], headers={"Authorization": f"Bearer {token()}"})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return resp.read(), int(meta["generation"])


def listar(bucket, prefixo, limite=20):
    q = urllib.parse.urlencode({"prefix": prefixo, "maxResults": limite})
    return [(o["name"], int(o["size"])) for o in req("GET", f"{GCS}/storage/v1/b/{bucket}/o?{q}").get("items", [])]


def listar_tudo(bucket, prefixo, teto=20000):
    """TODOS os objetos do prefixo (página por página). Passou do teto = erro alto: lista cortada em silêncio já fez
    a cabine ignorar coisas (02/12: as 300 entregas MAIS VELHAS no lugar das novas)."""
    saida, pagina = [], None
    while True:
        q = {"prefix": prefixo, "maxResults": 1000, **({"pageToken": pagina} if pagina else {})}
        r = req("GET", f"{GCS}/storage/v1/b/{bucket}/o?{urllib.parse.urlencode(q)}")
        saida += [(o["name"], int(o["size"])) for o in r.get("items", [])]
        assert len(saida) <= teto, f"{prefixo}: mais de {teto} objetos (aumente o teto de propósito, nunca corte calado)"
        pagina = r.get("nextPageToken")
        if not pagina:
            return saida


def apagar(bucket, obj):
    try:
        req("DELETE", f"{GCS}/storage/v1/b/{bucket}/o/{urllib.parse.quote(obj, safe='')}")
    except ErroGcp as e:
        if e.status != 404:
            raise


def gravar_se(bucket, obj, dados, geracao):
    """Grava só se ninguém mudou desde a leitura (troca atômica). False = alguém chegou antes."""
    q = urllib.parse.urlencode({"uploadType": "media", "name": obj, "ifGenerationMatch": str(geracao)})
    try:
        req("POST", f"{GCS}/upload/storage/v1/b/{bucket}/o?{q}", bruto=dados,
            cab={"Content-Type": "application/octet-stream"})
        return True
    except ErroGcp as e:
        if e.status == 412:
            return False
        raise
