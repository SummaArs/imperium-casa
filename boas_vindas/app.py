"""Central de BOAS-VINDAS da Domus — a primeira Central de toda casa nova (modo Forma).

Mora atrás do porteiro Google (IAP), no MESMO modelo das Centrais da Forma: quando a IMCORPTEC entrega a Central
de verdade, o Medicus só troca a imagem. Não tem código da Forma, não guarda dado, não fala com banco.
Responde ao que o Medicus examina (/saude/*) e mostra a quem entrou que a casa está de pé.
Só a biblioteca padrão do Python.
"""
import html
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSAO = os.environ.get("VERSAO", "dev")
CENTRAL = os.environ.get("CENTRAL", "")

PAGINA = """<!doctype html><html lang="pt-br"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sua Domus · IMPERIUM</title>
<style>
:root{{--fundo:#f6f7f9;--cartao:#fff;--texto:#1d2330;--suave:#5b6475;--linha:#e3e6ec;--verde:#127a3d;--azul:#1f4fbf;--azulc:#e9f0ff;--amar:#fff6dd}}
@media (prefers-color-scheme:dark){{:root{{--fundo:#11141a;--cartao:#1a1f28;--texto:#e8ebf1;--suave:#a3acbd;--linha:#2c3340;--verde:#4fd18a;--azul:#8fb0ff;--azulc:#1d2740;--amar:#2e2814}}}}
*{{box-sizing:border-box}}body{{margin:0;font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--fundo);color:var(--texto)}}
main{{max-width:820px;margin:0 auto;padding:32px 16px 64px}}h1{{font-size:28px;line-height:1.25;margin:0 0 8px}}
h2{{font-size:21px;margin:0 0 12px}}h3{{font-size:16px;margin:0 0 4px}}section{{background:var(--cartao);border:1px solid var(--linha);border-radius:14px;padding:22px;margin:18px 0}}
.topo{{text-align:center;padding:28px 22px}}.ok{{color:var(--verde)}}.suave{{color:var(--suave)}}small{{color:var(--suave)}}
nav{{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:14px 0 0}}nav a{{color:var(--azul);text-decoration:none;font-size:14px;padding:4px 10px;border:1px solid var(--linha);border-radius:99px}}
.grade{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}}.peca{{border:1px solid var(--linha);border-radius:12px;padding:14px}}
.peca b{{display:block;margin-bottom:2px}}.lat{{font-style:italic;color:var(--suave);font-size:14px}}
table{{width:100%;border-collapse:collapse;font-size:15px}}th,td{{text-align:left;vertical-align:top;padding:9px 8px;border-bottom:1px solid var(--linha)}}th{{font-size:14px;color:var(--suave);font-weight:600}}
.sim{{color:var(--verde);font-weight:600}}.nao{{color:#c0392b;font-weight:600}}@media (prefers-color-scheme:dark){{.nao{{color:#ff8a7a}}}}
.aviso{{background:var(--amar);border-radius:10px;padding:12px 14px}}.passos{{counter-reset:p;list-style:none;padding:0;margin:0}}
.passos li{{counter-increment:p;position:relative;padding:0 0 14px 40px}}.passos li:before{{content:counter(p);position:absolute;left:0;top:0;width:28px;height:28px;border-radius:50%;background:var(--azulc);color:var(--azul);font-weight:700;display:grid;place-items:center}}
details{{border-bottom:1px solid var(--linha);padding:10px 0}}summary{{cursor:pointer;font-weight:600}}details p{{margin:8px 0 0}}
.mapa{{display:grid;gap:8px}}.caixa{{flex:1 1 0;border:1px solid var(--linha);border-radius:10px;padding:10px 12px;background:var(--cartao)}}
.caixa b{{display:block}}.caixa small{{display:block}}.fora{{border-style:dashed}}.seta-v{{text-align:center;color:var(--suave);font-size:14px}}
.conta{{border:1.5px dashed var(--azul);background:var(--azulc);border-radius:14px;padding:12px;display:grid;gap:10px}}
.rotulo{{font-weight:700;font-size:13px;letter-spacing:.04em;color:var(--azul)}}.fluxo{{display:flex;gap:8px;align-items:center}}.seta{{color:var(--suave)}}
.tabela{{overflow-x:auto}}
@media (max-width:560px){{main{{padding:16px 10px 48px}}section{{padding:16px}}.fluxo{{flex-direction:column;align-items:stretch}}
.seta{{text-align:center;transform:rotate(90deg)}}table{{font-size:14px}}th,td{{padding:7px 5px}}h1{{font-size:24px}}}}
</style>
<main>
<section class="topo"><div style="font-size:40px">🏠</div><h1><span class="ok">✅</span> Sua Domus está pronta</h1>
<p>Você entrou como <b>{quem}</b>.</p>
<p class="suave">Enquanto a IMCORPTEC constrói o seu sistema, este guia explica o que você acabou de criar, quais são os
seus direitos e o que nós fazemos por você. Leva uns 5 minutos — e vale a pena.</p>
<nav><a href="#o-que-e">O que é</a><a href="#direitos">Seus direitos</a><a href="#nos">O que fazemos</a>
<a href="#como">Como funciona</a><a href="#seguranca">Segurança</a><a href="#equipe">Sua equipe</a>
<a href="#proximos">Próximos passos</a><a href="#duvidas">Dúvidas</a></nav></section>

<section id="o-que-e"><h2>1. O que é a sua Domus</h2>
<p><b>Domus</b> quer dizer <i>casa</i> em latim. É o lugar onde o seu sistema vai morar — e ela foi criada <b>na sua
própria conta</b>, não na nossa.</p>
<div class="grade">
<div class="peca"><b>É sua</b>A casa está na sua conta do Google e o banco de dados na sua conta do Neon, em nome da sua
empresa.</div>
<div class="peca"><b>Você paga direto</b>O Google e o Neon cobram direto de você, sem intermediário. Normalmente são poucos
dólares por mês.</div>
<div class="peca"><b>Os dados ficam com você</b>Tudo o que o sistema guarda fica no seu banco, em São Paulo. A IMCORPTEC
não recebe cópia.</div>
</div>
<p class="suave" style="margin-top:12px">Pense assim: o terreno e a casa são seus. A IMCORPTEC é a construtora que monta
o seu sistema e a equipe de manutenção que você contratou — mas a chave da porta fica com você.</p></section>

<section id="direitos"><h2>2. Seus direitos</h2>
<ol class="passos">
<li><b>Propriedade.</b> A conta, a casa, o sistema instalado nela e todos os dados são da sua empresa.</li>
<li><b>Privacidade.</b> Os seus dados não saem da sua conta. A IMCORPTEC não guarda senhas da sua casa e não entra no
sistema, a não ser que você a coloque em <b>Pessoas</b> — e mesmo assim só para olhar.</li>
<li><b>Controle de quem entra.</b> Só entra quem você autorizar, com a conta Google da pessoa. Você tira o acesso de
alguém com um clique, e vale na hora.</li>
<li><b>Transparência.</b> Todo cuidado que a IMCORPTEC pede na sua casa exige a digital de alguém da nossa equipe e fica
registrado, com recibo, dentro da sua própria conta.</li>
<li><b>Levar os seus dados.</b> O banco é um PostgreSQL comum, na sua conta do Neon: você pode exportar os dados quando
quiser, sem pedir a ninguém.</li>
<li><b>Sair quando quiser (é opcional).</b> Se um dia encerrar o serviço com a IMCORPTEC, um único comando apaga da sua
conta tudo o que é dela — o cuidado automático e qualquer acesso nosso — e confere que não sobrou nada. Ficam com você o
sistema, o banco com todos os dados, as cópias de segurança e o registro de tudo o que foi feito.</li>
</ol>
<p class="suave" style="font-size:14px">Os detalhes comerciais (prazo, valores, suporte) estão no seu contrato.</p></section>

<section id="nos"><h2>3. O que a IMCORPTEC faz por você</h2>
<div class="grade">
<div class="peca"><b>Constrói o seu sistema</b>Sob medida para o seu processo, conferido com os seus dados de verdade
antes de ir para o dia a dia.</div>
<div class="peca"><b>Entrega e atualiza</b>Cada versão nova é publicada com a digital de alguém da nossa equipe. Se ela não
passar na verificação, a casa volta sozinha para a versão anterior.</div>
<div class="peca"><b>Cuida 24 horas</b>Um cuidado automático confere a sua casa a cada 5 minutos e conserta sozinho o que tem
conserto. O que não tiver, chega na hora para a nossa equipe.</div>
<div class="peca"><b>Protege os dados</b>Antes de qualquer conserto que mexa no banco, é tirada uma foto dele — dá para voltar
ao ponto anterior.</div>
<div class="peca"><b>Acompanha com você</b>Nós enxergamos se a casa está saudável (sem ver os dados) e avisamos você quando algo
precisa da sua decisão.</div>
<div class="peca"><b>O que nunca fazemos</b>Guardar senhas da sua casa, copiar os seus dados ou entrar no sistema sem a
sua autorização.</div>
</div></section>

<section id="como"><h2>4. Como a sua casa funciona</h2>
<div class="mapa" role="img" aria-label="A IMCORPTEC fica fora da sua conta e só acompanha a saúde e deixa pedidos com digital; dentro da sua conta ficam o porteiro, o sistema, o banco, o cofre e o cuidado automático">
<div class="caixa fora"><b>IMCORPTEC</b><small>fica do lado de fora: acompanha a saúde da casa e deixa pedidos, sempre com digital</small></div>
<div class="seta-v">↓ só pelo quadro de saúde e pela caixa de pedidos</div>
<div class="conta"><div class="rotulo">A SUA CONTA (Google + Neon)</div>
<div class="fluxo"><div class="caixa"><b>Porteiro Google</b><small>confere quem entra</small></div><span class="seta">→</span>
<div class="caixa"><b>Seu sistema</b><small>as telas da sua equipe</small></div><span class="seta">→</span>
<div class="caixa"><b>Banco (Neon)</b><small>os seus dados</small></div></div>
<div class="fluxo"><div class="caixa"><b>Cuidado automático</b><small>confere tudo a cada 5 min</small></div>
<div class="caixa"><b>Cofre</b><small>as senhas, trancadas</small></div></div></div></div>
<div class="grade" style="margin-top:12px">
<div class="peca"><b>Porteiro Google</b>Antes de qualquer tela, o Google confere a conta de quem chega. Sem login, ninguém
passa.</div>
<div class="peca"><b>Seu sistema</b>Hoje é esta página de boas-vindas. Quando a IMCORPTEC entregar, o seu sistema aparece
aqui, neste mesmo endereço.</div>
<div class="peca"><b>Banco de dados</b>Onde ficam os dados. O sistema pode ser atualizado à vontade; os dados nunca moram
nele, e sim no banco.</div>
<div class="peca"><b>Cofre</b>Senhas e chaves ficam trancadas no cofre do Google, na sua conta. Nem esta página nem a
IMCORPTEC as enxergam.</div>
</div></section>

<section id="seguranca"><h2>5. Por que é seguro</h2>
<ol class="passos">
<li><b>Ninguém entra sem login do Google</b> — e o login só vale para quem você autorizou.</li>
<li><b>Todo pedido da IMCORPTEC precisa de digital.</b> Só aparelhos que você autorizou na instalação conseguem pedir
qualquer cuidado. Pedido sem digital válida é recusado e registrado.</li>
<li><b>Versão nova com problema não fica no ar.</b> Se não passar na verificação, a casa volta sozinha para a anterior.</li>
<li><b>Foto antes de mexer nos dados.</b> Qualquer conserto no banco começa com uma foto dele.</li>
<li><b>Se a IMCORPTEC fosse invadida</b>, o invasor não conseguiria nada aqui: sem digital nenhum pedido é aceito, e não
existe senha da sua casa guardada com a gente.</li>
</ol></section>

<section id="equipe"><h2>6. Sua equipe</h2>
<p>Quando o seu sistema for entregue, vai aparecer a tela <b>Pessoas</b>. É ali que você dá acesso:</p>
<ol class="passos">
<li>Digite o <b>e-mail Google</b> da pessoa e escolha o que ela pode fazer (Administrador, Operador, Técnico ou Só olha).</li>
<li>Pronto: ela entra com a conta Google dela, neste mesmo endereço. Sem senha nova e sem link de convite.</li>
<li>Para tirar o acesso, um clique em <b>Tirar acesso</b> — vale na hora.</li>
</ol>
<p class="aviso">A quantidade de pessoas segue o seu <b>contrato</b>. A tela mostra quantas já estão em uso
(por exemplo, “7 de 10”). A IMCORPTEC, se você a colocar, não conta nessa quantidade.</p></section>

<section id="proximos"><h2>7. Próximos passos</h2>
<ol class="passos">
<li><b>Agora:</b> nada a fazer. A casa já está sendo verificada e a IMCORPTEC já acompanha a saúde dela.</li>
<li><b>Entrega:</b> a IMCORPTEC prepara o seu sistema e o publica aqui. Você não precisa instalar nada.</li>
<li><b>Primeiro teste:</b> combinamos juntos um teste com os seus dados de verdade.</li>
<li><b>Sua equipe:</b> você coloca as pessoas em Pessoas e elas começam a usar.</li>
</ol></section>

<section id="duvidas"><h2>8. Dúvidas comuns</h2>
<details><summary>E se a IMCORPTEC deixar de existir?</summary><p>A casa continua funcionando: ela é sua e roda na sua conta.
Os seus dados nunca ficaram com a gente.</p></details>
<details><summary>Como faço para sair da IMCORPTEC?</summary><p>É opcional e é direito seu. O passo a passo está no arquivo
<code>SAIR.md</code> da pasta da instalação: um comando apaga da sua conta tudo o que é da IMCORPTEC e deixa só o que é seu.
Depois disso ninguém mais vigia nem conserta a casa — passa a ser com a sua empresa.</p></details>
<details><summary>Quanto custa a casa?</summary><p>O Google e o Neon cobram direto de você pelo uso — normalmente poucos dólares
por mês. O serviço da IMCORPTEC é cobrado à parte, conforme o contrato.</p></details>
<details><summary>A IMCORPTEC consegue ver os meus dados?</summary><p>Não. Ela vê se a casa está saudável, não o conteúdo. Dentro do
sistema, só se você a colocar em Pessoas — e sempre como “Só olha”.</p></details>
<details><summary>Posso ver o que a IMCORPTEC fez na minha casa?</summary><p>Sim. Todo pedido fica registrado com recibo na sua
própria conta. Se quiser, pedimos à nossa equipe que mostre esse histórico com você.</p></details>
<details><summary>E se aparecer alguma tela estranha?</summary><p>Tire um print e mande para a IMCORPTEC. Na maioria das vezes o
cuidado automático já resolveu antes de você perceber.</p></details>
<details><summary>O que é a Tessera que eu mandei?</summary><p>É o código de entrega da instalação. Não tem senha nenhuma: só diz à
IMCORPTEC onde acompanhar a saúde da sua casa.</p></details>
</section>
<p style="text-align:center"><small>IMPERIUM · IMCORPTEC · versão {versao}</small></p>
</main></html>"""


class Central(BaseHTTPRequestHandler):
    server_version = "domus"
    sys_version = ""

    def _fim(self, status, corpo, tipo="application/json"):
        b = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        rotas = {"/saude/vivo": {"vivo": True}, "/saude/pronto": {"pronto": True},
                 "/saude/versao": {"versao": VERSAO, "central": CENTRAL, "limite": None},
                 "/saude/integracoes": {"integracoes": []}}
        if self.path in rotas:
            return self._fim(200, rotas[self.path])
        if self.path == "/":
            # atrás do IAP o porteiro já conferiu quem é; aqui só se mostra (nada é decidido com isso)
            quem = self.headers.get("X-Goog-Authenticated-User-Email", "").split(":")[-1] or "?"
            return self._fim(200, PAGINA.format(quem=html.escape(quem), versao=html.escape(VERSAO)).encode(),
                             "text/html; charset=utf-8")
        self._fim(404, {"erro": "não existe"})

    def log_message(self, fmt, *a):  # registro sem cabeçalho nem e-mail
        print(json.dumps({"metodo": self.command, "rota": self.path[:60], "status": a[1] if len(a) > 1 else ""}), flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Central).serve_forever()
