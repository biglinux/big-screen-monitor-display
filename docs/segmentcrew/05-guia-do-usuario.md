# 05 — Guia do usuário

## Usar o relógio como tema

1. Abra **Big Screen Monitor Display** e entre em **Galeria de Temas**.
2. Escolha **SegmentCrew**. **Ver troca de minuto** mostra a equipe trabalhando, sem
   esperar.
3. Escolha 12 ou 24 horas e, se quiser, esconda a faixa de informações. Em **Mais
   opções** ficam o separador, a redução de movimento e a proteção da tela.
4. Clique em **Aplicar**.

Para usar só em um display, escolha o tema em **Meus Displays**, na página dele.

A faixa de baixo usa a skin e os itens escolhidos no **Big Media Player**.

## Usar o relógio como descanso de tela

1. Entre em **Descanso de tela**.
2. Ligue **Descansar quando ninguém usa o computador**.
3. Em **Iniciar após**, escolha o tempo sem teclado, mouse ou toque.
4. Escolha como o brilho cai e o **Brilho final**.
5. Clique em **Aplicar** e depois em **Testar no display** para ver no aparelho. O teste
   dura pouco mais de um minuto.

Ao mexer no mouse, no teclado ou no display, o tema e o brilho voltam na hora.

**Um display diferente dos outros:** em **Meus Displays**, abra o display e ligue
**Personalizar para este display**, em *Descanso de tela*.

**Filmes e música:** ligue **Manter tema enquanto houver reprodução**.

**Atualizou de uma versão anterior?** O descanso começa desligado, para nada mudar sem
você pedir. O Início mostra onde ligar.

## Se algo não acontece

| O que você vê | O que fazer |
| --- | --- |
| O display nunca descansa | Veja **Detecção de uso**, na mesma página. Se diz que o programa da sessão não responde, saia da sessão e entre de novo. |
| "Este ambiente não informa quando o computador está em uso" | O tema SegmentCrew e o teste funcionam; o descanso automático, não. |
| Não descansa durante um vídeo | Alguns ambientes Wayland contam o vídeo como uso. É esperado. |
| Descansa durante um vídeo | Ligue **Manter tema enquanto houver reprodução**. |
| A imagem escurece, mas a luz não | O painel não tem níveis de luz. O escurecimento é simulado. |
| O toque não acorda o display | O toque está desligado na página dele. O mouse e o teclado acordam. |
| O SmartMonitor não mostra o relógio | Ele só reduz a luz: trocar a imagem reiniciaria o painel. |

## Voltar atrás

- **Só o descanso:** desligue a chave em *Descanso de tela* e aplique. Os tempos e o
  brilho ficam guardados.
- **Só o tema:** escolha outro tema e aplique. As opções do relógio ficam guardadas.
- **Versão anterior do programa:** ela ignora as chaves novas do arquivo. Onde o
  SegmentCrew estava escolhido, mostra o tema Padrão.

Uma cópia de `/etc/big-screen-monitor-display/settings.json` antes de experimentar
restaura tudo.
