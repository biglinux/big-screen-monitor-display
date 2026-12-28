# 01 — Diagnóstico

O que existia no Big Screen Monitor Display (BSMD) e no SegmentCrew antes deste
trabalho, e o que cada achado decidiu. O uso está no
[guia do usuário](05-guia-do-usuario.md).

## O que se queria

1. **Tema SegmentCrew:** um relógio HH:MM grande cujos algarismos são desmontados e
   remontados por trabalhadores a cada minuto, com a faixa de telemetria do Big
   Media Player no rodapé.
2. **Descanso de tela:** depois de um tempo sem uso do computador, qualquer tema
   gráfico dá lugar ao mesmo relógio, com menos brilho, e volta no primeiro uso.

## SegmentCrew, a origem

Firmware C++ para um ESP32 com painel de 320×240 (licença MIT, revisão `5e6a9a1`
de [ruscher/SegmentCrew](https://github.com/ruscher/SegmentCrew)).

| Arquivo da origem | O que tem | Destino no BSMD |
| --- | --- | --- |
| `include/Segments.hpp` | segmentos de cada algarismo, tempos da montagem | `bsmd/segmentcrew/plan.py` |
| `include/Crew.hpp` | planos, papéis e poses dos trabalhadores | `bsmd/segmentcrew/plan.py` |
| `src/crew.cpp` | desenho de barras, escadas, trabalhadores e chão | `bsmd/segmentcrew/scene.py` |
| `include/ClockFace.hpp`, `Readout.hpp` | relógio pequeno do cabeçalho, ícone de Wi-Fi | não vieram: a faixa do rodapé já traz a hora |
| `src/Network.hpp`, `PhoneSetup.hpp`, `tools/wifi_config.py` | rede do ESP32 | não vieram e não foram lidos |

## BSMD, o que já servia

| Achado | Consequência |
| --- | --- |
| O tema recebe o tamanho lógico e devolve uma imagem; rotação, envio e retângulos alterados são do runtime | o relógio é só mais um tema em `bsmd/themes.py` |
| A faixa do Big Media Player era desenhada por métodos da classe do player | a superfície comum foi para `bsmd/bigmedia/surface.py`; o player e o relógio usam a mesma |
| Cada display tem sessão, thread de desenho e thread de transporte próprias | o descanso é um estado por sessão, não um segundo serviço |
| `FrameMailbox` guarda só o quadro mais novo | um quadro do relógio pronto depois da volta ainda poderia chegar: a caixa ganhou gerações |
| O serviço roda isolado, sem acesso à sessão gráfica | quem sabe do uso do computador é o agente da sessão, que já existia para a mídia |
| O SmartMonitor grava uma imagem no painel e reinicia para trocá-la | nele o descanso só reduz a luz |
| Os coolers DeepCool mostram números, sem imagem nem luz regulável | ficam como estão |

## Divergências do que se supunha

- A faixa do player não era um componente separado: foi preciso extraí-la antes de
  usá-la.
- A coreografia original retira algumas barras exatamente no segundo zero. No BSMD
  elas saem 0,7 s antes, para que o minuto novo apareça completo no segundo zero.
- Nem todo painel com controle de brilho tem níveis: alguns só ligam e desligam a
  luz. Neles o descanso escurece a imagem.

## Defeitos anteriores, fora deste trabalho

- `.github/workflows/install.yml` tem achados do `zizmor` (imagens de contêiner sem
  versão fixa, entre outros). A lista de temas que esse workflow desenha não inclui o
  SegmentCrew enquanto eles não forem resolvidos.
