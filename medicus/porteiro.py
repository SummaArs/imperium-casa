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

ACOES = {"consertar", "reconstruir", "reiniciar", "voltar_versao", "voltar_foto", "trocar_senha", "atualizar", "licenca",
         "aparelho", "revogar", "cuidado", "desacoplar"}
CAMPOS = ("acao", "cliente", "emitido", "expira", "nonce")
# "atualizar" (publicar versão nova) leva EXATAMENTE um campo a mais: a imagem por digest (imutável). A digital
# assina o digest: ninguém troca a imagem depois. O Medicus ainda confere que é do repositório do PRÓPRIO cliente.
# "licenca" (quantos usuários o contrato permite) leva EXATAMENTE o campo "usuarios": inteiro de 1 a 9.999.
# "aparelho" leva o aparelho NOVO da equipe ({cid, pem, quem}); "revogar" leva o cid a tirar. Os dois valem para
# a frota inteira com UMA digital (cliente "*"): cada casa consome o nonce uma vez. Nenhum outro comando vale para "*".
# "cuidado" (atualizar o próprio Medicus) leva SÓ o digest: cada casa procura a imagem no PRÓPRIO repositório.
EXTRA = {"atualizar": ("imagem",), "licenca": ("usuarios",), "aparelho": ("novo",), "revogar": ("alvo",),
         "cuidado": ("digest",)}
FROTA = {"aparelho", "revogar", "cuidado"}
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
CID = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
MAX_USUARIOS = 9999
IMAGEM = re.compile(r"^[a-z0-9-]+-docker\.pkg\.dev/[a-z0-9-]+/imperium/[a-z0-9-]+@sha256:[0-9a-f]{64}$")
JANELA_MAX = 120  # s entre emissão e validade (comando de UMA casa: a cabine dispara o médico na hora)
# comando de FROTA (cliente "*"): com 1.000 casas o disparo imediato não é garantido (cota da API); a casa lê a caixa
# na ronda (a cada 5 min). 15 min cobre 2 rondas + folga. Repetir dentro da janela não faz mal: o nonce é por casa e
# as três ações de frota são idempotentes (aparelho já aceito, já revogado, cuidado já instalado = nada muda).
JANELA_FROTA = 900
# "desacoplar" (o cliente sai da tutela da IMCORPTEC) exige a digital de N aparelhos DIFERENTES no MESMO comando.
# Três pessoas raramente estão juntas: até 3 dias para as assinaturas. Só para UMA casa (nunca "*").
MULTI = {"desacoplar": 3}
JANELA_MULTI = 3 * 86400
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
        self.contas = {}  # cid → conta de quem cadastrou (aparelhos antigos sem conta contam como 1 pessoa cada)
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

    def _ler(self, cmd_bytes, agora, multi):
        """Valida o comando (formato canônico, cliente, ação, campos, validade). Não consome nada."""
        if not isinstance(cmd_bytes, bytes) or len(cmd_bytes) > MAX_BYTES:
            raise Recusa("tamanho")
        cmd = json.loads(cmd_bytes)
        extra = EXTRA.get(cmd.get("acao"), ()) if isinstance(cmd, dict) else ()
        esperado = tuple(sorted(CAMPOS + extra))
        if not isinstance(cmd, dict) or tuple(sorted(cmd)) != esperado or canonico(cmd) != cmd_bytes:
            raise Recusa("comando não canônico")
        if cmd["cliente"] != self.cliente and not (cmd["cliente"] == "*" and cmd["acao"] in FROTA):
            raise Recusa("comando de outro cliente")
        if cmd["acao"] not in ACOES:
            raise Recusa("ação não permitida")
        if (cmd["acao"] in MULTI) != multi:
            raise Recusa("esta ação exige várias digitais" if not multi else "várias digitais só para ação que exige")
        if cmd["acao"] == "atualizar" and not (type(cmd["imagem"]) is str and IMAGEM.match(cmd["imagem"])):
            raise Recusa("imagem inválida (precisa ser por digest sha256)")
        if cmd["acao"] == "licenca" and not (type(cmd["usuarios"]) is int and 1 <= cmd["usuarios"] <= MAX_USUARIOS):
            raise Recusa("licença inválida (usuários: inteiro de 1 a 9.999)")
        if cmd["acao"] == "aparelho" and not aparelho_valido(cmd["novo"]):
            raise Recusa("aparelho novo inválido")
        if cmd["acao"] == "revogar" and not (type(cmd["alvo"]) is str and CID.match(cmd["alvo"])):
            raise Recusa("aparelho a revogar inválido")
        if cmd["acao"] == "cuidado" and not (type(cmd["digest"]) is str and DIGEST.match(cmd["digest"])):
            raise Recusa("cuidado inválido (precisa ser sha256:…)")
        if not all(type(cmd[k]) is int for k in ("emitido", "expira")) or type(cmd["nonce"]) is not str:
            raise Recusa("tipos")
        if not (cmd["emitido"] <= agora + FOLGA_RELOGIO and agora < cmd["expira"]
                and 0 < cmd["expira"] - cmd["emitido"] <= (JANELA_MULTI if multi else JANELA_FROTA if cmd["cliente"] == "*" else JANELA_MAX)):
            raise Recusa("fora da validade")
        if not 16 <= len(cmd["nonce"]) <= 64:
            raise Recusa("nonce")

        return cmd

    def _assinatura(self, cmd_bytes, a):
        """Confere UMA assinatura WebAuthn sobre este comando. Devolve (cid, contador). Não consome nada."""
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

        return cid, contador

    def _verificar(self, cmd_bytes, a, agora):
        cmd = self._ler(cmd_bytes, agora, multi=False)
        cid, contador = self._assinatura(cmd_bytes, a)
        anterior = self.mem.contador(cid)
        if anterior is not None and (contador or anterior) and contador <= anterior:
            raise Recusa("contador voltou (aparelho clonado?)")
        if not self.mem.usar_nonce(cmd["nonce"]):  # atômico: só passa UMA vez, mesmo com médicos simultâneos
            raise Recusa("comando repetido")
        self.mem.gravar_contador(cid, contador)
        return cmd

    def verificar_multi(self, cmd_bytes, assinaturas, agora):
        """Comando que exige N digitais de aparelhos DIFERENTES (ex.: desacoplar = 3). Assinatura inválida, repetida ou
        de aparelho repetido não conta. Só passa com N válidas de N aparelhos distintos; consome o nonce UMA vez."""
        try:
            cmd = self._ler(cmd_bytes, agora, multi=True)
            if not isinstance(assinaturas, list) or not 1 <= len(assinaturas) <= 10:
                raise Recusa("lista de assinaturas inválida")
            validas = {}
            for a in assinaturas:
                try:
                    cid, contador = self._assinatura(cmd_bytes, a)
                except Recusa:
                    continue
                anterior = self.mem.contador(cid)
                if anterior is not None and (contador or anterior) and contador <= anterior:
                    continue  # aparelho clonado não conta
                validas[cid] = contador  # o mesmo aparelho duas vezes conta UMA
            pessoas = {self.contas.get(cid, f"aparelho:{cid}") for cid in validas}  # 1 pessoa com 3 aparelhos = 1
            if len(pessoas) < MULTI[cmd["acao"]]:
                raise Recusa(f"faltam digitais: {len(pessoas)} de {MULTI[cmd['acao']]} pessoas diferentes "
                             f"({len(validas)} aparelho(s) válido(s))")
            if not self.mem.usar_nonce(cmd["nonce"]):
                raise Recusa("comando repetido")
            for cid, contador in validas.items():
                self.mem.gravar_contador(cid, contador)
            return cmd
        except Recusa:
            raise
        except Exception as e:  # qualquer surpresa = recusa
            raise Recusa(f"entrada malformada: {type(e).__name__}") from None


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


CONTA_IMC = re.compile(r"^[a-z0-9._%+-]+@imcorptec\.com\.br$")


def aparelho_valido(n):
    """{cid, pem, quem, conta}: cid simples, chave PÚBLICA P-256 de verdade (a mesma que a passkey gera), nome curto e a
    CONTA @imcorptec de quem cadastrou (o aparelho fica preso a ela: "3 pessoas" conta contas, não aparelhos)."""
    if not (isinstance(n, dict) and set(n) == {"cid", "pem", "quem", "conta"} and all(type(n[k]) is str for k in n)):
        return False
    if not CONTA_IMC.match(n["conta"]):
        return False
    if not (CID.match(n["cid"]) and len(n["quem"]) <= 60 and n["quem"].isprintable() and len(n["pem"]) <= 600):
        return False
    try:
        chave = _pem(n["pem"])
    except Exception:  # noqa: BLE001
        return False
    return isinstance(chave, ec.EllipticCurvePublicKey) and chave.curve.name == "secp256r1"


def _pem(pem):
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    return load_pem_public_key(pem.encode())
