# Sair da tutela da IMCORPTEC (opcional)

A casa (Domus) é sua. Sair é **opcional** e é **direito seu**, a qualquer momento.

## O que fica e o que sai

| Fica com você (é seu) | Sai da sua conta (é da IMCORPTEC) |
|---|---|
| O sistema (a Central) e o endereço dele | O cuidado automático e a agenda dele |
| O banco no Neon com **todos** os dados | As 3 caixas de comunicação com a IMCORPTEC |
| As cópias de segurança do banco | Os cofres, as contas de serviço e as imagens do cuidado |
| As suas chaves (Neon, banco, Central) | **Qualquer** acesso da IMCORPTEC: pessoas `@imcorptec`, cabine e fábrica |
| O registro de tudo o que foi feito na casa | A IMCORPTEC na tela **Pessoas** do sistema |

Depois de sair, **ninguém mais vigia nem conserta** a casa: isso passa a ser responsabilidade da sua empresa.

## Como sair

1. **Combine com a IMCORPTEC** (recomendado). Ela desacopla a sua casa com a digital de **três pessoas diferentes**
   da equipe. Na mesma hora a sua casa passa a recusar qualquer pedido da IMCORPTEC e o cuidado automático para.
2. **Apague o que é da IMCORPTEC.** No Cloud Shell, com a conta dona da casa, cole:

   ```sh
   git clone -q https://github.com/SummaArs/imperium-casa ~/imperium-casa 2>/dev/null; cd ~/imperium-casa && git fetch -q && git checkout -q origin/main && python3 sair.py
   ```

   Ele pergunta o nome curto da empresa, mostra tudo o que vai apagar e só apaga depois que você digitar `SAIR`.
   Se a casa acabou de ser desacoplada, ele espera alguns minutos a IMCORPTEC registrar a sua saída.
   No fim, **confere na própria Google, item por item**, que não sobrou nada da IMCORPTEC. Se algo sobrar, ele diz
   o quê; é só rodar de novo.

Você também pode fazer só o passo 2, sem o passo 1: a conta é sua.

Depois, se quiser, troque a chave do Neon (Neon → Account settings → API keys). O cuidado automático a usava dentro
da sua conta; a IMCORPTEC nunca a viu.
