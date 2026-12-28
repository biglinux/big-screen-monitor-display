# 02 — Relógio e rodapé

```text
bsmd/segmentcrew/
├── plan.py      algarismos, plano da troca e pose de cada trabalhador (só aritmética)
├── scene.py     onde o relógio cabe em cada painel, e o desenho
├── __init__.py  o tema: tempo, cache, rodapé, próximo quadro
└── LICENSE      texto MIT e "Copyright (c) 2026 SegmentCrew contributors"
bsmd/bigmedia/
├── surface.py   o que o player e outras cenas com as skins dele têm em comum
└── strip.py     a faixa de telemetria sozinha
```

![A troca de 20:59 para 21:00 em nove instantes](../images/segmentcrew/troca-de-minuto.png)

[Clipe da mesma troca](../images/segmentcrew/troca-de-minuto.webp) (20 s, com sensores
de exemplo).

## Um minuto

Um quadro é função da hora: nada é guardado entre quadros além do plano da troca em
curso. Um quadro atrasado mostra o instante certo, e uma mudança do relógio do sistema
não deixa sobras.

| Segundo | O que acontece |
| --- | --- |
| 42 | o plano da próxima troca é calculado uma vez |
| 47 a 51 | a equipe entra (trocas com muitas barras começam mais cedo) |
| até 60 | escadas, barras retiradas, entregues e encaixadas |
| 0 | o minuto novo está completo |
| 0 a 7 | a equipe recolhe as escadas e sai em fila |
| resto | relógio parado: só o separador pisca, e a faixa muda com os sensores |

Quem abre o relógio no meio de uma troca vê a hora na mesma hora; a equipe trabalha na
troca seguinte. Enquanto os algarismos estão incompletos, a hora aparece em texto
pequeno se a faixa não a mostrar.

## Tamanhos

`scene.arrange()` escolhe uma linha (HH:MM) ou duas (HH sobre MM) conforme a proporção
do painel. Tudo é desenhado no tamanho do painel, sem esticar a cena de 320×240. Em
painel redondo o relógio usa o disco inteiro e a faixa fica na área segura.

## A faixa

É a do Big Media Player: mesma skin, cores, itens e ordem escolhidos no player. Duas
escolhas dele não valem aqui: a posição (é sempre embaixo) e quando mostrar (é sempre
visível). Em telas minúsculas, onde o player não tem faixa, ficam as cores da skin
numa faixa simples. Os testes comparam o recorte com o do player em skins clássicas e
modernas.

O fundo da faixa só é refeito quando a aparência muda, e os números, quando um deles
muda. Sem mudança, o mesmo objeto é devolvido.

## Configurações

| Chave | Padrão | Efeito |
| --- | --- | --- |
| `sc_hours` | `24` | 24 horas, ou 12 com AM/PM |
| `sc_colon` | `blink` | separador piscando ou fixo |
| `sc_reduced_motion` | desligado | os algarismos trocam sem a equipe |
| `sc_footer` | ligado | a faixa de informações |
| `sc_footer_clock` | ligado | a hora também dentro da faixa |
| `sc_burn_in` | ligado | move a imagem um ou dois pixels a cada 5 minutos, nunca durante a troca |

## Ver uma troca sem esperar

```bash
./run-local.sh --render segmentcrew --size 480x320 --at 57 --out relogio.png
```

`--at` é o segundo de 20:59. Na janela, o botão **Ver troca de minuto** faz o mesmo na
prévia.

## SmartMonitor e coolers

O SmartMonitor recebe números, não quadros: com o SegmentCrew escolhido ele mostra o
painel próprio dele, e a janela diz isso. Nos coolers DeepCool o tema mantém os números
da CPU.
