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
| O escudo: trava contra apagar o projeto, lixeira de 90 dias, registros travados por 400 dias e o alarme | |

Depois de sair, **ninguém mais vigia nem conserta** a casa: isso passa a ser responsabilidade da sua empresa.

O projeto continua seu: para apagá-lo um dia, tire antes a trava (Gerenciador de recursos → Garantias de retenção, ou
`gcloud alpha resource-manager liens list` e `... liens delete`). Os registros travados não podem ser apagados antes
dos 400 dias, por ninguém: é o que faz deles uma prova.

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

## Levar os dados para fora do Google e do Neon (qualquer Postgres)

Toda madrugada a casa guarda uma cópia completa dos dados no **seu** armazenamento (pasta `copias/` do armazenamento
`imperium-<empresa>-<número>`). Com ela, os dados vão para **qualquer** Postgres — outra nuvem, servidor próprio, o
computador do escritório — sem depender do Google nem do Neon:

1. No Cloud Shell, veja as cópias e baixe a última (o nome de cada uma é a data e a hora em UTC, 3 h à frente de Brasília):

   ```sh
   gcloud storage ls gs://imperium-EMPRESA-NUMERO/copias/
   mkdir -p ~/copia && gcloud storage cp -r gs://imperium-EMPRESA-NUMERO/copias/CARIMBO ~/copia/
   ```

2. Crie um banco **vazio** no Postgres de destino.
3. Ponha a cópia nele (pede o endereço do Postgres sem mostrar na tela):

   ```sh
   cd ~/imperium-casa/medicus && pip install -q "psycopg[binary]" && python3 exodus.py ~/copia/CARIMBO
   ```

   Ou entra **tudo**, conferido parte por parte e tabela por tabela, ou **nada** entra. Donos e permissões voltam
   iguais. A senha nova do papel do sistema fica só no arquivo `conexao_app.txt`, que só você lê.

Depois, se quiser, troque a chave do Neon (Neon → Account settings → API keys). O cuidado automático a usava dentro
da sua conta; a IMCORPTEC nunca a viu.
