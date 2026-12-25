# 16 — Benchmarks do Universal Display Engine

Ferramenta: `python3 main.py --benchmark [--bench-sizes 160x80 480x320 …]
[--bench-themes standard …] [--frames N] [--json]`. Mede nesta máquina o
custo de render de cada tema, conversão de pixels (RGB565, BGRA, PNG/JPEG,
cabeçalho DES) e a fração do quadro que muda de um desenho para o seguinte.
Os desenhos seguem o ritmo do tema (um por segundo nos temas de painel, oito
no Brother Away) com a telemetria coletada a cada segundo, por isso a medição
completa leva cerca de meio minuto. Os tempos de link são **estimativas** a
partir da vazão (Turing rev. A 190 KB/s, medidos em um 480×320; demais seriais
~1 MB/s; AX206 6,7 MB/s, medido na 4.0; Turing USB 8 MB/s) e não incluem a
decodificação no painel — só hardware real confirma.

Máquina: x86_64, Python 3.14.10, três execuções de 9 quadros por tema com a
máquina em uso, 2026-12-25. Os tempos são a menor das três medianas; as
frações, a média das três.

## Render por tema (mediana, ms)

| Tamanho | Padrão | GKrellM | Planet | Comp. Antigo | Brother Away |
| --- | --- | --- | --- | --- | --- |
| 160×80 (layout compacto) | 1,2 | 1,2 | 1,2 | 1,2 | 2,0 |
| 480×320 | 6,9 | 6,4 | 10,0 | 7,3 | 4,1 |
| 480×480 | 7,4 | 7,3 | 11,3 | 9,0 | 4,4 |
| 800×480 | 8,3 | 7,4 | 6,2 | 5,8 | 5,0 |
| 1024×600 | 9,6 | 8,1 | 24,5 | 6,0 | 5,2 |
| 1280×720 | 10,9 | 8,7 | 33,4 | 6,7 | 6,1 |
| 1920×480 | 9,2 | 8,7 | 6,4 | 6,3 | 5,8 |

O primeiro quadro do tema Padrão custa 70 a 90 ms (carregamento do logotipo da
distribuição); depois fica em cache.

## Parte do quadro que muda de um desenho para o seguinte

| Tamanho | Padrão | GKrellM | Planet | Comp. Antigo | Brother Away |
| --- | --- | --- | --- | --- | --- |
| 160×80 (layout compacto) | 5% | 5% | 7% | 6% | 33% |
| 480×320 | 12% | 10% | 6% | 9% | 9% |
| 480×480 | 7% | 8% | 4% | 11% | 10% |
| 800×480 | 8% | 6% | 3% | 7% | 8% |
| 1024×600 | 7% | 5% | 3% | 6% | 9% |
| 1280×720 | 6% | 4% | 2% | 6% | 15% |
| 1920×480 | 5% | 4% | 2% | 5% | 14% |

Nos temas de painel isso é por segundo; no Brother Away, a cada 1/8 de segundo.
Os retângulos são os que o Turing rev. A recebe, recortados ao pixel.

## Codificação (ms) e tamanho do quadro inteiro

| Tamanho | RGB565 | BGRA | PNG/JPEG | bytes RGB565 | bytes PNG |
| --- | --- | --- | --- | --- | --- |
| 160×80 | 0,1 | 0,1 | 0,5 | 25 600 | 9 520 |
| 480×320 | 0,3 | 0,8 | 2,6 | 307 200 | 24 039 |
| 800×480 | 0,8 | 2,3 | 5,5 | 768 000 | 36 553 |
| 1280×720 | 2,5 | 5,6 | 12,3 | 1 843 200 | 58 992 |
| 1920×480 | 2,5 | 6,6 | 12,5 | 1 843 200 | 47 889 |

Cabeçalho DES do Turing USB: 0,03 ms com `python-cryptography`; ~10 ms com o
DES em Python puro (fallback).

## Quadro inteiro estimado por link

| Tamanho | Turing rev. A | WeAct, Kipye | Serial BGRA (rev. C) | AX206 | Turing USB (PNG)* |
| --- | --- | --- | --- | --- | --- |
| 160×80 | 135 ms | 26 ms | 51 ms | 4 ms | 1 ms |
| 480×320 | 1,6 s (medido) | 307 ms | 614 ms | 46 ms | 3 ms |
| 800×480 | 4,0 s | 768 ms | 1,5 s | 115 ms (medido) | 5 ms |
| 1920×480 | 9,7 s | 1,8 s | 3,7 s | — | 6 ms |

\* sem o tempo de decodificação do painel, desconhecido sem hardware.

## Consequências aplicadas

- As atualizações parciais são o que viabiliza painéis seriais: com os
  temas de painel mudando 6 a 12% do quadro por segundo, um 480×320 serial
  envia 17 a 36 KB por quadro em vez de 300 KB. No Turing rev. A isso ocupa o
  link por 90 a 190 ms a cada segundo, contra 1,6 s do quadro inteiro.
- O Brother Away muda 9% de um 480×320 a cada quadro, cerca de 145 ms nesse
  link: com o limite de 60% de ocupação do perfil automático, a conta dá uns
  4 quadros por segundo.
- O perfil automático limita o teto por família: rev. C 4 fps (cada parcial
  espera status), Turing USB 6 fps, XuanFang 6 fps (pausa de 50 ms por
  bitmap); além disso mantém o pipeline abaixo de ~60% de ocupação medindo
  render + transferência reais.
- O perfil "Fluido" continua disponível para quem quer animação mais suave
  em links rápidos.

## Medição em hardware real (AX206 800×480, versão 4.1 no código-fonte)

| Métrica | Valor |
| --- | --- |
| Estado | healthy, Brother Away |
| FPS entregue | 6,4–8,3 |
| Transferência média | 16 ms |
| CPU do processo | 5,5% de um núcleo |
| RSS | 90 MB (inclui o módulo de descoberta e a cena) |
| Reconexão após desautorizar/reautorizar o USB | ~2 s depois do retorno do dispositivo |
| Padrão de teste via spool | exibido e removido no tempo pedido (10 s) |
