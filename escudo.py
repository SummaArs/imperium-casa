"""ESCUDO (06/12/2026) — o projeto aguenta um ataque DESTRUTIVO (apagar, sobrescrever, sumir com o rastro).

O perímetro (porteiro, guarda, buckets travados) impede a ENTRADA. O escudo cuida do dia em que alguém entrou, com a
conta errada ou um programa nosso com defeito, e tenta destruir. Quatro peças, todas conferidas por `julgar()`:
  1. TRAVA DO PROJETO (lien): "apagar o projeto" é recusado até alguém tirar a trava, e tirar fica no registro do Google
     (_Required, 400 dias, que nem o dono apaga). Se mesmo assim apagarem, o Google guarda o projeto 30 dias.
  2. LIXEIRA DE 90 DIAS em todo balde: o que for apagado ou SOBRESCRITO (ransomware) volta por 90 dias, e desligar a
     lixeira depois não solta o que já estava nela (documentação do Cloud Storage, "Disable soft delete").
  3. REGISTRO TRAVADO de 400 dias (balde de registros `escudo`, com TODOS os registros do projeto): IP, hora, caminho,
     quem mudou o quê. Travado = nem o dono nem um invasor no lugar dele apaga ou encurta. É a prova para polícia e
     Justiça (Marco Civil, art. 15 e 22). A trava não tem volta: só com `--travar-registros`, decisão do Gustavo 06/12.
  4. ALARME DE ADULTERAÇÃO: mexeu na trava, no registro, na lixeira, apagou serviço, segredo ou projeto, criou chave de
     conta de serviço ou mudou permissões → e-mail na hora (Cloud Monitoring, alerta por registro).
O instalador da casa aplica sozinho, com trava (decisão de 06/12: o cliente primeiro). À mão (aba do Terminal):
  python3 -B casa/escudo.py conferir imperium-cabine
  python3 -B casa/escudo.py aplicar  imperium-cabine [--travar-registros] [--avisar a@x,b@y]
Saída 0 = escudo completo. stdlib apenas.
"""
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

GC = shutil.which("gcloud") or "/opt/homebrew/bin/gcloud"  # Cloud Shell do cliente ou o Mac
REG = "southamerica-east1"
LIXEIRA_DIAS, REGISTRO_DIAS, BALDE_REG, COLETOR, ORIGEM = 90, 400, "escudo", "escudo", "imperium-escudo"
ALARME_NOME = "escudo: mexeram na blindagem ou destruíram algo"
# o que um invasor faz para destruir ou apagar o rastro (nomes como aparecem no registro de auditoria do Google)
METODOS = ("DeleteLien", "DeleteSink", "UpdateSink", "DeleteBucket", "UpdateBucket", "storage.buckets.delete",
           "storage.buckets.update", "DeleteProject", "DeleteSecret", "DeleteService", "CreateServiceAccountKey",
           "DeleteAlertPolicy", "UpdateAlertPolicy", "DeleteNotificationChannel", "SetIamPolicy")
FILTRO = ('logName:"cloudaudit.googleapis.com%2Factivity" AND protoPayload.methodName:('
          + " OR ".join(f'"{m}"' for m in METODOS) + ")")


def julgar(f):
    """Fatos de um projeto -> lista de brechas (vazia = escudo completo). Puro: é o oráculo da prova."""
    br = []
    if not any("resourcemanager.projects.delete" in r for r in f.get("liens") or []):
        br.append("sem trava contra apagar o projeto")
    for nome, dias in sorted((f.get("baldes") or {}).items()):
        if (dias or 0) < LIXEIRA_DIAS:
            br.append(f"balde {nome}: lixeira de {dias or 0} dias (mínimo {LIXEIRA_DIAS})")
    r = f.get("registro")
    if not r:
        br.append(f"sem o balde de registros '{BALDE_REG}'")
    else:
        if (r.get("dias") or 0) < REGISTRO_DIAS:
            br.append(f"registros guardados só {r.get('dias') or 0} dias (mínimo {REGISTRO_DIAS})")
        if not r.get("travado"):
            br.append("registros sem trava (dono ou invasor apaga)")
    c = f.get("coletor")
    if not c or c.get("desligado") or not str(c.get("destino", "")).endswith(f"/buckets/{BALDE_REG}"):
        br.append("nada leva os registros ao balde travado")
    elif c.get("filtro") or c.get("exclusoes"):
        br.append("o coletor filtra: parte dos registros não chega ao balde travado")
    a = f.get("alarme")
    if not a or not a.get("ligado") or not a.get("canais"):
        br.append("sem alarme de adulteração ligado e com destino")
    else:
        falta = [m for m in METODOS if f'"{m}"' not in a.get("filtro", "")]
        if falta:
            br.append("o alarme não vigia: " + ", ".join(falta))
    return br


def g(*a, ok_falha=False):
    r = subprocess.run([GC, *a, "--format=json", "--quiet"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=180)
    if r.returncode:
        if ok_falha:
            return None
        raise SystemExit(f"gcloud {' '.join(a[:3])}: {r.stderr.strip()[-300:]}")
    return json.loads(r.stdout or "null")


def api(metodo, url, corpo=None):
    tok = subprocess.run([GC, "auth", "print-access-token"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
    q = urllib.request.Request(url, method=metodo, data=json.dumps(corpo).encode() if corpo is not None else None,
                               headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:  # fronteira: falha fechado, com o que o Google disse
        raise SystemExit(f"{metodo} {url.split('?')[0]}: {e.code} {e.read()[:300].decode(errors='replace')}") from None


def fatos(p):
    num = g("projects", "describe", p)["projectNumber"]
    liens = api("GET", f"https://cloudresourcemanager.googleapis.com/v1/liens?parent=projects/{num}").get("liens", [])
    baldes = {b["name"]: int((b.get("soft_delete_policy") or {}).get("retentionDurationSeconds") or 0) // 86400
              for b in g("storage", "buckets", "list", f"--project={p}") or []}
    rb = g("logging", "buckets", "describe", BALDE_REG, f"--location={REG}", f"--project={p}", ok_falha=True)
    sk = g("logging", "sinks", "describe", COLETOR, f"--project={p}", ok_falha=True)
    try:
        pols = api("GET", f"https://monitoring.googleapis.com/v3/projects/{p}/alertPolicies").get("alertPolicies", [])
    except SystemExit as e:  # casa nova: o Monitoring ainda não foi ligado = não há alarme (o aplicar liga)
        if "SERVICE_DISABLED" not in str(e) and "has not been used" not in str(e):
            raise
        pols = []
    al = next((x for x in pols if x.get("displayName") == ALARME_NOME), None)
    return {"projeto": p, "liens": [x.get("restrictions", []) for x in liens], "baldes": baldes,
            "registro": rb and {"dias": rb.get("retentionDays"), "travado": bool(rb.get("locked"))},
            "coletor": sk and {"destino": sk.get("destination", ""), "filtro": sk.get("filter", ""),
                               "exclusoes": sk.get("exclusions", []), "desligado": bool(sk.get("disabled"))},
            "alarme": al and {"ligado": bool(al.get("enabled")), "canais": len(al.get("notificationChannels", [])),
                              "filtro": ((al.get("conditions") or [{}])[0].get("conditionMatchedLog") or {}).get("filter", "")}}


def aplicar(p, travar, avisar):
    """Idempotente: cada peça só é criada/ajustada se faltar. O ALARME vem primeiro — as outras peças, ao entrar,
    já disparam o e-mail (prova de ponta a ponta de que o alarme funciona)."""
    f = fatos(p)
    if not f["alarme"]:
        g("services", "enable", "monitoring.googleapis.com", f"--project={p}")
        canais = []
        for email in avisar:
            ch = api("POST", f"https://monitoring.googleapis.com/v3/projects/{p}/notificationChannels",
                     {"type": "email", "displayName": f"escudo {email.split('@')[0]}", "labels": {"email_address": email}})
            canais.append(ch["name"])
        api("POST", f"https://monitoring.googleapis.com/v3/projects/{p}/alertPolicies", {
            "displayName": ALARME_NOME, "combiner": "OR", "enabled": True, "notificationChannels": canais,
            "conditions": [{"displayName": "mudança destrutiva ou na blindagem", "conditionMatchedLog": {"filter": FILTRO}}],
            "alertStrategy": {"notificationRateLimit": {"period": "300s"}, "autoClose": "1800s"},
            "documentation": {"mimeType": "text/markdown", "content": "Alguém mexeu na blindagem do projeto ou destruiu "
                              "algo. Se não foi você: seguranca/DEFESA_LEGAL.md, passo 1 (preservar), agora."}})
        print("  alarme de adulteração: criado →", len(canais), "destino(s)")
    if not any("resourcemanager.projects.delete" in r for r in f["liens"]):
        num = g("projects", "describe", p)["projectNumber"]
        api("POST", "https://cloudresourcemanager.googleapis.com/v1/liens", {
            "parent": f"projects/{num}", "restrictions": ["resourcemanager.projects.delete"], "origin": ORIGEM,
            "reason": "IMPERIUM escudo: apagar este projeto exige tirar a trava antes (fica no registro)"})
        print("  trava contra apagar o projeto: posta")
    for nome, dias in f["baldes"].items():
        if dias < LIXEIRA_DIAS:
            g("storage", "buckets", "update", f"gs://{nome}", f"--soft-delete-duration={LIXEIRA_DIAS}d", f"--project={p}")
            print(f"  lixeira {nome}: {dias} → {LIXEIRA_DIAS} dias")
    if not f["registro"]:
        g("logging", "buckets", "create", BALDE_REG, f"--location={REG}", f"--retention-days={REGISTRO_DIAS}",
          "--description=IMPERIUM escudo: todos os registros, 400 dias", f"--project={p}")
        print(f"  balde de registros: criado ({REGISTRO_DIAS} dias)")
    if not f["coletor"]:
        g("logging", "sinks", "create", COLETOR, f"logging.googleapis.com/projects/{p}/locations/{REG}/buckets/{BALDE_REG}",
          "--description=IMPERIUM escudo: tudo para o balde travado", f"--project={p}")
        print("  coletor: criado (todos os registros)")
    reg = (f["registro"] or {})
    if travar and not reg.get("travado"):
        # pela API: o gcloud pergunta "tem certeza?" e, sem ninguém para responder, cancela (medido 06/12 na cabine)
        api("PATCH", f"https://logging.googleapis.com/v2/projects/{p}/locations/{REG}/buckets/{BALDE_REG}?updateMask=locked",
            {"locked": True})
        print("  registros: TRAVADOS (irreversível)")


def main(a):
    if len(a) < 2 or a[0] not in ("conferir", "aplicar"):
        print(__doc__)
        return 2
    p = a[1]
    if a[0] == "aplicar":
        conta = subprocess.run([GC, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()
        extra = a[a.index("--avisar") + 1].split(",") if "--avisar" in a else []
        aplicar(p, "--travar-registros" in a, [e for e in dict.fromkeys([conta, *extra]) if "@" in e])
    br = julgar(fatos(p))
    for b in br:
        print("  BRECHA", b)
    print(f"ESCUDO {p}:", "COMPLETO" if not br else f"VERMELHO ({len(br)})")
    return 0 if not br else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
