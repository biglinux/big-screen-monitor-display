# 04 — Validação

O que foi verificado, onde, e o que falta ver num aparelho. As medições são de um
desktop com 16 threads e servem para comparar versões, não como promessa para outra
máquina.

## Onde cada coisa foi provada

| Item | Aparelho real | Simulador ou compositor real | Só testes ou leitura |
| --- | --- | --- | --- |
| Relógio, troca de minuto, tamanhos e tela redonda | não | sim | |
| Descanso, volta e brilho | não | sim, processo do serviço com painéis simulados | |
| Detecção em Wayland (`ext-idle-notify-v1`) | | KWin, labwc e wlmaker, em sessões ocultas | |
| Detecção em X11 | | Xvfb, com o XSync do servidor | Window Maker |
| Detecção no GNOME | | não | sim, com um `IdleMonitor` substituto no D-Bus |
| Janela (teclado, leitor de tela, tema claro e escuro, largura estreita) | | sim, em sessão oculta | |
| AX206, Turing, Android, FOSTON, SmartMonitor | não | | bytes comparados pelos testes de cada driver |
| Suspender e voltar | não | | sim, com o sinal do logind simulado |

Nenhum aparelho físico foi usado: um simulador não aprova hardware.

## Coreografia

Os planos e as poses foram comparados com o C++ original compilado no computador, para
as 1.440 trocas de um dia: 1.440 planos e 168.167 poses, nenhuma diferença além da
descrita em [01](01-diagnostico.md#divergências-do-que-se-supunha).
`tests/test_segmentcrew.py` guarda as propriedades: todas as trocas do dia terminam no
algarismo certo no segundo zero, em 12 e 24 horas.

![Nove instantes da troca](../images/segmentcrew/troca-de-minuto.png)

## Faixa do rodapé

| Comparação | Resultado |
| --- | --- |
| Big Media Player antes e depois de extrair a superfície comum | 0 de 180 quadros diferentes |
| Faixa do relógio e faixa do player, 15 skins lado a lado | iguais |
| Recorte exato, em teste, com skins clássicas e modernas | igual em 6 skins |

## Descanso de tela

Cenário principal, com relógio controlado: um display com Kojiro a 70 % e descanso em 5
minutos, outro com Big Media Player a 45 % sem descanso; o último uso é às 20:54:30.

| Hora | Display A | Display B |
| --- | --- | --- |
| 20:59:29 | Kojiro, 70 % | Big Media Player, 45 % |
| 20:59:30 | relógio, começa a reduzir | sem mudança |
| 20:59:45 | relógio, 40 % | sem mudança |
| 21:00:00 | relógio, 10 % | sem mudança |
| toque em A | Kojiro, 70 %, sem acionar nada | sem mudança |

Também cobertos: todos os temas, prazos diferentes, música, toque durante a redução,
agente que para, mensagem atrasada, escolha nova, relógio que falha, reconexão, padrão de
teste, parada do serviço, painel sem níveis de luz e cem ciclos seguidos.

## Volta ao tema

Tempo do aviso de uso, pelo socket real, até o primeiro quadro do tema entregue ao
painel. A meta era p95 abaixo de 250 ms.

| Tema e momento | Ciclos | p50 | p95 | Máximo |
| --- | ---: | ---: | ---: | ---: |
| Kojiro, relógio parado | 120 | 4,5 ms | 11,7 ms | 13,6 ms |
| Kojiro, durante a troca de minuto | 842 | 7,6 ms | 11,9 ms | 20,0 ms |
| Padrão, durante a troca | 86 | 7,6 ms | 9,3 ms | 10,8 ms |
| Big Media Player, durante a troca | 120 | 3,7 ms | 4,5 ms | 5,1 ms |
| Kojiro, painel que leva 120 ms por quadro | 60 | 124,6 ms | 130,1 ms | 221,9 ms |

O brilho normal é pedido em menos de 1 ms (p95). Num painel lento o que se espera é o fim
do quadro que já estava indo.

## Custo

Desenho de um quadro, p50 / p95. O SegmentCrew é medido durante a troca, o pior caso.

| Tamanho | Padrão | Big Media Player | SegmentCrew |
| --- | ---: | ---: | ---: |
| 320×240 | 7,6 / 8,4 ms | 2,2 / 3,3 ms | 1,0 / 2,0 ms |
| 800×480 | 8,4 / 9,6 ms | 2,3 / 3,4 ms | 1,3 / 2,5 ms |

Processo do serviço com dois painéis simulados (480×320 e 320×240), por 60 s:

| Tema | CPU de um núcleo | Quadros | Memória (PSS) | Threads |
| --- | ---: | ---: | ---: | ---: |
| Padrão | 3,2 % | 120 | 48 MB | |
| Big Media Player | 2,3 % | 118 | | 8 |
| SegmentCrew | 2,0 % | 282 | 50 MB | 7 |
| SegmentCrew, movimento reduzido | 1,3 % | 120 | | |

Em 842 ciclos seguidos de descanso e volta (7 minutos), a memória residente subiu de 87 para
96 MB nos primeiros 240, com os caches dos dois temas, e ficou em 96 MB até o fim. Threads: 7,
sempre. Descritores: 14 a 15. Nenhum incidente.

## Verificações

| Verificação | Resultado |
| --- | --- |
| Testes sem tela | 2.862 passam; os 26 que abrem a janela precisam de uma tela |
| Testes da janela, em sessão gráfica oculta | 38 de 38 |
| Cobertura (piso do CI: 68 %) | 79 % no total; relógio, faixa e `rest.py` entre 99 e 100 %, `presence.py` 93 % |
| `ruff check`, `shellcheck`, `git diff --check` | sem achados |
| `msgfmt --check` | 28 catálogos completos, 1.875 textos cada |
| Acessibilidade da página Descanso de tela | 17 controles com nome e alcançáveis pelo teclado; nenhum erro ou aviso |
| Instalação com `--destdir`, de uma cópia sem `docs/` | desenha os 8 tamanhos e roda 3 painéis simulados, sem rede e sem acesso à pasta pessoal |

## Como repetir

```bash
./run-local.sh --render segmentcrew --size 480x320 --at 57 --out relogio.png
./run-local.sh --benchmark --bench-themes standard big_media_player segmentcrew --bench-sizes 320x240 800x480 --frames 60
./run-local.sh --simulate 480x320,80x160,480x480:round --snapshot simulador.png
QT_QPA_PLATFORM=offscreen python -m pytest -q tests
```

O simulador roda até Ctrl+C. Os testes da janela precisam de uma tela; sem ela são
pulados ou falham ao abrir o GTK.

## Falta ver num aparelho

- A redução de luz em cada família de painel: o tamanho dos degraus muda (o AX206 tem 8).
- A cor e a legibilidade a 10 % de brilho.
- O descanso atravessando uma suspensão real.
- O GNOME real.
- A leitura das traduções por falantes nativos, sobretudo islandês, estoniano, hebraico e
  finlandês.
