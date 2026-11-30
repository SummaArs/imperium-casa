"""IMPERIUM — o porteiro do médico (roda DENTRO da conta do cliente).

Regra: o médico só obedece a um comando manual se ele vier assinado por uma passkey (Touch ID /
Face ID) de um dev autorizado. O IMPERIUM só transporta bytes; não tem chave nenhuma.
Verificação no formato WebAuthn (o mesmo do navegador), tudo falha FECHADO.

Comando = JSON canônico: {"acao","cliente","emitido","expira","nonce"}.
Desafio assinado = sha256(comando). A passkey assina authenticatorData || sha256(clientDataJSON).
"""
import base64
import hashlib
import json
import re
import sqlite3
import struct

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

ACOES = {"consertar", "reconstruir", "reiniciar", "voltar_versao", "voltar_foto", "trocar_senha", "atualizar"}
CAMPOS = ("acao", "cliente", "emitido", "expira", "nonce")
# "atualizar" (publicar versão nova) leva EXATAMENTE um campo a mais: a imagem por digest (imutável). A digital
# assina o digest: ninguém troca a imagem depois. O Medicus ainda confere que é do repositório do PRÓPRIO cliente.
CAMPOS_ATUALIZAR = tuple(sorted(CAMPOS + ("imagem",)))
IMAGEM = re.compile(r"^[a-z0-9-]+-docker\.pkg\.dev/[a-z0-9-]+/imperium/[a-z0-9-]+@sha256:[0-9a-f]{64}$")
JANELA_MAX = 120  # s entre emissão e validade
FOLGA_RELOGIO = 30  # s de relógio adiantado tolerado
MAX_BYTES = 4096


def canonico(cmd):
    return json.dumps(cmd, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def de_b64u(s):
    if not isinstance(s, str) or len(s) > 2 * MAX_BYTES:
        raise ValueError("base64 inválido")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Recusa(Exception):
    pass


class Porteiro:
    """Uma instância por cliente. `chaves` = {credential_id_b64u: chave_publica_pem}, fixas no deploy do médico."""

    def __init__(self, cliente, chaves, rp_id, origem, banco=":memory:", memoria=None):
        self.cliente, self.rp_id, self.origem = cliente, rp_id, origem
        self.chaves = {cid: _pem(pem) for cid, pem in chaves.items()}
        self.revogadas = set()
        # memória de nonces/contadores: NUNCA no banco do cliente (voltar o banco no tempo a apagaria)
        self.mem = memoria or MemoriaSqlite(banco)

    def verificar(self, cmd_bytes, assinatura, agora):
        """Devolve o comando (dict) se for legítimo e INÉDITO; senão levanta Recusa. Consome o nonce."""
        try:
            return self._verificar(cmd_bytes, assinatura, agora)
        except Recusa:
            raise
        except Exception as e:  # qualquer surpresa = recusa
            raise Recusa(f"entrada malformada: {type(e).__name__}") from None

    def _verificar(self, cmd_bytes, a, agora):
        if not isinstance(cmd_bytes, bytes) or len(cmd_bytes) > MAX_BYTES:
            raise Recusa("tamanho")
        cmd = json.loads(cmd_bytes)
        esperado = CAMPOS_ATUALIZAR if isinstance(cmd, dict) and cmd.get("acao") == "atualizar" else CAMPOS
        if not isinstance(cmd, dict) or tuple(sorted(cmd)) != esperado or canonico(cmd) != cmd_bytes:
            raise Recusa("comando não canônico")
        if cmd["cliente"] != self.cliente:
            raise Recusa("comando de outro cliente")
        if cmd["acao"] not in ACOES:
            raise Recusa("ação não permitida")
        if cmd["acao"] == "atualizar" and not (type(cmd["imagem"]) is str and IMAGEM.match(cmd["imagem"])):
            raise Recusa("imagem inválida (precisa ser por digest sha256)")
        if not all(type(cmd[k]) is int for k in ("emitido", "expira")) or type(cmd["nonce"]) is not str:
            raise Recusa("tipos")
        if not (cmd["emitido"] <= agora + FOLGA_RELOGIO and agora < cmd["expira"]
                and 0 < cmd["expira"] - cmd["emitido"] <= JANELA_MAX):
            raise Recusa("fora da validade")
        if not 16 <= len(cmd["nonce"]) <= 64:
            raise Recusa("nonce")

        cid = a["credencial"]
        if cid not in self.chaves or cid in self.revogadas:
            raise Recusa("chave desconhecida ou revogada")
        cd_bytes, auth = de_b64u(a["clientDataJSON"]), de_b64u(a["authenticatorData"])
        cd = json.loads(cd_bytes)
        if cd.get("type") != "webauthn.get":
            raise Recusa("tipo webauthn")
        if cd.get("challenge") != b64u(hashlib.sha256(cmd_bytes).digest()):
            raise Recusa("desafio não é este comando")
        if cd.get("origin") != self.origem:
            raise Recusa("origem errada (phishing?)")
        if len(auth) < 37 or auth[:32] != hashlib.sha256(self.rp_id.encode()).digest():
            raise Recusa("rp_id errado")
        flags, contador = auth[32], struct.unpack(">I", auth[33:37])[0]
        if not (flags & 0x01 and flags & 0x04):
            raise Recusa("sem presença + biometria (UP/UV)")
        try:
            self.chaves[cid].verify(de_b64u(a["assinatura"]), auth + hashlib.sha256(cd_bytes).digest(),
                                    ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            raise Recusa("assinatura inválida") from None

        anterior = self.mem.contador(cid)
        if anterior is not None and (contador or anterior) and contador <= anterior:
            raise Recusa("contador voltou (aparelho clonado?)")
        if not self.mem.usar_nonce(cmd["nonce"]):  # atômico: só passa UMA vez, mesmo com médicos simultâneos
            raise Recusa("comando repetido")
        self.mem.gravar_contador(cid, contador)
        return cmd


class MemoriaSqlite:
    """Memória local (testes). Produção: armazenamento de objetos com criação atômica (ver cliente/)."""

    def __init__(self, banco):
        self.db = sqlite3.connect(banco, isolation_level=None)
        self.db.execute("CREATE TABLE IF NOT EXISTS nonce_usado (nonce TEXT PRIMARY KEY)")
        self.db.execute("CREATE TABLE IF NOT EXISTS contador (cid TEXT PRIMARY KEY, n INTEGER NOT NULL)")

    def usar_nonce(self, nonce):
        try:
            self.db.execute("INSERT INTO nonce_usado VALUES (?)", (nonce,))
            return True
        except sqlite3.IntegrityError:
            return False

    def contador(self, cid):
        r = self.db.execute("SELECT n FROM contador WHERE cid = ?", (cid,)).fetchone()
        return r[0] if r else None

    def gravar_contador(self, cid, n):
        self.db.execute("INSERT INTO contador VALUES (?, ?) ON CONFLICT(cid) DO UPDATE SET n = excluded.n", (cid, n))


def _pem(pem):
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    return load_pem_public_key(pem.encode())
