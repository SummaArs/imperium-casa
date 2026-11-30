"""Veredito assinado: o médico (na conta do cliente) diz como o cliente está; o IMPERIUM só confere.

O médico assina com a chave DELE (Ed25519, guardada no cofre do cliente). Quem invadir o IMPERIUM, o mural ou
a rede não consegue inventar "está tudo verde", nem reapresentar um veredito velho, nem esconder que o médico
parou de falar. Corpo = JSON canônico: {cliente, seq, quando, desfecho, vermelhos, acoes, anterior}.
"""
import base64
import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key

CAMPOS = ("acoes", "anterior", "cliente", "desfecho", "quando", "seq", "vermelhos")
MAX_IDADE = 900  # s: sem veredito novo nesse tempo = médico mudo (alerta)


def canonico(d):
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def hash_corpo(corpo_bytes):
    return hashlib.sha256(corpo_bytes).hexdigest()


def assinar(priv_pem, cliente, seq, quando, desfecho, vermelhos, acoes, anterior):
    corpo = canonico({"cliente": cliente, "seq": seq, "quando": quando, "desfecho": desfecho,
                      "vermelhos": sorted(vermelhos), "acoes": list(acoes), "anterior": anterior})
    chave = load_pem_private_key(priv_pem.encode(), None)
    assert isinstance(chave, Ed25519PrivateKey)
    return {"corpo": corpo.decode(), "assinatura": base64.b64encode(chave.sign(corpo)).decode()}


class Falso(Exception):
    pass


def conferir(env, pub_pem, cliente, agora, ultimo_seq=None, ultimo_hash=None):
    """Devolve o corpo (dict) se autêntico, deste cliente e coerente com o último visto; senão levanta Falso.
    Estado 'mudo' é separado: ver `mudo()`."""
    try:
        corpo_b = env["corpo"].encode()
        load_pem_public_key(pub_pem.encode()).verify(base64.b64decode(env["assinatura"], validate=True), corpo_b)
        c = json.loads(corpo_b)
    except InvalidSignature:
        raise Falso("assinatura inválida") from None
    except Exception as e:  # noqa: BLE001
        raise Falso(f"malformado: {type(e).__name__}") from None
    if not isinstance(c, dict) or tuple(sorted(c)) != CAMPOS or canonico(c) != corpo_b:
        raise Falso("não canônico")
    if c["cliente"] != cliente:
        raise Falso("veredito de outro cliente")
    if type(c["seq"]) is not int or type(c["quando"]) is not int:
        raise Falso("tipos")
    if c["quando"] > agora + 60:
        raise Falso("veredito do futuro")
    if ultimo_seq is not None:
        if c["seq"] < ultimo_seq:
            raise Falso("veredito velho reapresentado")
        if c["seq"] == ultimo_seq and hash_corpo(corpo_b) != ultimo_hash:
            raise Falso("mesmo número, conteúdo diferente")
        if c["seq"] == ultimo_seq + 1 and c["anterior"] != ultimo_hash:
            raise Falso("corrente quebrada")
    return c


# ───────── recibo: a resposta do médico a CADA comando, permanente e assinada ─────────
# Campo "tipo" separa os domínios: um recibo nunca passa por veredito e vice-versa (conjuntos de campos diferentes).
CAMPOS_RECIBO = ("acao", "cliente", "motivo", "nonce", "quando", "resultado", "tipo")
RESULTADOS = ("ACEITO", "RECUSADO")


def assinar_recibo(priv_pem, cliente, quando, acao, nonce, resultado, motivo):
    assert resultado in RESULTADOS
    corpo = canonico({"tipo": "recibo", "cliente": cliente, "quando": quando, "acao": str(acao)[:40],
                      "nonce": str(nonce)[:64], "resultado": resultado, "motivo": str(motivo)[:200]})
    chave = load_pem_private_key(priv_pem.encode(), None)
    assert isinstance(chave, Ed25519PrivateKey)
    return {"corpo": corpo.decode(), "assinatura": base64.b64encode(chave.sign(corpo)).decode()}


def conferir_recibo(env, pub_pem, cliente):
    try:
        corpo_b = env["corpo"].encode()
        load_pem_public_key(pub_pem.encode()).verify(base64.b64decode(env["assinatura"], validate=True), corpo_b)
        c = json.loads(corpo_b)
    except InvalidSignature:
        raise Falso("assinatura inválida") from None
    except Exception as e:  # noqa: BLE001
        raise Falso(f"malformado: {type(e).__name__}") from None
    if not isinstance(c, dict) or tuple(sorted(c)) != CAMPOS_RECIBO or canonico(c) != corpo_b:
        raise Falso("não canônico")
    if c["tipo"] != "recibo" or c["resultado"] not in RESULTADOS or type(c["quando"]) is not int:
        raise Falso("tipos")
    if c["cliente"] != cliente:
        raise Falso("recibo de outro cliente")
    return c


def nome_recente_primeiro(prefixo, ns):
    """O armazenamento lista em ordem crescente e só a 1ª página: nome invertido = o mais novo vem primeiro."""
    return f"{prefixo}{10**20 - ns:020d}.json"


def mudo(corpo, agora, max_idade=MAX_IDADE):
    """True se o último veredito autêntico é velho demais: o médico parou (ou alguém o calou)."""
    return corpo is None or agora - corpo["quando"] > max_idade


def nova_chave():
    from cryptography.hazmat.primitives import serialization
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.PEM,
                                      serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return priv, pub
