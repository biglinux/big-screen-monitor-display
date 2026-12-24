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
| `0x02 AUTH` | app→PC | JSON: proof = HMAC(token, "bsmd-auth-v1", nonce_pc, nonce_app, device_id) |
| `0x03 PAIR` | app→PC | JSON: `{"method":"ticket","ticket","proof"}` (HMAC com o segredo do QR) ou `{"method":"confirm","reveal"}` (o nonce do código do app) |
| `0x04 VIEW` | app→PC | JSON {w,h}: a área mudou (rotação, janela) |
| `0x05 PRESENTED` | app→PC | u32 quadro, u16 ms de decodificação, u16 fila |
| `0x06 TOUCH` | app→PC | u8 tipo (1 down, 2 move, 3 up, 4 cancel), u8 ponteiro, u16 x, u16 y, u16 0, u32 ms — em coordenadas do quadro |
| `0x07 COMMAND` | app→PC | JSON `cmd` ∈ {menu, theme_next, theme_prev, close_overlay, set, media}; `set` só com chaves da lista `DEVICE_SETTABLE` |
| `0x08 STATS` | app→PC | JSON: fps, decode_ms, uptime_s… |
| `0x09/0x0A PING/PONG` | ambos | u32 token |
| `0x0B BYE` | ambos | JSON {reason} |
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
3. `WELCOME` (token só no pareamento) ou `REJECT`.
4. `CONFIG`, depois `RECT…` + `PRESENT` por quadro; o app compõe num buffer e só mostra no `PRESENT`.
5. PING a cada 5 s de silêncio (app) e 15 s sem quadro (PC); 20 s sem nada → reconexão.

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

## Versões diferentes

Os campos do código e da prova são adições ao BSDP v1:

| App | PC | Já pareado | QR Code | Código de 6 dígitos |
|---|---|---|---|---|
| antigo | novo | conecta | pareia | recusado (`version`): "Atualize os dois" |
| novo | antigo | conecta | pareia | recusado no app: atualizar o PC ou usar o QR Code |

Um celular pareado pelo cabo com um app antigo não guardou a impressão digital do certificado. Com os
dois lados novos, conectar pelo cabo basta para guardá-la; sem isso, ele confirma uma vez, com os
códigos, na primeira conexão pela rede.

Mensagens desconhecidas de versões novas são ignoradas pelo app; versão de protocolo diferente → `REJECT version`.
