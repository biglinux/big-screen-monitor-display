# 09 — Segurança e privacidade

O display mostra processos, endereços e hardware do computador; o celular manda toques e comandos.

| Ameaça | Proteção |
|---|---|
| Qualquer aparelho da rede pede a tela | só aparelhos pareados (token de 256 bits por aparelho, desafio-resposta HMAC-SHA256 com nonces dos dois lados); pareamento exige o QR Code mostrado no computador ou a aprovação na janela |
| Escuta na rede | TLS 1.2+ (certificado P-256 do computador, gerado com `openssl` no estado privado do serviço) |
| Intermediário (MITM) | o app fixa a impressão digital do certificado (do QR, ou da confirmação por código); o código cobre o certificado visto pelo app e nonces com que os dois lados se comprometem antes de revelar, então quem está no meio acerta uma vez em um milhão; nada é guardado nem desenhado antes de a pessoa confirmar no celular que os códigos são iguais; certificado diferente → não conecta, também por link ou endereço digitado |
| Computador falso no cabo USB | sem certificado no cabo, o token e a impressão digital guardados só são trocados com a prova (HMAC) de que o computador conhece o token; a resposta do celular vale só no canal em que foi dada (prova do canal, ver [03](03-protocolo.md#prova-do-canal)), e não pode ser repassada do cabo para a rede |
| Página ou aplicativo que abre o app com um link | um computador que o celular não conhece só é conectado depois da pergunta com nome e endereço |
| Força bruta / abuso | 5 falhas por endereço → bloqueio de 60 s. É falha: prova errada, código mostrado e não aprovado, mensagem malformada e prazo vencido; não é: ocupado, versão diferente, celular não pareado, QR Code vencido, conexão que caiu antes disso ou defeito do computador. `127.0.0.1` nunca é bloqueado (é de todos os celulares por adb e de qualquer programa local; toda a faixa 127.0.0.0/8 conta como um só endereço). No máximo 60 conexões por minuto e endereço que terminem sem autenticar, por qualquer motivo: acima disso são recusadas antes do TLS, sem bloqueio, com uma linha no log; não contam a conexão que autentica nem a que fecha sem enviar nada (o app tenta todos os endereços e larga os mais lentos). No máximo 8 handshakes simultâneos (4 por endereço); com todos ocupados, o endereço que tem mais cede um, se ainda ficar com tantos quanto quem chega, e a única conexão de um endereço nunca é tirada; no máximo 4 pedidos pendentes (1 por endereço; o de um celular não é trocado a partir de outro endereço) e 10 códigos por minuto, contados à parte na rede e no cabo; handshake com prazo de 10 s; descoberta limitada a 20 respostas/s; comandos do app limitados a 20/s; mídia a 10/s |
| Mensagens malformadas | cabeçalho, versão, tipo por sentido e tamanho checados antes de ler o payload; JSON validado campo a campo (strings imprimíveis com limite, números em faixa, id do aparelho só hex e hífen) |
| Comandos remotos | lista explícita: menu, tema anterior/próximo, fechar, `set` só com chaves da lista `DEVICE_SETTABLE` validadas pelo esquema de configurações, mídia só `play_pause/next/previous/volume_up/volume_down/mute`. O celular não altera configurações globais nem fala com o polkit; nada é injetado no desktop |
| Segredo do QR vazando | 144 bits, uso único, 5 min; gerado pela janela e entregue ao serviço pelo spool root; nunca no status nem no log |
| Token no celular | Android Keystore (AES-GCM, chave não exportável) no Android 6+; no 5.x, armazenamento privado do app (limitação documentada); também se o Keystore do aparelho falhar, e o diagnóstico do app avisa; fora de backup e de cópia entre aparelhos |
| Token no computador | `paired.json` 0600 no `StateDirectory` (usuário dinâmico do serviço), nunca publicado |
| Serviço exposto à internet | rede **desligada por padrão**; com ela ligada, a unidade systemd ainda bloqueia endereços públicos |
| USB | o serviço só acessa celulares já em modo acessório (pedido pela sessão do usuário); o serial USB é guardado só como hash |
| Revogação | "Remover pareamento" apaga o token e derruba a conexão na hora (BYE `revoked`) |
| Identificadores sensíveis | o app usa um UUID aleatório por instalação (sem IMEI, serial, conta) |

Com o certificado já fixado, o app não envia nada antes de conferi-lo. Na primeira vez, o `HELLO` (nome,
modelo e id da instalação) vai antes da comparação dos códigos: um intermediário o lê, mas não pareia.

**O que resta com apps antigos:** um app sem a prova do canal continua conectando, e um computador falso no
cabo ainda pode repassar a resposta dele para o serviço pela rede e receber a tela enquanto durar a conexão.
O mesmo vale para o primeiro contato de um app recém-atualizado, se quem está no meio retirar a prova: o
serviço só passa a exigi-la depois de vê-la uma vez. Conectar pela rede uma vez com o app novo encerra isso.

**Limites aceitos em uma rede doméstica hostil:** três endereços gastam os 10 códigos por minuto (o QR Code e
o cabo continuam funcionando); quem conhece o id de um celular pode manter o pedido dele como ocupado por até
120 s (recusar o pedido na janela o libera); cerca de oito endereços ocupam todos os handshakes. No próprio
computador, um programa local pode ocupar as quatro conexões de `127.0.0.1` e deixar de fora os celulares por
adb, mas não os da rede nem os do cabo.

Um certificado danificado no computador é refeito, e os celulares pareados passam a recusá-lo: é
preciso esquecer o computador no app e parear de novo. Um `paired.json` ilegível é guardado como
`paired.json.damaged` e a lista recomeça vazia. O mesmo vale se só alguns celulares da lista ou o
`server.json` estiverem danificados: a cópia fica, os demais celulares continuam pareados, e o log avisa.

Sem servidores externos, sem nuvem, sem internet: tudo acontece na rede local ou no cabo.
Permissões do app: só rede (ver 06). Logs não contêm tokens, segredos nem provas.
