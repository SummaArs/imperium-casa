# Abrir a sua Domus IMPERIUM

<walkthrough-tutorial-duration duration="12"></walkthrough-tutorial-duration>

## Bem-vindo

Em uns **10 minutos** vamos montar, **na sua própria conta**, a sua **Domus**: a casa onde o seu sistema vai morar.

- Tudo fica no **seu nome** e é pago por você, direto ao Google e ao Neon.
- A IMCORPTEC **não recebe nenhuma senha**. Ela só consegue **ver** se está tudo bem e **pedir** cuidados na sua casa, sempre com a digital de alguém da equipe dela.
- A sua casa passa a ser **verificada a cada 5 minutos** pelo cuidado automático da IMCORPTEC, que conserta sozinho o que tem conserto.
- **Sair é opcional e é direito seu.** Se um dia quiser seguir sem a IMCORPTEC, um único comando apaga da sua conta
  tudo o que é dela e deixa só o que é seu (veja o fim deste guia).

**Quem deve fazer:** de preferência quem **administra o Google da empresa** (quem entra em
[admin.google.com](https://admin.google.com)). Se não for você, tudo bem: pode ser que, em um ponto, o instalador
peça para essa pessoa rodar duas linhas — ele mostra quais.

Clique em **Próximo** (Next) para começar.

## Passo 1 — Faturamento do Google

O Google pede um cartão para cobrar o uso (normalmente poucos dólares por mês).

1. Abra este link e cadastre o cartão da empresa:
   [console.cloud.google.com/billing/create](https://console.cloud.google.com/billing/create)
2. Se a empresa **já tem** faturamento no Google, pode pular este passo.

Sem o cartão, o instalador para logo no começo — antes de criar qualquer coisa — e mostra este mesmo link.

Quando terminar, volte aqui e clique em **Próximo**.

## Passo 2 — Conta no Neon (o banco de dados)

1. Abra [console.neon.tech/signup](https://console.neon.tech/signup) e entre com o **Google da empresa**.
2. No canto superior direito, clique na sua foto → **Account settings** → **API keys**.
3. Clique em **Create new API key**, dê o nome `imperium` e **copie** a chave.
   Ela só aparece uma vez — deixe copiada para o próximo passo.

Clique em **Próximo**.

## Passo 3 — Instalar

Clique no botão de copiar ao lado do comando abaixo, cole no terminal (a tela preta embaixo) e aperte **Enter**.
Só **depois** dele as perguntas aparecem — não digite o nome da empresa antes:

```sh
python3 instalar.py
```

Ele vai perguntar 5 coisas:

1. **Nome curto da empresa** — só letras minúsculas, ex.: `padaria`.
2. **Vai entrar alguém com e-mail de fora da sua empresa?** (Gmail, outra empresa ou a IMCORPTEC) —
   `s` ou `n`. **Na dúvida, responda `n`**: a sua equipe entra do mesmo jeito, e os de fora você libera depois,
   rodando o instalador de novo. Se responder `s`, siga o **Passo 4** quando ele pedir.
   **Entrou com um Gmail** (conta sem empresa no Google)? Ele **não faz** esta pergunta: todo e-mail conta como
   de fora, e o **Passo 4** é obrigatório.
3. **A chave do Neon** — cole e aperte Enter. Ela **não aparece** na tela; é assim mesmo.
4. **Autorizar os aparelhos da IMCORPTEC** — digite `s`.
5. **E-mail da IMCORPTEC** — o que veio na mensagem que você recebeu.

Se o Google pedir para **Autorizar** o Cloud Shell, clique em **Autorizar**.

Depois é só esperar. Se aparecer **✋ PAROU**, leia a linha dele (diz o que fazer) e rode o mesmo comando de
novo: ele **continua de onde parou**, sem refazer nada.

**Fechou a aba ou o Cloud Shell desconectou?** Abra de novo
[shell.cloud.google.com](https://shell.cloud.google.com/?show=terminal) e cole:

```sh
cd ~/imperium-casa && python3 instalar.py
```

## Passo 4 — Login para e-mails de fora (se respondeu `s`, ou se entrou com um Gmail)

O Google só deixa entrar gente de fora da sua empresa se a sua casa tiver o **próprio login** registrado
(o Google chama isso de "cliente OAuth"). É feito **uma vez só**, em uns 5 minutos. O instalador mostra os
links certos (já com o seu projeto); aqui está o mesmo caminho com calma:

1. **Começar** — no primeiro link, clique em **Começar** (Get started) e preencha:
   nome do app **IMPERIUM**, e-mail de suporte **o seu**, público **Externo**, contato **o seu** → **Criar**.
2. **Publicar** — no segundo link, clique em **Publicar app** (Publish app) e confirme.
   Fica "Em produção". Isso **não** abre a sua Central: entra só quem estiver na lista de **Pessoas**.
3. **Criar o login** — no terceiro link, tipo **Aplicativo da Web**, nome **IMPERIUM** → **Criar**.
   Aparecem o **ID do cliente** e a **Chave secreta do cliente**. Deixe essa janela aberta.
4. Volte ao terminal: **cole o ID**, aperte Enter, **cole a chave** (ela não aparece) e aperte Enter.
5. O terminal mostra um endereço que começa com `https://iap.googleapis.com/...`. Na janela do login,
   em **URIs de redirecionamento autorizados** → **Adicionar URI**, cole esse endereço e clique em **Salvar**.
   Volte ao terminal e aperte Enter.

### Se aparecer a regra "só e-mails do nosso domínio"

Muitas empresas com Google Workspace (as criadas a partir de maio de 2024) vêm com essa regra ligada. O instalador
abre uma exceção **só para esta casa** — o resto da empresa continua como está. Ele mostra opções numeradas;
**Enter escolhe a recomendada**:

- **Você administra o Google da empresa:** escolha **1 — Liberar agora**. Ele faz tudo sozinho (leva até 2 min).
- **Você não administra, e só os e-mails de fora travaram:** escolha **1 — Seguir só com a sua equipe**.
  A casa fica pronta; os de fora você libera depois.
- **Parou com "só o administrador do Google da sua empresa pode liberar":** copie as **2 linhas** que ele mostrou
  e mande para quem administra o Google da empresa. Ele abre
  [shell.cloud.google.com](https://shell.cloud.google.com/?show=terminal) com a conta **dele**, cola as 2 linhas
  (uma vez só) e avisa você. Aí rode `python3 instalar.py` de novo.

### Se aparecer "regras da sua empresa barram a casa"

Empresas maiores costumam ter outras regras no Google: **só criar coisas nos EUA**, **sistemas só internos**,
**serviços bloqueados**, **sem contas de serviço** ou **criptografia com chave própria**. O instalador confere
**todas antes de criar qualquer coisa** e lista as que barram, **de uma vez**. O caminho é o mesmo de cima: quem
administra a organização escolhe **1 — Liberar agora**; quem não administra manda as linhas que aparecem para o
administrador. Cada exceção vale **só para esta casa** e é a menor possível: por exemplo, a de região libera
**só São Paulo**.

**Onde ficam os seus dados:** no Brasil, em São Paulo: o banco, o cofre de chaves, os programas e o histórico de
cuidados da casa. A exceção são os registros técnicos automáticos do Google (logs), que seguem o padrão da sua
organização.

### Se parar com outra mensagem

O instalador traduz o erro do Google e diz o que fazer. Os mais comuns:
- **"a conta de faturamento chegou ao limite de projetos"**: peça mais vagas ao Google pelo link que ele mostra
  (sai em cerca de 1 dia).
- **"a sua conta não pode criar projetos nesta empresa"**: peça ao administrador o papel "Criador de projetos", ou
  peça a ele que rode o instalador.
- **"o login no Google expirou"**: rode de novo; ele refaz o login.

## Passo 5 — Enviar a Tessera (o código de entrega)

No final aparece **✅ DOMUS PRONTA** e um código grande que começa com `IMPERIUM1.` — é a **Tessera**.

**Copie o código inteiro** e mande para a IMCORPTEC pelo WhatsApp.

A Tessera não tem senha nenhuma: ela só diz à IMCORPTEC onde acompanhar a saúde da sua casa.

## Pronto!

<walkthrough-conclusion-trophy></walkthrough-conclusion-trophy>

A sua Domus está de pé e já está sendo verificada a cada 5 minutos.

Para entrar: o endereço da sua Central aparece no final do instalador. Para dar acesso à sua equipe,
use a tela **Pessoas** dentro do sistema (cada pessoa entra com a conta Google dela; a quantidade segue
o seu contrato).

A IMCORPTEC vai colocar o seu sistema dentro dela e combinar com você o primeiro teste.

### Se um dia quiser sair (opcional)

Você **não precisa** fazer nada disto agora. Fica aqui para você saber que a porta de saída existe e é sua.

- **Fica com você:** o sistema (a Central), o banco com **todos** os dados, as cópias de segurança, as suas chaves e
  o registro de tudo o que foi feito na casa.
- **Sai da sua conta:** tudo o que é da IMCORPTEC — o cuidado automático, as caixas de comunicação, as contas e as
  imagens dele e qualquer acesso da IMCORPTEC.
- Depois de sair, **ninguém mais vigia nem conserta** a casa: isso passa a ser com você.

O passo a passo está no arquivo `SAIR.md` desta mesma pasta: é **um comando**, que mostra tudo antes, só apaga
depois que você digitar `SAIR` e no fim confere, item por item, que não sobrou nada da IMCORPTEC.
