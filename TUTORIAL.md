# Abrir a sua Domus IMPERIUM

<walkthrough-tutorial-duration duration="12"></walkthrough-tutorial-duration>

## Bem-vindo

Em uns **10 minutos** vamos montar, **na sua própria conta**, a sua **Domus**: a casa onde o seu sistema vai morar.

- Tudo fica no **seu nome** e é pago por você, direto ao Google e ao Neon.
- A IMCORPTEC **não recebe nenhuma senha**. Ela só consegue **ver** se está tudo bem e **pedir** ao médico que conserte, sempre com a digital de alguém da equipe.
- O **Medicus** (o médico) é um programa que mora na sua conta e cuida de tudo sozinho a cada 5 minutos.

Clique em **Próximo** (Next) para começar.

## Passo 1 — Faturamento do Google

O Google pede um cartão para cobrar o uso (normalmente poucos dólares por mês).

1. Abra este link e cadastre o cartão da empresa:
   [console.cloud.google.com/billing/create](https://console.cloud.google.com/billing/create)
2. Se a empresa **já tem** faturamento no Google, pode pular este passo.

Quando terminar, volte aqui e clique em **Próximo**.

## Passo 2 — Conta no Neon (o banco de dados)

1. Abra [console.neon.tech/signup](https://console.neon.tech/signup) e entre com o **Google da empresa**.
2. No canto superior direito, clique na sua foto → **Account settings** → **API keys**.
3. Clique em **Create new API key**, dê o nome `imperium` e **copie** a chave.
   Ela só aparece uma vez — deixe copiada para o próximo passo.

Clique em **Próximo**.

## Passo 3 — Instalar

Clique no botão de copiar ao lado do comando abaixo, cole no terminal (a tela preta embaixo) e aperte **Enter**:

```sh
python3 instalar.py
```

Ele vai perguntar 4 coisas:

1. **Nome curto da empresa** — só letras minúsculas, ex.: `padaria`.
2. **A chave do Neon** — cole e aperte Enter. Ela **não aparece** na tela; é assim mesmo.
3. **Autorizar os aparelhos da IMCORPTEC** — digite `s`.
4. **E-mail da IMCORPTEC** — o que veio na mensagem que você recebeu.

Se o Google pedir para **Autorizar** o Cloud Shell, clique em **Autorizar**.

Depois é só esperar. Se aparecer **✋ PAROU**, rode o mesmo comando de novo: ele continua de onde parou.

## Passo 4 — Enviar a Tessera (o código de entrega)

No final aparece **✅ DOMUS PRONTA** e um código grande que começa com `IMPERIUM1.` — é a **Tessera**.

**Copie o código inteiro** e mande para a IMCORPTEC pelo WhatsApp.

A Tessera não tem senha nenhuma: ela só diz à IMCORPTEC onde fica o mural do seu Medicus.

## Pronto!

<walkthrough-conclusion-trophy></walkthrough-conclusion-trophy>

A sua Domus está de pé e o Medicus já está de ronda.

A IMCORPTEC vai colocar o seu sistema dentro dela e combinar com você o primeiro teste.
