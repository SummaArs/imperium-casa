"""SAIR — tira da SUA conta TUDO o que é da IMCORPTEC. Roda no Cloud Shell, com a conta dona da casa.

SAI (é da IMCORPTEC): o cuidado automático e a agenda dele, as 3 caixas de comunicação, os 3 cofres e as 2 contas de
serviço dele, as imagens dele e QUALQUER acesso da IMCORPTEC (pessoas, cabine, fábrica) em qualquer lugar da conta.
FICA (é seu): a Central (o sistema), o banco no Neon com todos os dados e as cópias de segurança, as suas chaves e o
registro de tudo o que foi feito na casa.

No fim, confere UM POR UM, na própria Google, que nada da IMCORPTEC ficou. Se algo ficou, diz o quê: rode de novo.
Uso: python3 sair.py"""
import json
import pathlib
import subprocess
import sys
import tempfile
import time

AQUI = pathlib.Path(__file__).resolve().parent
REG = "southamerica-east1"
DOMINIO = "@imcorptec.com.br"
ESPERA = 600  # até 10 min esperando a IMCORPTEC registrar a saída (ela confere a cada 5)


def rodar(args):
    r = subprocess.run(["gcloud", *args, "--quiet"], capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def g(*a, projeto):
    return rodar([*a, f"--project={projeto}"])


def sumiu(err):
    """Só 'não existe' de verdade conta como sumido; erro de rede/permissão NÃO (senão diria ✅ com algo sobrando)."""
    return any(x in err for x in ("NOT_FOUND", "not found", "Cannot find", "does not exist", "404"))


def nomes(nome, pid, num, imc):
    medico, vigilia = f"medicus-{nome}@{pid}.iam.gserviceaccount.com", f"vigilia-{nome}@{pid}.iam.gserviceaccount.com"
    return {"nome": nome, "pid": pid, "job": f"medicus-{nome}", "agenda": f"vigilia-{nome}", "servico": f"central-{nome}",
            "memoria": f"imperium-{nome}-{num}", "caixa": f"imperium-{nome}-cista-{num}", "mural": f"imperium-{nome}-tabula-{num}",
            "cofres": ["imperium-chaves", "medico-chave", f"{nome}-vigia"],
            "cofres_do_cliente": ["neon-admin", "neon-api", f"{nome}-db", "central-chave"],
            "contas": [medico, vigilia], "computa": f"{num}-compute@developer.gserviceaccount.com",
            "imc_google": imc.get("cliente_google"),
            "membros": {f"serviceaccount:{x}".lower() for x in (medico, vigilia, imc["cabine"], imc["fabrica"])}}


def nosso(membro, n):
    m = membro.lower()
    if m.startswith("deleted:"):
        m = m[len("deleted:"):].split("?")[0]
    return m in n["membros"] or (m.startswith(("user:", "group:")) and m.endswith(DOMINIO)) or m == "domain:imcorptec.com.br"


def politicas(n):
    """(rótulo, ler, gravar) de cada lugar onde a IMCORPTEC recebeu acesso. {ARQ} = arquivo da política nova."""
    p, loc = n["pid"], f"--location={REG}"
    iap = ["--resource-type=cloud-run", f"--service={n['servico']}", f"--region={REG}"]
    lst = [("projeto", ["projects", "get-iam-policy", p], ["projects", "set-iam-policy", p, "{ARQ}"]),
           ("conta do sistema", ["iam", "service-accounts", "get-iam-policy", n["computa"]],
            ["iam", "service-accounts", "set-iam-policy", n["computa"], "{ARQ}"]),
           ("repositório de programas", ["artifacts", "repositories", "get-iam-policy", "imperium", loc],
            ["artifacts", "repositories", "set-iam-policy", "imperium", "{ARQ}", loc]),
           ("porteiro da Central", ["iap", "web", "get-iam-policy", *iap], ["iap", "web", "set-iam-policy", "{ARQ}", *iap])]
    return lst + [(f"cofre {s}", ["secrets", "get-iam-policy", s], ["secrets", "set-iam-policy", s, "{ARQ}"])
                  for s in n["cofres_do_cliente"]]


def ler_politica(n, ler):
    code, out, err = g(*ler, "--format=json", projeto=n["pid"])
    if code:
        return "sumiu" if sumiu(err) else None
    return json.loads(out or "{}")


def limpar_politica(n, ler, gravar):
    pol = ler_politica(n, ler)
    if not isinstance(pol, dict):
        return pol == "sumiu"  # o lugar nem existe mais: nada a tirar; sem ler (None) = não deu
    novos, tirados = [], 0
    for b in pol.get("bindings", []):
        ficam = [m for m in b.get("members", []) if not nosso(m, n)]
        tirados += len(b.get("members", [])) - len(ficam)
        if ficam:
            novos.append({**b, "members": ficam})
    if not tirados:
        return True
    pol["bindings"] = novos
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(pol, f)
    try:
        return g(*[f.name if x == "{ARQ}" else x for x in gravar], projeto=n["pid"])[0] == 0
    finally:
        pathlib.Path(f.name).unlink()


def regra_dominio(n):
    """Tira SÓ a IMCORPTEC da exceção de domínio aberta na instalação. 'Qualquer conta' (gente de fora) é escolha sua: fica."""
    if not n["imc_google"]:
        return True
    code, out, err = g("resource-manager", "org-policies", "describe", "iam.allowedPolicyMemberDomains", "--format=json",
                       projeto=n["pid"])
    if code:
        return True if sumiu(err) else None
    lp = json.loads(out or "{}").get("listPolicy", {})
    atuais = lp.get("allowedValues") or []
    if n["imc_google"] not in atuais:
        return True
    resto = [v for v in atuais if v != n["imc_google"]]
    if not resto:  # a lista era só nossa: volta à regra da empresa
        return g("resource-manager", "org-policies", "delete", "iam.allowedPolicyMemberDomains", projeto=n["pid"])[0] == 0
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"constraint": "constraints/iam.allowedPolicyMemberDomains", "listPolicy": {"allowedValues": resto}}, f)
    try:
        return g("resource-manager", "org-policies", "set-policy", f.name, projeto=n["pid"])[0] == 0
    finally:
        pathlib.Path(f.name).unlink()


def recursos(n):
    """(rótulo, conferir, apagar) — tudo o que a instalação criou PARA a IMCORPTEC. Nada do cliente está aqui."""
    loc = f"--location={REG}"
    return ([("agenda do cuidado", ["scheduler", "jobs", "describe", n["agenda"], loc], ["scheduler", "jobs", "delete", n["agenda"], loc]),
             ("cuidado automático", ["run", "jobs", "describe", n["job"], f"--region={REG}"],
              ["run", "jobs", "delete", n["job"], f"--region={REG}"])]
            + [(f"caixa {b}", ["storage", "buckets", "describe", f"gs://{b}"], ["storage", "rm", "-r", f"gs://{b}"])
               for b in (n["memoria"], n["caixa"], n["mural"])]
            + [(f"cofre {s}", ["secrets", "describe", s], ["secrets", "delete", s]) for s in n["cofres"]]
            + [("imagens do cuidado", ["artifacts", "packages", "describe", "medicus", "--repository=imperium", loc],
                ["artifacts", "packages", "delete", "medicus", "--repository=imperium", loc])]
            + [(f"conta {c.split('@')[0]}", ["iam", "service-accounts", "describe", c], ["iam", "service-accounts", "delete", c])
               for c in n["contas"]])


def existe(n, conferir):
    code, _, err = g(*conferir, projeto=n["pid"])
    return True if code == 0 else (False if sumiu(err) else None)  # None = não deu para saber


def esperar_registro(n):
    """Saída pelas 3 digitais: espera a IMCORPTEC ler o recibo (senão o painel dela ficaria com a sua casa 'sem acesso')."""
    # na dúvida (a Google não respondeu), espera: pular a espera por um soluço deixaria o painel da IMCORPTEC sem o registro
    if existe(n, ["storage", "objects", "describe", f"gs://{n['memoria']}/estado/desacoplada.json"]) is False:
        print("   (sem desacoplamento pelas 3 digitais em andamento: a IMCORPTEC vai ver a sua casa sair do painel dela)")
        return
    fim = time.time() + ESPERA
    while existe(n, ["storage", "objects", "describe", f"gs://{n['caixa']}/ciente/desacoplar.json"]) is not True:
        if time.time() > fim:
            print("   a IMCORPTEC ainda não registrou: sigo assim mesmo (a conta é sua)")
            return
        print("   esperando a IMCORPTEC registrar a sua saída (ela confere a cada 5 min)…", flush=True)
        time.sleep(30)
    print("   ✓ a IMCORPTEC registrou a sua saída")


def conferir_tudo(n):
    """Fonte da verdade: pergunta de novo à Google, item por item. Devolve a lista do que AINDA é da IMCORPTEC."""
    sobra = [r for r, conf, _ in recursos(n) if existe(n, conf) is not False]
    for rot, ler, _ in politicas(n):
        pol = ler_politica(n, ler)
        if pol is None or (isinstance(pol, dict) and any(nosso(m, n) for b in pol.get("bindings", []) for m in b.get("members", []))):
            sobra.append(f"acesso da IMCORPTEC: {rot}")
    if regra_dominio_tem_imc(n):
        sobra.append("exceção de domínio da IMCORPTEC")
    return sobra


def regra_dominio_tem_imc(n):
    if not n["imc_google"]:
        return False
    code, out, err = g("resource-manager", "org-policies", "describe", "iam.allowedPolicyMemberDomains", "--format=json",
                       projeto=n["pid"])
    if code:
        return not sumiu(err)
    return n["imc_google"] in (json.loads(out or "{}").get("listPolicy", {}).get("allowedValues") or [])


def main():
    imc = json.loads((AQUI / "imcorptec.json").read_text())
    nome = input("Nome curto da empresa (o mesmo da instalação; é o que vem depois de 'central-' no endereço): ").strip().lower()
    arq = pathlib.Path.home() / f".imperium-{nome}.json"
    pid = json.loads(arq.read_text())["projeto"] if arq.exists() else input("ID do projeto Google da casa: ").strip()
    code, out, err = rodar(["projects", "describe", pid, "--format=value(projectNumber)"])
    if code or not out.strip():
        raise SystemExit(f"não consegui ler o projeto {pid} com esta conta: {err.strip()[-200:]}")
    n = nomes(nome, pid, out.strip(), imc)
    print(f"\nVou APAGAR da casa {pid} tudo o que é da IMCORPTEC:\n"
          "  • o cuidado automático, a agenda dele, as contas de serviço, os cofres e as imagens dele\n"
          "  • as 3 caixas de comunicação com a IMCORPTEC\n"
          "  • QUALQUER acesso da IMCORPTEC (pessoas @imcorptec, cabine, fábrica), em qualquer lugar da conta\n"
          "FICA com você: a Central e o banco com TODOS os dados, as cópias de segurança, as suas chaves e o registro\n"
          "de tudo o que foi feito na casa. Daqui em diante NINGUÉM vigia nem conserta a casa: isso passa a ser com você.")
    if input("\nDigite SAIR para confirmar: ").strip() != "SAIR":
        raise SystemExit("nada foi mudado")
    esperar_registro(n)
    if existe(n, recursos(n)[1][1]):  # a última limpeza DENTRO do banco (login do cuidado e a IMCORPTEC em Pessoas)
        ok = g("run", "jobs", "execute", n["job"], "--args=sair", f"--region={REG}", "--wait", projeto=pid)[0] == 0
        print(f"  {'✓' if ok else '·'} acessos da IMCORPTEC dentro do banco" + ("" if ok else " (não deu: veja o fim)"), flush=True)
    for rot, conf, apagar in recursos(n)[:2]:  # primeiro parar: agenda e cuidado
        print(f"  {'✓' if existe(n, conf) is False or g(*apagar, projeto=pid)[0] == 0 else '✗'} {rot}", flush=True)
    for rot, ler, gravar in politicas(n):  # acessos ANTES de apagar as contas (senão viram 'conta apagada' na lista)
        print(f"  {'✓' if limpar_politica(n, ler, gravar) else '✗'} acessos da IMCORPTEC: {rot}", flush=True)
    for rot, conf, apagar in recursos(n)[2:]:
        print(f"  {'✓' if existe(n, conf) is False or g(*apagar, projeto=pid)[0] == 0 else '✗'} {rot}", flush=True)
    print(f"  {'✓' if regra_dominio(n) else '✗'} exceção de domínio da IMCORPTEC", flush=True)
    print("\nConferindo na Google, item por item…", flush=True)
    sobra = conferir_tudo(n)
    if sobra:
        print("\n❌ Ainda sobrou da IMCORPTEC:\n" + "".join(f"   • {s}\n" for s in sobra) + "Rode de novo: python3 sair.py")
        sys.exit(1)
    print("\n✅ Pronto, e conferido: não sobrou NADA da IMCORPTEC na sua conta. A Central e os dados continuam seus.\n"
          "   Se quiser, troque também a chave do Neon (Neon → Account settings → API keys): o cuidado a usava\n"
          "   dentro da sua conta; a IMCORPTEC nunca a viu.")


if __name__ == "__main__":
    main()
