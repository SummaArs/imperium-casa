"""EXODUS (03/12/2026) — os dados do cliente saem para QUALQUER Postgres. O IMPERIUM usa Google + Neon por padrão,
mas o cliente nunca fica preso a eles.

A ARCA guarda toda madrugada uma cópia completa no armazenamento DO CLIENTE. Com a pasta de uma cópia (baixada de lá,
ex.: `gcloud storage cp -r gs://BUCKET/copias/CARIMBO .` — ou pelo console, arquivo por arquivo) e um banco VAZIO em
qualquer Postgres (outra nuvem, servidor próprio, o computador do escritório), um comando põe tudo de volta, conferido
pelo MESMO código da Arca (lido do medico.py ao lado): md5 de cada parte, sha256 e impressão de cada tabela, sequências,
índices, restrições e permissões. Ou entra tudo conferido, ou nada entra.

    EXODUS_DESTINO='host=… dbname=… user=…' python3 exodus.py PASTA-DA-COPIA      (sem a variável, pergunta sem mostrar)

O endereço é de um papel que cria papéis (superusuário, ou CREATEROLE como o 'postgres' do RDS/Supabase/Azure), num
banco vazio. Papéis: o do app (app_*) nasce com login e senha NOVA, gravada só em PASTA/conexao_app.txt (só o dono do
arquivo lê) — nunca na tela; o dono do banco de lá vira quem roda a volta (o dono daqui). Provado: prova_exodus.py.
"""
import base64
import copy
import datetime as dt
import getpass
import gzip
import hashlib
import io
import json
import os
import pathlib
import re
import secrets
import sys
import time
import urllib.parse
import zlib

import psycopg
from psycopg import sql

AQUI = pathlib.Path(__file__).resolve().parent
_F = (AQUI / "medico.py").read_text()
ARCA = {"os": os, "dt": dt, "json": json, "hashlib": hashlib, "base64": base64, "gzip": gzip, "io": io, "zlib": zlib,
        "urllib": urllib, "psycopg": psycopg, "sql": sql, "time": time, "BUCKET": "", "CLIENTE": "",
        "NEON_GRATIS_TRAFEGO": 0, "diario": lambda *a, **k: None}
exec(compile(_F[_F.index("# ───────── ARCA"):_F.index("def branch_padrao():")], "arca", "exec"), ARCA)  # noqa: S102
APP = re.compile(r"^app_")


def papeis(man):
    """Todo papel que a cópia cita: donos e quem recebeu acesso (esquema, tabela, sequência). '' = PUBLIC."""
    tem = {t["dono"] for t in man["tabelas"]}
    tem |= {q for t in man["tabelas"] for q, *_ in t["acesso"] + [a for s in t["sequencias"] for a in s["acesso"]]}
    tem |= {q for e in man["esquemas"] for q, *_ in e["acesso"]}
    return sorted(tem - {""})


def trocar(man, mapa):
    """O manifesto com os papéis renomeados (cópia: o original fica como veio)."""
    m = copy.deepcopy(man)
    for t in m["tabelas"]:
        t["dono"] = mapa.get(t["dono"], t["dono"])
        for lista in [t["acesso"]] + [s["acesso"] for s in t["sequencias"]]:
            for a in lista:
                a[0] = mapa.get(a[0], a[0])
    for e in m["esquemas"]:
        for a in e["acesso"]:
            a[0] = mapa.get(a[0], a[0])
    return m


def voltar(pasta, destino, saida=print):
    """Põe a cópia de `pasta` no banco vazio de `destino`. Devolve {tabela: linhas}."""
    pasta = pathlib.Path(pasta).resolve()
    man = json.loads((pasta / "manifesto.json").read_bytes())
    pref = f"copias/{man['carimbo']}/"

    def ler(obj):
        nome = obj[len(pref):]
        if not obj.startswith(pref) or not re.fullmatch(r"[0-9]{5}-[0-9]{5}\.csv\.gz", nome):
            raise ValueError(f"{obj}: parte com nome estranho (a volta nunca lê fora da pasta da cópia)")
        f = pasta / nome
        return f.read_bytes() if f.is_file() else None

    novos = {}
    with psycopg.connect(destino, autocommit=True, connect_timeout=15) as c:
        eu, su = c.execute("SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()
        mapa = {}
        for p in papeis(man):
            if p.startswith("pg_"):  # papel do próprio Postgres: existe em todo lugar
                continue
            if not APP.match(p):
                mapa[p] = eu  # o dono do banco de lá (ex.: neondb_owner) vira o dono daqui
                continue
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (p,)).fetchone():
                novos[p] = secrets.token_urlsafe(32)
                c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(p), sql.Literal(novos[p])))
            if not su:  # quem roda a volta cria as tabelas do app COMO o app (o dono delas continua o mesmo)
                try:
                    c.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(sql.Identifier(p), sql.Identifier(eu)))
                except psycopg.errors.SyntaxError:  # Postgres ≤ 15: ser membro já basta
                    c.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(p), sql.Identifier(eu)))
        linhas = ARCA["arca_voltar"](c, trocar(man, mapa), ler)
    if novos:
        base = {k: v for k, v in psycopg.conninfo.conninfo_to_dict(destino).items() if k not in ("user", "password")}
        f = pasta / "conexao_app.txt"
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as arq:
            for p, s in novos.items():
                arq.write(psycopg.conninfo.make_conninfo(**base, user=p, password=s) + "\n")
        os.chmod(f, 0o600)
    for p, para in sorted(mapa.items()):
        saida(f"   dono '{p}' (de lá) → '{para}' (daqui)")
    for p in sorted(novos):
        saida(f"   papel '{p}' criado com senha nova: está em {pasta / 'conexao_app.txt'} (só você lê)")
    saida(f"✅ {len(linhas)} tabelas, {sum(linhas.values())} linhas — tudo conferido (cópia {man['carimbo']})")
    return linhas


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    alvo = os.environ.get("EXODUS_DESTINO") or getpass.getpass("endereço do Postgres de destino (não aparece na tela): ")
    voltar(sys.argv[1], alvo)
