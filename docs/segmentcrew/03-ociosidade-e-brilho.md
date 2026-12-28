# 03 — Ociosidade e brilho

```text
Área de trabalho                        Serviço do display
┌───────────────────────────┐           ┌──────────────────────────────────────────┐
│ ext-idle-notify-v1        │           │ media/hub.py   último aviso por usuário  │
│ XSync IDLETIME (X11)      │  socket   │        │ "sem uso desde T"               │
│ IdleMonitor (GNOME)       │   Unix    │        ▼                                 │
│        ▼                  │ ────────► │ rest.py        um Rest por display       │
│ presence.py (agente)      │           │        ├─► relógio no lugar do tema      │
└───────────────────────────┘           │        └─► nível de brilho deste instante│
                                        └──────────────────────────────────────────┘
```

## Quem diz que ninguém usa o computador

O agente da sessão (`main.py --media-agent`, o mesmo do Big Media Player) pede à área
de trabalho que avise. Nada é consultado por tempo e nenhum dispositivo de entrada é
lido. A única informação que existe, e que vai para o serviço, é o instante do último
uso: nenhuma tecla, posição do ponteiro ou nome de janela.

| Ambiente | Fonte | Observação |
| --- | --- | --- |
| Wayland (KDE Plasma, compositores wlroots e outros) | `ext-idle-notify-v1` | na versão 1 do protocolo, um vídeo que impede o bloqueio também segura o descanso; na versão 2 só conta a entrada |
| X11 | contador `IDLETIME` do XSync | só conta a entrada |
| GNOME | `org.gnome.Mutter.IdleMonitor` | só conta a entrada |
| Outro | nenhuma | o Diagnóstico explica; o teste manual funciona |

O aviso pedido é o do menor prazo entre os displays. Prazos maiores não precisam de
outro: o instante do último uso continua valendo até a volta.

O serviço só ouve o usuário ativo, na sessão ativa. Um "em uso" não expira. Um "sem uso"
expira em 45 s se o agente parar de confirmá-lo: agente travado devolve o tema em vez de
prender o descanso. Na suspensão a contagem recomeça ao acordar.

## Estados

`bsmd/rest.py` tem uma classe por display, sem thread, timer nem dispositivo próprios:
cada passo recebe a hora e responde.

```text
normal ──prazo──► entrando ──tempo da redução──► descansando
   ▲                 │                               │
   └── voltando ◄────┴──────── qualquer uso ─────────┘
```

- **Brilho:** é função do tempo desde o começo do descanso. Não há fila de comandos, e a
  volta não desfaz nada: pede o nível normal. O mesmo degrau do hardware não é enviado
  duas vezes. O brilho final nunca passa do brilho do display.
- **Volta:** a caixa de quadros começa outra geração. Um quadro do relógio que termine
  de ser desenhado depois disso é recusado. O tema continua carregado durante o descanso
  e volta como estava.
- **Toque:** o gesto que acorda o display é consumido inteiro, do dedo que desce ao dedo
  que sobe. Não aciona nenhum botão.
- **Escolha nova:** mudar o tema ou o brilho do display encerra o descanso.
- **Falha:** se o relógio não puder ser desenhado, o tema volta, o incidente é registrado
  e o prazo recomeça.
- **Desconexão:** a sessão que volta durante a ausência retoma o descanso no ponto certo.
- **Parar o serviço:** o display fica com o brilho normal.

## O que cada tipo de painel faz

| Painel | Descanso |
| --- | --- |
| Com níveis de luz (AX206, Turing, Android e outros) | relógio e luz reduzida |
| Sem níveis, ou que só liga e desliga | relógio com a imagem escurecida; a janela avisa que é simulado e não economiza energia |
| SmartMonitor | mantém a imagem e reduz a luz: outra imagem exigiria regravar e reiniciar o painel |
| Coolers DeepCool | não descansam |

O brilho do monitor principal, o bloqueio, a suspensão e as políticas de energia da área
de trabalho não são consultados nem alterados.

## Privacidade

O relógio mostra a hora e a faixa de telemetria. Não mostra música, capa, nome de
usuário nem de arquivo, então serve também com a sessão bloqueada.

## Configurações

Valem para todos os displays, e cada um pode ter as suas.

| Chave | Padrão | Valores |
| --- | --- | --- |
| `rest_enabled` | ligado | ligado, desligado |
| `rest_after` | 5 | 1 a 240 minutos |
| `rest_dim` | `gradual` | `keep`, `instant`, `gradual` |
| `rest_brightness` | 10 | 1 a 100 % |
| `rest_ramp` | 30 | 1 a 300 segundos |
| `rest_keep_playing` | desligado | mantém o tema enquanto um player toca |

**Atualização:** um arquivo de configurações sem `rest_enabled` é lido como desligado.
Quem nunca salvou nada recebe, ao atualizar o pacote, um arquivo gravado antes da
troca de versão, com o mesmo efeito. Só instalações novas começam com o descanso
ligado.

## Teste no display

`rest_test` e `rest_test_stop` passam pelo assistente Polkit, como os outros testes. O
teste dura 75 s, para caber uma troca de minuto. Termina com toque, com **Parar** ou
sozinho; mexer no mouse não o encerra, senão ele acabaria no próprio clique.

## Onde ver

`main.py --status` traz `presence` (fonte, motivo, em uso ou não) e, em cada display,
`rest` (fase, brilho do instante, tipo de redução, tempo da última volta). A página
**Diagnóstico** diz o mesmo em texto.
