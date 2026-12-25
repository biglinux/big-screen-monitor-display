# 03 — BSDP v1 (Big Screen Display Protocol)

Fontes da verdade: `bsmd/displays/android/protocol.py` e `android/.../Bsdp.kt`.
`tests/data/bsdp-vectors.json` (gerado pelos testes Python, conferido pelo JUnit no CI) mantém os
dois iguais byte a byte.

## Enquadramento

`"BS"` · u8 versão (1) · u8 tipo · u32 tamanho do payload (big endian) · payload.
Fluxos confiáveis (TCP, USB bulk): cabeçalho inválido encerra a conexão (sem ressincronização).
Limites: 64 KiB por mensagem vinda do app, 8 MiB vinda do PC, JSON ≤ 64 KiB, tipos aceitos por sentido.

## Mensagens

| Tipo | Sentido | Payload |
|---|---|---|
| `0x01 HELLO` | app→PC | JSON: proto, device_id, name, model, manufacturer, android, sdk, app_version, screen{w,h}, view{w,h}, density, formats[], touch, brightness, transport, nonce, commit (compromisso com o nonce do código, abaixo) |
| `0x02 AUTH` | app→PC | JSON: proof = HMAC(token, "bsmd-auth-v1", nonce_pc, nonce_app, device_id); channel (prova do canal, abaixo) |
| `0x03 PAIR` | app→PC | JSON: `{"method":"ticket","ticket","proof"}` (HMAC com o segredo do QR) ou `{"method":"confirm","reveal"}` (o nonce do código do app) |
| `0x04 VIEW` | app→PC | JSON {w,h}: a área mudou (rotação, janela) |
| `0x05 PRESENTED` | app→PC | u32 quadro, u16 ms de decodificação, u16 fila |
| `0x06 TOUCH` | app→PC | u8 tipo (1 down, 2 move, 3 up, 4 cancel), u8 ponteiro, u16 x, u16 y, u16 0, u32 ms — em coordenadas do quadro |
| `0x07 COMMAND` | app→PC | JSON `cmd` ∈ {menu, theme_next, theme_prev, close_overlay, set, media}; `set` só com chaves da lista `DEVICE_SETTABLE` |
| `0x08 STATS` | app→PC | JSON: fps, decode_ms, uptime_s… |
| `0x09/0x0A PING/PONG` | ambos | u32 token |
| `0x0B BYE` | ambos | JSON {reason}; `cancelled` (app→PC): a sessão terminou no celular com o código ainda na tela |
| `0x41 CHALLENGE` | PC→app | JSON: server_id, name, nonce, need ("auth"/"pair"), pairing, fp, sas_commit (compromisso com o nonce do código do PC) |
| `0x42 PAIR_WAIT` | PC→app | JSON: code (6 dígitos), timeout, sas_nonce (o nonce do código do PC) |
| `0x43 WELCOME` | PC→app | JSON: display_id, server_id, name, addresses (endereços IPv4 da rede local e da VPN em que o serviço escuta, os melhores primeiro; ausente sem "Conectar pela rede"); fp (impressão digital do certificado); proof (prova de que o PC conhece o token que o app já tinha); token só ao parear |
| `0x44 REJECT` | PC→app | JSON: reason (version, unknown_device, auth_failed, denied, expired, busy, rate_limited, revoked, disabled, replaced) |
| `0x45 CONFIG` | PC→app | JSON: orientation (landscape/portrait/reverse_*/auto), keep_screen_on, burn_in, touch, touch_media, theme, quality, profile, resolution, canvas |
| `0x50 RECT` | PC→app | u16 x,y,w,h, u16 largura/altura do quadro, u8 formato (0 fill RGB, 1 RGB+zlib, 2 JPEG, 3 PNG, 4 WebP), u8 0, dados |
| `0x51 PRESENT` | PC→app | u32 quadro, u16 largura, u16 altura |
| `0x52 BRIGHTNESS` | PC→app | u8 % (o app aplica só na própria janela) |

## Sessão

1. `HELLO` → `CHALLENGE` (aparelho conhecido: `need=auth`).
2. `AUTH`, ou `PAIR` (ticket do QR, ou confirmação: `PAIR_WAIT` com o código; o app confere o
   compromisso do PC e o código calculado com o certificado que **ele** viu, e aborta se não baterem).
   O app só guarda o token e só desenha depois que a pessoa confirma no celular que os códigos são
   iguais. Se o computador permite antes, o `WELCOME` espera na memória; sem o toque em 130 s, a
   conexão termina e nada é guardado. Se a pessoa cancela, volta ou sai do app (apagar a tela
   conta), o app manda `BYE cancelled`: como primeira mensagem depois do `WELCOME`, na mesma conexão, ele
   desfaz o pareamento no PC e devolve o anterior.
   Depois de uns 12 s sem resposta do celular o PC já encerrou a conexão, e o pareamento fica na lista.
3. `WELCOME` (token só no pareamento) ou `REJECT` (`busy`: o pedido deste celular está aberto em outro
   endereço, ou já há pedidos demais; `rate_limited`: códigos demais no último minuto).
4. `CONFIG`, depois `RECT…` + `PRESENT` por quadro; o app compõe num buffer e só mostra no `PRESENT`.
5. PING a cada 5 s de silêncio (app) e 15 s sem quadro (PC); 20 s sem nada → reconexão.

Uma conexão começa por `HELLO`. Qualquer outra mensagem antes dele recebe `BYE closed`: é um app que não
soube, no cabo, que o serviço reiniciou, e assim conecta de novo.

No acessório USB, o PC responde ao `BYE` do app com outro `BYE`: a leitura do app só termina quando
chegam dados, e sem isso o Android não abre o acessório de novo.

## Código de confirmação

Cada lado sorteia um nonce de 32 bytes só para o código e manda antes o compromisso
`SHA256("bsmd-commit-v1" + nonce)`: o app no `HELLO`, o PC no `CHALLENGE`. O app revela o seu no
`PAIR`; o PC confere, calcula o código e só então revela o dele no `PAIR_WAIT`. O código são os 4
primeiros bytes, módulo 1 000 000, de `SHA256("bsmd-sas-v2" + partes)`, cada parte precedida do
tamanho (u32): certificado, nonce do PC, nonce do app, id do aparelho, nonce do código do app, nonce
do código do PC. Quem está no meio precisa se comprometer antes de ver o nonce do outro lado: tem
uma chance em um milhão por tentativa, em vez de procurar nonces até os dois códigos coincidirem.

## Prova do PC

`proof` = HMAC(token anterior, "bsmd-welcome-v1", nonce_pc, nonce_app, device_id, token novo em
base64url ou vazio, fp em base64url). No cabo não há certificado para conferir: só com essa prova o
app troca o token ou a impressão digital que já guardava.

## Prova do canal

`channel` = HMAC(token, "bsmd-channel-v1", nonce_pc, nonce_app, device_id, impressão digital que o app
viu, em 32 bytes; vazia no cabo). O PC refaz a conta com o certificado do seu próprio canal:
uma resposta colhida no cabo não serve na rede, nem o contrário. O PC anota em `paired.json`
(`channel_proof`) que o celular envia a prova, ao parear com um app que tem o compromisso ou no
primeiro `AUTH` com ela; daí em diante, um `AUTH` sem ela é recusado (`auth_failed`).

## Versões diferentes

Os campos do código e das provas são adições ao BSDP v1:

| App | PC | Já pareado | QR Code | Código de 6 dígitos |
|---|---|---|---|---|
| antigo | novo | conecta | pareia | recusado (`version`): "Atualize os dois" |
| novo | antigo | conecta | pareia | recusado no app: atualizar o PC ou usar o QR Code |

Um celular pareado pelo cabo com um app antigo não guardou a impressão digital do certificado. Com os
dois lados novos, conectar pelo cabo basta para guardá-la; sem isso, ele confirma uma vez, com os
códigos, na primeira conexão pela rede.

Com o app novo e o PC antigo, esse celular continua no cabo, mas é recusado na rede: a conexão direta
pede para atualizar o PC (`old_computer`), e um QR Code não muda isso, porque o PC antigo não tem como
provar que conhece o token. Atualizar o PC resolve; esquecer o computador no app e ler o QR Code também.

Voltar a um app antigo depois que o novo já conectou exige parear de novo: falta a prova do canal.

Mensagens desconhecidas de versões novas são ignoradas pelo app; versão de protocolo diferente → `REJECT version`.
