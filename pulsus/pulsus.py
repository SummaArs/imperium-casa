"""PULSUS — o pulso da Central do cliente (trabalho de fundo sem CPU sempre ligada).

A agenda do cliente roda este job a cada 15 min, e a própria Central o cutuca quando entra trabalho novo. Ele só faz
UMA coisa: chama POST /tarefas/pulso na Central, passando pelo porteiro Google com um JWT assinado pela própria
conta (o método da doc do IAP para conta de serviço). A Central roda a fila, a captação e o lucro e responde.
É do cliente: fica na conta dele mesmo se ele sair da IMCORPTEC. Só a biblioteca padrão do Python.
Saída 0 = a Central respondeu (falha de negócio fica registrada na própria Central); 1 = não alcançou a Central.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

META = os.environ.get("PULSUS_META", "http://metadata.google.internal/computeMetadata/v1")
IAM = os.environ.get("PULSUS_IAM", "https://iamcredentials.googleapis.com/v1")


def _get(url, cab):
    with urllib.request.urlopen(urllib.request.Request(url, headers=cab), timeout=10) as r:
        return r.read().decode()


def jwt_do_porteiro(url_central):
    sa = _get(f"{META}/instance/service-accounts/default/email", {"Metadata-Flavor": "Google"})
    tok = json.loads(_get(f"{META}/instance/service-accounts/default/token", {"Metadata-Flavor": "Google"}))["access_token"]
    agora = int(time.time())
    carga = {"iss": sa, "sub": sa, "aud": url_central.rstrip("/") + "/*", "iat": agora, "exp": agora + 3600}
    pedido = urllib.request.Request(f"{IAM}/projects/-/serviceAccounts/{sa}:signJwt", method="POST",
                                    data=json.dumps({"payload": json.dumps(carga)}).encode(),
                                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    with urllib.request.urlopen(pedido, timeout=20) as r:
        return json.loads(r.read())["signedJwt"]


def main():
    url = os.environ.get("CENTRAL_URL", "")
    if not url.startswith("https://") and not os.environ.get("PULSUS_TESTE"):
        print(json.dumps({"pulso": "erro", "motivo": "CENTRAL_URL ausente ou sem https"}))
        return 1
    try:
        jwt = jwt_do_porteiro(url)
        pedido = urllib.request.Request(url.rstrip("/") + "/tarefas/pulso", method="POST", data=b"{}",
                                        headers={"Authorization": f"Bearer {jwt}", "Content-Type": "application/json"})
        with urllib.request.urlopen(pedido, timeout=int(os.environ.get("PULSUS_TEMPO_S", "870"))) as r:
            corpo = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        print(json.dumps({"pulso": "erro", "http": e.code}))
        return 1
    except Exception as e:  # noqa: BLE001 — rede, metadata, tempo: registra e falha (a próxima agenda tenta de novo)
        print(json.dumps({"pulso": "erro", "motivo": type(e).__name__}))
        return 1
    print(json.dumps({"pulso": "ok", "falhas": corpo.get("falhas", 0),
                      "resultados": [{k: r.get(k) for k in ("nome", "ok", "ms")} for r in corpo.get("resultados", [])]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
