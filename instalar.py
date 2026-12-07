"""IMPERIUM — instalador da casa do cliente.

Roda no Cloud Shell DO CLIENTE, com a conta DELE. Tudo nasce na conta dele e é pago por ele.
A IMCORPTEC recebe só: a cabine LÊ o mural, DEPOSITA comandos na caixa e DISPARA o médico.
Nenhuma senha sai daqui: as chaves vão direto para o cofre do próprio cliente.
Pode rodar de novo a qualquer momento: continua de onde parou.
"""
import base64
import getpass
import hashlib
import json
import pathlib
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import escudo  # 06/12: trava, lixeira 90 d, registros travados 400 d, alarme (mesma pasta)

AQUI = pathlib.Path(__file__).resolve().parent
REG = "southamerica-east1"  # São Paulo
NEON = "https://console.neon.tech/api/v2"
# --ligar-max e --abrir-fora rodam no computador da IMCORPTEC, sem o pacote do cliente (que é quem traz o imcorptec.json)
IMC = {} if sys.argv[1:2] in (["--ligar-max"], ["--abrir-fora"]) else json.loads((AQUI / "imcorptec.json").read_text())
TOTAL = 10


def passo(n, t):
    print(f"\n[{n}/{TOTAL}] {t}", flush=True)


def falha(o_que, detalhe=""):
    print(f"\n✋ PAROU: {o_que}")
    if detalhe:
        print(f"   detalhe: {detalhe}")
    print("   Rode de novo o mesmo comando (python3 instalar.py): ele continua de onde parou.\n"
          "   Se parar no mesmo ponto, mande um print desta tela para a IMCORPTEC.")
    sys.exit(1)


def g(*a, projeto=None, entrada=None, checar=True, js=False, tentativas=1, pausa=15):
    cmd = ["gcloud", *a, "--quiet"] + ([f"--project={projeto}"] if projeto else []) + (["--format=json"] if js else [])
    for i in range(tentativas):
        r = subprocess.run(cmd, capture_output=True, text=True, input=entrada)
        if r.returncode == 0:
            break
        if i < tentativas - 1:
            time.sleep(pausa)  # permissão ou API recém-ligada leva um tempo para valer
    if checar and r.returncode:
        o_que, como = traduzir(r.stderr)
        falha(o_que or f"o Google recusou: gcloud {' '.join(a[:3])}",
              (f"{como}\n   " if como else "") + "o Google disse: " + r.stderr.strip()[-400:])
    return json.loads(r.stdout or "null") if js else r


def traduzir(stderr):
    """Função pura (prova_casa.py). O erro do Google em português e o que fazer. ("", "") = desconhecido (vai cru).
    Cada linha vem de um tropeço real ou documentado de conta de empresa: com 100 clientes, cada erro cru vira um
    chamado; traduzido, o cliente (ou o administrador dele) resolve sozinho."""
    s, b = stderr, stderr.lower()
    c = re.search(r"constraints/([a-z][\w.]+)", s, re.I)
    if c and "permission" not in b:
        return (f"uma regra da sua empresa barrou este passo ({c.group(1)})",
                "quem resolve é o administrador do Google da empresa: uma exceção SÓ neste projeto. Rode o "
                "instalador de novo: ele mostra as linhas exatas para o administrador (mande este print para a IMCORPTEC)")
    if "billing quota" in b:
        return ("a conta de faturamento chegou ao limite de projetos ligados a ela",
                "peça mais vagas ao Google (sai em ~1 dia): https://support.google.com/code/contact/billing_quota_increase "
                "— ou desligue o faturamento de um projeto que não usa mais — e rode de novo")
    if re.search(r"project[s]? quota|quota[^.\n]{0,40}project|project_quota", b):
        return ("a sua conta chegou ao limite de projetos do Google",
                "apague um projeto parado (console.cloud.google.com/cloud-resource-manager) ou peça mais: "
                "https://support.google.com/code/contact/project_quota_increase — e rode de novo")
    if "resourcemanager.projects.create" in b:
        return ("a sua conta não pode criar projetos nesta empresa",
                "peça ao administrador do Google da empresa o papel 'Criador de projetos' "
                "(roles/resourcemanager.projectCreator) — ou que ele mesmo rode o instalador")
    if re.search(r"reauthentication|refreshing your current auth|no active account|do not currently have an active", b):
        return ("o login no Google expirou", "rode de novo: o instalador refaz o login ali mesmo")
    if re.search(r"billing[^.\n]{0,60}(disabled|not enabled|closed|not open)|billing_disabled", b):
        return ("o faturamento deste projeto está desligado (ou a conta de faturamento foi fechada)",
                "confira em console.cloud.google.com/billing e rode de novo")
    if re.search(r"has not been used in project|service_disabled|it is disabled", b):
        return ("um serviço do Google acabou de ser ligado e ainda não vale", "espere 2 minutos e rode de novo")
    if "permission" in b and "denied" in b or "does not have permission" in b:
        return ("a sua conta não tem permissão para este passo",
                "quem instala precisa ser Proprietário (Owner) do projeto e poder ligar o faturamento")
    return "", ""


def neon(chave, metodo, caminho, corpo=None):
    for _ in range(30):
        rq = urllib.request.Request(NEON + caminho, method=metodo,
                                    data=None if corpo is None else json.dumps(corpo).encode(),
                                    headers={"Authorization": f"Bearer {chave}", "Accept": "application/json",
                                             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(rq, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code in (423, 429, 500, 502, 503):  # 423 = o Neon ainda está terminando a etapa anterior
                time.sleep(4)
                continue
            if e.code in (401, 403):
                falha("o Neon não aceitou a chave", "copie a chave inteira de novo (Neon → Account settings → API keys)")
            txt = e.read()[:300].decode(errors="replace")
            if "limit" in txt.lower() and "project" in txt.lower():
                falha("a sua conta do Neon chegou ao limite de projetos do plano",
                      f"apague um projeto que não usa no Neon ou suba o plano, e rode de novo. O Neon disse: {txt}")
            falha(f"o Neon respondeu {e.code}", txt)
        except (urllib.error.URLError, TimeoutError):
            time.sleep(4)
    falha("o Neon não respondeu")


# ───────── memória do instalador (para continuar de onde parou) ─────────
def estado_arq(nome):
    return pathlib.Path.home() / f".imperium-{nome}.json"


def guardar(nome, est):
    p = estado_arq(nome)
    p.write_text(json.dumps(est, indent=1))
    p.chmod(0o600)


# ───────── cofre do cliente (valor vai por stdin; nunca aparece) ─────────
def cofre_existe(pid, nome):
    return g("secrets", "describe", nome, projeto=pid, checar=False).returncode == 0


def cofre_tem_valor(pid, nome):
    return g("secrets", "versions", "access", "latest", f"--secret={nome}", projeto=pid,
             checar=False).returncode == 0


def cofre_ler(pid, nome):
    return g("secrets", "versions", "access", "latest", f"--secret={nome}", projeto=pid).stdout


def cofre_gravar(pid, nome, valor=None):
    if not cofre_existe(pid, nome):
        g("secrets", "create", nome, "--replication-policy=user-managed", f"--locations={REG}", projeto=pid,
          tentativas=3)  # só em São Paulo: TODO dado da casa fica no Brasil (cofre, banco, mural, imagens)
    if valor is not None:
        g("secrets", "versions", "add", nome, "--data-file=-", projeto=pid, entrada=valor)


def papel_cofre(pid, nome, membro, papel):
    g("secrets", "add-iam-policy-binding", nome, f"--member={membro}", f"--role={papel}", projeto=pid, tentativas=4)


def papel_projeto(pid, membro, papel):
    g("projects", "add-iam-policy-binding", pid, f"--member={membro}", f"--role={papel}", "--condition=None",
      tentativas=4)


def balde(pid, nome):
    if g("storage", "buckets", "describe", f"gs://{nome}", projeto=pid, checar=False).returncode:
        g("storage", "buckets", "create", f"gs://{nome}", f"--location={REG}", "--uniform-bucket-level-access", "--public-access-prevention",
          projeto=pid, tentativas=3)
    # O Google dá a todo balde novo leitura ao papel "Leitor" do projeto — que é o da pessoa da IMCORPTEC que acompanha
    # a casa. Aqui mora a CÓPIA DO BANCO (Arca): sem isto, "a IMCORPTEC não recebe cópia" seria falso (achado 04/12).
    # Fora também em balde que já existia: rodar o instalador de novo conserta casa antiga.
    for papel in ("roles/storage.legacyObjectReader", "roles/storage.legacyBucketReader"):
        tirar("storage", "buckets", "remove-iam-policy-binding", f"gs://{nome}", f"--member=projectViewer:{pid}",
              f"--role={papel}", projeto=pid)


def papel_balde(pid, nome, membro, papel):
    g("storage", "buckets", "add-iam-policy-binding", f"gs://{nome}", f"--member={membro}", f"--role={papel}",
      projeto=pid, tentativas=4)


def gravar_objeto(pid, url, texto):
    tmp = pathlib.Path.home() / ".imperium-tmp"
    tmp.write_text(texto)
    tmp.chmod(0o600)
    try:
        g("storage", "cp", str(tmp), url, projeto=pid, tentativas=3)
    finally:
        tmp.unlink()


def sql_preparo(nome, sal, hash_):
    db, papel = f"t_{nome}", f"app_{nome}"
    return f"""
REVOKE ALL ON DATABASE {db} FROM PUBLIC;
GRANT CONNECT ON DATABASE {db} TO {papel};
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE TABLE IF NOT EXISTS usuarios(login text PRIMARY KEY, sal bytea NOT NULL, hash bytea NOT NULL);
CREATE TABLE IF NOT EXISTS lancamentos(id bigserial PRIMARY KEY, descricao text NOT NULL,
                                       valor_centavos bigint NOT NULL);
GRANT USAGE ON SCHEMA public TO {papel};
GRANT SELECT ON usuarios TO {papel};
GRANT SELECT, INSERT ON lancamentos TO {papel};
GRANT USAGE ON SEQUENCE lancamentos_id_seq TO {papel};
INSERT INTO usuarios VALUES ('vigia', '\\x{sal.hex()}'::bytea, '\\x{hash_.hex()}'::bytea)
  ON CONFLICT (login) DO UPDATE SET sal = EXCLUDED.sal, hash = EXCLUDED.hash;
GRANT CREATE ON SCHEMA public TO {papel};
CREATE TABLE IF NOT EXISTS c_forma_acta (seq bigserial, _id text PRIMARY KEY, doc jsonb NOT NULL, txt text NOT NULL);
GRANT SELECT, INSERT ON c_forma_acta TO {papel};
GRANT USAGE ON SEQUENCE c_forma_acta_seq_seq TO {papel};
INSERT INTO lancamentos(descricao, valor_centavos)
  SELECT 'abertura da casa IMPERIUM', 0 WHERE NOT EXISTS (SELECT 1 FROM lancamentos);
"""


def perguntar(texto, padrao=None, valida=None, oculto=False):
    while True:
        v = (getpass.getpass(texto) if oculto else input(texto)).strip() or (padrao or "")
        if not valida or valida(v):
            return v
        print("   não entendi, tente de novo")


def identidade_porteiro(num):
    """Cria a conta do porteiro Google (IAP) no projeto. Chamada direta à API: não depende do 'gcloud beta'
    (no Mac ele não vem instalado e o gcloud travava tentando baixá-lo — ensaio de 30/11)."""
    tok = g("auth", "print-access-token").stdout.strip()
    url = f"https://serviceusage.googleapis.com/v1beta1/projects/{num}/services/iap.googleapis.com:generateServiceIdentity"
    for i in range(5):
        try:
            rq = urllib.request.Request(url, data=b"{}", method="POST",
                                        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
            urllib.request.urlopen(rq, timeout=60).read()
            return
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            if i == 4:
                falha("o Google não criou a conta do porteiro", str(getattr(e, "code", e))[:200])
            time.sleep(10)


def porteiro_papel(pid, servico, membro, papel):
    g("iap", "web", "add-iam-policy-binding", f"--member={membro}", f"--role={papel}", f"--region={REG}",
      "--resource-type=cloud-run", f"--service={servico}", projeto=pid, tentativas=4)


def regra_dominio(lp, fora, imc):
    """Função pura (provada em prova_casa.py). lp = regra 'só e-mails do nosso domínio' em vigor no projeto.
    Devolve a regra nova do PROJETO, ou None se nada precisa mudar:
      · sem regra (conta comum, ou organização que não restringe) → None
      · só a equipe da empresa vai entrar → acrescenta SÓ a IMCORPTEC à lista que a empresa já permite (estreito)
      · vai entrar gente de fora (Gmail, outra empresa) → abre para qualquer conta, SÓ neste projeto
    Quem de fato entra continua sendo a lista de Pessoas, dentro da licença."""
    if lp.get("allValues") == "ALLOW" or not (lp.get("allowedValues") or lp.get("allValues") == "DENY"):
        return None
    if fora == "s":
        return {"allValues": "ALLOW"}
    atuais = list(lp.get("allowedValues") or [])
    return None if imc in atuais else {"allowedValues": sorted(set(atuais) | {imc})}


def motivo_curto(stderr):
    """Função pura. O motivo do Google em palavras simples: a linha crua do gcloud cortava no meio do e-mail (ensaio2)."""
    m = (stderr.strip().splitlines() or ["o Google não disse o motivo"])[-1]
    m = re.sub(r"^ERROR: \([^)]*\)\s*", "", m).split(" This command is authenticated")[0]
    if "does not have permission" in m or "PERMISSION_DENIED" in m:
        return "o seu login não tem permissão de administrador da organização"
    return m[:200]


def depois_da_recusa(lp, fora, imc):
    """Função pura (prova_casa.py). O Google recusou abrir a exceção: só quem administra a ORGANIZAÇÃO pode (dono do
    projeto não basta — ensaio de 03/12). Devolve "sem_fora" quando, sem e-mails de fora, nada precisaria mudar (dá para
    seguir agora e abrir depois); senão "admin" (a IMCORPTEC nem entra: só o administrador resolve)."""
    return "sem_fora" if fora == "s" and regra_dominio(lp, "n", imc) is None else "admin"


SERVICOS = ("run.googleapis.com", "cloudbuild.googleapis.com", "artifactregistry.googleapis.com",
            "secretmanager.googleapis.com", "cloudscheduler.googleapis.com", "iam.googleapis.com",
            "iamcredentials.googleapis.com", "storage.googleapis.com", "cloudresourcemanager.googleapis.com",
            "iap.googleapis.com", "billingbudgets.googleapis.com")
GUARDAM_DADO = {"run.googleapis.com", "storage.googleapis.com", "secretmanager.googleapis.com",
                "artifactregistry.googleapis.com", "cloudbuild.googleapis.com"}
# Regras de organização que empresas grandes ligam e que barram a casa no MEIO da instalação (a de domínio tem a
# sua própria função, porque tem o caminho "seguir só com a equipe"). Conferidas de uma vez, antes de criar nada.
REGRAS = ("gcp.resourceLocations", "run.allowedIngress", "gcp.restrictServiceUsage", "iam.disableServiceAccountCreation",
          "gcp.restrictNonCmekServices", "cloudbuild.allowedWorkerPools")
SP = {"southamerica-east1", "in:southamerica-east1-locations", "in:br-locations", "in:southamerica-locations",
      "in:southamerica-low-carbon-locations"}  # os grupos do Google que contêm São Paulo (doc "defining-locations")
LONGE = ("us", "eu", "europe", "asia", "northamerica", "australia", "me", "africa", "ca", "uk", "jp", "kr", "cl", "mx",
         "southamerica-west1", "global")  # prefixos que com CERTEZA não incluem São Paulo


def _valores(lp, chave):
    return [str(v).removeprefix("is:") for v in (lp.get(chave) or [])]


def _longe_de_sp(v):
    n = v.removeprefix("in:").removesuffix("-locations")
    return v not in SP and not n.startswith("southamerica-east1") and any(n == p or n.startswith(p + "-") for p in LONGE)


def regras_que_barram(pols):
    """Função pura (prova_casa.py). pols = {restrição: política EFETIVA no projeto, como o gcloud devolve}.
    Devolve [(restrição, o que barra, a exceção SÓ neste projeto em YAML)]. Só acusa o que é CERTO: valor que não
    reconheço nunca barra (se barrar de verdade, o erro do Google sai traduzido por traduzir())."""
    out = []

    def lp(c):
        return (pols.get(c) or {}).get("listPolicy") or {}

    def lista(c, valores):
        return f"constraint: constraints/{c}\nlistPolicy:\n  allowedValues:\n" + "".join(f"  - {v}\n" for v in valores)

    def tudo(c):
        return f"constraint: constraints/{c}\nlistPolicy:\n  allValues: ALLOW\n"

    r = lp("gcp.resourceLocations")
    perm, neg = _valores(r, "allowedValues"), _valores(r, "deniedValues")
    if r.get("allValues") == "DENY" or set(neg) & SP or (perm and all(_longe_de_sp(v) for v in perm)):
        out.append(("gcp.resourceLocations", "a empresa só deixa criar recursos fora de São Paulo (a casa fica em São Paulo, "
                    "pela LGPD)", lista("gcp.resourceLocations", ["in:southamerica-east1-locations"])))
    r = lp("run.allowedIngress")
    perm, neg = _valores(r, "allowedValues"), _valores(r, "deniedValues")
    if r.get("allValues") == "DENY" or "all" in neg or (perm and "all" not in perm):
        out.append(("run.allowedIngress", "a empresa não deixa a Central receber acesso direto (ela fica atrás do porteiro "
                    "do Google, que confere quem entra)", lista("run.allowedIngress", ["all"])))
    r = lp("gcp.restrictServiceUsage")
    perm, neg = _valores(r, "allowedValues"), _valores(r, "deniedValues")
    falta = sorted(s for s in SERVICOS if s in neg or (perm and s not in perm) or r.get("allValues") == "DENY")
    if falta:
        out.append(("gcp.restrictServiceUsage", "a empresa bloqueia serviços do Google que a casa usa: " + ", ".join(falta),
                    lista("gcp.restrictServiceUsage", SERVICOS)))
    if ((pols.get("iam.disableServiceAccountCreation") or {}).get("booleanPolicy") or {}).get("enforced"):
        out.append(("iam.disableServiceAccountCreation", "a empresa não deixa criar as 2 contas de serviço da casa (o "
                    "cuidado e a agenda)", "constraint: constraints/iam.disableServiceAccountCreation\nbooleanPolicy:\n"
                    "  enforced: false\n"))
    r = lp("gcp.restrictNonCmekServices")
    if r.get("allValues") == "DENY" or set(_valores(r, "deniedValues")) & GUARDAM_DADO:
        out.append(("gcp.restrictNonCmekServices", "a empresa exige chave de criptografia própria (CMEK); a casa usa a "
                    "criptografia do Google (AES-256, sempre ligada)", tudo("gcp.restrictNonCmekServices")))
    r = lp("cloudbuild.allowedWorkerPools")
    if r.get("allValues") == "DENY" or _valores(r, "allowedValues"):
        out.append(("cloudbuild.allowedWorkerPools", "a empresa só deixa montar programas em máquinas próprias dela",
                    tudo("cloudbuild.allowedWorkerPools")))
    return out


def conferir_regras(pid):
    """ANTES de ligar os serviços e de criar qualquer coisa: lê as regras da empresa e, se alguma barra, diz TODAS de
    uma vez (nada de parar no passo 5, depois no 7...). Quem administra a organização libera aqui mesmo com 1 Enter;
    quem não administra recebe as linhas exatas para o administrador. Regra ilegível = segue (não inventa bloqueio)."""
    pols = {}
    for c in REGRAS:
        p = g("resource-manager", "org-policies", "describe", c, "--effective", projeto=pid, js=True, checar=False)
        if isinstance(p, dict):
            pols[c] = p
    barra = regras_que_barram(pols)
    if not barra:
        print("   regras da empresa: nada barra a casa")
        return
    print("\n   Regras da sua empresa que barram a casa (a exceção vale SÓ neste projeto; o resto fica como está):"
          + "".join(f"\n     • {o}" for _, o, _ in barra))
    org = org_do_projeto(pid)
    if oferecer_liberar(org, "   Você ADMINISTRA a organização do Google."):
        ruins = [c for c, _, y in barra if aplicar_regra(pid, y, tentativas=6).returncode]  # papel novo: até ~2 min
        if not ruins:
            print("   regras da empresa: exceções abertas SÓ neste projeto")
            return
        barra = [b for b in barra if b[0] in ruins]
    linhas ="".join(f"   printf '{y.replace(chr(10), chr(92) + 'n')}' > r{n}.yaml && gcloud resource-manager org-policies "
                     f"set-policy r{n}.yaml --project={pid}\n" for n, (_, _, y) in enumerate(barra, 1))
    falha(f"{len(barra)} regra(s) da sua empresa barram a casa — só o administrador do Google da empresa libera",
          "Quem resolve: o super-administrador do Google Workspace (quem entra em admin.google.com). Ele abre\n"
          "   shell.cloud.google.com com a conta DELE e roda, uma vez:\n"
          f"   gcloud organizations add-iam-policy-binding {org or 'ID_DA_ORGANIZACAO'} "
          "--member=user:$(gcloud config get account) --role=roles/orgpolicy.policyAdmin\n" + linhas
          + "   (a 1ª dá a ele o direito de mexer nas regras; as outras abrem a exceção SÓ neste projeto)")


def org_do_projeto(pid):
    anc = g("projects", "get-ancestors", pid, js=True, checar=False)
    return next((a["id"] for a in (anc if isinstance(anc, list) else []) if a.get("type") == "organization"), "")


def pode_dar_papel(org):
    """Quem instala ADMINISTRA a organização? (pode dar papéis nela). Só pergunta ao Google; não muda nada."""
    try:
        tok = g("auth", "print-access-token").stdout.strip()
        rq = urllib.request.Request(f"https://cloudresourcemanager.googleapis.com/v1/organizations/{org}:testIamPermissions",
                                    data=json.dumps({"permissions": ["resourcemanager.organizations.setIamPolicy"]}).encode(),
                                    method="POST", headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=30) as r:
            return "resourcemanager.organizations.setIamPolicy" in json.loads(r.read() or b"{}").get("permissions", [])
    except Exception:  # noqa: BLE001 — sem resposta = trata como quem não administra (o caminho seguro)
        return False


def aplicar_regra(pid, texto, tentativas=1):
    arq = pathlib.Path.home() / ".imperium-dominio.yaml"
    arq.write_text(texto)
    try:
        return g("resource-manager", "org-policies", "set-policy", str(arq), projeto=pid, checar=False,
                 tentativas=tentativas, pausa=20)
    finally:
        arq.unlink()


def oferecer_liberar(org, explica):
    """Quem instala ADMINISTRA a organização? Oferece liberar aqui mesmo (Enter = 1) e, se ele escolher, dá a ele o
    papel que falta — nem o super-administrador vem com ele. True = pode aplicar a exceção agora."""
    if not (org and pode_dar_papel(org)):
        return False
    print(explica + """
     1. Liberar agora   ← recomendado: dá a você o papel "Administrador de políticas da organização"
                          e abre a exceção SÓ neste projeto (o resto da empresa continua como está)
     2. Parar aqui""")
    if perguntar("   Escolha 1 ou 2 (Enter = 1): ", padrao="1", valida=lambda v: v in ("1", "2")) != "1":
        return False
    conta = g("config", "get", "account").stdout.strip()
    g("organizations", "add-iam-policy-binding", org, f"--member=user:{conta}",
      "--role=roles/orgpolicy.policyAdmin", "--condition=None", tentativas=3)
    return True


def abrir_para_imcorptec(pid, fora):
    """Roda ANTES de qualquer permissão à IMCORPTEC (fábrica, cabine, e-mail): numa empresa com a regra de domínio,
    sem isto a instalação pararia no meio (a regra barra também as contas de serviço de fora).
    Devolve a resposta de "e-mails de fora" que VALEU (o cliente pode desistir dela aqui e abrir depois)."""
    pol = g("resource-manager", "org-policies", "describe", "iam.allowedPolicyMemberDomains", "--effective",
            projeto=pid, js=True, checar=False)
    lp = (pol or {}).get("listPolicy", {}) if isinstance(pol, dict) else {}
    nova = regra_dominio(lp, fora, IMC.get("cliente_google", ""))  # com "s" não usa
    if nova is None:
        print("   regra de domínio: nada a mudar")
        return fora
    corpo = ("  allValues: ALLOW\n" if "allValues" in nova
             else "  allowedValues:\n" + "".join(f"  - {v}\n" for v in nova["allowedValues"]))
    texto = "constraint: constraints/iam.allowedPolicyMemberDomains\nlistPolicy:\n" + corpo
    r = aplicar_regra(pid, texto)
    if r.returncode == 0:
        print("   regra de domínio: exceção aberta SÓ neste projeto (o resto da sua empresa continua como está)")
        return fora
    motivo = motivo_curto(r.stderr)
    org = org_do_projeto(pid)
    # quem instala é o administrador: antes o instalador parava e mandava ELE rodar 2 comandos (ensaio2, 03/12)
    if oferecer_liberar(org, '\n   A regra "só e-mails do nosso domínio" barra esta casa, e você ADMINISTRA a organização.'):
        r = aplicar_regra(pid, texto, tentativas=6)  # papel novo leva até ~2 min para valer
        if r.returncode == 0:
            print("   regra de domínio: exceção aberta SÓ neste projeto")
            return fora
        motivo = motivo_curto(r.stderr)
    if depois_da_recusa(lp, fora, IMC.get("cliente_google", "")) == "sem_fora":
        # escolha numerada, recomendada no Enter: "seguir? [s/n]" foi lido ao contrário no ensaio2 (03/12)
        print(f"""
   Liberar e-mails de FORA (Gmail, outras empresas) nesta casa precisa do administrador do Google da empresa
   ({motivo}). Para a SUA equipe não precisa de nada.
     1. Seguir agora só com a sua equipe   ← recomendado: os de fora você libera depois, rodando de novo
     2. Parar aqui e chamar o administrador""")
        if perguntar("   Escolha 1 ou 2 (Enter = 1): ", padrao="1", valida=lambda v: v in ("1", "2")) == "1":
            print("   regra de domínio: nada a mudar (só e-mails da sua empresa, por enquanto)")
            return "n"
    org = org or "ID_DA_ORGANIZACAO"
    linha = texto.replace("\n", "\\n")
    falha("só o administrador do Google da sua empresa pode liberar esta casa (o seu login não administra a organização)",
          f"o Google respondeu: {motivo}\n"
          "   Quem resolve: o super-administrador do Google Workspace da empresa (quem entra em admin.google.com).\n"
          "   Ele abre o Cloud Shell (shell.cloud.google.com) com a conta DELE e roda estas 2 linhas, uma vez:\n"
          f"   gcloud organizations add-iam-policy-binding {org} --member=user:$(gcloud config get account) "
          "--role=roles/orgpolicy.policyAdmin\n"
          f"   printf '{linha}' > d.yaml && gcloud resource-manager org-policies set-policy d.yaml --project={pid}\n"
          "   (a 1ª dá a ele o direito de mexer na regra — nem o super-administrador vem com ele; "
          "a 2ª abre a exceção SÓ neste projeto)")


def oauth_proprio(pid, servico):
    """Login para e-mails de fora: o Google exige um "cliente OAuth" do próprio projeto (passo à mão, uma vez).
    O ID e a chave vão direto ao porteiro da SUA Central; nada sai da sua conta."""
    atual = g("iap", "settings", "get", "--resource-type=cloud-run", f"--service={servico}", f"--region={REG}",
              projeto=pid, js=True, checar=False)
    if ((atual or {}).get("accessSettings") or {}).get("oauthSettings", {}).get("clientId"):
        print("   login para e-mails de fora: já configurado")
        return
    c = "https://console.cloud.google.com/auth"
    print(f"""
   Agora o LOGIN para e-mails de fora (uns 5 minutos, só desta vez). Siga também o painel do tutorial:
     1. Abra {c}/overview?project={pid}  → "Começar" (Get started):
        nome do app: IMPERIUM · e-mail de suporte: o seu · Público: EXTERNO · contato: o seu → Criar
     2. Abra {c}/audience?project={pid}  → "Publicar app" (Publish app) → Confirmar
        (fica "Em produção": quem entra continua sendo só quem está em Pessoas)
     3. Abra {c}/clients/create?project={pid}  → Tipo: "Aplicativo da Web" · Nome: IMPERIUM → Criar
        Aparece o "ID do cliente" e a "Chave secreta do cliente": deixe a janela aberta.""")
    cid = perguntar("   Cole o ID do cliente (termina em .apps.googleusercontent.com): ",
                    valida=lambda v: v.endswith(".apps.googleusercontent.com") and " " not in v)
    segredo = perguntar("   Cole a chave secreta do cliente (ela NÃO aparece na tela): ", oculto=True,
                        valida=lambda v: len(v) >= 8 and " " not in v)
    arq = pathlib.Path.home() / ".imperium-oauth.yaml"
    arq.write_text(f"accessSettings:\n  oauthSettings:\n    clientId: {cid}\n    clientSecret: {segredo}\n")
    arq.chmod(0o600)
    del segredo
    try:
        g("iap", "settings", "set", str(arq), "--resource-type=cloud-run", f"--service={servico}", f"--region={REG}",
          projeto=pid, tentativas=3)
    finally:
        arq.unlink()
    print(f"""
     4. Na mesma janela do cliente, em "URIs de redirecionamento autorizados" → "Adicionar URI", cole:
        https://iap.googleapis.com/v1/oauth/clientIds/{cid}:handleRedirect
        e clique em Salvar.""")
    perguntar("   Aperte Enter quando tiver salvo: ", padrao="ok")


REAUT = {"method": "LOGIN", "maxAge": f"{12 * 3600}s", "policyType": "MINIMUM"}  # decisão do Gustavo (05/12): 12 h


def porteiro_reautenticar(pid, num, servico):
    """A cada 12 h o porteiro do Google pede o login de novo (quem tem chave de acesso no Google vê a digital).
    Pela API com MÁSCARA, nunca pelo 'gcloud iap settings set': esse SUBSTITUI tudo (medido na ensaio2, 05/12:
    gravar outro campo apagou a reautenticação) e apagaria o login próprio de quem entra com Gmail. Idempotente."""
    nome = f"projects/{num}/iap_web/cloud_run-{REG}/services/{servico}"
    corpo = json.dumps({"name": nome, "accessSettings": {"reauthSettings": REAUT}}).encode()
    volta, erro = {}, ""
    for i in range(4):  # porteiro recém-ligado leva um tempo para aceitar configuração
        tok = g("auth", "print-access-token").stdout.strip()
        rq = urllib.request.Request(
            f"https://iap.googleapis.com/v1/{nome}:iapSettings?updateMask=iapSettings.accessSettings.reauthSettings",
            data=corpo, method="PATCH", headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
                                                "x-goog-user-project": pid})
        try:
            with urllib.request.urlopen(rq, timeout=60) as r:
                volta = json.loads(r.read() or b"{}")
            break
        except urllib.error.HTTPError as e:
            erro = f"{e.code}: {e.read().decode(errors='replace')[-300:]}"
            time.sleep(15 * (i < 3))
    if ((volta.get("accessSettings") or {}).get("reauthSettings") or {}) != REAUT:  # a verdade é o que o Google gravou
        falha("não consegui ligar o 'login de novo a cada 12 h' no porteiro da Central", erro or json.dumps(volta)[:300])


def pulso_env(pid, nome):
    """O que a Central precisa saber do PULSO (trabalho de fundo sem CPU sempre ligada). Função pura."""
    return {"FORMA_PULSO": "agenda", "FORMA_PULSO_JOB": f"projects/{pid}/locations/{REG}/jobs/pulsus-{nome}",
            "FORMA_PULSO_SA": f"pulsus-{nome}@{pid}.iam.gserviceaccount.com"}


def tirar(*a, projeto=None):
    """Tira um acesso. Já não ter = ok (rodar de novo); qualquer outro erro para tudo (falhar fechado)."""
    r = g(*a, projeto=projeto, checar=False)
    if r.returncode and "not found" not in r.stderr.lower():
        falha(f"não consegui tirar um acesso: gcloud {' '.join(a[:3])}", r.stderr.strip()[-400:])


def conta_da_central(pid, nome, segredos):
    """A Central (a parte que a internet alcança e que mexe com o dinheiro) roda com uma conta SÓ DELA: lê os segredos
    dela e NADA no projeto (o porteiro e o pulso ela ganha em cada recurso). Antes rodava com a conta padrão do Google,
    a mesma que constrói os programas — e essa pode apagar qualquer arquivo do projeto, inclusive as cópias da Arca:
    quem invadisse a Central apagaria as cópias antes de sequestrar os dados (achado 04/12)."""
    sa = f"central-{nome}@{pid}.iam.gserviceaccount.com"
    if g("iam", "service-accounts", "describe", sa, projeto=pid, checar=False).returncode:
        g("iam", "service-accounts", "create", f"central-{nome}", "--display-name=Central (só o necessário)", projeto=pid)
    for s_ in segredos:
        papel_cofre(pid, s_, f"serviceAccount:{sa}", "roles/secretmanager.secretAccessor")
    return sa


PAPEL_MAX, PERMISSAO_MAX = "imperiumMax", "aiplatform.endpoints.predict"


def ligar_max(pid, nome):
    """O Max (assistente) pergunta ao Gemini do Google Cloud da PRÓPRIA empresa: sem chave de ninguém (05/12/2026).
    A conta da Central ganha um papel feito sob medida com UMA permissão — perguntar ao modelo (doc "access control"
    do Vertex: "Make prompt requests → aiplatform.endpoints.predict") — e nada mais; papel que alguém alargou volta a
    ter só ela. Opcional: regra da empresa que barra o Vertex NÃO para a casa — o Max responde só com o que a Central
    sabe com certeza (modo símbolo). Devolve True se ligou."""
    sa = f"serviceAccount:central-{nome}@{pid}.iam.gserviceaccount.com"
    if g("services", "enable", "aiplatform.googleapis.com", projeto=pid, checar=False, tentativas=3).returncode:
        print("   aviso: o Google não ligou o Gemini neste projeto (regra da empresa?). O Max responde sem IA.")
        return False
    atual = g("iam", "roles", "describe", PAPEL_MAX, projeto=pid, checar=False, js=True)
    acao = "create" if not atual else "update" if atual.get("includedPermissions") != [PERMISSAO_MAX] else None
    if acao and g("iam", "roles", acao, PAPEL_MAX, "--title=Max: perguntar ao Gemini", f"--permissions={PERMISSAO_MAX}",
                  *(["--stage=GA"] if acao == "create" else []), projeto=pid, checar=False).returncode:
        print("   aviso: não consegui criar o papel do Max. O Max responde sem IA.")
        return False
    if g("projects", "add-iam-policy-binding", pid, f"--member={sa}", f"--role=projects/{pid}/roles/{PAPEL_MAX}",
         "--condition=None", "--format=none", checar=False, tentativas=4).returncode:
        print("   aviso: não consegui dar o papel do Max à Central. O Max responde sem IA.")
        return False
    return True


def fechar_depois_de_construir(pid, computa):
    """Depois de construir: (1) a conta padrão perde o papel de construir — serviço que um dia nascer sem conta própria
    nasce sem poder; (2) TODO balde do projeto fica com a trava de acesso público, inclusive os que o Cloud Build cria
    sozinho no meio da instalação (achado 04/12: os da ensaio2 ficaram sem a trava)."""
    tirar("projects", "remove-iam-policy-binding", pid, f"--member=serviceAccount:{computa}",
          "--role=roles/cloudbuild.builds.builder", "--condition=None")
    for b in g("storage", "buckets", "list", "--format=value(name)", projeto=pid).stdout.split():
        g("storage", "buckets", "update", f"gs://{b}", "--public-access-prevention", projeto=pid, tentativas=3)


def separar_central(pid, nome):
    """Casa instalada ANTES de 04/12: a Central passa a rodar com a conta só dela (o que a instalação faz hoje), a conta
    padrão perde o poder de construir e todo balde ganha a trava. Nenhum dado muda. Ordem segura: dá o novo → troca →
    confere que a Central subiu com a conta nova → só então tira o velho (parou no meio = nada quebra; rodar de novo
    continua). Uso: python3 instalar.py --separar-central PROJETO NOME"""
    num = g("projects", "describe", pid, js=True)["projectNumber"]
    computa = f"{num}-compute@developer.gserviceaccount.com"
    servico, job = f"central-{nome}", f"medicus-{nome}"
    if g("run", "jobs", "describe", job, f"--region={REG}", projeto=pid, checar=False).returncode:
        job = f"medico-{nome}"  # casa da 1ª geração
    t = g("run", "jobs", "describe", job, f"--region={REG}", projeto=pid, js=True)["spec"]["template"]["spec"]["template"]["spec"]
    medico = t["serviceAccountName"]
    memoria = next(e["value"] for e in t["containers"][0]["env"] if e["name"] == "BUCKET")
    s = g("run", "services", "describe", servico, f"--region={REG}", projeto=pid, js=True)
    segredos = sorted({e["valueFrom"]["secretKeyRef"]["name"] for e in s["spec"]["template"]["spec"]["containers"][0].get("env", [])
                       if "valueFrom" in e})  # os que a Central usa HOJE (casa antiga pode ter outros nomes)
    central = conta_da_central(pid, nome, segredos)
    porteiro_papel(pid, servico, f"serviceAccount:{central}", "roles/iap.admin")
    pulso = g("run", "jobs", "describe", f"pulsus-{nome}", f"--region={REG}", projeto=pid, checar=False).returncode == 0
    if pulso:
        g("run", "jobs", "add-iam-policy-binding", f"pulsus-{nome}", f"--region={REG}", f"--member=serviceAccount:{central}",
          "--role=roles/run.invoker", projeto=pid, tentativas=4)
    g("iam", "service-accounts", "add-iam-policy-binding", central, f"--member=serviceAccount:{medico}",
      "--role=roles/iam.serviceAccountUser", projeto=pid, tentativas=4)
    url = f"gs://{memoria}/config/{servico}.json"
    m = json.loads(g("storage", "cat", url, projeto=pid).stdout)
    m["template"]["serviceAccount"] = central  # o molde com que o Medicus reconstrói: senão um REINICIAR voltaria à velha
    gravar_objeto(pid, url, json.dumps(m))
    g("run", "services", "update", servico, f"--service-account={central}", f"--region={REG}", projeto=pid, tentativas=3, pausa=20)
    s = g("run", "services", "describe", servico, f"--region={REG}", projeto=pid, js=True)
    st = s.get("status", {})
    pronta = any(c.get("type") == "Ready" and c.get("status") == "True" for c in st.get("conditions", []))
    if (s["spec"]["template"]["spec"].get("serviceAccountName") != central or not pronta
            or st.get("latestReadyRevisionName") != st.get("latestCreatedRevisionName")):
        falha("a Central não subiu com a conta nova", "nada antigo foi tirado: ela segue no ar como estava; rode de novo")
    # quem ATENDE tem de ser a revisão nova: tráfego preso numa antiga (volta de versão) ainda roda com a conta velha
    if {x.get("revisionName") for x in st.get("traffic", []) if x.get("percent")} != {st.get("latestReadyRevisionName")}:
        falha("o tráfego da Central está preso numa revisão antiga (volta de versão?)",
              "nada antigo foi tirado: resolva a versão no ar pela cabine e rode de novo")
    for s_ in segredos:
        tirar("secrets", "remove-iam-policy-binding", s_, f"--member=serviceAccount:{computa}",
              "--role=roles/secretmanager.secretAccessor", projeto=pid)
    tirar("iap", "web", "remove-iam-policy-binding", f"--member=serviceAccount:{computa}", "--role=roles/iap.admin",
          f"--region={REG}", "--resource-type=cloud-run", f"--service={servico}", projeto=pid)
    if pulso:
        tirar("run", "jobs", "remove-iam-policy-binding", f"pulsus-{nome}", f"--region={REG}",
              f"--member=serviceAccount:{computa}", "--role=roles/run.invoker", projeto=pid)
    tirar("iam", "service-accounts", "remove-iam-policy-binding", computa, f"--member=serviceAccount:{medico}",
          "--role=roles/iam.serviceAccountUser", projeto=pid)
    fechar_depois_de_construir(pid, computa)
    print(f"✅ {servico}: roda com a conta só dela; a conta padrão não lê os segredos nem constrói; baldes travados")


def ligar_pulso(pid, nome, url, servico, central, imagem):
    """O PULSO da Central: agenda do CLIENTE (a cada 15 min) → job pulsus → POST /tarefas/pulso pelo porteiro.
    Sem relógio dentro da Central: ela é cobrada só enquanto atende e o banco dorme quando ninguém usa (medido no
    ensaio: CPU sempre ligada ~US$ 62/mês + banco acordado 24 h). É do cliente: fica se ele sair. Rodar de novo só confere."""
    sa = pulso_env(pid, nome)["FORMA_PULSO_SA"]
    if g("iam", "service-accounts", "describe", sa, projeto=pid, checar=False).returncode:
        g("iam", "service-accounts", "create", f"pulsus-{nome}", "--display-name=Pulso da Central (trabalho de fundo)", projeto=pid)
    g("iam", "service-accounts", "add-iam-policy-binding", sa, f"--member=serviceAccount:{sa}",
      "--role=roles/iam.serviceAccountTokenCreator", projeto=pid, tentativas=4)  # assina o próprio JWT do porteiro
    porteiro_papel(pid, servico, f"serviceAccount:{sa}", "roles/iap.httpsResourceAccessor")
    job = f"pulsus-{nome}"
    g("run", "jobs", "deploy", job, f"--image={imagem}", f"--region={REG}", f"--service-account={sa}",
      f"--set-env-vars=CENTRAL_URL={url}", "--max-retries=0", "--task-timeout=900", "--memory=512Mi", projeto=pid,
      tentativas=3, pausa=20)
    for membro in (f"serviceAccount:{sa}", f"serviceAccount:{central}"):  # a agenda roda o job; a Central cutuca
        g("run", "jobs", "add-iam-policy-binding", job, f"--region={REG}", f"--member={membro}", "--role=roles/run.invoker",
          projeto=pid, tentativas=4)
    uri = f"https://run.googleapis.com/v2/projects/{pid}/locations/{REG}/jobs/{job}:run"
    # (01/12) de 15 em 15 min só no expediente; fora dele, de hora em hora. Cada pulso deixa o banco ~5 min acordado:
    # à noite, 4 por hora = banco acordado 35% da madrugada; 1 por hora = 9%. Trabalho novo não espera: a Central cutuca.
    for agenda, quando in ((f"pulso-{nome}", "15,30,45 7-19 * * 1-5"), (f"pulso-hora-{nome}", "0 * * * *")):
        acao = "update" if g("scheduler", "jobs", "describe", agenda, f"--location={REG}", projeto=pid,
                             checar=False).returncode == 0 else "create"
        g("scheduler", "jobs", acao, "http", agenda, f"--location={REG}", f"--schedule={quando}",
          "--time-zone=America/Sao_Paulo", f"--uri={uri}", "--http-method=POST", f"--oauth-service-account-email={sa}",
          "--oauth-token-scope=https://www.googleapis.com/auth/cloud-platform", projeto=pid, tentativas=3)


ORCAMENTO_REAIS = 60  # Google normal da casa ≈ R$ 2–10/mês: R$ 60 só chega se algo mudou (CPU sempre ligada, laço preso)
REGRAS_ORCAMENTO = ("--threshold-rule=percent=0.5", "--threshold-rule=percent=0.9", "--threshold-rule=percent=1.0",
                    "--threshold-rule=percent=1.0,basis=forecasted-spend")


def alarme_orcamento(pid, nome, reais=ORCAMENTO_REAIS):
    """Alarme de gasto do Google na conta de cobrança DO CLIENTE, só para o projeto da casa: e-mail para quem administra
    a cobrança em 50%, 90%, 100% e quando a PREVISÃO do mês passa de 100%. Só avisa (o Google não corta por orçamento).
    Rodar de novo não duplica: mesmo valor = nada; valor novo = troca."""
    g("services", "enable", "billingbudgets.googleapis.com", projeto=pid, tentativas=3)  # casa antiga não tinha a API
    conta = g("billing", "projects", "describe", pid, js=True)["billingAccountName"].split("/")[-1]
    moeda = g("billing", "accounts", "describe", conta, js=True).get("currencyCode", "BRL")
    valor = reais if moeda == "BRL" else -(-reais * 10_000 // 55_501)  # conta em dólar: PTAX de 01/12/2026, para cima
    titulo = f"IMPERIUM casa {nome}"
    for b in g("billing", "budgets", "list", f"--billing-account={conta}", projeto=pid, js=True) or []:
        if b.get("displayName") != titulo:
            continue
        if str(b.get("amount", {}).get("specifiedAmount", {}).get("units")) == str(valor):
            return valor, moeda
        g("billing", "budgets", "delete", b["name"], projeto=pid)
    g("billing", "budgets", "create", f"--billing-account={conta}", f"--display-name={titulo}",
      f"--budget-amount={valor}{moeda}", f"--filter-projects=projects/{pid}", *REGRAS_ORCAMENTO, projeto=pid, tentativas=3)
    return valor, moeda


SEM_FATURAMENTO = ("o seu Google ainda não tem uma conta de faturamento (o cartão)",
                   "o Google só liga os serviços da casa com um cartão cadastrado (uso normal: poucos dólares por mês).\n"
                   "   Cadastre o cartão aqui: https://console.cloud.google.com/billing/create\n"
                   "   A empresa JÁ paga o Google Cloud? Peça a quem administra a cobrança 2 papéis para este e-mail, na\n"
                   "   conta de faturamento: Billing Account User (liga o projeto) e Billing Account Costs Manager (cria o\n"
                   "   alarme de gasto da casa — só o primeiro e a instalação para no meio).")


def projeto_com_faturamento(est):
    """Passo 1. O cartão é conferido ANTES de criar o projeto: conta sem faturamento para aqui, sem projeto órfão e
    sem pergunta à toa (teste do Gustavo com um Gmail, 05/12: criava o projeto e só depois parava). Rodar de novo:
    projeto com faturamento já ligado (até por outra pessoa) segue direto. Devolve o id do projeto."""
    if est.get("projeto") and g("projects", "describe", est["projeto"], "--format=value(lifecycleState)",
                                checar=False).stdout.strip() == "DELETE_REQUESTED":
        # 07/12: a casa antiga com este nome foi apagada; o estado salvo apontava para projeto e banco que não existem mais
        nome = est["nome"]
        est.clear()
        est["nome"] = nome
        print("   a casa antiga com este nome foi apagada: começo uma nova do zero")
    pid = est.get("projeto") or f"imperium-{est['nome']}-{secrets.token_hex(2)}"
    existe = g("projects", "describe", pid, checar=False).returncode == 0
    if existe and g("billing", "projects", "describe", pid, js=True, tentativas=3).get("billingEnabled"):
        return pid
    contas = g("billing", "accounts", "list", "--filter=open=true", js=True) or []
    if not contas:
        falha(*SEM_FATURAMENTO)
    conta = contas[0]
    if len(contas) > 1:
        for i, c in enumerate(contas, 1):
            print(f"   {i}. {c['displayName']}")
        conta = contas[int(perguntar("Qual conta de faturamento usar? (número): ",
                                     valida=lambda v: v.isdigit() and 1 <= int(v) <= len(contas))) - 1]
    if not existe:
        g("projects", "create", pid, f"--name=IMPERIUM {est['nome']}", tentativas=2)
    est["projeto"] = pid
    guardar(est["nome"], est)
    g("billing", "projects", "link", pid, f"--billing-account={conta['name'].split('/')[-1]}", tentativas=3)
    return pid


def quem_entra(pid, ant):
    """Vai entrar gente de FORA da empresa? Conta SEM organização do Google (ex.: Gmail) não pergunta: lá não existe
    "a empresa", e o Google só tem login pronto para projeto DENTRO de organização (doc do IAP: sem ele a Central
    responde 502 "Empty Google Account OAuth client ID(s)/secret(s)") — então o login próprio (Passo 4) é obrigatório.
    Não conseguiu ler a organização (erro não é "sem organização"): pergunta, como sempre."""
    anc = g("projects", "get-ancestors", pid, js=True, checar=False)
    if isinstance(anc, list) and not any(a.get("type") == "organization" for a in anc):
        print("   conta sem organização no Google (ex.: Gmail): todo e-mail conta como de fora,\n"
              "   então mais adiante o instalador pede o LOGIN próprio da casa (Passo 4 do tutorial)")
        return "s"
    return perguntar("Vai entrar alguém com e-mail de FORA da sua empresa (Gmail, outra empresa, a IMCORPTEC)? [s/n]"
                     + (f" (Enter = {ant}): " if ant else ": "), padrao=ant, valida=lambda v: v.lower() in ("s", "n")).lower()


def com_login():
    """Conta ativa no gcloud, ANTES de perguntar ou criar qualquer coisa. Cloud Shell em aba nova (ou parado) abre sem
    login e o gcloud recusa tudo — ensaio2, 03/12: parou no passo 1 com a mensagem crua do Google. Sem login: faz o
    login aqui mesmo (link + código) e segue. Devolve a conta, que aparece na tela (conta errada = Ctrl+C)."""
    def conta():
        c = g("config", "get", "account", checar=False).stdout.strip()
        return c if c and g("auth", "print-access-token", checar=False).returncode == 0 else ""
    c = conta()
    if not c:
        print("\n   O Cloud Shell está SEM login no Google agora (acontece com aba nova ou parada).\n"
              "   Vai aparecer um link: abra, entre com o Google da EMPRESA, copie o código e cole aqui embaixo.\n")
        subprocess.run(["gcloud", "auth", "login", "--no-launch-browser"])  # interativo: o cliente vê e responde
        c = conta()
    if not c:
        falha("o login no Google não terminou", "rode de novo (python3 instalar.py) e conclua o login pelo link")
    print(f"   entrando como {c}  (se não for o Google da empresa, aperte Ctrl+C)")
    return c


def main():
    print("═" * 60 + "\n  IMPERIUM — Fundatio: a sua Domus (casa) em uns 10 minutos\n" + "═" * 60)
    conta = com_login()
    nome = perguntar("Nome curto da empresa (só letras minúsculas e números, ex.: padaria): ",
                     valida=lambda v: re.fullmatch(r"[a-z][a-z0-9]{2,14}", v) is not None)
    est = json.loads(estado_arq(nome).read_text()) if estado_arq(nome).exists() else {"nome": nome}

    passo(1, "projeto na sua conta Google + faturamento")
    pid = projeto_com_faturamento(est)
    g("config", "set", "project", pid)
    print(f"   ok: {pid}")

    passo(2, "ligando os serviços do Google (pode levar 1–2 min)")
    g("services", "enable", "cloudresourcemanager.googleapis.com", projeto=pid, tentativas=3)  # para ler as regras
    fora = est["fora"] = quem_entra(pid, est.get("fora"))  # muda de ideia rodando de novo (Enter = mantém a anterior)
    guardar(nome, est)
    conferir_regras(pid)  # ANTES de ligar o resto e de criar qualquer coisa: o que barra, tudo de uma vez
    g("services", "enable", *SERVICOS, projeto=pid, tentativas=3)
    num = g("projects", "describe", pid, js=True)["projectNumber"]
    identidade_porteiro(num)
    fora = est["fora"] = abrir_para_imcorptec(pid, fora)
    guardar(nome, est)
    computa = f"{num}-compute@developer.gserviceaccount.com"
    print("   ok")

    passo(3, "banco de dados no Neon (na SUA conta Neon, em São Paulo)")
    if cofre_tem_valor(pid, "neon-api"):
        chave = cofre_ler(pid, "neon-api").strip()
    else:
        chave = perguntar("Cole a chave do Neon (ela NÃO aparece na tela) e aperte Enter: ", oculto=True,
                          valida=lambda v: len(v) > 20)
        neon(chave, "GET", "/projects?limit=1&org_id=" + urllib.parse.quote(_org(chave)))
        cofre_gravar(pid, "neon-api", chave)
    if not est.get("neon"):  # a organização só importa ao criar: rodar de novo não pergunta de novo
        r = neon(chave, "POST", "/projects", {"project": {"name": f"imperium-{nome}", "region_id": "aws-sa-east-1",
                                                          "pg_version": 17, "org_id": _org(chave)}})
        est["neon"], est["ramo"] = r["project"]["id"], r["branch"]["id"]
        est["dono_db"] = r["roles"][0]["name"] if r.get("roles") else "neondb_owner"
        guardar(nome, est)  # antes do cofre: rodar de novo nunca cria um segundo banco
        cofre_gravar(pid, "neon-admin", r["connection_uris"][0]["connection_uri"])
    pn, ramo = est["neon"], est["ramo"]
    base = f"/projects/{pn}/branches/{ramo}"
    if not cofre_tem_valor(pid, "neon-admin"):
        q = urllib.parse.urlencode({"role_name": est.get("dono_db", "neondb_owner"), "database_name": "neondb"})
        cofre_gravar(pid, "neon-admin", neon(chave, "GET", f"/projects/{pn}/connection_uri?{q}")["uri"])
    adm = urllib.parse.urlparse(cofre_ler(pid, "neon-admin").strip())
    if f"t_{nome}" not in {d["name"] for d in neon(chave, "GET", base + "/databases")["databases"]}:
        neon(chave, "POST", base + "/databases", {"database": {"name": f"t_{nome}", "owner_name": adm.username}})
    if not cofre_tem_valor(pid, f"{nome}-db"):  # o papel nasce por SQL no preparo, sem poder nenhum (pela API do Neon
        # nasceria em neon_superuser: lê e escreve tudo, cria papéis, e nem o dono do banco troca a senha dele)
        senha = secrets.token_urlsafe(32)
        cofre_gravar(pid, f"{nome}-db", f"postgresql://app_{nome}:{urllib.parse.quote(senha, safe='')}@"
                                        f"{adm.hostname}/t_{nome}?sslmode=require")
        del senha
    print("   ok")

    passo(4, "cofre: as chaves ficam guardadas na sua conta")
    if not cofre_tem_valor(pid, f"{nome}-vigia"):
        cofre_gravar(pid, f"{nome}-vigia", json.dumps({"login": "vigia", "senha": secrets.token_urlsafe(24)}))
    vigia = json.loads(cofre_ler(pid, f"{nome}-vigia"))
    sal = secrets.token_bytes(16)
    preparo = sql_preparo(nome, sal, hashlib.scrypt(vigia.pop("senha").encode(), salt=sal, n=2**14, r=8, p=1))
    if not cofre_tem_valor(pid, "central-chave"):  # a Central cifra com ela os segredos que guarda no banco
        cofre_gravar(pid, "central-chave", base64.b64encode(secrets.token_bytes(32)).decode())
    cofre_gravar(pid, "medico-chave")  # vazio: a chave nasce DENTRO do médico, nem este instalador a vê
    print("   ok")

    passo(5, "montando os programas na sua nuvem (3–5 min)")
    papel_projeto(pid, f"serviceAccount:{computa}", "roles/cloudbuild.builds.builder")
    if g("artifacts", "repositories", "describe", "imperium", f"--location={REG}", projeto=pid,
         checar=False).returncode:
        g("artifacts", "repositories", "create", "imperium", "--repository-format=docker", f"--location={REG}",
          projeto=pid, tentativas=3)
    # imagens não crescem para sempre: guarda as 10 mais recentes de cada programa (a do ar e as de voltar), apaga o resto > 30 dias
    pol = pathlib.Path.home() / ".imperium-limpeza.json"
    pol.write_text('[{"name": "guardar-10-recentes", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 10}}, {"name": "apagar-velhas", "action": {"type": "Delete"}, "condition": {"olderThan": "30d"}}]')
    g("artifacts", "repositories", "set-cleanup-policies", "imperium", f"--location={REG}", f"--policy={pol}", "--no-dry-run",
      projeto=pid, tentativas=3)
    pol.unlink()
    repo = f"{REG}-docker.pkg.dev/{pid}/imperium"
    img = {}
    for parte in ("boas_vindas", "medicus", "pulsus"):
        g("builds", "submit", str(AQUI / parte), f"--tag={repo}/{parte}:v1", f"--region={REG}", projeto=pid,
          tentativas=3, pausa=30)
        dig = g("artifacts", "docker", "images", "describe", f"{repo}/{parte}:v1", projeto=pid,
                js=True)["image_summary"]["digest"]
        img[parte] = f"{repo}/{parte}@{dig}"
        print(f"   {parte}: pronto")
    fechar_depois_de_construir(pid, computa)

    passo(6, "a Central de boas-vindas, atrás do porteiro Google")
    servico = f"central-{nome}"
    medico = f"medicus-{nome}@{pid}.iam.gserviceaccount.com"
    dono = g("config", "get-value", "account").stdout.strip().lower()
    url = f"https://{servico}-{num}.{REG}.run.app"
    central = conta_da_central(pid, nome, (f"{nome}-db", "central-chave"))
    ligar_max(pid, nome)
    # O MESMO modelo das Centrais da Forma: a Central de verdade chega depois só trocando a imagem (entrega assinada)
    env = {"FORMA_PORTEIRO": "iap", "FORMA_IAP_AUD": f"/projects/{num}/locations/{REG}/services/{servico}",
           "FORMA_ADMINS": dono, "FORMA_MEDICO": medico, "NEOTASS_WORKER": "on", "PUBLIC_APP_URL": url,
           "CENTRAL": servico, "VERSAO": img["boas_vindas"].rsplit(":", 1)[1][:12], **pulso_env(pid, nome)}
    seg = {"DATABASE_URL": f"{nome}-db", "NEOTASS_CHAVE_SEGREDOS": "central-chave"}
    g("run", "deploy", servico, f"--image={img['boas_vindas']}", f"--region={REG}", "--no-allow-unauthenticated", "--iap",
      f"--service-account={central}", "--min-instances=0", "--max-instances=2", "--memory=1Gi", "--cpu=1",
      "--concurrency=40", "--timeout=900", "--set-env-vars=" + ",".join(f"{k}={v}" for k, v in env.items()),
      "--set-secrets=" + ",".join(f"{k}={v}:latest" for k, v in seg.items()), projeto=pid, tentativas=3, pausa=20)
    g("run", "services", "update-traffic", servico, "--to-latest", f"--region={REG}", projeto=pid)
    g("run", "services", "add-iam-policy-binding", servico, f"--region={REG}", "--role=roles/run.invoker",
      f"--member=serviceAccount:service-{num}@gcp-sa-iap.iam.gserviceaccount.com", projeto=pid, tentativas=4)
    # dono entra; a Central administra SÓ o próprio porteiro (Pessoas põe/tira e-mails)
    for membro, papel in ((f"user:{dono}", "roles/iap.httpsResourceAccessor"), (f"serviceAccount:{central}", "roles/iap.admin")):
        porteiro_papel(pid, servico, membro, papel)
    # a fábrica da IMCORPTEC pode ENTREGAR imagem no seu repositório (não publica: só o Medicus, com digital)
    g("artifacts", "repositories", "add-iam-policy-binding", "imperium", f"--location={REG}",
      f"--member=serviceAccount:{IMC['fabrica']}", "--role=roles/artifactregistry.writer", projeto=pid, tentativas=4)
    ligar_pulso(pid, nome, url, servico, central, img["pulsus"])
    v, m = alarme_orcamento(pid, nome)
    print(f"   ok: alarme de gasto do Google em {m} {v}/mês (e-mail para quem administra a cobrança)")
    modelo = {"ingress": "INGRESS_TRAFFIC_ALL", "iapEnabled": True, "template": {
        "serviceAccount": central, "scaling": {"minInstanceCount": 0, "maxInstanceCount": 2},
        "maxInstanceRequestConcurrency": 40, "timeout": "900s",  # 900 s: o pulso (fila + captação) cabe num pedido
        "containers": [{"image": img["boas_vindas"], "env": [{"name": k, "value": v} for k, v in env.items()] + [
            {"name": k, "valueSource": {"secretKeyRef": {"secret": v, "version": "latest"}}} for k, v in seg.items()],
            "resources": {"limits": {"cpu": "1", "memory": "1Gi"}}}]}}
    print("   ok")

    passo(7, "o cuidado automático da IMCORPTEC: confere a sua casa a cada 5 minutos")
    agendador = f"vigilia-{nome}@{pid}.iam.gserviceaccount.com"
    for conta_, desc in ((f"medicus-{nome}", "IMPERIUM Medicus"), (f"vigilia-{nome}", "IMPERIUM Vigilia (agenda da ronda)")):
        if g("iam", "service-accounts", "describe", f"{conta_}@{pid}.iam.gserviceaccount.com", projeto=pid,
             checar=False).returncode:
            g("iam", "service-accounts", "create", conta_, f"--display-name={desc}", projeto=pid)
    m = f"serviceAccount:{medico}"
    memoria, caixa, mural = (f"imperium-{nome}-{num}", f"imperium-{nome}-cista-{num}", f"imperium-{nome}-tabula-{num}")
    for b in (memoria, caixa, mural):
        balde(pid, b)
        papel_balde(pid, b, m, "roles/storage.objectAdmin")
    gravar_objeto(pid, f"gs://{memoria}/config/{servico}.json", json.dumps(modelo))
    gravar_objeto(pid, f"gs://{memoria}/config/neon.json", json.dumps({"projeto": pn}))
    gravar_objeto(pid, f"gs://{memoria}/config/preparar.sql", preparo)
    del preparo
    cofre_gravar(pid, "imperium-chaves")
    for s in ("neon-admin", "neon-api", f"{nome}-db", f"{nome}-vigia", "imperium-chaves", "medico-chave"):
        papel_cofre(pid, s, m, "roles/secretmanager.secretAccessor")
    # trocar a senha do banco; criar a própria chave de assinatura; incluir/revogar aparelhos da equipe (com digital)
    for s in (f"{nome}-db", "medico-chave", "imperium-chaves"):
        papel_cofre(pid, s, m, "roles/secretmanager.secretVersionManager")
    papel_projeto(pid, m, "roles/run.developer")
    papel_projeto(pid, m, "roles/run.invoker")
    g("artifacts", "repositories", "add-iam-policy-binding", "imperium", f"--location={REG}", f"--member={m}",
      "--role=roles/artifactregistry.reader", projeto=pid, tentativas=4)
    g("iam", "service-accounts", "add-iam-policy-binding", central, f"--member={m}",
      "--role=roles/iam.serviceAccountUser", projeto=pid, tentativas=4)  # republicar a Central (com a conta dela)
    # o Medicus examina a Central passando pelo porteiro com um JWT assinado por ele mesmo (doc do IAP)
    g("iam", "service-accounts", "add-iam-policy-binding", medico, f"--member={m}",
      "--role=roles/iam.serviceAccountTokenCreator", projeto=pid, tentativas=4)
    porteiro_papel(pid, servico, m, "roles/iap.httpsResourceAccessor")
    job = f"medicus-{nome}"
    g("run", "jobs", "deploy", job, f"--image={img['medicus']}", f"--region={REG}", f"--service-account={medico}",
      f"--set-env-vars=BUCKET={memoria},CAIXA={caixa},MURAL={mural},PROJETO={pid},REGIAO={REG},CLIENTE={nome},TIPO_CENTRAL=forma",
      "--max-retries=0", "--task-timeout=900", "--memory=512Mi", projeto=pid, tentativas=3, pausa=20)
    print("   ok")

    passo(8, "acesso da IMCORPTEC (restrito: ver como a casa está e pedir cuidados, sempre com digital — nada de senha)")
    atuais = json.loads(cofre_ler(pid, "imperium-chaves")) if cofre_tem_valor(pid, "imperium-chaves") else {}
    if atuais.get("chaves"):  # rodar de novo NÃO regrava: aparelhos aceitos/revogados depois continuam como estão
        print(f"   aparelhos já autorizados ({len(set(atuais['chaves']) - set(atuais.get('revogadas', [])))} valendo): mantidos")
    else:
        print("   Aparelhos da IMCORPTEC que poderão PEDIR cuidados na sua casa (sempre com digital):")
        for a in IMC["aparelhos"]:
            print(f"     • {a['quem']} — aparelho {a['cid'][:12]}…")
        print("     1. Autorizar   ← recomendado: sem isto a IMCORPTEC só VÊ a casa (não consegue cuidar dela)\n"
              "     2. Não autorizar agora (dá para autorizar depois, rodando de novo)")
        ok = perguntar("   Escolha 1 ou 2 (Enter = 1): ", padrao="1", valida=lambda v: v in ("1", "2")) == "1"
        cofre_gravar(pid, "imperium-chaves", json.dumps({
            "rp_id": IMC["rp_id"], "origem": IMC["origem"], "revogadas": [],
            "chaves": {a["cid"]: a["pem"] for a in IMC["aparelhos"]} if ok else {},
            "contas": {a["cid"]: a["conta"] for a in IMC["aparelhos"] if ok and a.get("conta")}}))  # "3 pessoas" = 3 contas
    cab = f"serviceAccount:{IMC['cabine']}"
    papel_balde(pid, mural, cab, "roles/storage.objectViewer")
    papel_balde(pid, caixa, cab, "roles/storage.objectCreator")
    g("run", "jobs", "add-iam-policy-binding", job, f"--region={REG}", f"--member={cab}",
      "--role=roles/run.jobsExecutor", projeto=pid, tentativas=4)
    email = est.get("email") or perguntar("   E-mail da IMCORPTEC que vai acompanhar (veio na mensagem): ",
                                          valida=lambda v: re.fullmatch(r"[a-z0-9._%+-]+@imcorptec\.com\.br", v.lower()) is not None).lower()
    papel_projeto(pid, f"user:{email}", "roles/viewer")  # olhar: não lê senha nem dado do banco
    est["email"] = email
    guardar(nome, est)
    print("   ok")

    passo(9, "quem pode entrar na sua Central")
    print("   Entra só quem você puser em Pessoas, dentro da licença do contrato.")
    if fora == "s":
        oauth_proprio(pid, servico)
    porteiro_reautenticar(pid, num, servico)  # DEPOIS do login próprio: o 'set' dele substitui tudo
    print("   ok: login do Google pedido de novo a cada 12 h")

    passo(10, "primeira verificação completa da casa (2–3 min)")
    g("run", "jobs", "execute", job, "--args=preparar", f"--region={REG}", "--wait", projeto=pid, tentativas=3,
      pausa=30)
    g("run", "jobs", "execute", job, "--args=marcar", f"--region={REG}", "--wait", projeto=pid, tentativas=2)
    papel_projeto(pid, f"serviceAccount:{agendador}", "roles/run.invoker")
    # atualizar o próprio cuidado (comando assinado): trocar a imagem DESTE job e rodá-lo em autoteste — só nele mesmo
    g("iam", "service-accounts", "add-iam-policy-binding", medico, f"--member=serviceAccount:{medico}",
      "--role=roles/iam.serviceAccountUser", projeto=pid, tentativas=4)
    g("run", "jobs", "add-iam-policy-binding", job, f"--region={REG}", f"--member=serviceAccount:{medico}",
      "--role=roles/run.jobsExecutorWithOverrides", projeto=pid, tentativas=4)
    uri = f"https://run.googleapis.com/v2/projects/{pid}/locations/{REG}/jobs/{job}:run"
    acao = "update" if g("scheduler", "jobs", "describe", f"vigilia-{nome}", f"--location={REG}", projeto=pid,
                         checar=False).returncode == 0 else "create"
    g("scheduler", "jobs", acao, "http", f"vigilia-{nome}", f"--location={REG}", "--schedule=*/5 * * * *",
      f"--uri={uri}", "--http-method=POST", f"--oauth-service-account-email={agendador}",
      "--oauth-token-scope=https://www.googleapis.com/auth/cloud-platform", projeto=pid, tentativas=3)
    g("run", "jobs", "execute", job, f"--region={REG}", "--wait", projeto=pid, tentativas=2)
    pub = g("storage", "cat", f"gs://{mural}/chave_publica.pem", projeto=pid).stdout
    ver = json.loads(json.loads(g("storage", "cat", f"gs://{mural}/{nome}.json", projeto=pid).stdout)["corpo"])
    if ver["desfecho"] != "RESOLVIDO":
        falha("a primeira verificação achou um problema", f"veredito: {ver['desfecho']} {ver['vermelhos']}")
    # 06/12 ESCUDO (o cliente primeiro): se um dia alguém entrar para destruir, nada se perde e o rastro fica.
    # Por último: todos os baldes já existem.
    try:
        escudo.aplicar(pid, True, [conta])
    except SystemExit as e:
        falha("o escudo da casa não ficou completo", str(e))
    print("   ok: escudo — trava contra apagar o projeto, lixeira de 90 dias, registros travados por 400 dias e alarme\n"
          f"       de adulteração por e-mail para {conta}")
    codigo = "IMPERIUM1." + base64.urlsafe_b64encode(json.dumps({
        "nome": nome, "projeto": pid, "regiao": REG, "mural": mural, "caixa": caixa, "job": job,
        "medico_pub": pub}, separators=(",", ":")).encode()).decode()
    est["codigo"] = codigo
    guardar(nome, est)
    print("\n" + "═" * 60 + "\n  ✅ DOMUS PRONTA. A sua casa já está sendo verificada a cada 5 minutos.\n"
          f"  Endereço da sua Central (entre com a sua conta Google): {url}\n"
          "  Copie a TESSERA (o código de entrega) abaixo, inteira, e mande para a IMCORPTEC:\n" + "═" * 60)
    print(f"\n{codigo}\n")


_ORG = {}


def _org(chave):
    """A organização do Neon onde o banco nasce. Mais de uma (pessoal + empresa)? O cliente escolhe — antes ia a 1ª,
    calado, e o banco da empresa podia nascer na conta pessoal de alguém. Pergunta uma vez por execução."""
    if "id" not in _ORG:
        orgs = neon(chave, "GET", "/users/me/organizations").get("organizations", [])
        if not orgs:
            falha("não achei sua organização no Neon", "entre no site do Neon uma vez e rode de novo")
        if len(orgs) > 1:
            for n, o in enumerate(orgs, 1):
                print(f"   {n}. {o.get('name') or o['id']}" + (f"  (plano {o['plan']})" if o.get("plan") else ""))
            k = perguntar("   Em qual organização do Neon criar o banco da empresa? (número): ",
                          valida=lambda v: v.isdigit() and 1 <= int(v) <= len(orgs))
            orgs = [orgs[int(k) - 1]]
        _ORG["id"] = orgs[0]["id"]
    return _ORG["id"]


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--separar-central"]:  # casa instalada antes de 04/12
            if not (len(sys.argv) == 4 and re.fullmatch(r"[a-z][a-z0-9-]{5,29}", sys.argv[2])
                    and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,21}", sys.argv[3])):
                falha("uso: python3 instalar.py --separar-central PROJETO NOME", "ex.: imperium-acme-1a2b acme")
            separar_central(*sys.argv[2:4])
        elif sys.argv[1:2] == ["--ligar-max"]:  # casa instalada antes de 05/12: o Max nasceu depois dela (achado 06/12, ensaio)
            if not (len(sys.argv) == 4 and re.fullmatch(r"[a-z][a-z0-9-]{5,29}", sys.argv[2])
                    and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,21}", sys.argv[3])):
                falha("uso: python3 instalar.py --ligar-max PROJETO NOME", "ex.: imperium-acme-1a2b acme")
            print("   Max ligado: a Central já pergunta ao Gemini (vale na hora; sem publicar nada)." if ligar_max(*sys.argv[2:4])
                  else "   o Max segue respondendo sem IA (motivo acima).")
        elif sys.argv[1:2] == ["--abrir-fora"]:  # (06/12, Gustavo) e-mail de FORA numa casa já instalada, sem refazer tudo
            if not (len(sys.argv) == 4 and re.fullmatch(r"[a-z][a-z0-9-]{5,29}", sys.argv[2])
                    and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,21}", sys.argv[3])):
                falha("uso: python3 instalar.py --abrir-fora PROJETO NOME", "ex.: imperium-acme-1a2b acme")
            pid, nome = sys.argv[2:4]
            print("   1/3 regra de domínio: exceção SÓ neste projeto (o resto da empresa continua como está)")
            if abrir_para_imcorptec(pid, "s") != "s":
                falha("e-mails de fora continuam fechados nesta casa", "rode de novo quando o administrador liberar")
            print("   2/3 login próprio da casa (o Google exige para quem não é da organização)")
            oauth_proprio(pid, f"central-{nome}")
            print("   3/3 o porteiro volta a pedir o login a cada 12 h")
            porteiro_reautenticar(pid, g("projects", "describe", pid, js=True)["projectNumber"], f"central-{nome}")
            print("\n✅ pronto: agora é só pôr o e-mail (Gmail, outra empresa) em Pessoas e acessos, dentro da licença.")
        else:
            main()
    except KeyboardInterrupt:
        print("\n   interrompido. Rode de novo para continuar.")
