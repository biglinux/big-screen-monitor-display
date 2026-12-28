# 04 — Segurança, permissões e configurações

## Antes × depois

| Tema | 3.1.0 | 4.0.0 / 4.1.0 |
| --- | --- | --- |
| Usuário do serviço | `root` | `DynamicUser=yes` (usuário transitório sem privilégios) |
| Acesso aos painéis | udev `MODE="0666"` (qualquer processo local) | `0660`, grupo `big-screen-monitor` + `uaccess`, só para os IDs/seriais das famílias suportadas (4.1: o serviço saiu do grupo `uucp`) |
| Operações administrativas | sudoers `%wheel NOPASSWD` restart/enable/disable | Polkit + helper com verbos fixos (sudoers removido) |
| Configurações | serviço lia o **primeiro** `/home/*` | `/etc/big-screen-monitor-display/settings.json`, fonte única |
| Isolamento | `ProtectSystem=full`, `ProtectHome=read-only` | `ProtectSystem=strict`, `ProtectHome=read-only` (4.2.1; `yes` escondia as partições do `/home`), `DevicePolicy=closed`, filtro de syscalls, sem capabilities |

## Serviço sem root

`DynamicUser=yes` + `SupplementaryGroups=big-screen-monitor`. O grupo
`big-screen-monitor` vem de `usr/lib/sysusers.d/` e a regra udev o aplica
apenas aos nós dos painéis conhecidos (doc 14), inclusive as portas
seriais — por isso o serviço não precisa mais de `uucp` e não alcança
outras portas seriais. Dispositivos permitidos no cgroup:

- `char-usb_device`, `char-ttyACM` e `char-ttyUSB`: displays USB e seriais;
- `char-hidraw`: coolers DeepCool e o painel SmartMonitor;
- `char-nvidia-frontend` e `char-nvidia`: uso, temperatura e memória das placas
  NVIDIA com o driver proprietário (NVML).

Nos quatro primeiros o serviço só abre os nós com o grupo certo. O resto da
telemetria vem de `/proc` e `/sys`. O serviço não acessa o socket do Docker de
propósito (dar acesso ao Docker equivale a dar root); por isso o tema GKrellM
não conta contêineres. A música que ele mostra vem do agente de mídia da sessão.
Do mesmo agente vem o instante do último uso do computador, para o descanso de tela: nunca
teclas, posição do ponteiro ou janelas.

Validado na máquina real com uma unit de runtime equivalente (veja 09):
`Type=notify`, watchdog, filtro de syscalls e `DevicePolicy=closed`
funcionando com a AX206.

## Polkit no lugar do sudoers

`/usr/lib/big-screen-monitor-display/bsm-helper` (executado via `pkexec`):

| Verbo | Efeito |
| --- | --- |
| `apply-settings` | JSON pela entrada padrão (≤ 8 MiB), validado pelo esquema, gravado atomicamente. Com o membro `changes`, só essa parte é mesclada ao arquivo, sob trava; com `over_damage` também, o resto substitui um arquivo danificado; sem `changes`, o arquivo todo é substituído |
| `service start\|stop\|restart\|enable\|disable` | `systemctl` só para `big-screen-monitor-display.service` (`enable` usa `--now`) |
| `recover` | `systemctl kill --signal=SIGUSR1 --kill-whom=main` |
| `migrate` | importa uma única vez o arquivo da série 3.x (ver abaixo) e devolve os modos 0755 ao diretório das configurações e 0644 ao arquivo (nunca através de um link) |
| `import-wallpaper` | imagem PNG pela entrada padrão (≤ 8 MiB), só com a estrutura conferida, gravada na pasta `wallpapers` ao lado das configurações; devolve o identificador |
| `remove-wallpaper <id>` | apaga um papel de parede dessa pasta |
| `display-command` | JSON validado (≤ 4 KiB; ações `reconnect`, `pattern`, `identify`, `clear_pattern`, `calibrate`, `touch_test`, `quit_client`, `rest_test`, `rest_test_stop`, `android_pair_open`, `android_pair_close`, `android_approve`, `android_deny` e `android_revoke`) gravado no spool do serviço em execução; recusa link simbólico, cria com `O_EXCL\|O_NOFOLLOW` e só então dá o nome definitivo |

Nenhum argumento chega a um shell; o interpretador roda com `python3 -I`;
`pkexec` limpa o ambiente. A política tem cinco ações, com o prefixo
`br.com.biglinux.big-screen-monitor-display.`: `apply-settings`, `display-command`,
`import-wallpaper` e `remove-wallpaper`, uma para cada um desses verbos, e `manage`
para os outros. Todas pedem a senha de um administrador (`auth_admin_keep` na sessão
ativa, `auth_admin` nas demais); a regra `50-big-screen-monitor-display.rules` libera
sem senha **apenas** membros de `wheel` em sessão local ativa — o mesmo
alcance do sudoers anterior, mas restrito às operações validadas.

## Fonte única de configurações

- Caminho: `/etc/big-screen-monitor-display/settings.json` (0644, root).
- Validação (`bsmd/settings.py`): tipos, faixas e opções; chaves desconhecidas
  descartadas; valores inválidos voltam ao padrão **e são relatados**; arquivo
  corrompido nunca derruba o serviço.
- Gravação atômica: arquivo temporário + `fsync` + `rename`. O arquivo anterior
  fica, byte a byte, em `settings.json.bak`, ou em `settings.json.damaged` quando
  não é um objeto JSON. Um arquivo que não pôde ser aberto nunca é substituído: a
  gravação falha com o motivo.
- O serviço detecta mudanças por `stat` a cada 1 s e aplica **sem reiniciar**:
  brilho, tema, orientação, idioma e até o modelo do display (reabre o driver).
- Migração: na instalação/atualização, `bsm-helper migrate` copia o arquivo
  `~/.config/big-screen-monitor/settings.json` da série 3.x, convertendo valores
  legados (brilho 1–7, modelo "other"). Procura primeiro na conta que iniciou a
  operação (`PKEXEC_UID`, `SUDO_UID`), depois em `/root` e por fim nos
  administradores (grupos `wheel` e `sudo`, o mais recente antes); nunca na conta
  de outra pessoa, que assim escolheria o que o Polkit protege. Como o root lê um
  caminho que a conta controla, só serve um arquivo comum dela, de até 8 MiB, sem
  seguir link. Nunca sobrescreve um arquivo existente.
- Separação: configurações do dispositivo (`model`, `size`, `orientation`,
  `brightness`), da aplicação (tema, Brother Away, overlay, desempenho) e
  administrativas (habilitar/iniciar o serviço, via helper).

## Feedback ao aplicar

A janela grava via helper em segundo plano e mostra um *toast*
("Configurações aplicadas. O display será atualizado em instantes."), ou um
diálogo explicando a falha (autorização negada, helper ausente…). Som curto do
sistema opcional (`ui_sound_feedback`, desligado por padrão).

## Itens verificados

- `udevadm verify` nas regras (passa; o grupo só existe após o sysusers).
- `systemd-sysusers --dry-run` no arquivo de grupo.
- `xmllint` na política Polkit.
- `tests/test_helper.py`: verbos inválidos, JSON inválido, entrada grande,
  somente esta unit, `recover` com SIGUSR1, spool e papéis de parede.
- O arquivo sudoers foi removido do pacote; não há regra `NOPASSWD: ALL`.
