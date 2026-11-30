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

AQUI = pathlib.Path(__file__).resolve().parent
REG = "southamerica-east1"  # São Paulo
NEON = "https://console.neon.tech/api/v2"
IMC = json.loads((AQUI / "imcorptec.json").read_text())
TOTAL = 9
RESP = None  # modo tela: as respostas chegam pela entrada padrão (python3 instalar.py --respostas)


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
        falha(f"o Google recusou: gcloud {' '.join(a[:3])}", r.stderr.strip()[-500:])
    return json.loads(r.stdout or "null") if js else r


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
            falha(f"o Neon respondeu {e.code}", e.read()[:300].decode(errors="replace"))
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
        g("secrets", "create", nome, "--replication-policy=automatic", projeto=pid, tentativas=3)
    if valor is not None:
        g("secrets", "versions", "add", nome, "--data-file=-", projeto=pid, entrada=valor)


def papel_cofre(pid, nome, membro, papel):
    g("secrets", "add-iam-policy-binding", nome, f"--member={membro}", f"--role={papel}", projeto=pid, tentativas=4)


def papel_projeto(pid, membro, papel):
    g("projects", "add-iam-policy-binding", pid, f"--member={membro}", f"--role={papel}", "--condition=None",
      tentativas=4)


def balde(pid, nome):
    if g("storage", "buckets", "describe", f"gs://{nome}", projeto=pid, checar=False).returncode:
        g("storage", "buckets", "create", f"gs://{nome}", f"--location={REG}", "--uniform-bucket-level-access",
          projeto=pid, tentativas=3)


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
INSERT INTO lancamentos(descricao, valor_centavos)
  SELECT 'abertura da casa IMPERIUM', 0 WHERE NOT EXISTS (SELECT 1 FROM lancamentos);
"""


def perguntar(texto, padrao=None, valida=None, oculto=False, campo=None):
    if RESP is not None:
        v = str(RESP.get(campo) or padrao or "").strip()
        if valida and not valida(v):
            falha(f"falta ou não serve na tela: {campo}", "corrija na tela e clique em Tentar de novo")
        return v
    while True:
        v = (getpass.getpass(texto) if oculto else input(texto)).strip() or (padrao or "")
        if not valida or valida(v):
            return v
        print("   não entendi, tente de novo")


def main():
    print("═" * 60 + "\n  IMPERIUM — Fundatio: a sua Domus (casa) em uns 10 minutos\n" + "═" * 60)
    nome = perguntar("Nome curto da empresa (só letras minúsculas e números, ex.: padaria): ",
                     valida=lambda v: re.fullmatch(r"[a-z][a-z0-9]{2,14}", v) is not None, campo="nome")
    est = json.loads(estado_arq(nome).read_text()) if estado_arq(nome).exists() else {"nome": nome}

    passo(1, "projeto na sua conta Google + faturamento")
    pid = est.get("projeto") or f"imperium-{nome}-{secrets.token_hex(2)}"
    if g("projects", "describe", pid, checar=False).returncode:
        g("projects", "create", pid, f"--name=IMPERIUM {nome}", tentativas=2)
    est["projeto"] = pid
    guardar(nome, est)
    fat = g("billing", "projects", "describe", pid, js=True, tentativas=3)
    if not fat.get("billingEnabled"):
        contas = [c for c in g("billing", "accounts", "list", "--filter=open=true", js=True)]
        if not contas:
            falha("sua conta ainda não tem faturamento", "faça o passo 1 do tutorial e rode de novo")
        if len(contas) > 1 and RESP is not None:
            conta = next((c for c in contas if c["name"].split("/")[-1] == RESP.get("conta")), None) or \
                falha("escolha na tela qual conta de faturamento usar")
        elif len(contas) > 1:
            for i, c in enumerate(contas, 1):
                print(f"   {i}. {c['displayName']}")
            k = int(perguntar("Qual conta de faturamento usar? (número): ",
                              valida=lambda v: v.isdigit() and 1 <= int(v) <= len(contas)))
            conta = contas[k - 1]
        else:
            conta = contas[0]
        g("billing", "projects", "link", pid, f"--billing-account={conta['name'].split('/')[-1]}", tentativas=3)
    g("config", "set", "project", pid)
    print(f"   ok: {pid}")

    passo(2, "ligando os serviços do Google (pode levar 1–2 min)")
    g("services", "enable", "run.googleapis.com", "cloudbuild.googleapis.com", "artifactregistry.googleapis.com",
      "secretmanager.googleapis.com", "cloudscheduler.googleapis.com", "iam.googleapis.com",
      "iamcredentials.googleapis.com", "storage.googleapis.com", "cloudresourcemanager.googleapis.com",
      projeto=pid, tentativas=3)
    num = g("projects", "describe", pid, js=True)["projectNumber"]
    computa = f"{num}-compute@developer.gserviceaccount.com"
    print("   ok")

    passo(3, "banco de dados no Neon (na SUA conta Neon, em São Paulo)")
    if cofre_tem_valor(pid, "neon-api"):
        chave = cofre_ler(pid, "neon-api").strip()
    else:
        chave = perguntar("Cole a chave do Neon (ela NÃO aparece na tela) e aperte Enter: ", oculto=True,
                          valida=lambda v: len(v) > 20, campo="neon")
        neon(chave, "GET", "/projects?limit=1&org_id=" + urllib.parse.quote(_org(chave)))
        cofre_gravar(pid, "neon-api", chave)
    org = _org(chave)
    if not est.get("neon"):
        r = neon(chave, "POST", "/projects", {"project": {"name": f"imperium-{nome}", "region_id": "aws-sa-east-1",
                                                          "pg_version": 17, "org_id": org}})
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
    if not cofre_tem_valor(pid, f"{nome}-db"):
        papeis = {p["name"] for p in neon(chave, "GET", base + "/roles")["roles"]}
        if f"app_{nome}" in papeis:
            senha = neon(chave, "POST", f"{base}/roles/app_{nome}/reset_password")["role"]["password"]
        else:
            senha = neon(chave, "POST", base + "/roles", {"role": {"name": f"app_{nome}"}})["role"]["password"]
        cofre_gravar(pid, f"{nome}-db", f"postgresql://app_{nome}:{urllib.parse.quote(senha, safe='')}@"
                                        f"{adm.hostname}/t_{nome}?sslmode=require")
        del senha
    print("   ok")

    passo(4, "cofre: as chaves ficam guardadas na sua conta")
    if not cofre_tem_valor(pid, f"{nome}-sessao"):
        cofre_gravar(pid, f"{nome}-sessao", secrets.token_hex(32))
    if not cofre_tem_valor(pid, f"{nome}-vigia"):
        cofre_gravar(pid, f"{nome}-vigia", json.dumps({"login": "vigia", "senha": secrets.token_urlsafe(24)}))
    vigia = json.loads(cofre_ler(pid, f"{nome}-vigia"))
    sal = secrets.token_bytes(16)
    preparo = sql_preparo(nome, sal, hashlib.scrypt(vigia.pop("senha").encode(), salt=sal, n=2**14, r=8, p=1))
    cofre_gravar(pid, "medico-chave")  # vazio: a chave nasce DENTRO do médico, nem este instalador a vê
    print("   ok")

    passo(5, "montando os programas na sua nuvem (3–5 min)")
    papel_projeto(pid, f"serviceAccount:{computa}", "roles/cloudbuild.builds.builder")
    if g("artifacts", "repositories", "describe", "imperium", f"--location={REG}", projeto=pid,
         checar=False).returncode:
        g("artifacts", "repositories", "create", "imperium", "--repository-format=docker", f"--location={REG}",
          projeto=pid, tentativas=3)
    repo = f"{REG}-docker.pkg.dev/{pid}/imperium"
    img = {}
    for parte in ("central", "medicus"):
        g("builds", "submit", str(AQUI / parte), f"--tag={repo}/{parte}:v1", f"--region={REG}", projeto=pid,
          tentativas=3, pausa=30)
        dig = g("artifacts", "docker", "images", "describe", f"{repo}/{parte}:v1", projeto=pid,
                js=True)["image_summary"]["digest"]
        img[parte] = f"{repo}/{parte}@{dig}"
        print(f"   {parte}: pronto")

    passo(6, "a Central de boas-vindas (o médico já cuida dela desde o 1º minuto)")
    servico = f"central-{nome}"
    for s in (f"{nome}-db", f"{nome}-sessao"):
        papel_cofre(pid, s, f"serviceAccount:{computa}", "roles/secretmanager.secretAccessor")
    seg = {"DATABASE_URL": f"{nome}-db", "SEGREDO_SESSAO": f"{nome}-sessao"}
    g("run", "deploy", servico, f"--image={img['central']}", f"--region={REG}", "--no-allow-unauthenticated",
      "--min-instances=0", "--max-instances=2", "--memory=512Mi", "--cpu=1", "--concurrency=20", "--timeout=30",
      "--set-secrets=" + ",".join(f"{k}={v}:latest" for k, v in seg.items()), "--set-env-vars=VERSAO=v1",
      projeto=pid, tentativas=3, pausa=20)
    g("run", "services", "update-traffic", servico, "--to-latest", f"--region={REG}", projeto=pid)
    modelo = {"ingress": "INGRESS_TRAFFIC_ALL", "template": {
        "serviceAccount": computa, "scaling": {"minInstanceCount": 0, "maxInstanceCount": 2},
        "maxInstanceRequestConcurrency": 20, "timeout": "30s",
        "containers": [{"image": img["central"], "env": [{"name": "VERSAO", "value": "v1"}] + [
            {"name": k, "valueSource": {"secretKeyRef": {"secret": v, "version": "latest"}}} for k, v in seg.items()],
            "resources": {"limits": {"cpu": "1", "memory": "512Mi"}}}]}}
    print("   ok")

    passo(7, "o Medicus (o médico): mora na sua conta e cuida de tudo sozinho")
    medico = f"medicus-{nome}@{pid}.iam.gserviceaccount.com"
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
    for s in (f"{nome}-db", "medico-chave"):  # trocar a senha do banco; criar a própria chave de assinatura
        papel_cofre(pid, s, m, "roles/secretmanager.secretVersionManager")
    papel_projeto(pid, m, "roles/run.developer")
    papel_projeto(pid, m, "roles/run.invoker")
    g("artifacts", "repositories", "add-iam-policy-binding", "imperium", f"--location={REG}", f"--member={m}",
      "--role=roles/artifactregistry.reader", projeto=pid, tentativas=4)
    g("iam", "service-accounts", "add-iam-policy-binding", computa, f"--member={m}",
      "--role=roles/iam.serviceAccountUser", projeto=pid, tentativas=4)
    job = f"medicus-{nome}"
    g("run", "jobs", "deploy", job, f"--image={img['medicus']}", f"--region={REG}", f"--service-account={medico}",
      f"--set-env-vars=BUCKET={memoria},CAIXA={caixa},MURAL={mural},PROJETO={pid},REGIAO={REG},CLIENTE={nome}",
      "--max-retries=0", "--task-timeout=900", "--memory=512Mi", projeto=pid, tentativas=3, pausa=20)
    print("   ok")

    passo(8, "acesso da IMCORPTEC (restrito: ver, pedir e disparar o médico — nada de senha)")
    print("   Aparelhos da IMCORPTEC que poderão PEDIR ações ao médico (sempre com digital):")
    for a in IMC["aparelhos"]:
        print(f"     • {a['quem']} — aparelho {a['cid'][:12]}…")
    ok = perguntar("   Autorizar esses aparelhos? [s/n]: ", valida=lambda v: v.lower() in ("s", "n"), campo="aparelhos").lower() == "s"
    cofre_gravar(pid, "imperium-chaves", json.dumps({
        "rp_id": IMC["rp_id"], "origem": IMC["origem"], "revogadas": [],
        "chaves": {a["cid"]: a["pem"] for a in IMC["aparelhos"]} if ok else {}}))
    cab = f"serviceAccount:{IMC['cabine']}"
    papel_balde(pid, mural, cab, "roles/storage.objectViewer")
    papel_balde(pid, caixa, cab, "roles/storage.objectCreator")
    g("run", "jobs", "add-iam-policy-binding", job, f"--region={REG}", f"--member={cab}",
      "--role=roles/run.jobsExecutor", projeto=pid, tentativas=4)
    email = est.get("email") or perguntar("   E-mail da IMCORPTEC que vai acompanhar (veio na mensagem): ",
                                          valida=lambda v: re.fullmatch(r"[a-z0-9._%+-]+@imcorptec\.com\.br", v.lower()) is not None,
                                          campo="email").lower()
    papel_projeto(pid, f"user:{email}", "roles/viewer")  # olhar: não lê senha nem dado do banco
    est["email"] = email
    guardar(nome, est)
    print("   ok")

    passo(9, "primeira Vigilia (ronda) do Medicus (2–3 min)")
    g("run", "jobs", "execute", job, "--args=preparar", f"--region={REG}", "--wait", projeto=pid, tentativas=3,
      pausa=30)
    g("run", "jobs", "execute", job, "--args=marcar", f"--region={REG}", "--wait", projeto=pid, tentativas=2)
    papel_projeto(pid, f"serviceAccount:{agendador}", "roles/run.invoker")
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
        falha("o médico achou problema na primeira ronda", f"veredito: {ver['desfecho']} {ver['vermelhos']}")
    codigo = "IMPERIUM1." + base64.urlsafe_b64encode(json.dumps({
        "nome": nome, "projeto": pid, "regiao": REG, "mural": mural, "caixa": caixa, "job": job,
        "medico_pub": pub}, separators=(",", ":")).encode()).decode()
    est["codigo"] = codigo
    guardar(nome, est)
    print("\n" + "═" * 60 + "\n  ✅ DOMUS PRONTA. O Medicus já está de ronda (Vigilia) a cada 5 minutos.\n"
          "  Copie a TESSERA (o código de entrega) abaixo, inteira, e mande para a IMCORPTEC:\n" + "═" * 60)
    print(f"\n{codigo}\n")


def _org(chave):
    orgs = neon(chave, "GET", "/users/me/organizations").get("organizations", [])
    if not orgs:
        falha("não achei sua organização no Neon", "entre no site do Neon uma vez e rode de novo")
    return orgs[0]["id"]


if __name__ == "__main__":
    if sys.argv[1:] == ["--respostas"]:
        RESP = json.loads(sys.stdin.readline() or "{}")
    try:
        main()
    except KeyboardInterrupt:
        print("\n   interrompido. Rode de novo para continuar.")
