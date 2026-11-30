"""Integrações externas vistas pelo Medicus — parte PURA (sem rede), provada à parte.

A Central da FORMA responde /saude/integracoes: [{nome, estado, detalhe, pausada}]. Aqui se traduz isso nos
exames da política (medico.py) e no plano de remédio. Estado fora do combinado = "contrato" (falha fechada).
"""
ESTADOS = ("ok", "nao_configurada", "fora", "chave", "chave_reserva", "contrato", "contrato_conhecido")
EXAME_DE = {"chave_reserva": "api_chave_reserva", "contrato_conhecido": "api_contrato_conhecido",
            "chave": "api_chave", "contrato": "api_contrato", "fora": "api_fora"}
REMEDIO_PARA = {"RODAR_CHAVE": "chave_reserva", "RECALIBRAR": "contrato_conhecido", "SEGURAR": "contrato"}
AVISO = {"chave": "{n}: a chave foi recusada — cole a chave nova em Configurar",
         "contrato": "{n}: o formato da API mudou — fila pausada, nada se perde; o especialista foi chamado",
         "fora": "{n}: fora do ar ou de castigo — a fila espera e volta sozinha"}


def _estado(i):
    e = i.get("estado")
    return e if e in ESTADOS else "contrato"


def exames(lista):
    """Conjunto de exames vermelhos de API."""
    return {EXAME_DE[_estado(i)] for i in lista if _estado(i) in EXAME_DE}


def alvos(lista, acao):
    """Integrações em que o remédio `acao` deve ser aplicado (nunca segura de novo o que já está pausado)."""
    estado = REMEDIO_PARA[acao]
    return sorted(i["nome"] for i in lista if _estado(i) == estado and not (acao == "SEGURAR" and i.get("pausada")))


def soltar(lista):
    """Pausadas que voltaram a funcionar (alguém consertou): o médico solta sozinho."""
    return sorted(i["nome"] for i in lista if i.get("pausada") and _estado(i) in ("ok", "nao_configurada"))


def avisos(lista):
    """Frases para o veredito (vão à cabine). Nunca carregam o 'detalhe' do provedor: pode ter dado sensível."""
    return [AVISO[_estado(i)].format(n=i["nome"]) for i in sorted(lista, key=lambda x: x["nome"]) if _estado(i) in AVISO]
