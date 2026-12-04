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
          "servico_perdido", "container_travado", "versao_ruim", "ostium_fora",
          # integrações externas (Omie, Monday…): o provedor muda, e o médico também cuida disso
          "chave_api_com_reserva", "contrato_conhecido", "chave_api_sem_reserva", "contrato_novo", "provedor_fora",
          "banco_perto_do_limite",  # o banco chega a 85% do limite do plano: o cliente precisa subir o plano
          "gasto_acima",  # o banco passou do gasto combinado no mês (avisa; não para o sistema)
          "copia_falhando",  # a cópia dos dados fora do Neon (Arca) não sai há mais de 2 dias
          "desconhecida")

EXAMES = ("cobranca", "banco", "dados", "credencial", "servico", "container", "versao", "ostium",
          "api_chave_reserva", "api_contrato_conhecido", "api_chave", "api_contrato", "api_fora", "capacidade", "gasto", "copia", "vigia")

# que exames cada causa deixa vermelhos (o que se enxerga de fora)
EFEITO = {
    "cobranca": set(EXAMES),                                  # conta suspensa: tudo cai
    "banco_fora": {"banco", "dados", "credencial", "vigia"},  # Neon fora do ar
    "dados_corrompidos": {"dados", "vigia"},                  # apagado por engano / ransomware
    "senha_app": {"credencial", "vigia"},                     # papel do app não entra
    "servico_perdido": {"servico", "container", "versao", "vigia"},  # serviço apagado
    "container_travado": {"container", "versao", "vigia"},
    "versao_ruim": {"versao", "vigia"},
    "ostium_fora": {"ostium"},  # a porta do webhook não leva mais até a Central (o resto da casa funciona)
    "chave_api_com_reserva": {"api_chave_reserva"},     # provedor recusou a chave; há reserva na Arca
    "contrato_conhecido": {"api_contrato_conhecido"},   # formato mudou de um jeito que sabemos remapear
    "chave_api_sem_reserva": {"api_chave"},             # chave recusada e nenhuma reserva
    "contrato_novo": {"api_contrato"},                  # formato mudou de um jeito nunca visto
    "provedor_fora": {"api_fora"},                      # provedor fora do ar / castigo de consumo
    "banco_perto_do_limite": {"capacidade"},
    "gasto_acima": {"gasto"},
    "copia_falhando": {"copia"},
    "desconhecida": {"vigia"},                                # tudo verde, mas o cliente não entra
}

# o que cada remédio realmente cura
CURA = {
    "VOLTAR_FOTO": {"dados_corrompidos"},
    "TROCAR_SENHA": {"senha_app"},
    "RECONSTRUIR": {"servico_perdido", "container_travado", "versao_ruim"},
    "REINICIAR": {"container_travado"},
    "VOLTAR_VERSAO": {"versao_ruim"},
    "REABRIR_OSTIUM": {"ostium_fora"},
    "RODAR_CHAVE": {"chave_api_com_reserva"},
    "RECALIBRAR": {"contrato_conhecido"},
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
    "ostium": "REABRIR_OSTIUM",  # republica a porta a partir do modelo guardado
    "api_chave_reserva": "RODAR_CHAVE",      # troca para a chave reserva (Arca) e confere
    "api_contrato_conhecido": "RECALIBRAR",  # remapeia (campo renomeado, coluna trocada) e confere com ensaio
    "api_chave": "AVISAR_CLIENTE",           # "cole a chave nova em Configurar" — 1 colagem, qualquer um faz
    "api_contrato": "SEGURAR",               # pausa SÓ essa integração; a fila guarda tudo; diagnóstico pronto
    "api_fora": "AGUARDAR_PROVEDOR",         # fila durável + disjuntor: volta sozinho
    "capacidade": "AVISAR_CLIENTE",          # depois dos consertos: só o cliente sobe o plano do banco
    "gasto": "AVISAR_CLIENTE",               # depois dos consertos: avisa o gasto; nunca desliga o banco
    "copia": "ESPECIALISTA",                 # depois dos consertos: cópia que não sai = gente olha (nunca calado)
    "vigia": "ESPECIALISTA",
}
TERMINAIS = {"AVISAR_CLIENTE", "AGUARDAR_PROVEDOR", "SEGURAR", "ESPECIALISTA"}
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
