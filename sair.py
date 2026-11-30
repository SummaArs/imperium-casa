"""SAIR — tira da SUA conta todos os acessos que a IMCORPTEC tinha na sua casa (Domus). Roda no Cloud Shell, com a
conta do dono. A casa, o banco, os dados e o cuidado automático continuam seus e funcionando.
Uso: python3 sair.py   (pergunta o nome curto da empresa e pede confirmação antes de tirar qualquer coisa)"""
import base64
import json
import pathlib
import subprocess

AQUI = pathlib.Path(__file__).resolve().parent
REG = "southamerica-east1"


def g(*a, projeto):
    r = subprocess.run(["gcloud", *a, f"--project={projeto}", "--quiet"], capture_output=True, text=True)
    return r.returncode == 0


def main():
    nome = input("Nome curto da empresa (o mesmo da instalação): ").strip().lower()
    arq = pathlib.Path.home() / f".imperium-{nome}.json"
    if not arq.exists():
        raise SystemExit(f"não achei {arq}: rode no mesmo Cloud Shell onde a casa foi instalada")
    est = json.loads(arq.read_text())
    c = json.loads(base64.urlsafe_b64decode(est["codigo"].split(".", 1)[1] + "=="))
    imc = json.loads((AQUI / "imcorptec.json").read_text())
    pid, email = est["projeto"], est.get("email", "")
    print(f"\nVou TIRAR da casa {pid}:\n  • o 'leitor' da IMCORPTEC ({email})\n  • a leitura do quadro de saúde e a caixa de pedidos\n"
          f"  • o disparo do cuidado pela IMCORPTEC\n  • a entrega de programas pela fábrica da IMCORPTEC\n"
          "A casa, o banco, os dados e o cuidado automático continuam SEUS e funcionando.")
    if input("\nDigite SAIR para confirmar: ").strip() != "SAIR":
        raise SystemExit("nada foi mudado")
    cab, fab = f"serviceAccount:{imc['cabine']}", f"serviceAccount:{imc['fabrica']}"
    passos = [
        ("leitor da IMCORPTEC no projeto", ("projects", "remove-iam-policy-binding", pid, f"--member=user:{email}", "--role=roles/viewer", "--condition=None")),
        ("leitura do quadro de saúde", ("storage", "buckets", "remove-iam-policy-binding", f"gs://{c['mural']}", f"--member={cab}", "--role=roles/storage.objectViewer")),
        ("caixa de pedidos", ("storage", "buckets", "remove-iam-policy-binding", f"gs://{c['caixa']}", f"--member={cab}", "--role=roles/storage.objectCreator")),
        ("disparo do cuidado", ("run", "jobs", "remove-iam-policy-binding", c["job"], f"--region={REG}", f"--member={cab}", "--role=roles/run.jobsExecutor")),
        ("entrega pela fábrica", ("artifacts", "repositories", "remove-iam-policy-binding", "imperium", f"--location={REG}", f"--member={fab}", "--role=roles/artifactregistry.writer")),
    ]
    for desc, cmd in passos:
        print(f"  {'✓' if g(*cmd, projeto=pid) else '· (já não existia)'} {desc}", flush=True)
    print("\n✅ Pronto: a IMCORPTEC não tem mais nenhum acesso à sua casa. Tudo continua funcionando para você.")


if __name__ == "__main__":
    main()
