"""IMPERIUM — o médico que MORA na conta do cliente (job do Cloud Run).

Sem argumento: ronda automática (examina e conserta sozinho).
Com `comando=<b64> assinatura=<b64>`: comando manual — só executa se o porteiro aprovar (passkey de um dev).
Política = a mesma provada (medico.decidir). Credenciais: só as do cliente, lidas do cofre DELE pela identidade
do job. A IMCORPTEC não vê senha nem dado: só o veredito no registro.
Memória (marca de verde, nonces, modelo do serviço) fica no armazenamento do cliente, fora do banco.
"""
import base64
import datetime as dt
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

import gcp_rest as G
import integracoes as INT
import politica
import porteiro as PORT
import psycopg
from psycopg import sql

BUCKET = os.environ["BUCKET"]
CLIENTE = os.environ.get("CLIENTE", "acme")
SERVICO = f"central-{CLIENTE}"
DB, PAPEL = f"t_{CLIENTE}", f"app_{CLIENTE}"
NEON = "https://console.neon.tech/api/v2"
GUARDAR, MARGEM = 3, 600


def diario(evento, **d):  # vai para o registro do cliente; o job não tem permissão de apagar registro
    print("DIARIO " + json.dumps({"t": round(time.time(), 1), "cliente": CLIENTE, "evento": evento, **d},
                                 ensure_ascii=False), flush=True)


# ───────── memória fora do banco ─────────
def mem_ler(obj):
    d, g = G.ler(BUCKET, obj)
    return (json.loads(d) if d else None), g


def mem_gravar(obj, valor):
    _, g = G.ler(BUCKET, obj)
    assert G.gravar_se(BUCKET, obj, json.dumps(valor).encode(), g), f"{obj} mudou durante a gravação"


class MemoriaGcs:
    def usar_nonce(self, nonce):
        return G.criar_se_novo(BUCKET, f"nonce/{nonce}", b"1")

    def contador(self, cid):
        v, _ = mem_ler(f"contador/{cid}")
        return v

    def gravar_contador(self, cid, n):
        mem_gravar(f"contador/{cid}", n)


# ───────── Neon (conta do cliente) ─────────
def neon(metodo, caminho, corpo=None):
    for i in range(4):
        r = urllib.request.Request(NEON + caminho, method=metodo,
                                   data=None if corpo is None else json.dumps(corpo).encode(),
                                   headers={"Authorization": f"Bearer {G.segredo('neon-api')}",
                                            "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                t = resp.read()
                return json.loads(t) if t else {}
        except urllib.error.HTTPError as e:
            if e.code in (423, 429) or e.code >= 500:
                time.sleep(2 * (i + 1))
                continue
            raise G.ErroGcp(e.code, e.read().decode(errors="replace")) from None
    raise G.ErroGcp(0, "Neon sem resposta")


def projeto_neon():
    v, _ = mem_ler("config/neon.json")
    return v["projeto"]


def np(caminho="", metodo="GET", corpo=None):
    return neon(metodo, f"/projects/{projeto_neon()}{caminho}", corpo)


def esperar_ops(ops):
    for op in ops:
        for _ in range(180):
            st = np(f"/operations/{op['id']}")["operation"]["status"]
            if st == "finished":
                break
            assert st not in ("failed", "error", "cancelled"), f"operação Neon {st}"
            time.sleep(1)


LIMITE_CAPACIDADE = 0.85


def exame_capacidade():
    """Banco perto do limite do plano (Neon: grátis ≈ 512 MB; cheio = gravações FALHAM). A 85% avisa o cliente a subir o
    plano ANTES de parar. Sem dado do Neon, não acusa (falha do Neon é do exame 'banco'; alarme falso é ruído)."""
    try:
        limite = np()["project"].get("branch_logical_size_limit_bytes")
        usado = branch_padrao().get("logical_size")
    except Exception:  # noqa: BLE001
        return set()
    if isinstance(limite, int) and isinstance(usado, int) and limite > 0 and usado >= LIMITE_CAPACIDADE * limite:
        diario("CAPACIDADE", usado_mb=usado // 2**20, limite_mb=limite // 2**20)
        return {"capacidade"}
    return set()


# ───── freio e alarme de gasto do banco (01/12) ─────
# Sem limite, o Neon pago cresce sozinho até 8–16 CU (doc do Neon): o custo máximo do cliente ficava indefinido.
# Medido: a Central usa 0,25 CU. Freio = 0,25 a 1 CU (1 CU = 4 GB de RAM: 4× o que se usa, folga para pico) e o
# banco dormindo quando ninguém usa. O alarme AVISA e não para: sistema parado custa mais ao cliente que a fatura.
NEON_MIN_CU, NEON_MAX_CU = 0.25, 1
NEON_CU_H_ALERTA = int(os.environ.get("NEON_CU_H_ALERTA", "180"))  # ≈ "mês pesado" da calculadora (12 usuários)


def freio_banco():
    """Põe e MANTÉM o freio em todo computador do banco (alguém mexeu no painel do Neon? volta na próxima ronda).
    Só chama a API do Neon: não acorda o banco. Devolve os endpoints corrigidos."""
    try:
        eps = np("/endpoints").get("endpoints", [])
    except Exception:  # noqa: BLE001 — Neon fora é o exame 'banco'; o freio tenta de novo na próxima ronda
        return []
    corrigidos = []
    for ep in eps:
        errado = {k: v for k, v in (("autoscaling_limit_min_cu", NEON_MIN_CU), ("autoscaling_limit_max_cu", NEON_MAX_CU))
                  if ep.get(k) != v}
        if isinstance(ep.get("suspend_timeout_seconds"), int) and ep["suspend_timeout_seconds"] < 0:
            errado["suspend_timeout_seconds"] = 0  # -1 = nunca dorme (cobra 24 h); 0 = padrão do Neon (dorme em 5 min)
        if not errado:
            continue
        try:
            np(f"/endpoints/{ep['id']}", "PATCH", {"endpoint": errado})
            corrigidos.append(ep["id"])
        except Exception as e:  # noqa: BLE001
            diario("FREIO_FALHOU", endpoint=ep.get("id"), erro=f"{type(e).__name__}: {str(e)[:200]}")
    if corrigidos:
        diario("FREIO_BANCO", endpoints=corrigidos, min_cu=NEON_MIN_CU, max_cu=NEON_MAX_CU)
    return corrigidos


def exame_gasto():
    """Banco passou do combinado no mês (CU-hora desde o início do ciclo do Neon): avisa o cliente e a IMCORPTEC.
    Sem dado do Neon, não acusa (alarme falso é ruído; Neon fora é o exame 'banco')."""
    try:
        seg = np()["project"].get("compute_time_seconds")
    except Exception:  # noqa: BLE001
        return set()
    if NEON_CU_H_ALERTA > 0 and isinstance(seg, int) and seg >= NEON_CU_H_ALERTA * 3600:
        diario("GASTO", cu_h=seg // 3600, alerta_cu_h=NEON_CU_H_ALERTA)
        return {"gasto"}
    return set()


def branch_padrao():
    return next(b for b in np("/branches")["branches"] if b.get("default"))


def carimbo():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S%f")[:17]


def limpar(manter=GUARDAR):
    while True:
        todas = np("/branches")["branches"]
        nossas = sorted((b for b in todas if b["name"].startswith(("foto-", "antes-"))),
                        key=lambda b: b["name"].split("-", 1)[1])
        if len(nossas) <= manter:
            return
        pais = {b.get("parent_id") for b in todas}
        prot = {b["id"] for b in nossas[len(nossas) - manter:]} if manter else set()
        folha = next((b for b in nossas if b["id"] not in pais and b["id"] not in prot), None)
        assert folha is not None, "nenhuma folha apagável"
        esperar_ops(np(f"/branches/{folha['id']}", "DELETE").get("operations", []))


# ───────── conexões ─────────
def adm():
    return psycopg.connect(**(psycopg.conninfo.conninfo_to_dict(G.segredo("neon-admin")) | {"dbname": DB}),
                           autocommit=True, connect_timeout=10)


def tentar(f, n=3):
    for i in range(n):
        try:
            return f()
        except Exception:  # noqa: BLE001
            time.sleep(1.5 * (i + 1))
    return None


def http(caminho, metodo="GET", corpo=None, cab=None, timeout=20):
    url = (G.servico(SERVICO) or {}).get("uri")
    if not url:
        raise ConnectionError("serviço não existe")
    r = urllib.request.Request(url + caminho, method=metodo,
                               data=None if corpo is None else json.dumps(corpo).encode(),
                               headers={"X-Serverless-Authorization": f"Bearer {G.id_token(url)}", **(cab or {})})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def ponta_a_ponta():
    v = json.loads(G.segredo(f"{CLIENTE}-vigia"))
    s, r = http("/login", "POST", v)
    if s != 200:
        return False, False
    s2, r2 = http("/buscar?q=", cab={"Authorization": f"Bearer {r['token']}"})
    return True, s2 == 200 and bool(r2.get("lancamentos"))


# ───────── marca de verde (só hashes/contagens: nenhum dado do cliente sai daqui) ─────────
def impressao(c, ate):
    hu, hl = hashlib.sha256(), hashlib.sha256()
    for l in c.execute("SELECT login, sal, hash FROM usuarios ORDER BY login"):
        hu.update(repr(l).encode())
    for l in c.execute("SELECT id, descricao, valor_centavos FROM lancamentos WHERE id <= %s ORDER BY id", (ate,)):
        hl.update(repr(l).encode())
    return hu.hexdigest(), hl.hexdigest()


def marcar_verde():
    if TIPO == "forma":  # Central da FORMA: banco é o Atlas do cliente; a marca guarda hora boa e revisão boa
        mem_gravar(f"estado/{CLIENTE}.json", {"ultimo_verde": dt.datetime.now(dt.timezone.utc).isoformat(),
                                              "revisao_boa": G.revisao_servindo(SERVICO), "ultimo_completo": time.time()})
        return
    with adm() as c:
        mx = c.execute("SELECT coalesce(max(id),0) FROM lancamentos").fetchone()[0]
        hu, hl = impressao(c, mx)
        agora = c.execute("SELECT now()").fetchone()[0]
    mem_gravar(f"estado/{CLIENTE}.json", {"max_id": mx, "h_usuarios": hu, "h_prefixo": hl,
                                          "ultimo_verde": agora.astimezone(dt.timezone.utc).isoformat(),
                                          "revisao_boa": G.revisao_servindo(SERVICO), "ultimo_completo": time.time()})


# ───────── exames ─────────
class Inconclusivo(Exception):
    pass


def examinar():
    return examinar_forma() if TIPO == "forma" else examinar_sql()


# ───────── Central da FORMA (Neotass e as próximas): exames pelo porteiro + integrações externas ─────────
TIPO = os.environ.get("TIPO_CENTRAL", "sql")
ULTIMAS_INTEGRACOES = []


def http_forma(caminho, metodo="GET", corpo=None, timeout=25):
    """Chamada à Central atrás do porteiro Google: o médico passa com um JWT assinado pela própria conta (doc do IAP;
    o token de acesso simples falha de dentro da nuvem — medido: erro 90)."""
    url = (G.servico(SERVICO) or {}).get("uri")
    if not url:
        raise ConnectionError("serviço não existe")
    r = urllib.request.Request(url + caminho, method=metodo, data=None if corpo is None else json.dumps(corpo).encode(),
                               headers={"Authorization": f"Bearer {G.jwt_iap(url)}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:  # noqa: BLE001
            return e.code, {}


def forma_completo_agora():
    """Ronda leve na Central da Forma (01/12): /saude/pronto faz SELECT 1 e /saude/integracoes chama o Omie/Monday a
    cada ronda (~4,6 min < os 5 min que o Neon espera para dormir) — o banco do cliente nunca dormia. A marca só é
    gravada depois de um completo VERDE: integração vermelha continua sendo examinada a cada ronda."""
    marca, _ = mem_ler(f"estado/{CLIENTE}.json")
    try:
        estados = [e.get("current_state") for e in np("/endpoints").get("endpoints", [])]
    except Exception:  # noqa: BLE001 — sem saber se dorme: completo (falha fechada)
        estados = []
    return deve_examinar_completo(estados, (marca or {}).get("ultimo_completo"), time.time())


def examinar_forma():
    if G.servico(SERVICO) is None:
        return {"servico", "container", "versao", "vigia"}
    if not any(tentar(lambda: http_forma("/saude/vivo")[0] == 200, 1) for _ in range(2)):
        return {"container", "versao", "vigia"}
    if not forma_completo_agora():  # banco dormindo + último completo VERDE recente: não acorda o banco nem o Omie
        LEVE["modo"] = "leve"
        return set()
    LEVE["modo"] = "completo"
    st, pronto = tentar(lambda: http_forma("/saude/pronto"), 2) or (0, {})
    if st != 200:
        return {"credencial", "vigia"} if pronto.get("motivo") == "credencial" else {"banco", "vigia"}
    st, r = tentar(lambda: http_forma("/saude/integracoes"), 2) or (0, {})
    if st != 200:
        return {"vigia"}  # a Central não responde aos exames: ponta a ponta quebrada
    lista = r.get("integracoes", [])
    ULTIMAS_INTEGRACOES[:] = lista
    acesso = r.get("acesso") or {}
    if acesso.get("tirados"):  # a Central tirou do porteiro alguém que não estava em Pessoas
        diario("ACESSO_CORRIGIDO", tirados=acesso["tirados"])
    elif acesso.get("erro"):
        diario("ACESSO_SEM_CONFERIR", erro=str(acesso["erro"])[:200])
    for nome in INT.soltar(lista):  # alguém consertou: solta sozinho
        http_forma("/saude/remedio", "POST", {"integracao": nome, "acao": "SOLTAR"})
        diario("SOLTOU", integracao=nome)
    return INT.exames(lista) | exame_ostium() | exame_capacidade() | exame_gasto()


# ───────── Ostium: a porta pública do webhook (só existe se abrir_ostium.py guardou o modelo dela) ─────────
OSTIUM = f"ostium-{CLIENTE}"


def modelo_ostium():
    m, _ = mem_ler(f"config/{OSTIUM}.json")
    return m


def exame_ostium():
    """Faz o que o Monday faz: manda um `challenge` pela porta pública e espera o mesmo de volta. Só volta se
    atravessou Ostium → porteiro → Central. O token do caminho é falso: a Central responde o challenge sem gravar nada."""
    m = modelo_ostium()
    if m is None:
        return set()
    url = (G.servico(OSTIUM) or {}).get("uri")
    if not url:
        return {"ostium"}
    rota = next(e["value"] for e in m["template"]["containers"][0]["env"] if e["name"] == "ROTAS").split(",")[0]

    def atravessa():
        r = urllib.request.Request(url + rota + "medicus" + "0" * 20, data=b'{"challenge":"medicus"}', method="POST",
                                   headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=30) as resp:
            return json.loads(resp.read()) == {"challenge": "medicus"}

    return set() if tentar(atravessa, 2) else {"ostium"}


def reabrir_ostium(acoes):
    """Republica a porta a partir do modelo. Porta APAGADA o Medicus não recria: criar serviço público exige um
    poder (setIamPolicy) que ele de propósito não tem — chama gente com o diagnóstico."""
    if G.servico(OSTIUM) is None:
        diario("OSTIUM_APAGADO", conserto="rodar abrir_ostium.py com a conta do dono")
        return "ESPECIALISTA"
    G.implantar(OSTIUM, modelo_ostium(), {"REINICIO": carimbo()})
    acoes.append("REABRIR_OSTIUM")
    diario("REABRIR_OSTIUM")


def remedio_api(acao, acoes):
    for nome in INT.alvos(ULTIMAS_INTEGRACOES, acao):
        st, r = http_forma("/saude/remedio", "POST", {"integracao": nome, "acao": acao, "motivo": "medicus"})
        diario(acao, integracao=nome, status=st, depois=(r.get("depois") or {}).get("estado"))
        acoes.append(f"{acao}:{nome}")


# ───────── ronda leve: não acordar o banco à toa ─────────
COMPLETO_A_CADA = int(os.environ.get("COMPLETO_A_CADA_S", "10800"))  # parado: completo no mínimo a cada 3 h
# (01/12) o pulso de hora em hora já acorda o banco; acordado, o exame completo sai de graça na ronda seguinte
# (o banco fica 5 min acordado e a ronda é a cada 5 min). Os 3 h são só a rede de segurança.
LEVE = {"modo": "completo"}


def deve_examinar_completo(estados_endpoint, ultimo_completo, agora, intervalo=COMPLETO_A_CADA):
    """Banco DORMINDO = ninguém usou e nada mudou nele (banco desligado não recebe escrita, nem de ataque):
    a ronda olha só a Central, sem acordá-lo. Exceções: estado desconhecido/acordado → completo (acordado já
    custa); completo vencido → completo (pega pane do provedor). Função pura: provada pela tabela inteira."""
    if not estados_endpoint or any(e != "idle" for e in estados_endpoint):
        return True
    return ultimo_completo is None or agora - ultimo_completo >= intervalo


def examinar_sql():
    marca, _ = mem_ler(f"estado/{CLIENTE}.json")
    try:
        estados = [e.get("current_state") for e in np("/endpoints").get("endpoints", [])]
    except Exception:  # noqa: BLE001 — sem saber, examina tudo (falha fechada)
        estados = []
    ultimo = (marca or {}).get("ultimo_completo")
    if not deve_examinar_completo(estados, ultimo, time.time()):
        LEVE["modo"] = "leve"
        if G.servico(SERVICO) is None:
            return {"servico", "container", "versao", "vigia"}
        vivo = any(tentar(lambda: http("/saude/vivo")[0] == 200, 1) for _ in range(2))
        return set() if vivo else {"container", "versao", "vigia"}
    LEVE["modo"] = "completo"
    return examinar_sql_completo()


def examinar_sql_completo():
    try:
        np()
    except G.ErroGcp as e:
        if e.status in (401, 402, 403, 404):
            return {"cobranca"}
        raise Inconclusivo(str(e)) from None
    marca, _ = mem_ler(f"estado/{CLIENTE}.json")
    if marca is None:
        raise Inconclusivo("sem marca de verde (instalação incompleta)")
    c = tentar(adm)
    if c is None:
        return {"banco", "dados", "credencial", "vigia"}
    v = set()
    with c:
        try:
            atual = c.execute("SELECT coalesce(max(id),0) FROM lancamentos").fetchone()[0]
            if atual < marca["max_id"] or impressao(c, marca["max_id"]) != (marca["h_usuarios"], marca["h_prefixo"]):
                v.add("dados")
        except Exception:  # noqa: BLE001
            v.add("dados")
    app = tentar(lambda: psycopg.connect(G.segredo(f"{CLIENTE}-db"), connect_timeout=10), 2)
    if app is None:
        v.add("credencial")
    else:
        app.close()
    if G.servico(SERVICO) is None:
        return v | {"servico", "container", "versao", "vigia"}
    vivo = any(tentar(lambda: http("/saude/vivo")[0] == 200, 1) for _ in range(2))
    if not vivo:
        return v | {"container", "versao", "vigia"}
    login, busca = tentar(ponta_a_ponta, 1) or (False, False)
    if not login:
        v |= {"versao", "vigia"}
    elif not busca:
        v.add("vigia")
    return v | exame_capacidade() | exame_gasto()


# ───────── remédios ─────────
def modelo():
    m, _ = mem_ler(f"config/{SERVICO}.json")
    return m


def foto(acoes):
    nome = "foto-" + carimbo()
    esperar_ops(np("/branches", "POST", {"branch": {"parent_id": branch_padrao()["id"], "name": nome}})
                .get("operations", []))
    acoes.append("FOTO")
    diario("FOTO", branch=nome)


def voltar_foto(acoes):
    marca, _ = mem_ler(f"estado/{CLIENTE}.json")
    janela = np()["project"]["history_retention_seconds"]
    if time.time() - dt.datetime.fromisoformat(marca["ultimo_verde"]).timestamp() > janela - MARGEM:
        diario("RECUSA", motivo="última hora boa fora da janela")
        return "ESPECIALISTA"
    b, nome = branch_padrao(), "antes-" + carimbo()
    esperar_ops(np(f"/branches/{b['id']}/restore", "POST", {"source_branch_id": b["id"],
                   "source_timestamp": marca["ultimo_verde"], "preserve_under_name": nome}).get("operations", []))
    acoes += ["FOTO", "VOLTAR_FOTO"]
    diario("VOLTAR_FOTO", para=marca["ultimo_verde"], backup=nome)
    limpar()


def trocar_senha(acoes):
    foto(acoes)
    nova = secrets.token_urlsafe(24)  # nasce aqui dentro e só vai para o cofre do cliente
    info = psycopg.conninfo.conninfo_to_dict(G.segredo("neon-admin")) | {
        "dbname": DB, "user": PAPEL, "password": nova, "sslmode": "require"}
    G.segredo_novo(f"{CLIENTE}-db", psycopg.conninfo.make_conninfo(**info))  # cofre primeiro
    with adm() as c:
        c.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(PAPEL), sql.Literal(nova)))
    G.implantar(SERVICO, modelo(), {"REINICIO": carimbo()})  # o container só lê o segredo ao nascer
    acoes += ["TROCAR_SENHA", "PUBLICOU_SEGREDO"]
    diario("TROCAR_SENHA")
    limpar()


def reconstruir(acoes):
    G.implantar(SERVICO, modelo())
    acoes.append("RECONSTRUIR")
    diario("RECONSTRUIR")


def reiniciar(acoes):
    G.implantar(SERVICO, modelo(), {"REINICIO": carimbo()})
    acoes.append("REINICIAR")
    diario("REINICIAR")


def voltar_versao(acoes):
    marca, _ = mem_ler(f"estado/{CLIENTE}.json")
    if marca.get("revisao_boa") == G.revisao_servindo(SERVICO):
        # a versão boa JÁ está no ar: voltar não muda nada (loop real achado na bateria). O que sobra é
        # instância velha (ex.: segredo antigo em memória) → reiniciar cria instâncias novas.
        diario("VOLTAR_VERSAO_VIROU_REINICIAR", revisao=marca.get("revisao_boa"))
        return reiniciar(acoes)
    try:
        G.trafego_para(SERVICO, marca["revisao_boa"])
        acoes.append("VOLTAR_VERSAO")
        diario("VOLTAR_VERSAO", para=marca["revisao_boa"])
    except G.ErroGcp:
        reconstruir(acoes)


REMEDIOS = {"VOLTAR_FOTO": voltar_foto, "TROCAR_SENHA": trocar_senha, "RECONSTRUIR": reconstruir,
            "REINICIAR": reiniciar, "VOLTAR_VERSAO": voltar_versao, "REABRIR_OSTIUM": reabrir_ostium,
            "RODAR_CHAVE": lambda acoes: remedio_api("RODAR_CHAVE", acoes),
            "RECALIBRAR": lambda acoes: remedio_api("RECALIBRAR", acoes)}


ULTIMOS_VERMELHOS = set()  # nomes de exames (sem dado) para o veredito


def consertar(max_passos=8):
    acoes = []
    anterior = None
    for _ in range(max_passos):
        try:
            v = examinar()
        except Inconclusivo as e:
            diario("SEM_EXAME", motivo=str(e)[:200])
            return "SEM_EXAME", acoes
        d = politica.decidir(frozenset(v))
        ULTIMOS_VERMELHOS.clear()
        ULTIMOS_VERMELHOS.update(v)
        diario("EXAME", vermelhos=sorted(v), decisao=d)
        # O modelo provado supõe que todo remédio cura algo; na vida real nem sempre (ex.: o porteiro ainda não
        # deixou o Medicus entrar). Mesmo remédio e NADA mudou = não insistir: chama gente com o diagnóstico.
        if d not in politica.TERMINAIS and d != "RESOLVIDO" and anterior == (d, frozenset(v)):
            diario("REMEDIO_SEM_EFEITO", remedio=d, vermelhos=sorted(v))
            return "ESPECIALISTA", acoes + [f"{d} não mudou nada: especialista chamado com o diagnóstico"]
        anterior = (d, frozenset(v))
        if d == "RESOLVIDO":
            if LEVE["modo"] == "completo":  # na ronda leve não se toca no banco (nem para marcar verde)
                marcar_verde()
            return d, acoes
        if d in politica.TERMINAIS:
            if d == "SEGURAR":  # formato novo: pausa SÓ a integração afetada (a fila guarda tudo) e chama gente
                remedio_api("SEGURAR", acoes)
            acoes += INT.avisos(ULTIMAS_INTEGRACOES) if TIPO == "forma" else []
            return d, acoes
        try:
            if REMEDIOS[d](acoes) == "ESPECIALISTA":
                return "ESPECIALISTA", acoes
        except Exception as e:  # noqa: BLE001 — remédio que falha não pode derrubar o médico: registra e para
            diario("REMEDIO_FALHOU", remedio=d, erro=f"{type(e).__name__}: {str(e)[:300]}")
            return "ESPECIALISTA", acoes
    diario("LOOP")
    return "ESPECIALISTA", acoes


# ───────── comando manual (passkey) ─────────
ACAO_REMEDIO = {"reconstruir": "RECONSTRUIR", "reiniciar": "REINICIAR", "voltar_versao": "VOLTAR_VERSAO",
                "voltar_foto": "VOLTAR_FOTO", "trocar_senha": "TROCAR_SENHA"}


CAIXA = os.environ.get("CAIXA", "")  # caixa de entrada: o operador só DEPOSITA (não lê, não apaga)


def processar_caixa(limite=5):
    """Comandos depositados pela cabine. Cada um é conferido pelo porteiro e apagado depois, aceito ou não."""
    feitos = []
    for nome, tamanho in G.listar(CAIXA, "cmd/", limite) if CAIXA else []:
        try:
            dados, _ = G.ler(CAIXA, nome)
            assert tamanho <= 8192, "grande demais"
            pedido = json.loads(dados)
            if "assinaturas" in pedido:  # comando de várias digitais (ex.: desacoplar = 3 aparelhos diferentes)
                feitos.append(comando_multi(pedido["comando"], pedido["assinaturas"]))
            else:
                feitos.append(comando_manual(pedido["comando"], pedido["assinatura"]))
        except Exception as e:  # noqa: BLE001
            diario("COMANDO_RECUSADO", motivo=f"malformado: {type(e).__name__}", detalhe=str(e)[:300])
            recibo({}, "RECUSADO", f"malformado ({type(e).__name__})")
            feitos.append(("RECUSADO", [f"comando recusado: malformado ({type(e).__name__})"]))
        finally:
            G.apagar(CAIXA, nome)
    return feitos


def comando_multi(cmd_b64, assinaturas_b64):
    cfg = json.loads(G.segredo("imperium-chaves"))
    p = PORT.Porteiro(CLIENTE, cfg["chaves"], cfg["rp_id"], cfg["origem"], memoria=MemoriaGcs())
    p.revogadas = set(cfg.get("revogadas", []))
    p.contas = cfg.get("contas", {})  # "3 pessoas" = 3 CONTAS diferentes, não 3 aparelhos
    try:
        cmd = p.verificar_multi(base64.urlsafe_b64decode(cmd_b64),
                                [json.loads(base64.urlsafe_b64decode(a)) for a in assinaturas_b64], int(time.time()))
    except PORT.Recusa as e:
        diario("COMANDO_RECUSADO", motivo=str(e))
        recibo(_lido(cmd_b64), "RECUSADO", str(e))
        return "RECUSADO", [f"comando recusado: {e}"]
    diario("COMANDO_ACEITO", acao=cmd["acao"], nonce=cmd["nonce"], digitais=PORT.MULTI[cmd["acao"]])
    motivo = desacoplar()
    recibo(cmd, "ACEITO", motivo)
    return "RESOLVIDO", [motivo]


DESACOPLADA = "estado/desacoplada.json"


def desacoplar():
    """O cliente sai da tutela da IMCORPTEC (3 digitais conferidas). Ordem que falha FECHADO:
    1) todo aparelho da IMCORPTEC é revogado AQUI DENTRO (nenhum pedido nosso vale mais);
    2) a marca 'desacoplada': a partir da próxima ronda o médico NÃO FAZ MAIS NADA nesta casa;
    3) tira os nossos rastros de dentro do banco. O dono apaga o resto (o próprio médico) com o sair.py."""
    cfg = json.loads(G.segredo("imperium-chaves"))
    cfg["revogadas"] = sorted(set(cfg.get("revogadas", [])) | set(cfg["chaves"]))
    cfg["desacoplada"] = int(time.time())
    G.segredo_novo("imperium-chaves", json.dumps(cfg))
    G.criar_se_novo(BUCKET, DESACOPLADA, json.dumps({"em": cfg["desacoplada"]}).encode())
    diario("DESACOPLADA", aparelhos_revogados=len(cfg["revogadas"]))
    limpos = limpar_rastros()
    return (f"casa desacoplada: {len(cfg['revogadas'])} aparelho(s) da IMCORPTEC revogado(s), o cuidado parou, "
            f"{limpos}. O dono apaga o resto da IMCORPTEC com o sair.py da casa.")


def limpar_rastros():
    """O que é NOSSO dentro do banco do cliente: o login 'vigia' do médico e a IMCORPTEC em Pessoas. Os dados do
    cliente não são tocados. Falhar aqui não desfaz a revogação (já gravada): fica no diário e o sair.py repete."""
    try:
        with adm() as c:
            n = 0
            if c.execute("SELECT to_regclass('usuarios')").fetchone()[0]:
                n += c.execute("DELETE FROM usuarios WHERE login = 'vigia'").rowcount
            if c.execute("SELECT to_regclass('c_forma_pessoas')").fetchone()[0]:
                n += c.execute("DELETE FROM c_forma_pessoas WHERE lower(_id) LIKE '%@imcorptec.com.br'").rowcount
        diario("RASTROS_LIMPOS", linhas=n)
        return f"{n} acesso(s) da IMCORPTEC tirado(s) do banco"
    except Exception as e:  # noqa: BLE001
        diario("RASTROS_FALHOU", erro=f"{type(e).__name__}: {str(e)[:200]}")
        return "rastros no banco ficam para o sair.py"


def desacoplada():
    try:
        return G.ler(BUCKET, DESACOPLADA)[0] is not None
    except Exception:  # noqa: BLE001 — ler falhou: segue a ronda normal (os aparelhos já estão revogados no cofre)
        return False


def recibo(cmd, resultado, motivo):
    """Resposta permanente e assinada a CADA comando, no mural (o IMPERIUM lista e confere). Falhar aqui não
    pode impedir o remédio: fica registrado no diário do cliente."""
    import veredito as VER
    try:
        env = VER.assinar_recibo(G.segredo("medico-chave"), CLIENTE, int(time.time()), cmd.get("acao", "?"),
                                 cmd.get("nonce", "?"), resultado, motivo)
        assert G.criar_se_novo(MURAL, VER.nome_recente_primeiro("recibos/", time.time_ns()), json.dumps(env).encode())
    except Exception as e:  # noqa: BLE001
        diario("RECIBO_FALHOU", erro=type(e).__name__)


def _lido(cmd_b64):  # só para o recibo dizer QUAL comando foi recusado; a decisão é do porteiro
    try:
        c = json.loads(base64.urlsafe_b64decode(cmd_b64))
        return c if isinstance(c, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def comando_manual(cmd_b64, ass_b64):
    cfg = json.loads(G.segredo("imperium-chaves"))
    p = PORT.Porteiro(CLIENTE, cfg["chaves"], cfg["rp_id"], cfg["origem"], memoria=MemoriaGcs())
    p.revogadas = set(cfg.get("revogadas", []))
    try:
        cmd = p.verificar(base64.urlsafe_b64decode(cmd_b64), json.loads(base64.urlsafe_b64decode(ass_b64)),
                          int(time.time()))
    except PORT.Recusa as e:
        diario("COMANDO_RECUSADO", motivo=str(e))
        recibo(_lido(cmd_b64), "RECUSADO", str(e))
        return "RECUSADO", [f"comando recusado: {e}"]
    # O Touch ID mostra o site, não o comando: uma cabine invadida pode pedir a digital para "voltar_foto"
    # mostrando "reiniciar". Por isso comando DESTRUTIVO só passa se os exames do próprio médico mostram o sintoma.
    sintoma = {"voltar_foto": "dados", "trocar_senha": "credencial"}.get(cmd["acao"])
    if sintoma:
        try:
            vermelhos = examinar()
        except Inconclusivo:
            vermelhos = set()
        if sintoma not in vermelhos:
            motivo = f"{cmd['acao']} sem sintoma ({sintoma} está verde)"
            diario("COMANDO_RECUSADO", motivo=motivo)
            recibo(cmd, "RECUSADO", motivo)
            return "RECUSADO", [f"comando recusado: {motivo}"]
    diario("COMANDO_ACEITO", acao=cmd["acao"], nonce=cmd["nonce"])
    d = "ERRO"
    if cmd["acao"] == "cuidado":  # atualizar o próprio cuidado: troca a imagem, autoteste, volta se falhar
        resultado, acoes = atualizar_cuidado(cmd["digest"])
        recibo(cmd, "RECUSADO" if resultado == "RECUSADO" else "ACEITO", acoes[-1])
        return ("RESOLVIDO" if resultado in ("ATUALIZADO", "JA") else "RECUSADO" if resultado == "RECUSADO" else "ESPECIALISTA"), acoes
    if cmd["acao"] in ("aparelho", "revogar"):  # equipe da IMCORPTEC: aparelho novo ou perdido
        ok, motivo = mudar_aparelhos(cmd)
        recibo(cmd, "ACEITO" if ok else "RECUSADO", motivo)
        return ("RESOLVIDO" if ok else "RECUSADO"), [motivo]
    if cmd["acao"] == "licenca":  # quantas pessoas o contrato permite: o recibo diz se a Central confirmou
        resultado, acoes = aplicar_licenca(cmd["usuarios"])
        recibo(cmd, "ACEITO" if resultado == "APLICADA" else "RECUSADO", acoes[-1])
        return ("RESOLVIDO" if resultado == "APLICADA" else "ESPECIALISTA"), acoes
    if cmd["acao"] == "atualizar":  # publicar versão nova: o recibo diz se ficou ou se voltou sozinho
        resultado, acoes = publicar_versao(cmd["imagem"])
        recibo(cmd, "ACEITO" if resultado != "RECUSADA" else "RECUSADO", acoes[-1] if acoes else resultado)
        return ("RESOLVIDO" if resultado == "PUBLICADA" else "RECUSADO" if resultado == "RECUSADA" else "ESPECIALISTA"), acoes
    try:
        if cmd["acao"] == "consertar":
            d, depois = consertar()
            return d, ["comando aceito: consertar"] + depois
        acoes = [f"comando aceito: {cmd['acao']}"]
        REMEDIOS[ACAO_REMEDIO[cmd["acao"]]](acoes)
        d, depois = consertar()  # depois do remédio pedido, examina e confirma
        return d, acoes + depois
    finally:
        recibo(cmd, "ACEITO", f"executado; cliente ficou {d}")


# ───────── publicar versão (comando "atualizar", assinado pela digital) ─────────
EXAMES_DE_VERSAO = {"servico", "container", "versao", "vigia", "banco", "credencial"}  # o que uma versão pode quebrar


def publicar_versao(imagem):
    """Publica a imagem (por digest) e SÓ a grava como boa se a Central ficar verde; senão volta sozinho.
    Devolve (PUBLICADA | VOLTOU | RECUSADA, ações)."""
    repo = f"{G.REGIAO}-docker.pkg.dev/{G.PROJETO}/imperium/"
    if not imagem.startswith(repo):
        diario("VERSAO_RECUSADA", motivo="imagem fora do repositório do cliente")
        return "RECUSADA", ["versão recusada: a imagem não está no repositório desta casa"]
    pacote, digest = imagem[len(repo):].split("@", 1)
    try:  # existe de verdade no repositório do cliente? (o Medicus só lê o próprio repositório)
        G.req("GET", f"https://artifactregistry.googleapis.com/v1/projects/{G.PROJETO}/locations/{G.REGIAO}/"
                     f"repositories/imperium/dockerImages/{pacote}@{digest}")
    except G.ErroGcp as e:
        diario("VERSAO_RECUSADA", motivo=f"imagem não encontrada ({e.status})")
        return "RECUSADA", ["versão recusada: a imagem não existe no repositório desta casa"]
    m = modelo()
    anterior = m["template"]["containers"][0]["image"]
    revisao_antes = G.revisao_servindo(SERVICO)
    novo = json.loads(json.dumps(m))
    novo["template"]["containers"][0]["image"] = imagem
    curto = digest.split(":")[1][:12]
    c0 = novo["template"]["containers"][0]
    c0["env"] = [e for e in c0.get("env", []) if e["name"] != "VERSAO"] + [{"name": "VERSAO", "value": curto}]
    diario("VERSAO_PUBLICANDO", de=anterior.rsplit(":", 1)[-1][:12], para=curto)
    try:
        G.implantar(SERVICO, novo)
        time.sleep(5)
        vermelhos = set()
        for _ in range(3):  # a revisão nova precisa responder; dá ~1 min para aquecer
            vermelhos = examinar() & EXAMES_DE_VERSAO
            if not vermelhos and TIPO == "forma" and versao_no_ar() != curto:
                vermelhos = {"versao"}  # quem responde não é a versão publicada
            if not vermelhos:
                break
            time.sleep(20)
    except Exception as e:  # noqa: BLE001 — revisão que nem sobe também é "não ficou verde"
        vermelhos = {f"publicação falhou: {type(e).__name__}"}
    if vermelhos:
        if revisao_antes:
            try:
                G.trafego_para(SERVICO, revisao_antes)  # volta o tráfego para a versão que estava boa
            except G.ErroGcp as e:  # o Google acusa a revisão quebrada mesmo mudando só o tráfego (ensaio 30/11)
                diario("TRAFEGO_AVISO", erro=str(e)[:200])
        if G.revisao_servindo(SERVICO) != revisao_antes:  # a verdade é quem está servindo, não a resposta da chamada
            diario("VERSAO_NAO_VOLTOU", servindo=G.revisao_servindo(SERVICO), esperada=revisao_antes)
            return "NAO_VOLTOU", [f"versão {curto} falhou e a volta NÃO se confirmou: especialista chamado"]
        diario("VERSAO_VOLTOU", para=revisao_antes, motivo=sorted(vermelhos))
        return "VOLTOU", [f"versão {curto} falhou na saúde ({', '.join(sorted(vermelhos))}): voltou sozinho para a anterior"]
    mem_gravar(f"config/{SERVICO}.json", novo)  # daqui para frente, reconstruir usa a versão nova
    marcar_verde()
    diario("VERSAO_PUBLICADA", imagem=curto)
    return "PUBLICADA", [f"versão {curto} publicada e verde"]


def atualizar_cuidado(digest):
    """Troca a imagem DESTE job pela do digest (que tem de estar no repositório desta casa), manda a imagem nova
    rodar um autoteste e só fica com ela se o autoteste confirmar. Senão, volta a imagem anterior.
    Devolve (ATUALIZADO | JA | VOLTOU | RECUSADO, ações)."""
    curto = digest.split(":")[1][:12]
    try:
        G.req("GET", f"https://artifactregistry.googleapis.com/v1/projects/{G.PROJETO}/locations/{G.REGIAO}/"
                     f"repositories/imperium/dockerImages/medicus@{digest}")
    except G.ErroGcp as e:
        diario("CUIDADO_RECUSADO", motivo=f"imagem não encontrada ({e.status})")
        return "RECUSADO", [f"cuidado {curto} recusado: a imagem não está no repositório desta casa"]
    url = f"{G.RUN}/projects/{G.PROJETO}/locations/{G.REGIAO}/jobs/{os.environ['CLOUD_RUN_JOB']}"
    nova = f"{G.REGIAO}-docker.pkg.dev/{G.PROJETO}/imperium/medicus@{digest}"
    anterior = G.req("GET", url)["template"]["template"]["containers"][0]["image"]
    if anterior == nova:
        return "JA", [f"cuidado {curto} já estava nesta casa"]

    def trocar(img):
        job = G.req("GET", url)
        job["template"]["template"]["containers"][0]["image"] = img
        G._esperar(G.req("PATCH", url, job))
    trocar(nova)
    senha = secrets.token_hex(8)  # uso único: resultado velho nunca vale como novo
    try:
        G._esperar(G.req("POST", f"{url}:run", {"overrides": {"containerOverrides": [{"args": ["autoteste", senha]}]}}))
        marca, _ = mem_ler(f"cuidado/autoteste-{senha}.json")
        ok = bool(marca and marca.get("ok") is True)
    except Exception:  # noqa: BLE001 — imagem nova que nem roda também é "não passou"
        ok = False
    if not ok:
        trocar(anterior)
        diario("CUIDADO_VOLTOU", para=anterior.rsplit(":", 1)[-1][:12], tentou=curto)
        return "VOLTOU", [f"cuidado {curto} não passou no autoteste: voltou sozinho para o anterior"]
    diario("CUIDADO_ATUALIZADO", de=anterior.rsplit(":", 1)[-1][:12], para=curto)
    return "ATUALIZADO", [f"cuidado {curto} instalado e autotestado"]


def mudar_aparelhos(cmd):
    """Inclui um aparelho novo da equipe (pedido com a digital de um aparelho JÁ aceito) ou revoga um. Nunca deixa a
    casa sem nenhum aparelho válido; aparelho revogado não volta (cadastra-se de novo e ganha outro cid)."""
    cfg = json.loads(G.segredo("imperium-chaves"))
    revogadas = set(cfg.get("revogadas", []))
    if cmd["acao"] == "aparelho":
        n = cmd["novo"]
        if n["cid"] in revogadas:
            return False, f"aparelho {n['quem']} foi revogado e não volta: cadastre de novo na cabine"
        if n["cid"] in cfg["chaves"]:
            return True, f"aparelho {n['quem']} já estava aceito"
        cfg["chaves"][n["cid"]] = n["pem"]
        cfg.setdefault("contas", {})[n["cid"]] = n["conta"]  # o aparelho fica preso à conta de quem cadastrou
        motivo = f"aparelho {n['quem']} ({n['conta']}) aceito"
    else:
        ativos = set(cfg["chaves"]) - revogadas
        if cmd["alvo"] not in ativos:
            return True, "esse aparelho já não valia aqui"
        if len(ativos) <= 1:
            return False, "recusado: seria o último aparelho e a casa ficaria sem ninguém para pedir cuidados"
        cfg["revogadas"] = sorted(revogadas | {cmd["alvo"]})
        motivo = "aparelho revogado"
    G.segredo_novo("imperium-chaves", json.dumps(cfg))
    diario("APARELHOS", acao=cmd["acao"], cid=(cmd.get("alvo") or cmd["novo"]["cid"])[:12])
    return True, motivo


def aplicar_licenca(n):
    """Grava o limite no modelo da Central e republica. Só vale (e só fica no modelo) se a Central no ar CONFIRMAR o
    número em /saude/versao. A licença não mexe em quem já tem acesso: só trava quem é novo."""
    if TIPO != "forma":
        diario("LICENCA_RECUSADA", motivo="Central sem Pessoas")
        return "RECUSADA", ["licença recusada: esta Central não tem Pessoas"]
    novo = json.loads(json.dumps(modelo()))
    c0 = novo["template"]["containers"][0]
    c0["env"] = [e for e in c0.get("env", []) if e["name"] != "FORMA_LIMITE_PESSOAS"] + [
        {"name": "FORMA_LIMITE_PESSOAS", "value": str(n)}]
    G.implantar(SERVICO, novo)
    for _ in range(4):
        st, r = tentar(lambda: http_forma("/saude/versao"), 2) or (0, {})
        if r.get("limite") == n:
            mem_gravar(f"config/{SERVICO}.json", novo)  # reconstruir/republicar mantém a licença
            diario("LICENCA", usuarios=n)
            return "APLICADA", [f"licença: {n} usuários (confirmada pela Central)"]
        time.sleep(15)
    diario("LICENCA_NAO_CONFIRMADA", usuarios=n)
    return "NAO_CONFIRMADA", [f"licença {n} não confirmada pela Central: especialista chamado"]


def versao_no_ar():
    return (tentar(lambda: http_forma("/saude/versao"), 2) or (0, {}))[1].get("versao")


# ───────── trava: duas rondas nunca consertam ao mesmo tempo ─────────
TRAVA, VALIDADE_TRAVA = "trava/ronda", 900


def pegar_trava():
    """Devolve um token se pegou a trava; None se outra ronda viva está trabalhando. Atômico no armazenamento."""
    tok = secrets.token_hex(8)
    corpo = json.dumps({"token": tok, "ate": time.time() + VALIDADE_TRAVA}).encode()
    if G.criar_se_novo(BUCKET, TRAVA, corpo):
        return tok
    atual, ger = G.ler(BUCKET, TRAVA)
    if atual is not None and json.loads(atual)["ate"] > time.time():
        return None  # outra ronda está viva
    return tok if G.gravar_se(BUCKET, TRAVA, corpo, ger) else None  # trava vencida: assume (ou perde a corrida)


def soltar_trava(tok):
    atual, _ = G.ler(BUCKET, TRAVA)
    if atual is not None and json.loads(atual)["token"] == tok:
        G.apagar(BUCKET, TRAVA)


# ───────── veredito assinado no mural (o IMPERIUM só lê e confere) ─────────
MURAL = os.environ.get("MURAL", "")


URL_CENTRAL = __import__("re").compile(r"^https://[a-z0-9-]+(\.[a-z0-9-]+)*\.run\.app$")


def publicar_endereco(servico=None, ler=None, criar=None, gravar=None):
    """O ENDEREÇO da Central no mural (02/12/2026). O mensageiro (conversas com a equipe) e a ronda de segurança da
    IMCORPTEC leem daqui, e só o médico escreve — antes ninguém escrevia, e os dois ficavam sem a Central. Só grava se
    mudou (não acorda nada à toa) e só endereço https://….run.app (nunca o que vier de fora)."""
    servico, ler = servico or G.servico, ler or G.ler
    criar, gravar = criar or G.criar_se_novo, gravar or G.gravar_se
    url = str((servico(SERVICO) or {}).get("uri", "")).rstrip("/")
    if not URL_CENTRAL.match(url):
        return False
    atual, ger = ler(MURAL, "endereco.json")
    if atual and json.loads(atual).get("central") == url:
        return False
    dados = json.dumps({"central": url, "quando": int(time.time())}).encode()
    assert (gravar(MURAL, "endereco.json", dados, ger) if ger else criar(MURAL, "endereco.json", dados)), "endereço mudou durante a gravação"
    return True


def publicar_veredito(desfecho, vermelhos, acoes):
    import veredito as VER
    est, _ = mem_ler(f"veredito/{CLIENTE}.json")
    seq, anterior = (est["seq"] + 1, est["hash"]) if est else (1, "0" * 64)
    env = VER.assinar(G.segredo("medico-chave"), CLIENTE, seq, int(time.time()), desfecho, vermelhos, acoes, anterior)
    for _ in range(3):  # gravação que falha NÃO pode passar em silêncio nem avançar a numeração
        if G.gravar_se(MURAL, f"{CLIENTE}.json", json.dumps(env).encode(), G.ler(MURAL, f"{CLIENTE}.json")[1]):
            break
        time.sleep(3)
    else:
        diario("VEREDITO_FALHOU", seq=seq)  # o IMPERIUM verá o silêncio e acusará "mudo"
        return
    mem_gravar(f"veredito/{CLIENTE}.json", {"seq": seq, "hash": VER.hash_corpo(env["corpo"].encode())})
    diario("VEREDITO", seq=seq, desfecho=desfecho)


def preparar():
    """Só na instalação (argumento = só o dono passa). Esquema do banco vem do arquivo da casa; a chave de
    assinatura NASCE AQUI, dentro da conta do cliente: a privada nunca passa nem pelo instalador."""
    sql, _ = G.ler(BUCKET, "config/preparar.sql")
    assert sql, "config/preparar.sql ausente"
    with adm() as c:
        c.execute(sql.decode())
    import veredito as VER
    vers = G.req("GET", f"{G.SM}/projects/{G.PROJETO}/secrets/medico-chave/versions").get("versions", [])
    if not vers:  # SÓ cofre vazio gera; erro de leitura não pode trocar a chave em silêncio (cabine acusaria falso)
        priv, pub = VER.nova_chave()
        G.segredo_novo("medico-chave", priv)
        G.criar_se_novo(MURAL, "chave_publica.pem", pub.encode())
        del priv
    diario("PREPARADO")


if __name__ == "__main__":
    t0 = time.time()
    if sys.argv[1:] == ["sonda-forma"]:  # diagnóstico (só o dono passa argumento): o Medicus passa pelo porteiro?
        for caminho in ("/saude/vivo", "/saude/integracoes"):
            try:
                st, corpo = http_forma(caminho)
                print("SONDA", caminho, st, json.dumps(corpo)[:160], flush=True)
            except Exception as e:  # noqa: BLE001
                print("SONDA", caminho, "ERRO", type(e).__name__, str(e)[:200], flush=True)
        sys.exit(0)
    if sys.argv[1:2] == ["autoteste"] and len(sys.argv) == 3:  # imagem nova provando que roda (pedida pelo cuidado atual)
        try:
            examinar()  # só lê: o teste é "o código novo examina a casa", não "a casa está verde"
            ok = True
        except Exception as e:  # noqa: BLE001
            diario("AUTOTESTE_FALHOU", erro=f"{type(e).__name__}: {str(e)[:200]}")
            ok = False
        G.criar_se_novo(BUCKET, f"cuidado/autoteste-{sys.argv[2][:32]}.json", json.dumps({"ok": ok, "t": time.time()}).encode())
        sys.exit(0 if ok else 1)
    if sys.argv[1:] == ["sair"]:  # só o dono passa argumento: o sair.py pede a última limpeza antes de apagar o médico
        print("SAIR " + limpar_rastros(), flush=True)
        sys.exit(0)
    if sys.argv[1:] == ["preparar"]:
        preparar()
        desfecho, acoes, manuais = "PREPARADO", [], []
    elif sys.argv[1:] == ["marcar"]:  # só a instalação (dono da conta) consegue passar argumento
        marcar_verde()
        desfecho, acoes, manuais = "MARCADO", [], []
    elif desacoplada():  # a casa saiu da tutela: o médico da IMCORPTEC não faz mais nada aqui
        diario("DESACOPLADA_PARADO")
        desfecho, acoes, manuais = "DESACOPLADA", [], []
    else:
        tok = pegar_trava()
        if tok is None:
            diario("RONDA_PULADA", motivo="outra ronda está trabalhando")
            desfecho, acoes, manuais = "PULADA", [], []
        else:
            try:
                manuais = processar_caixa()
                desfecho, acoes = ("DESACOPLADA", []) if desacoplada() else consertar()  # desacoplou agora: não mexe em mais nada
                if desfecho != "DESACOPLADA" and (c := freio_banco()):  # casa desacoplada é só do cliente: não toca
                    acoes = acoes + [f"freio do banco posto em {len(c)} computador(es) (0,25 a 1 CU)"]
            except Exception as e:  # noqa: BLE001 — sempre deixa um RESULTADO no registro
                diario("ERRO", erro=f"{type(e).__name__}: {str(e)[:300]}")
                desfecho, acoes, manuais = "ESPECIALISTA", [], locals().get("manuais", [])
            try:  # o endereço nunca derruba a ronda: falhou, tenta na próxima
                if desfecho != "DESACOPLADA" and publicar_endereco():
                    diario("ENDERECO_PUBLICADO")
            except Exception as e:  # noqa: BLE001
                diario("ENDERECO_FALHOU", erro=f"{type(e).__name__}: {str(e)[:200]}")
            try:
                vermelhos = [] if desfecho == "RESOLVIDO" else sorted(ULTIMOS_VERMELHOS)
                publicar_veredito(desfecho, vermelhos, acoes + [a for m in manuais for a in m[1]])
            finally:
                soltar_trava(tok)
    print("RESULTADO " + json.dumps({"desfecho": desfecho, "acoes": acoes, "manuais": manuais,
                                     "s": round(time.time() - t0, 1)}, ensure_ascii=False), flush=True)
