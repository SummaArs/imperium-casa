"""IMPERIUM — o médico (modelo puro, sem nuvem).

Por dentro: causas reais pintam exames de vermelho; o médico só vê os exames.
Por fora: um botão, `consertar`. Ele examina na ordem de dependência, decide pelo
PRIMEIRO exame vermelho (tabela, não IA), tira foto antes de mexer no banco,
aplica o remédio e examina de novo — até ficar verde ou chegar a um desfecho
que uma pessoa comum resolve (avisar o cliente / aguardar o provedor) ou,
só quando não há remédio escrito, chamar o especialista.

Este arquivo é o MODELO. A fase seguinte troca `observar`/`aplicar` por chamadas
reais ao Neon e ao container; a política (`decidir`) e a prova continuam as mesmas.
"""

# ───────── o mundo (simulado aqui; real na próxima fase) ─────────

CAUSAS = ("cobranca", "banco_fora", "dados_corrompidos", "senha_app",
          "servico_perdido", "container_travado", "versao_ruim", "desconhecida")

EXAMES = ("cobranca", "banco", "dados", "credencial", "servico", "container", "versao", "vigia")

# que exames cada causa deixa vermelhos (o que se enxerga de fora)
EFEITO = {
    "cobranca": set(EXAMES),                                  # conta suspensa: tudo cai
    "banco_fora": {"banco", "dados", "credencial", "vigia"},  # Neon fora do ar
    "dados_corrompidos": {"dados", "vigia"},                  # apagado por engano / ransomware
    "senha_app": {"credencial", "vigia"},                     # papel do app não entra
    "servico_perdido": {"servico", "container", "versao", "vigia"},  # serviço apagado
    "container_travado": {"container", "versao", "vigia"},
    "versao_ruim": {"versao", "vigia"},
    "desconhecida": {"vigia"},                                # tudo verde, mas o cliente não entra
}

# o que cada remédio realmente cura
CURA = {
    "VOLTAR_FOTO": {"dados_corrompidos"},
    "TROCAR_SENHA": {"senha_app"},
    "RECONSTRUIR": {"servico_perdido", "container_travado", "versao_ruim"},
    "REINICIAR": {"container_travado"},
    "VOLTAR_VERSAO": {"versao_ruim"},
}

# ───────── a política (o médico) ─────────

ORDEM = EXAMES  # ordem de dependência: quem está embaixo é examinado primeiro

DECISAO = {
    "cobranca": "AVISAR_CLIENTE",
    "banco": "AGUARDAR_PROVEDOR",
    "dados": "VOLTAR_FOTO",
    "credencial": "TROCAR_SENHA",
    "servico": "RECONSTRUIR",
    "container": "REINICIAR",
    "versao": "VOLTAR_VERSAO",
    "vigia": "ESPECIALISTA",
}
TERMINAIS = {"AVISAR_CLIENTE", "AGUARDAR_PROVEDOR", "ESPECIALISTA"}
TOCA_BANCO = {"VOLTAR_FOTO", "TROCAR_SENHA"}  # foto antes, sempre


def observar(causas):
    """Conjunto de exames vermelhos."""
    return frozenset(e for c in causas for e in EFEITO[c])


def decidir(vermelhos):
    for exame in ORDEM:
        if exame in vermelhos:
            return DECISAO[exame]
    return "RESOLVIDO"


def aplicar(causas, acao):
    return frozenset(causas) - CURA.get(acao, set())


def consertar(causas, injetar=None, max_passos=200):
    """Devolve (desfecho, diario, causas_finais).
    diario = [(acao, causas_antes, causas_depois)], com ("FOTO", c, c) antes de mexer no banco.
    `injetar(passo)` simula falhas novas aparecendo no meio do conserto."""
    causas, diario = frozenset(causas), []
    for passo in range(max_passos):
        if injetar:
            causas |= injetar(passo)
        acao = decidir(observar(causas))
        if acao == "RESOLVIDO" or acao in TERMINAIS:
            return acao, diario, causas
        if acao in TOCA_BANCO:
            diario.append(("FOTO", causas, causas))
        depois = aplicar(causas, acao)
        diario.append((acao, causas, depois))
        causas = depois
    return "LOOP", diario, causas
