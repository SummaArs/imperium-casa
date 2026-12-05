"""IMPERIUM — o médico que MORA na conta do cliente (job do Cloud Run).

Sem argumento: ronda automática (examina e conserta sozinho).
Com `comando=<b64> assinatura=<b64>`: comando manual — só executa se o porteiro aprovar (passkey de um dev).
Política = a mesma provada (medico.decidir). Credenciais: só as do cliente, lidas do cofre DELE pela identidade
do job. A IMCORPTEC não vê senha nem dado: só o veredito no registro.
Memória (marca de verde, nonces, modelo do serviço) fica no armazenamento do cliente, fora do banco.
"""
import base64
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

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


# Plano GRÁTIS do Neon, por projeto e por mês (doc do Neon, conferida em 03/12): acabou = banco SUSPENSO até o mês virar.
NEON_GRATIS_CU_H, NEON_GRATIS_TRAFEGO = 100, 5 * 10**9


def plano_vai_estourar(p, agora):
    """Função pura (prova_capacidade.py). Projeto do plano grátis: as CU-hora ou o tráfego do mês acabam antes do fim
    do ciclo? Avisa com 80% já usado, ou pela PREVISÃO no ritmo atual a partir de 20% do ciclo (antes disso, o ritmo
    de 1–2 dias engana). Plano pago não suspende: é o exame de gasto. Dado estranho/ausente: não acusa."""
    if not str((p.get("owner") or {}).get("subscription_type", "")).startswith("free"):
        return False
    try:
        ini, fim = (dt.datetime.fromisoformat(str(p[k]).replace("Z", "+00:00")).timestamp()
                    for k in ("consumption_period_start", "consumption_period_end"))
        frac = (agora - ini) / (fim - ini)
    except (KeyError, ValueError, ZeroDivisionError):
        frac = 0
    for usado, teto in ((p.get("compute_time_seconds"), NEON_GRATIS_CU_H * 3600),
                        (p.get("data_transfer_bytes"), NEON_GRATIS_TRAFEGO)):
        if type(usado) is not int:
            continue
        if usado >= 0.8 * teto or (0.2 <= frac < 1 and usado / frac >= teto):
            return True
    return False


def exame_capacidade():
    """Banco perto do limite do plano: espaço (cheio = gravações FALHAM; a 85% avisa) e, no plano grátis, as horas de
    computação e o tráfego do mês (acabou = banco SUSPENSO — achado de 03/12: a regra antiga da ronda gastava 176 CU-h
    num mês de 100). Avisa o cliente a subir o plano ANTES de parar. Sem dado do Neon, não acusa (é o exame 'banco')."""
    try:
        proj = np()["project"]
        limite = proj.get("branch_logical_size_limit_bytes")
        usado = branch_padrao().get("logical_size")
    except Exception:  # noqa: BLE001
        return set()
    if isinstance(limite, int) and isinstance(usado, int) and limite > 0 and usado >= LIMITE_CAPACIDADE * limite:
        diario("CAPACIDADE", usado_mb=usado // 2**20, limite_mb=limite // 2**20)
        return {"capacidade"}
    if plano_vai_estourar(proj, time.time()):
        diario("CAPACIDADE_PLANO", cu_h=proj.get("compute_time_seconds", 0) // 3600,
               trafego_mb=(proj.get("data_transfer_bytes") or 0) // 10**6)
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


# ───────── ARCA: cópia dos dados FORA do Neon (03/12) ─────────
# A FOTO volta do histórico do Neon, que cobre poucas horas no plano grátis e some junto com a conta do Neon: apagado
# por engano na sexta e visto na segunda = perdido. A Arca grava de madrugada uma cópia completa no armazenamento DO
# CLIENTE (São Paulo; a IMCORPTEC não tem leitura nele), de carona num exame completo (não acorda o banco à toa), num
# retrato único do banco (REPEATABLE READ: nenhuma tabela "no meio" de outra), parte por parte, com o md5 calculado
# pelo Google conferido, manifesto por último (cópia sem manifesto não existe). Nada mudou desde a última = não copia
# de novo (a impressão é calculada DENTRO do banco: zero tráfego). Guarda 35 dias + a última de cada mês por 12 meses.
# Volta só em banco VAZIO, numa transação só, conferindo o md5 de cada parte e o sha256 e a impressão de cada tabela:
# ou volta tudo conferido, ou nada muda. Dono e permissões voltam iguais (o 'acta' continua só-acrescenta para o app).
# Provado ida e volta num Postgres de verdade, com mutantes: prova_arca.py.
ARCA, ARCA_ESTADO = "copias/", "estado/arca.json"
ARCA_A_CADA = int(os.environ.get("ARCA_A_CADA_S", "86400"))
ARCA_ATRASO = 2 * 86400 + 4 * 3600  # sem cópia boa há mais que isso: exame "copia" (chama a equipe)
ARCA_TENTA_A_CADA = 3600  # tentativa que não copiou (falha ou verba): a próxima só 1 h depois
ARCA_PARTE = 64 << 20  # bytes comprimidos por parte (a memória do job aguenta folgado)
# 04/12: a cópia saiu da ronda (teto de 540 s ≈ 1,9 GB) para uma EXECUÇÃO PRÓPRIA deste job, disparada pela ronda
ARCA_PRAZO = 20 * 3600  # s: prazo da execução própria (o Cloud Run aceita até 24 h; só cobra o tempo que ela roda)
ARCA_TEMPO = 8 * 3600  # s: a cópia para aqui (sobra prazo para o ensaio de restauração, que leva ~2× a cópia)
ARCA_RONDA, TRAVA_ARCA = "estado/arca_ronda.json", "trava/arca"  # arca_ronda.json é SÓ da ronda; arca.json é SÓ da execução
ARCA_ENSAIO = "arca_ensaio_"  # prefixo do banco descartável do ensaio de restauração (nada mais no Neon começa assim)
ARCA_ENSAIO_A_CADA = int(os.environ.get("ARCA_ENSAIO_A_CADA_S", str(30 * 86400)))
ARCA_ENSAIO_FATOR = 3  # o banco descartável ocupa até 3× o CSV da cópia (tabelas + índices): é o que a guarda de espaço reserva
ARCA_DIAS, ARCA_MESES = 35, 12
ARCA_VERBA_GRATIS = NEON_GRATIS_TRAFEGO // 5  # plano grátis: a cópia gasta no máximo 1/5 do tráfego do mês
FUSO_SP = dt.timezone(dt.timedelta(hours=-3))  # São Paulo (sem horário de verão desde 2019)
_ARCA_ESQ = "n.nspname NOT IN ('pg_catalog', 'information_schema') AND left(n.nspname, 3) <> 'pg_'"
# a mesma sessão na ida e na volta: nomes sempre com esquema, datas e números num formato só, sem depender do servidor
_ARCA_SESSAO = ("SET LOCAL search_path = pg_catalog; SET LOCAL DateStyle = 'ISO, YMD'; SET LOCAL IntervalStyle = 'postgres';"
                " SET LOCAL TimeZone = 'UTC'; SET LOCAL extra_float_digits = 3; SET LOCAL bytea_output = 'hex'")
_ARCA_NAO_SABE = f"""
SELECT 'tabela particionada, herdada ou externa' FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE {_ARCA_ESQ} AND (c.relkind IN ('p', 'f') OR c.relispartition OR EXISTS (SELECT FROM pg_inherits i WHERE i.inhrelid = c.oid))
UNION ALL SELECT 'visão' FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_ARCA_ESQ} AND c.relkind IN ('v', 'm')
UNION ALL SELECT 'função' FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
 WHERE {_ARCA_ESQ} AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
UNION ALL SELECT 'gatilho' FROM pg_trigger t WHERE NOT t.tgisinternal
UNION ALL SELECT 'regra de reescrita' FROM pg_rewrite r JOIN pg_class c ON c.oid = r.ev_class
 JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_ARCA_ESQ} AND c.relkind = 'r'
UNION ALL SELECT 'regra por linha (RLS)' FROM pg_policy
UNION ALL SELECT 'permissão por coluna' FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
 JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_ARCA_ESQ} AND a.attacl IS NOT NULL
UNION ALL SELECT 'tipo próprio' FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
 WHERE {_ARCA_ESQ} AND (t.typtype IN ('e', 'd', 'r', 'm') OR (t.typtype = 'c' AND (SELECT relkind FROM pg_class WHERE oid = t.typrelid) = 'c'))
 AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = t.oid AND d.deptype = 'e')
UNION ALL SELECT 'sequência solta' FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE {_ARCA_ESQ} AND c.relkind = 'S' AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a', 'i'))
UNION ALL SELECT 'objeto grande (large object)' FROM pg_largeobject_metadata"""
_ARCA_ACESSO = ("SELECT CASE WHEN a.grantee = 0 THEN '' ELSE pg_get_userbyid(a.grantee) END, a.privilege_type, a.is_grantable "
                "FROM aclexplode(%s::aclitem[]) a WHERE a.grantee <> %s::oid ORDER BY 1, 2")


def _arca_acesso(c, acl, dono_oid):
    return [list(r) for r in c.execute(_ARCA_ACESSO, (acl, dono_oid))]


def arca_tabelas(c):
    """(esquemas, tabelas, extensões): tudo o que é preciso para reconstruir as tabelas num banco vazio. O que a Arca
    não sabe reconstruir (visão, função, gatilho…) faz a cópia FALHAR alto — cópia que perde coisa calada é pior que
    nenhuma (o exame 'copia' chama a equipe)."""
    nao = sorted({r[0] for r in c.execute(_ARCA_NAO_SABE)})
    if nao:
        raise ValueError("a Arca não sabe copiar: " + ", ".join(nao))
    ext = [r[0] for r in c.execute("SELECT extname FROM pg_extension WHERE extname <> 'plpgsql' ORDER BY 1")]
    tabs = []
    for oid, esq, nome, dono, dono_oid, acl in c.execute(
            "SELECT c.oid, n.nspname, c.relname, pg_get_userbyid(c.relowner), c.relowner, c.relacl::text "
            f"FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_ARCA_ESQ} AND c.relkind = 'r' "
            "ORDER BY 2, 3").fetchall():
        cols = [dict(zip(("nome", "tipo", "notnull", "identidade", "gerada", "expr", "colacao"), r)) for r in c.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attidentity::text, a.attgenerated::text,"
            " pg_get_expr(d.adbin, d.adrelid), CASE WHEN a.attcollation <> t.typcollation THEN co.collname END "
            "FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid "
            "AND d.adnum = a.attnum LEFT JOIN pg_collation co ON co.oid = a.attcollation "
            "WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum", (oid,))]
        seqs = []
        for r in c.execute(
                "SELECT sn.nspname, s.relname, a.attname, d.deptype = 'i', format_type(q.seqtypid, NULL), q.seqincrement,"
                " q.seqmin, q.seqmax, q.seqstart, q.seqcache, q.seqcycle, s.relacl::text, s.relowner "
                "FROM pg_depend d JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S' "
                "JOIN pg_namespace sn ON sn.oid = s.relnamespace JOIN pg_sequence q ON q.seqrelid = s.oid "
                "JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid "
                "WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass AND d.refobjid = %s "
                "AND d.deptype IN ('a', 'i') ORDER BY 2", (oid,)).fetchall():
            s = dict(zip(("esquema", "nome", "coluna", "identidade", "tipo", "inc", "min", "max", "inicio", "cache", "ciclo"), r))
            s["acesso"] = _arca_acesso(c, r[11], r[12])
            seqs.append(s)
        tabs.append({
            "esquema": esq, "nome": nome, "dono": dono, "colunas": cols, "sequencias": seqs,
            "restricoes": [list(r) for r in c.execute(
                "SELECT k.conname, pg_get_constraintdef(k.oid), k.contype::text, (SELECT n2.nspname || '.' || c2.relname "
                "FROM pg_class c2 JOIN pg_namespace n2 ON n2.oid = c2.relnamespace WHERE c2.oid = k.confrelid) "
                "FROM pg_constraint k WHERE k.conrelid = %s AND k.contype IN ('p', 'u', 'c', 'f', 'x') "
                "ORDER BY k.contype = 'f', k.conname", (oid,))],
            "indices": [r[0] for r in c.execute(
                "SELECT pg_get_indexdef(i.indexrelid) FROM pg_index i WHERE i.indrelid = %s AND NOT EXISTS (SELECT FROM "
                "pg_constraint k WHERE k.conindid = i.indexrelid AND k.conrelid = i.indrelid AND k.contype IN ('p', 'u', 'x'))"
                " ORDER BY 1", (oid,))],
            "acesso": _arca_acesso(c, acl, dono_oid)})
    esqs = [{"nome": n, "acesso": _arca_acesso(c, acl, d)} for n, acl, d in c.execute(
        "SELECT n.nspname, coalesce(n.nspacl, acldefault('n', n.nspowner))::text, n.nspowner FROM pg_namespace n "
        "WHERE n.nspname = ANY(%s) ORDER BY 1", (sorted({t["esquema"] for t in tabs}),)).fetchall()]
    return esqs, tabs, ext


def _arca_nome(t):
    return sql.SQL("{}.{}").format(sql.Identifier(t["esquema"]), sql.Identifier(t["nome"]))


def arca_impressao(c, t):
    """Impressão de uma tabela calculada DENTRO do banco (só volta um número): linhas + soma de 64 bits do md5 de cada
    linha. Não depende da ordem; nada de dado trafega."""
    n, s = c.execute(sql.SQL("SELECT count(*), coalesce(sum(('x' || left(md5(_arca_::text), 16))::bit(64)::bigint), 0)::text"
                             " FROM {} _arca_").format(_arca_nome(t))).fetchone()
    return [n, s]


def _arca_retrato(c, gravar, carimbo_, anterior, cabe):
    t0 = time.time()
    esqs, tabelas, ext = arca_tabelas(c)
    esquema = hashlib.sha256(json.dumps([esqs, tabelas, ext], sort_keys=True).encode()).hexdigest()
    imp = {f"{t['esquema']}.{t['nome']}": arca_impressao(c, t) for t in tabelas}
    if anterior and anterior.get("esquema") == esquema and anterior.get("impressao") == imp:
        return "igual"
    if not cabe():
        return "verba"
    pref, lidos = f"{ARCA}{carimbo_}/", 0

    def parte(i, partes, buf):
        obj = f"{pref}{i:05d}-{len(partes):05d}.csv.gz"
        dados = buf.getvalue()
        partes.append({"obj": obj, "md5": gravar(obj, dados), "bytes": len(dados)})

    for i, t in enumerate(tabelas):
        h, partes, n = hashlib.sha256(), [], 0
        buf = io.BytesIO()
        z = gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=1, mtime=0)
        with c.cursor().copy(sql.SQL("COPY {} TO STDOUT (FORMAT csv)").format(_arca_nome(t))) as cp:
            for bloco in cp:
                h.update(bloco)
                z.write(bloco)
                n += len(bloco)
                if buf.tell() >= ARCA_PARTE:
                    z.close()
                    parte(i, partes, buf)
                    buf = io.BytesIO()
                    z = gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=1, mtime=0)
                if time.time() - t0 > ARCA_TEMPO:
                    raise TimeoutError(f"a cópia passou de {ARCA_TEMPO} s: o banco é grande demais para uma execução da Arca")
        z.close()
        parte(i, partes, buf)
        for s in t["sequencias"]:  # depois dos dados: o valor guardado é ≥ todo id copiado
            s["valor"] = list(c.execute(sql.SQL("SELECT last_value, is_called FROM {}.{}").format(
                sql.Identifier(s["esquema"]), sql.Identifier(s["nome"]))).fetchone())
        t.update(partes=partes, sha256=h.hexdigest(), bytes=n)
        lidos += n
    man = {"versao": 1, "cliente": CLIENTE, "carimbo": carimbo_, "quando": time.time(), "esquema": esquema,
           "impressao": imp, "esquemas": esqs, "extensoes": ext, "tabelas": tabelas, "bytes": lidos,
           "pg": c.execute("SHOW server_version_num").fetchone()[0]}
    gravar(f"{pref}manifesto.json", json.dumps(man, ensure_ascii=False).encode())  # por último: só agora a cópia existe
    return man


def arca_copiar(c, gravar, carimbo_, anterior=None, cabe=lambda: True):
    """Uma cópia completa num retrato único do banco. `gravar(obj, bytes) -> md5` cria e confere. Devolve o manifesto,
    "igual" (nada mudou desde `anterior`: nada é lido) ou "verba" (mudou, mas não cabe no plano grátis agora)."""
    c.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    try:
        c.execute(_ARCA_SESSAO)
        return _arca_retrato(c, gravar, carimbo_, anterior, cabe)
    finally:
        try:
            c.execute("ROLLBACK")  # só leitura: nada a confirmar
        except Exception:  # noqa: BLE001 — conexão quebrada no meio: o erro que importa é o de dentro
            pass


def _arca_conceder(c, alvo, tipo, acesso):
    for quem, priv, repassa in acesso:
        assert priv.replace(" ", "").isalpha() and priv.isupper(), priv  # vem do catálogo; nunca texto livre
        c.execute(sql.SQL("GRANT {} ON {} {} TO {}{}").format(
            sql.SQL(priv), sql.SQL(tipo), alvo, sql.Identifier(quem) if quem else sql.SQL("PUBLIC"),
            sql.SQL(" WITH GRANT OPTION" if repassa else "")))


def _arca_tabela(x, t, man, ler):
    """Cria uma tabela, enche, confere (sha256 + impressão dentro do banco), sequências, restrições, índices e
    permissões. Na conexão `x`, já com o papel do dono."""
    alvo, chave = _arca_nome(t), f"{t['esquema']}.{t['nome']}"
    for s in t["sequencias"]:
        if not s["identidade"]:
            x.execute(sql.SQL("CREATE SEQUENCE {}.{} AS {} INCREMENT {} MINVALUE {} MAXVALUE {} START {} CACHE {} {}").format(
                sql.Identifier(s["esquema"]), sql.Identifier(s["nome"]), sql.SQL(s["tipo"]), *map(sql.Literal, (
                    s["inc"], s["min"], s["max"], s["inicio"], s["cache"])), sql.SQL("CYCLE" if s["ciclo"] else "NO CYCLE")))
    cols = []
    for col in t["colunas"]:
        p = [sql.Identifier(col["nome"]), sql.SQL(col["tipo"])]
        if col["colacao"]:
            p.append(sql.SQL("COLLATE {}").format(sql.Identifier(col["colacao"])))
        if col["gerada"]:
            p.append(sql.SQL("GENERATED ALWAYS AS ({}) STORED").format(sql.SQL(col["expr"])))
        elif col["identidade"]:
            p.append(sql.SQL("GENERATED ALWAYS AS IDENTITY" if col["identidade"] == "a" else "GENERATED BY DEFAULT AS IDENTITY"))
        elif col["expr"] is not None:
            p.append(sql.SQL("DEFAULT {}").format(sql.SQL(col["expr"])))
        if col["notnull"]:
            p.append(sql.SQL("NOT NULL"))
        cols.append(sql.SQL(" ").join(p))
    x.execute(sql.SQL("CREATE TABLE {} ({})").format(alvo, sql.SQL(", ").join(cols)))
    h = hashlib.sha256()
    with x.cursor().copy(sql.SQL("COPY {} FROM STDIN (FORMAT csv)").format(alvo)) as cp:
        for p in t["partes"]:
            dados = ler(p["obj"])
            if dados is None or base64.b64encode(hashlib.md5(dados).digest()).decode() != p["md5"]:
                raise ValueError(f"{p['obj']}: parte sumida, adulterada ou corrompida")
            z = zlib.decompressobj(31)
            for k in range(0, len(dados), 1 << 20):
                bruto = z.decompress(dados[k:k + (1 << 20)])
                h.update(bruto)
                cp.write(bruto)
            bruto = z.flush()
            h.update(bruto)
            cp.write(bruto)
            if not z.eof:
                raise ValueError(f"{p['obj']}: parte cortada")
    if h.hexdigest() != t["sha256"]:
        raise ValueError(f"{chave}: os dados não são os da cópia")
    if arca_impressao(x, t) != man["impressao"][chave]:
        raise ValueError(f"{chave}: o que entrou no banco não é o que saiu")
    for s in t["sequencias"]:
        if s["identidade"]:
            seq = x.execute("SELECT pg_get_serial_sequence(format('%%I.%%I', %s::text, %s::text), %s)",
                            (t["esquema"], t["nome"], s["coluna"])).fetchone()[0]
        else:
            x.execute(sql.SQL("ALTER SEQUENCE {}.{} OWNED BY {}.{}").format(
                sql.Identifier(s["esquema"]), sql.Identifier(s["nome"]), alvo, sql.Identifier(s["coluna"])))
            seq = x.execute("SELECT format('%%I.%%I', %s::text, %s::text)", (s["esquema"], s["nome"])).fetchone()[0]
        x.execute("SELECT setval(%s::regclass, %s, %s)", (seq, *s["valor"]))
        _arca_conceder(x, sql.SQL(seq), "SEQUENCE", s["acesso"])
    for nome, defi, tipo, _ in t["restricoes"]:
        if tipo != "f":
            x.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(alvo, sql.Identifier(nome), sql.SQL(defi)))
    for ix in t["indices"]:
        x.execute(ix)
    _arca_conceder(x, alvo, "TABLE", t["acesso"])
    return man["impressao"][chave][0]


def _arca_desfazer(x, comando="ROLLBACK"):
    try:
        x.execute(comando)
    except Exception:  # noqa: BLE001 — conexão quebrada: o erro que importa é o original
        pass


def arca_voltar(c, man, ler, outros=None):
    """Põe a cópia num banco VAZIO (desastre: banco novo). Depois, rodar o preparo da casa (é idempotente).
    `c` = conexão do dono do banco; `outros` = {papel: conexão} para as tabelas de um dono que ele não pode assumir —
    no Neon o dono do banco NÃO vira o papel do app (medido 03/12) e 17 de 20 tabelas da 'ensaio' são do app.
    Cada dono cria as suas na própria conexão; todas as transações ficam abertas até TUDO conferir (md5 de cada parte,
    sha256 e impressão de cada tabela) e só então confirmam. Falha antes: nada entra. Falha numa confirmação depois de
    outra já confirmada (rede caindo no segundo exato): apaga o que entrou — o banco volta a ficar sem tabelas.
    `ler(obj) -> bytes | None`. Devolve {tabela: linhas}."""
    if man.get("versao") != 1:
        raise ValueError("manifesto de versão desconhecida")
    eu = c.execute("SELECT current_user").fetchone()[0]
    quem = {}
    for d in sorted({t["dono"] for t in man["tabelas"]}):
        if d == eu or c.execute("SELECT pg_has_role(current_user, %s, 'SET')", (d,)).fetchone()[0]:
            quem[d] = c
        elif d in (outros or {}):
            quem[d] = outros[d]
        else:
            raise ValueError(f"as tabelas de {d} só voltam com uma conexão desse papel (o dono do banco não vira {d})")
    dono_de = {f"{t['esquema']}.{t['nome']}": t["dono"] for t in man["tabelas"]}
    for t in man["tabelas"]:
        for nome, _, tipo, ref in t["restricoes"]:
            if tipo == "f" and quem[dono_de.get(ref, t["dono"])] is not quem[t["dono"]]:
                raise ValueError(f"{nome}: chave estrangeira entre tabelas que voltam por conexões diferentes")
    conexoes = list({id(x): x for x in quem.values()}.values())
    c.execute("BEGIN")  # 1) esquemas e permissões (o dono do banco): o app precisa poder criar as tabelas dele
    try:
        c.execute(_ARCA_SESSAO)
        if c.execute(f"SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {_ARCA_ESQ} "
                     "AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')").fetchone()[0]:
            raise ValueError("o banco de destino não está vazio: a Arca nunca volta por cima de nada")
        for e in man["extensoes"]:
            c.execute(sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(e)))
        for e in man["esquemas"]:
            nome = sql.Identifier(e["nome"])
            c.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(nome))
            c.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(nome))
            _arca_conceder(c, nome, "SCHEMA", e["acesso"])
    except BaseException:
        _arca_desfazer(c)
        raise
    c.execute("COMMIT")

    def papel(x, d):
        x.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(d)) if x is c and d != eu else sql.SQL("RESET ROLE"))

    for x in conexoes:  # 2) as tabelas, cada dono na sua conexão
        x.execute("BEGIN")
        x.execute(_ARCA_SESSAO)
    try:
        linhas = {}
        for t in man["tabelas"]:
            papel(quem[t["dono"]], t["dono"])
            linhas[f"{t['esquema']}.{t['nome']}"] = _arca_tabela(quem[t["dono"]], t, man, ler)
        for t in man["tabelas"]:  # chaves estrangeiras por último: todas as tabelas já estão cheias
            for nome, defi, tipo, _ in t["restricoes"]:
                if tipo == "f":
                    papel(quem[t["dono"]], t["dono"])
                    quem[t["dono"]].execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                        _arca_nome(t), sql.Identifier(nome), sql.SQL(defi)))
        for x in conexoes:
            x.execute("RESET ROLE")
    except BaseException:
        for x in conexoes:
            _arca_desfazer(x)
        raise
    feitas = []
    try:
        for x in conexoes:  # 3) tudo conferido: confirma
            x.execute("COMMIT")
            feitas.append(x)
    except BaseException:
        for x in conexoes:
            if x not in feitas:
                _arca_desfazer(x)
        for t in man["tabelas"]:
            x = quem[t["dono"]]
            if x in feitas:
                cmd = [sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(_arca_nome(t))]
                if x is c and t["dono"] != eu:
                    cmd = [sql.SQL("BEGIN"), sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(t["dono"])), *cmd, sql.SQL("COMMIT")]
                _arca_desfazer(x, sql.SQL("; ").join(cmd))
        raise
    return linhas


def arca_gravar(obj, dados):
    """Cria (nunca sobrescreve) e confere o md5 que o GOOGLE calculou do que chegou lá."""
    md5 = base64.b64encode(hashlib.md5(dados).digest()).decode()
    q = urllib.parse.urlencode({"uploadType": "media", "name": obj, "ifGenerationMatch": "0"})
    try:
        meta = G.req("POST", f"{G.GCS}/upload/storage/v1/b/{BUCKET}/o?{q}", bruto=dados,
                     cab={"Content-Type": "application/octet-stream"})
    except G.ErroGcp as e:
        if e.status != 412:  # 412 = já existe (repetição depois de falha de rede): confere o que está lá
            raise
        meta = G.req("GET", f"{G.GCS}/storage/v1/b/{BUCKET}/o/{urllib.parse.quote(obj, safe='')}")
    if meta.get("md5Hash") != md5 or int(meta.get("size", -1)) != len(dados):
        raise IOError(f"{obj}: o armazenamento guardou diferente do que saiu do banco")
    return md5


def _arca_s(carimbo_):
    return dt.datetime.strptime(carimbo_[:14], "%Y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc).timestamp()


def arca_manter(carimbos, agora, dias=ARCA_DIAS, meses=ARCA_MESES):
    """Pura. Quais cópias ficam: todas dos últimos `dias` dias, a última de cada um dos últimos `meses` meses (de São
    Paulo) e sempre a mais nova de todas (velha é melhor que nenhuma)."""
    def mes(t):
        d = dt.datetime.fromtimestamp(t, FUSO_SP)
        return d.year * 12 + d.month - 1
    fica = {c for c in carimbos if agora - _arca_s(c) <= dias * 86400}
    ultima = {}
    for c in sorted(carimbos):
        ultima[mes(_arca_s(c))] = c
    fica |= {c for m, c in ultima.items() if mes(agora) - m < meses}
    return fica | ({max(carimbos)} if carimbos else set())


def arca_limpar(agora):
    """Apaga o que a retenção não guarda. Manifesto primeiro: cópia meio apagada nunca parece inteira. Cópia sem
    manifesto só sai com mais de 1 dia (pode ser a de outra ronda, ainda gravando). Nome estranho: não toca."""
    por = {}
    for nome, _ in G.listar_tudo(BUCKET, ARCA, teto=200000):
        c = nome[len(ARCA):].split("/", 1)[0]
        if len(c) == 17 and c.isdigit():
            por.setdefault(c, []).append(nome)
    inteiras = [c for c, ns in por.items() if f"{ARCA}{c}/manifesto.json" in ns]
    fica, apagadas = arca_manter(inteiras, agora), 0
    for c, ns in sorted(por.items()):
        if c in fica or (c not in inteiras and agora - _arca_s(c) < 86400):
            continue
        for n in sorted(ns, key=lambda n: not n.endswith("/manifesto.json")):
            G.apagar(BUCKET, n)
        apagadas += 1
    return apagadas


def arca_hora(est, agora):
    """Pura. Hora de tentar? A primeira: já. Depois: de madrugada em SP (0h–6h) com ≥ 20 h da última boa, ou a
    qualquer hora com ≥ 30 h. Nunca mais de uma tentativa por hora."""
    if agora - est.get("tentou", -1e18) < ARCA_TENTA_A_CADA:
        return False
    ok = est.get("ultima_ok")
    if ok is None:
        return True
    idade = agora - ok
    return idade >= ARCA_A_CADA * 1.25 or (idade >= ARCA_A_CADA * 5 / 6 and dt.datetime.fromtimestamp(agora, FUSO_SP).hour < 6)


def arca_cabe(est, agora, periodo):
    """Pura. Plano grátis: o tráfego da cópia é dosado ao longo do ciclo do Neon, até 1/5 do grátis no ciclo."""
    ini, fim = periodo
    gasto = est.get("lidos_periodo", 0) if est.get("periodo") == ini else 0
    return gasto + est.get("bytes", 0) <= ARCA_VERBA_GRATIS * min(1.0, (agora - ini + ARCA_A_CADA) / max(fim - ini, 1))


def arca_exame(est, agora):
    """Pura. 'copia' (a equipe resolve) quando o último ENSAIO DE RESTAURAÇÃO falhou — cópia que não volta não é
    cópia — ou quando não há cópia boa há mais de ARCA_ATRASO; 'capacidade' (o cliente sobe o plano) quando o que
    impede a cópia é o tráfego do plano grátis."""
    if (est.get("ensaio") or {}).get("ok") is False:
        return {"copia"}
    base = est.get("ultima_ok") or est.get("desde")
    if base is None or agora - base <= ARCA_ATRASO:
        return set()
    return {"capacidade"} if est.get("motivo") == "verba" else {"copia"}


def exame_copia():
    est, _ = mem_ler(ARCA_ESTADO)
    meu, _ = mem_ler(ARCA_RONDA)  # disparo que nunca vira execução (imagem quebrada, permissão) também acende, pelo 'desde'
    return arca_exame({**(meu or {}), **(est or {})}, time.time())


def _iso_s(x):
    return dt.datetime.fromisoformat(str(x).replace("Z", "+00:00")).timestamp()


def arca_disparar():
    """A execução própria da Arca, NESTE mesmo job, com prazo de horas. Argumento só o dono e este médico passam."""
    url = f"{G.RUN}/projects/{G.PROJETO}/locations/{G.REGIAO}/jobs/{os.environ['CLOUD_RUN_JOB']}"
    G.req("POST", f"{url}:run", {"overrides": {"containerOverrides": [{"args": ["arca"]}], "timeout": f"{ARCA_PRAZO}s"}})


def arca_ronda(agora=None):
    """Na ronda COMPLETA (banco já acordado): conta o que a Arca fez desde a última ronda — o veredito assinado continua
    com um escritor só — e, se é hora, DISPARA a execução própria da Arca, sem esperar por ela. Nunca derruba a ronda."""
    agora = agora or time.time()
    try:
        est = mem_ler(ARCA_ESTADO)[0] or {}
        meu = mem_ler(ARCA_RONDA)[0] or {"desde": agora}
        antes = dict(meu)
        novas = [a for a in est.get("avisos", []) if a["t"] > meu.get("relatou", 0)]
        if novas:
            meu["relatou"] = max(a["t"] for a in novas)
        if arca_hora({**est, "tentou": max(est.get("tentou", -1e18), meu.get("disparou", -1e18))}, agora):
            arca_disparar()
            meu["disparou"] = agora
            diario("ARCA_DISPAROU")
        if meu != antes:
            mem_gravar(ARCA_RONDA, meu)
        return [a["texto"] for a in novas]
    except Exception as e:  # noqa: BLE001
        diario("ARCA_DISPARO_FALHOU", erro=f"{type(e).__name__}: {str(e)[:300]}")
        return []


def arca_ensaio_cabe(limite, usado, bytes_):
    """Pura. O banco descartável do ensaio cabe no plano sem levar a casa ao aviso de capacidade? Plano sem teto: cabe."""
    if not isinstance(limite, int) or limite <= 0:
        return True
    return isinstance(usado, int) and usado + ARCA_ENSAIO_FATOR * bytes_ <= LIMITE_CAPACIDADE * limite


def _arca_apagar_banco(c, nome):
    """Conexão fechada sai do servidor em milissegundos, não na hora; e o dono do banco não pode derrubar processo do app
    (medido 04/12: 'permission denied to terminate process'). Espera elas saírem, depois apaga."""
    for _ in range(60):
        if not c.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = %s", (nome,)).fetchone()[0]:
            break
        time.sleep(0.5)
    c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(nome)))


def arca_ensaio(c, man, ler, abrir):
    """ENSAIO DE RESTAURAÇÃO (04/12). A cópia volta inteira num banco DESCARTÁVEL ao lado do da casa, pelo MESMO
    arca_voltar do desastre (confere md5 de cada parte, sha256 e impressão de cada tabela), e o banco é APAGADO —
    sempre, até na falha; sobra de ensaio morto no meio sai antes. O tempo medido é o tempo real de voltar (RTO).
    `c` = dono, no banco da casa; `abrir(banco) -> (dono, {papel: conexão})`. Devolve o resultado (ok True/False)."""
    for (sobra,) in c.execute("SELECT datname FROM pg_database WHERE datname LIKE %s",
                              (ARCA_ENSAIO.replace("_", "\\_") + "%",)).fetchall():
        _arca_apagar_banco(c, sobra)
    nome, t0, abertas = ARCA_ENSAIO + man["carimbo"], time.time(), []
    c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(nome)))
    try:
        dono, outros = abrir(nome)
        abertas = [dono, *outros.values()]
        linhas = arca_voltar(dono, man, ler, outros)
        return {"ok": True, "carimbo": man["carimbo"], "segundos": round(time.time() - t0, 1), "tabelas": len(linhas),
                "linhas": sum(linhas.values())}
    except Exception as e:  # noqa: BLE001 — não voltou: é o achado do ensaio, não um erro do ensaio
        return {"ok": False, "carimbo": man["carimbo"], "segundos": round(time.time() - t0, 1),
                "erro": f"{type(e).__name__}: {str(e)[:200]}"}
    finally:
        for x in abertas:
            x.close()
        _arca_apagar_banco(c, nome)


def arca_abrir(banco):
    """Conexões no banco descartável: o dono (neon-admin) e o app — no Neon o dono não vira o app (medido 03/12)."""
    def con(segredo):
        return psycopg.connect(**(psycopg.conninfo.conninfo_to_dict(G.segredo(segredo)) | {"dbname": banco}),
                               autocommit=True, connect_timeout=10)
    dono = con("neon-admin")
    try:
        app = con(f"{CLIENTE}-db")
    except BaseException:
        dono.close()
        raise
    return dono, {app.info.user: app}


def arca_ensaio_hora(est, agora):
    """Pura. Ensaio de novo? Último ok: depois de ARCA_ENSAIO_A_CADA. Nunca houve, falhou ou não coube: na próxima."""
    e = est.get("ensaio") or {}
    return e.get("ok") is not True or agora - e.get("inicio", -1e18) >= ARCA_ENSAIO_A_CADA


def _arca_aviso(est, agora, texto):
    est["avisos"] = (est.get("avisos", []) + [{"t": agora, "texto": texto}])[-20:]


def arca_ensaiar(est, proj, t0):
    man = json.loads(G.ler(BUCKET, f"{ARCA}{est['ultima']}/manifesto.json")[0])
    if not arca_ensaio_cabe(proj.get("branch_logical_size_limit_bytes"), branch_padrao().get("logical_size"), man["bytes"]):
        diario("ARCA_ENSAIO_ADIADO", motivo="o banco descartável não cabe no plano")
        return
    if ARCA_PRAZO - (time.time() - t0) < max(1800, 2 * est.get("segundos", 0)):
        diario("ARCA_ENSAIO_ADIADO", motivo="não cabe no prazo desta execução")
        return
    est["ensaio"] = {"inicio": time.time(), "carimbo": man["carimbo"]}
    mem_gravar(ARCA_ESTADO, est)  # a execução morreu no meio? a próxima vê o ensaio sem fim e acusa
    try:
        with adm() as c:
            r = arca_ensaio(c, man, lambda o: G.ler(BUCKET, o)[0], arca_abrir)
    except Exception as e:  # noqa: BLE001
        r = {"ok": False, "carimbo": man["carimbo"], "erro": f"{type(e).__name__}: {str(e)[:200]}"}
    est["ensaio"] = {"inicio": est["ensaio"]["inicio"], "fim": time.time(), **r}
    diario("ARCA_ENSAIO", **r)
    if r["ok"]:
        _arca_aviso(est, time.time(), f"ensaio de restauração: a cópia de {man['carimbo'][6:8]}/{man['carimbo'][4:6]} voltou "
                    f"inteira e conferida num banco à parte ({r['tabelas']} tabelas, {r['linhas']} linhas, {r['segundos']:.0f} s)")


def arca_executar(agora=None):
    """A EXECUÇÃO PRÓPRIA da Arca (disparada pela ronda, ou pelo dono à mão), sob a trava da Arca: copia se mudou e,
    uma vez por mês, ENSAIA a restauração. Só ela escreve estado/arca.json. Nunca levanta: falha vira registro e, passado
    ARCA_ATRASO sem cópia boa (ou com o ensaio vermelho), o exame 'copia' chama a equipe."""
    agora = agora or time.time()
    est = mem_ler(ARCA_ESTADO)[0] or {"desde": agora}
    e = est.get("ensaio") or {}
    if e.get("inicio") and "ok" not in e:  # começou e não terminou: a execução morreu no meio do ensaio
        est["ensaio"] = {**e, "ok": False, "erro": "o ensaio anterior não terminou (a execução morreu no meio)"}
        diario("ARCA_ENSAIO_MORREU", carimbo=e.get("carimbo"))
    est["tentou"] = agora
    r, p = None, {}
    try:
        p = np()["project"]
        gratis = str((p.get("owner") or {}).get("subscription_type", "")).startswith("free")
        periodo = (_iso_s(p["consumption_period_start"]), _iso_s(p["consumption_period_end"])) if gratis else (None, None)
        ultima = est.get("ultima")
        anterior = est if ultima and G.ler(BUCKET, f"{ARCA}{ultima}/manifesto.json")[0] else None  # a última existe?
        with adm() as c:
            r = arca_copiar(c, arca_gravar, carimbo(), anterior, lambda: not gratis or arca_cabe(est, agora, periodo))
    except Exception as e:  # noqa: BLE001
        diario("ARCA_FALHOU", erro=f"{type(e).__name__}: {str(e)[:300]}")
        est.update(falha=f"{type(e).__name__}: {str(e)[:200]}", motivo=None)
    if r == "igual":
        est.update(ultima_ok=agora, motivo=None, falha=None)
        diario("ARCA_IGUAL", ultima=est.get("ultima"))
    elif r == "verba":
        est.update(motivo="verba", falha=None)
        diario("ARCA_ADIADA", motivo="tráfego do plano grátis")
    elif r is not None:
        lidos = (est.get("lidos_periodo", 0) if est.get("periodo") == periodo[0] else 0) + r["bytes"]
        est.update(ultima_ok=agora, ultima=r["carimbo"], bytes=r["bytes"], esquema=r["esquema"], impressao=r["impressao"],
                   periodo=periodo[0], lidos_periodo=lidos, motivo=None, falha=None, segundos=round(time.time() - agora))
        mb = sum(p_["bytes"] for t in r["tabelas"] for p_ in t["partes"]) / 1e6
        _arca_aviso(est, time.time(), f"cópia dos dados guardada fora do Neon ({len(r['tabelas'])} tabelas, {mb:.1f} MB)")
        diario("ARCA_COPIA", carimbo=r["carimbo"], tabelas=len(r["tabelas"]), bytes=r["bytes"])
    try:
        if r in ("igual",) or isinstance(r, dict):
            if est.get("ultima") and arca_ensaio_hora(est, time.time()):
                arca_ensaiar(est, p, agora)
    except Exception as e:  # noqa: BLE001
        diario("ARCA_ENSAIO_FALHOU", erro=f"{type(e).__name__}: {str(e)[:200]}")
    try:
        mem_gravar(ARCA_ESTADO, est)
        if n := arca_limpar(agora):
            diario("ARCA_LIMPOU", copias=n)
    except Exception as e:  # noqa: BLE001
        diario("ARCA_ESTADO_FALHOU", erro=f"{type(e).__name__}: {str(e)[:200]}")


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


def completo_agora():
    """Exame completo agora? (a regra é a função pura `deve_examinar_completo`). Ronda leve (01/12): /saude/pronto faz
    SELECT 1 e /saude/integracoes chama o Omie/Monday — feitos a cada ronda, o banco do cliente nunca dormia.
    ERRO REAL (03/12): a hora do último completo só era gravada depois de um completo VERDE. Casa esperando alguém
    (chave do Omie vencida, banco perto do limite) fazia o completo a cada 5 min ATÉ alguém resolver: banco acordado
    24 h/dia e, no plano grátis, o próprio aviso de "plano acabando" acabava com o plano em ~3 dias. Agora o completo
    que termina esperando alguém também grava a hora e o que viu: a ronda leve repete o mesmo aviso sem tocar o banco
    (nunca um verde falso); completo de novo de hora em hora, de carona quando alguém usa o sistema (quem conserta a
    chave usa o sistema) ou já, quando a cabine pede "Verificar agora" ou chega comando manual. Provado no mês
    simulado com estas mesmas funções (prova_pendente.py)."""
    marca, _ = mem_ler(f"estado/{CLIENTE}.json")
    pend, _ = mem_ler(PENDENTE_OBJ)
    verde, quando = (marca or {}).get("ultimo_completo"), (pend or {}).get("quando")
    vale = quando is not None and (verde is None or quando > verde)
    PENDENTE.update(pend["pendente"] if vale else {"vermelhos": [], "avisos": []})
    if FORCAR["completo"]:
        return True
    try:
        eps = np("/endpoints").get("endpoints", [])
    except Exception:  # noqa: BLE001 — sem saber se dorme: completo (falha fechada)
        eps = []
    ultimo = quando if vale else verde
    if vale:
        return deve_examinar_completo(eps, ultimo, time.time(), PENDENTE_A_CADA, ACORDADO_PENDENTE)
    return deve_examinar_completo(eps, ultimo, time.time())


def pedido_de_completo():
    """A cabine pediu "Verificar agora" (deixa `pedido/…` na caixa antes de disparar a ronda): consome e diz sim."""
    nomes = [n for n, _ in G.listar(CAIXA, "pedido/", 50)] if CAIXA else []
    for n in nomes:
        G.apagar(CAIXA, n)
    return bool(nomes)


def examinar_forma():
    if G.servico(SERVICO) is None:
        return {"servico", "container", "versao", "vigia"}
    if not any(tentar(lambda: http_forma("/saude/vivo")[0] == 200, 1) for _ in range(2)):
        return {"container", "versao", "vigia"}
    if not completo_agora():  # banco dormindo + último completo recente: não acorda o banco nem o Omie
        LEVE["modo"] = "leve"
        return set(PENDENTE["vermelhos"])  # esperando alguém: repete o que o último completo viu (nunca verde falso)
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
    return INT.exames(lista) | exame_ostium() | exame_capacidade() | exame_gasto() | exame_copia()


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
ACORDADO_FRESCO = 60  # s: alguém (não o Medicus) usou o banco agora há pouco → o exame vai de carona
ACORDADO_A_CADA = 900  # s: com o banco em uso, exame completo no máximo a cada 15 min
ACORDADO_PENDENTE = 300  # s: idem, com aviso pendente — quem conserta usando o sistema vê o verde em minutos
COMPLETO_A_CADA = int(os.environ.get("COMPLETO_A_CADA_S", "10800"))  # rede de segurança: completo a cada 3 h
# ERRO REAL (03/12, Neon da casa 'ensaio'): a regra antiga era "acordado → completo (acordado já custa)". Mas cada
# consulta reinicia o relógio de 5 min do Neon: o exame mantinha o banco acordado para a ronda seguinte, que via
# "acordado" e examinava de novo — 55 h seguidas acordado, ~176 CU-h/mês (o plano grátis tem 100: banco suspenso no
# dia ~17). Agora o Medicus NUNCA é a razão de o banco ficar acordado: só vai de carona em uso de OUTRO (pessoa ou
# pulso, há ≤ 60 s) e no máximo a cada 15 min. Provado no mês simulado (simular_banco.py) com esta mesma função.
LEVE = {"modo": "completo"}
PENDENTE_A_CADA = 3600  # s: casa esperando alguém (cliente, provedor, equipe): completo no máximo de hora em hora
PENDENTE_OBJ = f"estado/{CLIENTE}-pendente.json"  # o último completo que terminou esperando alguém: hora + o que viu
PENDENTE = {"vermelhos": [], "avisos": []}
FORCAR = {"completo": False}  # "Verificar agora" da cabine ou comando manual nesta ronda


def _idade_s(quando, agora):
    """Segundos desde `last_active` do Neon (ISO 8601). Ilegível = 0 (trata como uso agora: falha fechada)."""
    try:
        return agora - dt.datetime.fromisoformat(str(quando).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def deve_examinar_completo(endpoints, ultimo_completo, agora, intervalo=COMPLETO_A_CADA, em_uso=ACORDADO_A_CADA):
    """Função pura (prova_ronda_leve.py + simular_banco.py). endpoints = computadores do banco, como o Neon devolve.
    Completo quando: não sei o estado (falha fechada) · nunca examinou / passou da rede de 3 h · o banco está em uso
    por OUTRO agora (last_active ≤ 60 s) e o último completo tem ≥ `em_uso` (15 min; 5 com aviso pendente). Fora disso, só a Central (não toca o banco):
    o próprio exame, 5 min depois, nunca parece "uso fresco" — o laço que mantinha o banco acordado não fecha mais."""
    if not endpoints or not all(isinstance(e, dict) for e in endpoints):
        return True
    if ultimo_completo is None or agora - ultimo_completo >= intervalo:
        return True
    acordados = [e for e in endpoints if e.get("current_state") != "idle"]
    if not acordados or agora - ultimo_completo < em_uso:
        return False
    return any(_idade_s(e.get("last_active"), agora) <= ACORDADO_FRESCO for e in acordados)


def examinar_sql():
    if not completo_agora():
        LEVE["modo"] = "leve"
        if G.servico(SERVICO) is None:
            return {"servico", "container", "versao", "vigia"}
        vivo = any(tentar(lambda: http("/saude/vivo")[0] == 200, 1) for _ in range(2))
        return set(PENDENTE["vermelhos"]) if vivo else {"container", "versao", "vigia"}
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
    return v | exame_capacidade() | exame_gasto() | exame_copia()


# ───────── papel do app: só o que a casa concedeu (03/12) ─────────
# Papel criado pela API do Neon nasce em neon_superuser: lê e escreve tudo (até o acta só-acrescenta), passa por cima de
# RLS, cria papéis, replica o banco — e o dono do banco nem consegue trocar a senha dele (o TROCAR_SENHA falhava).
# Papel criado por SQL pelo dono nasce sem nada e recebe só os GRANTs da casa (medido na 'ensaio' em 03/12).
_PODER = ("SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication OR EXISTS "
          "(SELECT 1 FROM pg_auth_members m WHERE m.member = r.oid) FROM pg_roles r WHERE rolname = %s")
_ACESSOS = """
SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, c.oid::regclass::text, a.privilege_type
  FROM pg_class c, aclexplode(c.relacl) a WHERE a.grantee = %(u)s::regrole AND c.relowner <> %(u)s::regrole
UNION ALL SELECT 'SCHEMA', quote_ident(n.nspname), a.privilege_type FROM pg_namespace n, aclexplode(n.nspacl) a
  WHERE a.grantee = %(u)s::regrole AND n.nspowner <> %(u)s::regrole
UNION ALL SELECT 'DATABASE', quote_ident(d.datname), a.privilege_type FROM pg_database d, aclexplode(d.datacl) a
  WHERE a.grantee = %(u)s::regrole AND d.datname = current_database()"""
# o que prende o papel velho, fora os GRANTs que _ACESSOS copia. Antes da troca só pode haver posse neste banco (o
# REASSIGN leva); depois do REASSIGN, nada — senão a API do Neon apagaria junto
_RESTOS = """
SELECT d.classid::regclass::text, d.objsubid, d.deptype,
       d.dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) FROM pg_shdepend d
 WHERE d.refclassid = 'pg_authid'::regclass AND d.refobjid = %(u)s::regrole AND NOT (d.deptype = 'a' AND d.objsubid = 0 AND (
       (d.classid IN ('pg_class'::regclass, 'pg_namespace'::regclass)
        AND d.dbid = (SELECT oid FROM pg_database WHERE datname = current_database()))
    OR (d.classid = 'pg_database'::regclass AND d.objid = (SELECT oid FROM pg_database WHERE datname = current_database()))))"""

PAPEL_TRAVA_MS = 5000  # espera máxima por trava no REASSIGN (a Central não fica atrás dele mais que isso)


def papel_poderoso(c, nome):
    """None = não existe; True = pode mais que os GRANTs (superusuário, cria papel/banco, passa RLS, replica, ou é
    membro de outro papel); False = papel mínimo."""
    r = c.execute(_PODER, (nome,)).fetchone()
    return None if r is None else r[0]


def papel_minimo(c, app, conectar, apagar_papel):
    """Deixa o papel do app (usuário e senha do cofre, em `app`) só com o que a casa concedeu. c = dono do banco.
    Casa nova: cria. Papel da API: papel novo por SQL → mesmos GRANTs → o app passa a ele tudo o que é seu → confere que
    não sobrou nada → a API apaga o velho → o novo ganha o nome e a senha do velho (a Central entra com o mesmo cofre).
    Parou no meio: a próxima chamada termina. None = já estava mínimo."""
    u, s, ident = app["user"], app["password"], sql.Identifier
    t = u + "_novo"
    p = papel_poderoso(c, u)
    if p is False:
        assert papel_poderoso(c, t) is None, f"sobrou o papel {t}"
        return None
    if p is None and papel_poderoso(c, t) is None:  # casa nova
        c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(ident(u), sql.Literal(s)))
        assert papel_poderoso(c, u) is False, f"{u} nasceu com poder"
        return "criado"
    if p:
        trava = [r for r in c.execute(_RESTOS, {"u": u}) if not (r[2] == "o" and r[3] and r[0] != "pg_default_acl")]
        assert not trava, f"{u} tem o que a troca não sabe levar: {sorted(set(trava))}"  # antes de mexer em nada
        if papel_poderoso(c, t) is None:
            c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(ident(t), sql.Literal(s)))
        for tipo, obj, priv in c.execute(_ACESSOS, {"u": u}).fetchall():
            c.execute(sql.SQL("GRANT {} ON {} {} TO {}").format(sql.SQL(priv), sql.SQL(tipo), sql.SQL(obj), ident(t)))
        c.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(ident(t), ident(u)))  # só p/ o REASSIGN
        with conectar(app) as a:  # a Central com transação aberta: desiste (tenta na outra noite) em vez de fazer fila
            a.execute(f"SET lock_timeout = {PAPEL_TRAVA_MS}")
            a.execute(sql.SQL("REASSIGN OWNED BY {} TO {}").format(ident(u), ident(t)))
        c.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(ident(u)))  # nada nasce do velho até a API apagar
        resto = c.execute(_RESTOS, {"u": u}).fetchall()
        assert not resto, f"{u} ainda é dono de algo depois do REASSIGN: {sorted(set(resto))}"
        apagar_papel(u)
    c.execute(sql.SQL("ALTER ROLE {} RENAME TO {}").format(ident(t), ident(u)))
    c.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(ident(u), sql.Literal(s)))  # senha md5 some no RENAME
    assert papel_poderoso(c, u) is False, f"{u} ficou com poder"
    return "reduzido"


def conectar_app(info):
    return psycopg.connect(**info, autocommit=True, connect_timeout=10)


def apagar_papel_api(nome):
    esperar_ops(np(f"/branches/{branch_padrao()['id']}/roles/{nome}", "DELETE").get("operations", []))


def papel_ronda(desfecho, agora=None):
    """Casa de antes de 03/12 (papel da API): troca sozinha, de madrugada e com a casa verde. Troca parada no meio (velho
    apagado, novo sem o nome: a Central não entra, a casa nunca fica verde) termina na ronda seguinte, a qualquer hora.
    Nunca derruba a ronda."""
    noite = dt.datetime.fromtimestamp(agora or time.time(), FUSO_SP).hour < 6
    if desfecho == "RESOLVIDO" and not noite:  # de dia, casa verde: nem consulta
        return []
    try:
        app = psycopg.conninfo.conninfo_to_dict(G.segredo(f"{CLIENTE}-db"))
        with adm() as c:
            meio = papel_poderoso(c, app["user"]) is None and papel_poderoso(c, app["user"] + "_novo") is not None
            if not (meio or desfecho == "RESOLVIDO"):
                return []
            r = papel_minimo(c, app, conectar_app, apagar_papel_api)
    except Exception as e:  # noqa: BLE001 — a ronda segue; antes ficava SÓ no diário (ninguém via): agora vai à cabine
        diario("PAPEL_FALHOU", erro=f"{type(e).__name__}: {str(e)[:300]}")
        return [f"papel do app NÃO reduzido ({type(e).__name__}): a casa segue como estava e tenta de novo; se repetir, "
                "chame o especialista"]
    if not r:
        return []
    diario("PAPEL_MINIMO", como=r)
    return ["papel do app reduzido ao mínimo: só os acessos da casa (antes podia tudo no banco)"]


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
    velha = G.segredo(f"{CLIENTE}-db")
    G.segredo_novo(f"{CLIENTE}-db", psycopg.conninfo.make_conninfo(**info))  # cofre primeiro
    try:
        with adm() as c:
            c.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(PAPEL), sql.Literal(nova)))
    except Exception:
        if not tentar(lambda: conectar_app(info).close() or True, 2):  # o banco não trocou: o cofre volta a dizer a verdade
            G.segredo_novo(f"{CLIENTE}-db", velha)
        raise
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


def esperar_especialista(d, v, acoes):
    """ERRO REAL achado na revisão (03/12): chamar o especialista não deixava nada gravado. A ronda leve seguinte (banco
    parado) não via o vermelho e dizia RESOLVIDO — verde falso — e, passadas 3 h do último verde, todo exame era completo
    e repetia o remédio a cada 5 min (TROCAR_SENHA: senha nova e foto do banco a cada 5 min; banco acordado 24 h/dia).
    Agora o quadro fica pendente: a ronda leve repete o diagnóstico sem tocar o banco; o mesmo remédio só de novo de hora
    em hora (ou já, com "Verificar agora" / comando manual). Provado no mês simulado (prova_pendente.py)."""
    if LEVE["modo"] == "completo":
        mem_gravar(PENDENTE_OBJ, {"quando": time.time(), "pendente": {"vermelhos": sorted(v), "avisos": [], "especialista": d,
                                                                      "em": time.time()}})
    return "ESPECIALISTA", acoes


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
        if (PENDENTE.get("especialista") and sorted(v) == PENDENTE["vermelhos"] and d not in politica.TERMINAIS
                and not FORCAR["completo"] and time.time() - PENDENTE.get("em", 0) < PENDENTE_A_CADA):
            return "ESPECIALISTA", acoes  # o MESMO quadro que já chamou gente: não repete o remédio (de hora em hora, no máximo)
        # O modelo provado supõe que todo remédio cura algo; na vida real nem sempre (ex.: o porteiro ainda não
        # deixou o Medicus entrar). Mesmo remédio e NADA mudou = não insistir: chama gente com o diagnóstico.
        if d not in politica.TERMINAIS and d != "RESOLVIDO" and anterior == (d, frozenset(v)):
            diario("REMEDIO_SEM_EFEITO", remedio=d, vermelhos=sorted(v))
            return esperar_especialista(d, v, acoes + [f"{d} não mudou nada: especialista chamado com o diagnóstico"])
        anterior = (d, frozenset(v))
        if d == "RESOLVIDO":
            if LEVE["modo"] == "completo":  # na ronda leve não se toca no banco (nem para marcar verde)
                marcar_verde()
            return d, acoes
        if d in politica.TERMINAIS:
            if LEVE["modo"] == "completo":
                if d == "SEGURAR":  # formato novo: pausa SÓ a integração afetada (a fila guarda tudo) e chama gente
                    remedio_api("SEGURAR", acoes)
                avisos = INT.avisos(ULTIMAS_INTEGRACOES) if TIPO == "forma" else []
                mem_gravar(PENDENTE_OBJ, {"quando": time.time(), "pendente": {"vermelhos": sorted(v), "avisos": avisos}})
            else:  # ronda leve: o mesmo aviso do último completo, sem tocar o banco
                avisos = PENDENTE["avisos"]
            return d, acoes + avisos
        try:
            if REMEDIOS[d](acoes) == "ESPECIALISTA":
                return esperar_especialista(d, v, acoes)
        except Exception as e:  # noqa: BLE001 — remédio que falha não pode derrubar o médico: registra e para
            diario("REMEDIO_FALHOU", remedio=d, erro=f"{type(e).__name__}: {str(e)[:300]}")
            return esperar_especialista(d, v, acoes)
    diario("LOOP")
    return esperar_especialista(d, v, acoes)


# ───────── comando manual (passkey) ─────────
ACAO_REMEDIO = {"reconstruir": "RECONSTRUIR", "reiniciar": "REINICIAR", "voltar_versao": "VOLTAR_VERSAO",
                "voltar_foto": "VOLTAR_FOTO", "trocar_senha": "TROCAR_SENHA"}


CAIXA = os.environ.get("CAIXA", "")  # caixa de entrada: o operador só DEPOSITA (não lê, não apaga)


def processar_caixa(limite=5):
    """Comandos depositados pela cabine. Cada um é conferido pelo porteiro e apagado depois, aceito ou não."""
    feitos = []
    pedidos = G.listar(CAIXA, "cmd/", limite) if CAIXA else []
    if pedidos:  # comando manual decide com exame completo, nunca com o aviso que a ronda leve repete
        FORCAR["completo"] = True
    for nome, tamanho in pedidos:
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


def pegar_trava(trava=TRAVA, validade=VALIDADE_TRAVA):
    """Devolve um token se pegou a trava; None se outra ronda viva está trabalhando. Atômico no armazenamento."""
    tok = secrets.token_hex(8)
    corpo = json.dumps({"token": tok, "ate": time.time() + validade}).encode()
    if G.criar_se_novo(BUCKET, trava, corpo):
        return tok
    atual, ger = G.ler(BUCKET, trava)
    if atual is not None and json.loads(atual)["ate"] > time.time():
        return None  # outra ronda está viva
    return tok if G.gravar_se(BUCKET, trava, corpo, ger) else None  # trava vencida: assume (ou perde a corrida)


def soltar_trava(tok, trava=TRAVA):
    atual, _ = G.ler(BUCKET, trava)
    if atual is not None and json.loads(atual)["token"] == tok:
        G.apagar(BUCKET, trava)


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
        papel_minimo(c, psycopg.conninfo.conninfo_to_dict(G.segredo(f"{CLIENTE}-db")), conectar_app, apagar_papel_api)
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
    if sys.argv[1:2] == ["arca-voltar"] and len(sys.argv) == 3:  # desastre: banco NOVO e VAZIO (só o dono passa argumento)
        man = json.loads(G.ler(BUCKET, f"{ARCA}{sys.argv[2]}/manifesto.json")[0])
        with adm() as c, psycopg.connect(G.segredo(f"{CLIENTE}-db"), autocommit=True, connect_timeout=10) as app:
            linhas = arca_voltar(c, man, lambda o: G.ler(BUCKET, o)[0], {PAPEL: app})
        print("ARCA_VOLTOU " + json.dumps({"carimbo": sys.argv[2], "tabelas": len(linhas), "linhas": sum(linhas.values())}), flush=True)
        sys.exit(0)
    if sys.argv[1:] == ["arca"]:  # execução própria da Arca: disparada pela ronda (só o dono e este médico passam argumento)
        if desacoplada():  # a casa saiu da tutela: o médico da IMCORPTEC não faz mais nada aqui
            diario("DESACOPLADA_PARADO")
            sys.exit(0)
        tok = pegar_trava(TRAVA_ARCA, ARCA_PRAZO + 600)
        if tok is None:
            diario("ARCA_PULADA", motivo="outra execução da Arca está trabalhando")
        else:
            try:
                arca_executar()
            finally:
                soltar_trava(tok, TRAVA_ARCA)
        print("RESULTADO " + json.dumps({"desfecho": "ARCA", "s": round(time.time() - t0, 1)}), flush=True)
        sys.exit(0)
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
                FORCAR["completo"] = pedido_de_completo()
                manuais = processar_caixa()
                desfecho, acoes = ("DESACOPLADA", []) if desacoplada() else consertar()  # desacoplou agora: não mexe em mais nada
                if desfecho != "DESACOPLADA" and (c := freio_banco()):  # casa desacoplada é só do cliente: não toca
                    acoes = acoes + [f"freio do banco posto em {len(c)} computador(es) (0,25 a 1 CU)"]
                if desfecho not in ("DESACOPLADA", "SEM_EXAME") and LEVE["modo"] == "completo":  # banco já acordado
                    acoes = acoes + papel_ronda(desfecho) + arca_ronda()  # nenhum dos dois derruba a ronda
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
