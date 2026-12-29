# Changelog

Todas as mudanças visíveis do Big Screen Monitor Display, da mais nova para a
mais antiga. As versões seguem [SemVer](https://semver.org/lang/pt-BR/); cada
`## [x.y.z]` tem uma tag `vx.y.z` e uma release com o APK do app Android a partir
da 5.5.0. Para publicar: `tools/release.sh` (veja o [CONTRIBUTING](CONTRIBUTING.md)).

## [Não lançado]

- **Pacote:** traz o texto das licenças das fontes DejaVu e do tema SegmentCrew, e a
  receita declara as três licenças do que instala.

## [5.7.0] — Relógio SegmentCrew, descanso de tela e revisão geral

Um tema novo, os displays que descansam quando você sai do computador e uma revisão de
todo o programa: serviço, janela, bandejas, temas, drivers e app Android. Melhorias de 2026
por **Rafael Ruscher** (rruscher@gmail.com).

**Ao atualizar:** saia da sessão e entre de novo, e atualize o app Android junto.

### ✨ Novidades

- **Tema SegmentCrew:** relógio digital grande cujos algarismos são desmontados e
  remontados por uma pequena equipe a cada minuto, com a faixa de telemetria do Big Media
  Player embaixo. Aceita 12 ou 24 horas, movimento reduzido e telas redondas.
- **Descanso de tela:** depois de um tempo sem usar o computador, os displays mostram esse
  relógio com menos brilho, e o tema volta no primeiro uso do teclado, do mouse ou do
  próprio display. O ajuste vale para todos ou para cada um, com teste na hora. Funciona em
  Wayland, X11 e GNOME; ao atualizar começa desligado, na nova seção *Descanso de tela*.

### 🪟 Janela

- **Fechar com alterações:** pergunta se você quer aplicar, descartar ou
  cancelar, em vez de perdê-las; se aplicar falhar, a janela fica aberta com elas.
- **Página do display:** mostra sempre o display que você abriu e acompanha o
  que muda nele (modelo escolhido, valores, desconexão), e *Esquecer este display*
  apaga o que foi guardado de um que você não usa mais. As opções do SmartMonitor
  mostram e guardam os valores daquele painel.
- **Início:** guarda o display escolhido, distingue conectado, sem resposta e
  desconectado, diz quando a prévia não é o que o display mostra, e os botões não
  perdem mais o foco do teclado a cada dois segundos.
- **Adicionar Android:** o código só é criado quando você pede, então a senha
  de administrador não aparece mais sozinha; o pedido do celular chega no mesmo
  diálogo, que diz quando ele foi adicionado, quando o código expirou e o que falhou.
- **Big Media Player:** os atalhos do teclado funcionam em toda a página, um
  comando que falha diz por quê ao lado dos botões, e um player de nome longo não
  alarga mais a janela.
- **Diagnóstico:** *Recuperar o display agora* e *Reiniciar o serviço*, na
  lista de ferramentas, não faziam nada; funcionam, e uma ação em andamento não é
  pedida duas vezes. O relatório pode ser salvo no celular ou numa pasta de rede, e os
  estados aparecem no idioma da janela.
- **Cooler DeepCool:** outro programa que controla o cooler aparece no alto da
  página, e o aviso some quando ele é fechado.
- **Avisos:** uma falha abre um aviso que espera você ler, em vez de sumir em
  quatro segundos, e nomes com `&` ou `<` (celular, música, arquivo) aparecem inteiros.
- **Roda do mouse:** rola a página também sobre os controles deslizantes, sem
  mudar o volume ou o brilho no caminho.
- **Ícones:** quatro que faltavam no tema Adwaita aparecem.
- **Janelas estreitas:** a janela cabe em 360 px em todas as páginas, com os botões principais
  dentro da página.
- **Desempenho:** a página anuncia a frequência em que os temas são mesmo desenhados.
- **Linha de comando:** `--page` e `--add-android` valem também com a janela já
  aberta, e uma seção que não existe dá erro no terminal.
- **Mais leve:** minimizada, ela para de trabalhar (de 1 % ou mais para cerca de
  0,1 % de um núcleo), e em Desempenho também quase não gasta. Abrir muitas vezes o
  diálogo do Android não acumula mais memória, e a página de um display acumula menos.
- **Kojiro, layout de cada display:** criar um layout próprio não altera mais o de todos
  os displays, cancelar volta ao que estava aberto, e *Usar o layout comum* (em Geral)
  desfaz a escolha. Um display conectado depois aparece na lista com o seu nome.
- **Kojiro, editor:** desfazer e refazer valem em toda a página e atualizam todas as abas;
  um elemento bloqueado não se move nem pelos campos; *Ao vivo* não perde a última mudança;
  em janelas estreitas o painel de opções tem espaço, e o leitor de tela diz o que está
  selecionado. O botão que volta à fonte padrão funciona.
- **Kojiro, arquivos:** remover um papel de parede ou substituir uma predefinição pergunta
  antes, excluir uma predefinição pode ser desfeito, e uma falha ao importar ou exportar
  é avisada, em vez de sumir.

### 📌 Bandejas

- **Estados:** as duas usam as mesmas palavras. Um display desligado na
  configuração aparece como *Desligado*, e um que não responde diz o que fazer, na
  janela e no menu.
- **Escolhas:** *Sair* espera gravar o que você acabou de mudar; negar a senha
  não faz pedi-la de novo; o controle de brilho não volta para trás enquanto é movido; e
  com uma só tela conectada, os ajustes das que estão guardadas não são trocados. A bandeja
  dos coolers lembra qual deles você escolheu.
- **Mais leves:** o painel só é avisado quando o ícone ou o texto muda, o menu
  não acumula memória, e uma miniatura que falha não é desenhada de novo a cada dois segundos.
- **Uma de cada:** abrir duas vezes ao mesmo tempo não deixa dois ícones, e os
  comandos aceitam `--help`.
- **LEDs dos coolers:** modos do OpenRGB com nome de duas palavras são reconhecidos, e uma
  falha dele não é mais mostrada como dispositivo ausente.

### 🎨 Temas

- **Tema Padrão:** sem placa de vídeo ou sem swap, o texto da rede não sai mais do
  painel nem cobre o ícone; com duas placas, o gráfico é o da placa cujo número
  aparece; e antes da primeira medição aparece um traço no lugar de zero.
- **GKrellM, núcleos:** os gráficos dos núcleos aparecem inteiros em processadores com muitas
  threads.
- **GKrellM, música e letras:** o módulo *Reprodutor de mídia* mostra a música que está tocando (antes
  dizia sempre "nenhum reprodutor"): o agente de mídia da sua sessão passa a servir
  também este tema. O módulo do Docker saiu, porque o serviço não tem, de propósito,
  acesso ao Docker e ele nunca mostrava nada. As letras ficam maiores nas telas em que
  a última coluna sobrava vazia, e o que ainda não foi medido aparece como traço.
- **Planet:** nada mais se sobrepõe em 480x320, 320x240 e painéis redondos, e em
  240x320 a última linha não fica mais fora da tela; os cartões mostram a potência
  medida no lugar de `V --  P --`.
- **Old Computer:** o modelo da peça não é mais cortado pelo gráfico, e o relógio não
  fica por cima do texto; sem medição aparece um traço, não 0 %.
- **Kojiro, elementos:** títulos, valores e detalhes não se cobrem nem saem da caixa
  em elementos pequenos ou estreitos; aparecem todos os detalhes escolhidos que
  cabem, também nas barras e nos gráficos, "sem swap" e a ventoinha parada (0 RPM);
  o negrito desligado vale em todos os textos, e o estilo pixel fica legível em
  letras pequenas. Os processos mostram a parte do processador inteiro, o perfil de
  energia sai no seu idioma, e antes da primeira medição há um traço no lugar de zero.
- **Kojiro, papel de parede:** o zoom vale também para as artes incluídas, uma imagem
  danificada dá lugar a uma delas sem parar o tema, e o zoom alto deixou de usar
  centenas de MB.
- **Kojiro, predefinições:** duas com nomes parecidos (que só mudam em acentos ou
  símbolos) não se apagam mais, e um pacote danificado é recusado com uma mensagem. Um
  pacote que mente sobre o próprio tamanho não ocupa mais gigabytes de memória.
- **Kojiro, elementos fora da tela:** um muito pequeno ou fora da tela não derruba mais o tema.
- **Kojiro, mais leve:** só as partes do painel que mudaram são redesenhadas, menos da
  metade do processador com valores que mudam sempre, e o tema dorme até a próxima
  mudança. Um acerto do relógio do sistema não congela mais os valores.
- **Brother Away:** as falas cabem sempre no painel, também no WeAct de 0,96"; ele
  dorme com a cabeça à sombra da palmeira e dentro da tela; os números continuam
  legíveis sobre nuvens e areia; sol, lua e estrelas somem com a chuva e a neblina; e
  caranguejos e cocos não se acumulam mais com os dias.
- **Brother Away, sons:** continuam depois que o tema ou o serviço reinicia.
- **Tema padrão de volta:** só falhas seguidas do tema escolhido fazem o painel
  voltar ao Padrão; falhas isoladas ao longo de dias, não.
- **Temas de painel mais leves:** Padrão, Planet, Old Computer e GKrellM são desenhados uma vez por
  segundo, logo depois de cada medição, e não duas; o globo do Planet só é refeito
  quando o minuto muda.
- **Telas minúsculas (160×80 e 80×160):** o tema Padrão respeita a unidade de
  temperatura, o relógio de 12 h e as métricas desligadas; textos e barras não se
  encostam mais, a placa de vídeo é a mesma das telas maiores e o que ainda não foi
  medido aparece como traço.
- **Opções removidas:** interface de rede e os módulos PPP e VLAN do GKrellM, que
  não tinham efeito. Arquivos antigos continuam abrindo.

### 🎵 Big Media Player e som

- **Big Media Player:** a transição e o fundo usam a capa certa ao trocar de música,
  e as cores da capa não se perdem depois de muitas músicas.
- **Big Media Player, capas:** voltam a aparecer numa lista com mais de 16 álbuns; a
  capa certa aparece quando o player grava todas no mesmo arquivo; uma que falhou
  com a rede fora do ar é tentada de novo; e a de um player pausado continua lá
  depois de muitas de outro. Capas com defeito não acumulam mais memória no agente.
- **Big Media Player, músicas e vídeos longos:** acima de uma hora o tempo aparece
  inteiro (o mostrador digital não corta mais os segundos), sem a barra nem o
  volume por cima, em todas as skins e tamanhos.
- **Big Media Player, opções que não faziam nada:** o layout Cinema, *Mostrar as
  teclas* e *Mostrar volume* no Big Ember e no Big Groove, o tempo restante no Big
  Lounge e no Big Stage (que agora mostram a duração total, como as outras skins,
  até você escolher o restante) e a porcentagem no Bigamp, no Bigative e no BigX. A
  janela diz quais skins não têm lugar para a descrição, a origem e a saída de áudio.
- **Big Media Player, textos:** a data do relógio de espera sai no idioma escolhido;
  o título do Bigamp fica legível em qualquer alfabeto; "sem som" não passa mais por
  cima do volume; o Big Stage diz quando a música está pausada; as barras da tela de
  espera seguem a placa de vídeo mostrada; e os painéis minúsculos mostram a
  temperatura.
- **Big Media Player, som:** o volume volta com o nome da saída quando o PipeWire
  demora a iniciar ou a tela com som é desligada, e o espectro real volta depois que
  o som reinicia. Com o WirePlumber parado, o volume vem do ALSA.
- **Volume:** aumentar ou baixar pelo display mantém o equilíbrio entre os lados, e aumentar
  não abaixa um som que já passou do limite.
- **Troca de usuário:** a música, a capa e os botões do outro usuário saem do painel
  na hora, em vez de até 20 s depois, também na tela de espera que mostra a última
  faixa.
- **Agente de mídia:** acorda o processador cerca de quatro vezes menos quando nada
  muda, usa menos de um quarto da memória ao abrir capas enormes e não é mais derrubado por valores
  estranhos de um player; um programa da sessão não consegue mais parar a recepção
  de mídia do serviço. As capas da internet só são baixadas de endereços públicos
  conferidos na conexão, sem passar por proxy.

### 🖥️ Displays e coolers

- **SmartMonitor, números certos em todos os temas:** 100 % não aparece mais como
  10 %, nem 104 °C como 10 °C; as velocidades de rede trocam de unidade no painel
  como no tema (1,5 MB/s, 940 Mb/s); e o que o computador não mede (sensor que não
  existe, placa suspensa, sem swap) fica com o traço do tema, não com 0. O painel é
  gravado de novo uma vez depois da atualização.
- **SmartMonitor, menos gravações:** o que muda sozinho no computador (uma placa que
  acorda, outra placa, um total de disco) regrava o painel no máximo uma vez a cada
  24 h, também depois de reiniciar o serviço ou religar o cabo, e só se o tema mostra
  a diferença. Um valor que já foi medido não volta a ser traço: com a placa suspensa
  aparece 0, até você reconectar ou trocar de tema. Com duas placas de vídeo o painel
  fica com uma, em vez de alternar. Uma temperatura abaixo de zero aparece como 0.
- **SmartMonitor, relógio de 12 horas:** aparece no Standard e no Kojiro, com AM e PM;
  antes sumia. No Kojiro digital os dois-pontos ficam no lugar certo.
- **SmartMonitor, GKrellM e Brother Away:** o GKrellM mostra a ocupação do disco ao
  vivo (parava no valor da gravação), e só a dos discos que o programa acompanha; uma
  ventoinha a 0 RPM ou a falta de perfil de energia não tira mais os outros números
  dele, e a potência da placa não para no valor da gravação. As cenas do Brother Away
  não ficam mais com números de exemplo.
- **SmartMonitor, Kojiro:** mostra a placa de vídeo escolhida no layout (apareciam
  traços) e a ventoinha escolhida, mesmo parada na hora da gravação; a que não informa
  a porcentagem mostra a rotação, não 0%.
- **SmartMonitor, gravações interrompidas:** uma gravação interrompida é refeita (o painel podia
  ficar sem tema até a próxima troca); um painel que falha em toda gravação espera
  de 1 min até 1 h entre tentativas, em vez de ser regravado sem parar: a janela e a
  bandeja mostram que o tema não foi enviado e a janela diz quando tenta de novo.
  "Reconectar" envia o tema na hora, mesmo com o painel fora do ar, e é o que o
  Diagnóstico oferece nesse caso. Um painel que cai do USB sem parar é tentado antes
  da hora no máximo uma vez a cada 10 min. O serviço só adapta os outros temas depois
  que você troca de tema (cerca de 23 s de CPU a menos a cada início).
- **SmartMonitor, player de música:** a posição da música, o volume, o mudo e o botão
  de tocar ou pausar se movem no painel nas 15 aparências; antes algumas ficavam
  paradas no momento em que o tema foi gravado.
- **AX206:** depois de um comando sem resposta, o display não fica mais lendo a
  resposta do comando anterior, nem deixa de abrir por causa dela.
- **FOSTON FS-707DC:** depois de reparar um quadro danificado o envio volta a
  respeitar o ritmo do navegador (podia danificar o quadro de novo e derrubar a
  sessão), e o painel não congela mais 5 s a cada 4 GB enviados. Fechar uma porta
  serial que o display parou de ler leva no máximo 1,5 s; antes segurava o serviço por
  5 s ou mais.
- **WeAct 3.5":** a temperatura e a umidade da sala não mostram mais leituras
  impossíveis, e somem quando o painel para de enviá-las.
- **Coolers DeepCool:** um cooler LS sem nenhum valor disponível mostra 0 e avisa na
  janela, em vez de manter a última temperatura como se fosse atual.
- **NVIDIA:** a placa aparece mesmo se o driver carregar depois do serviço, e uma
  placa suspensa (notebook híbrido) não é acordada pela leitura.

### 📱 Android

- **Pareamento do celular Android por código:** o código de 6 dígitos passa a
  impedir um intermediário na rede, e é confirmado no computador **e no celular**:
  sem os dois, nada é guardado, e cancelar ou sair da tela do código no celular
  desfaz o que o computador já permitiu. **Atualize o app e o programa juntos:** com um dos dois antigo, só
  o pareamento por código é recusado; o QR Code e os celulares já pareados
  continuam funcionando.
- **App Android:** reconecta pelo cabo USB sem religá-lo, também quando o serviço
  reinicia, e, se o cabo não responde, tenta a rede; diz por que não
  conectou; permite esquecer um computador cuja identidade mudou; a imagem
  respeita o recorte da câmera; as opções do próprio celular mudam também sem
  conexão; melhor uso com leitor de tela; um link que leva a um computador
  desconhecido pede confirmação antes de conectar.
- **Serviço, Android:** um aparelho na rede não consegue mais ocupar todas as
  conexões nem a fila de pedidos de pareamento, e códigos demais em um minuto são
  recusados, assim como conexões sem parar que nunca autenticam; um celular que só
  tenta de novo não é bloqueado; um
  computador falso no cabo não consegue mais repassar a resposta de um celular com
  o app novo; certificado ou lista de celulares danificados não impedem mais o
  serviço de aceitar conexões, e uma cópia deles é guardada.

### ⚙️ Serviço e configurações

- **Configurações:** a janela e as bandejas gravam só o que você mudou; uma não
  desfaz mais o que a outra salvou no meio-tempo, nem em cada display.
- **Arquivo de configurações danificado:** a janela avisa e oferece a última
  cópia boa ou os valores padrão; o arquivo com defeito fica guardado como
  `settings.json.damaged`. Um arquivo que não pode ser aberto não é tratado como
  danificado: a janela e as bandejas avisam, nada é gravado por cima dele, e a
  janela repara a permissão quando é ela que falta.
- **Configurações da série 3.x:** a importação na instalação só lê o arquivo de
  quem a iniciou, do root ou de um administrador (grupos `wheel` e `sudo`), e só se
  for um arquivo comum daquela conta.
- **Menos CPU em repouso:** sem display conectado o serviço para de medir o sistema (de
  0,8 % para menos de 0,1 % de um núcleo), e a lista de processos custa cinco vezes
  menos CPU. Uma tela ou um celular novo é percebido pelo aviso do udev, e não mais
  por uma varredura do USB a cada segundo (0,7 % de um núcleo).
- **Recuperação:** o serviço não cai mais depois de horas tentando um display que
  não responde, com um histórico de incidentes cortado por disco cheio, nem quando
  o cabo é retirado durante a leitura do sensor do WeAct; e uma transferência presa
  continua contando depois que o display some.
- **Diagnóstico:** as telas HID (SmartMonitor e coolers DeepCool) não aparecem mais
  com problema de permissão quando está tudo certo.
- **Suspensão:** o serviço e o painel SmartMonitor voltam ao acordar mesmo quando a
  preparação para suspender falha ou demora demais.

### 📦 Instalação e pacote

- **Pacote e instalador:** passam a pedir `qt6-svg` (sem ele os ícones das bandejas
  ficavam vazios), `libx11`, `libxext` e `pango`; no Debian e no Ubuntu, o plugin SVG do
  Qt com o nome que cada versão usa. No PKGBUILD do AUR, a versão é a do programa.
- **Abre mais rápido:** os módulos Python vão compilados no pacote e no instalador
  manual (cerca de 1 s de CPU a menos a cada início do serviço, da janela e das
  bandejas).
- **Módulos compilados:** o pacote passa a trazer os módulos compilados; se o gerenciador de pacotes reclamar
  de arquivos `__pycache__` já existentes em
  `/usr/share/big-screen-monitor-display`, são sobras de uma execução como root:
  apague essas pastas e atualize de novo.
- **Instalação manual:** a atualização apaga o que a versão nova não traz mais, os
  arquivos ficam legíveis com qualquer `umask`, e `--purge` apaga também os
  celulares pareados e o histórico.
- **Desinstalação manual:** apaga também o `.new` que uma atualização deixou ao lado de
  um arquivo que você mudou.
- **Publicação:** `tools/release.sh` só publica sem argumentos, e o app Android só sai
  assinado com a chave oficial.
- **Créditos e README:** Rafael Ruscher na autoria das melhorias de 2026, também na janela
  *Sobre*; README refeito, com telas atuais, dados gerais, dependências e uso.

### 🧰 Linha de comando e clientes antigos

- **Linha de comando:** `--render --set` aceita qualquer texto, como `ba_humor=family`,
  em vez de terminar com erro.
- **`--benchmark`:** compara desenhos feitos com um segundo de telemetria entre
  eles, estima o Turing rev. A pela vazão medida, e tamanho, contagem ou tema
  inválido na linha de comando é recusado com o motivo.
- **Clientes caseiros e Palm:** *volume +* não passa mais de 100 %; sem música o
  cliente BSMD-lite recebe `-` em vez de guardar a última; as bridges só medem o
  computador enquanto há um cliente conectado, e um endereço Bluetooth ou uma porta
  impossível é recusado na hora.
- **App ZireMon (Palm), para quem recompila:** deixa a tela apagar enquanto espera o
  computador, apaga os números quando os dados param, não desenha por cima do menu e
  reconecta com um toque; "Pick Device" sai do menu, igual a "Connect BT".
- **App FOSTON 1.2.2 (Windows CE), para quem recompila:** depois de um silêncio volta
  com a imagem inteira, só segura o aparelho aceso com o computador ligado no cabo e
  usa o brilho máximo certo.

## [5.6.1] — Log sem enxurrada, segurança e entrega vigiada

- **Pacote:** `nvidia-utils` como dependência opcional (é ele que traz a NVML,
  usada desde a 5.6.0 para o uso, a temperatura e a memória das GPUs NVIDIA);
  também no README e no pacote do AUR.
- **Releases:** título e notas saem automaticamente da seção do CHANGELOG.
- **Log sem enxurrada:** um display ligado que não responde (o FOSTON com o app
  fechado) gerava um aviso a cada 2 s, 23 mil por dia. Agora as tentativas
  esperam cada vez mais (até 30 s), e a mesma falha vira um resumo a cada 10 min.
- O aviso de falha de recuperação só fala em reinício pelo systemd quando ele vai
  mesmo acontecer (todos os displays falharam).
- **Segurança:** quem não é administrador precisa da senha de administrador para
  mudar a configuração do sistema, os papéis de parede e mandar comandos ao
  serviço (como aprovar um celular Android); administradores (`wheel`) seguem sem
  senha. Actions do CI fixadas por hash, com Dependabot; sem `tmate` no workflow
  de pacote.
- **Entrega vigiada:** um workflow diário confere se o repositório do BigLinux
  tem a última release e abre uma issue quando não tem (hoje o estável entrega a
  série 3.x, de março); a cada release, o repositório oficial
  `biglinux/big-screen-monitor-display` pode ser avançado automaticamente.
- **Bandejas:** os botões reconstruídos saem do layout antes de serem destruídos
  (suspeita de um *segfault* raro do PyQt5).
- **Qualidade:** a cobertura dos testes passa a medir também os subprocessos no
  CI (o arquivo de configuração estava fora do repositório); piso 68 %. Teste
  semanal de 2 h contra vazamento de memória, descritores e threads.
- **README:** os temas em movimento logo no topo.

## [5.6.0] — GPU NVIDIA de verdade, relatar problemas e primeiro uso guiado

**Para quem usa**

- **GPU NVIDIA de verdade:** uso, temperatura, VRAM, frequência e consumo pela
  NVML (a biblioteca do driver, lida em processo, sem `nvidia-smi`). Antes a
  NVIDIA aparecia sempre com 0 % e sem temperatura. **Intel:** frequência atual
  (i915 e xe).
- **Sem número falso:** GPU cujo driver não informa o uso mostra "—" em todos os
  temas, em vez de 0 %.
- **Diagnóstico › Relatar um problema** copia o relatório e abre o formulário de
  issue (agora ativas, com formulários de hardware, bug e ideia).
- **Primeiro uso:** sem display detectado, a janela oferece procurar de novo, usar
  um celular ou tablet (QR) ou relatar o modelo.
- **Acessibilidade:** botões só de ícone (Kojiro, galeria, Big Media Player) têm
  nome para o leitor de tela.
- **BSMD-lite:** protocolo e bridge (serial, TCP, terminal) para displays caseiros
  (ESP32, Arduino, Raspberry Pi), com cliente de referência.

**Distribuição e qualidade**

- O pacote do BigLinux só é pedido depois dos testes verdes na `main`; um token
  recusado deixa o job vermelho (antes ficava verde); um fork sem token só avisa.
- Pacote `big-screen-monitor-display-git` para o AUR, gerado do PKGBUILD;
  `docs/compatibilidade.md` gerado do registro de drivers.
- CI com Python 3.10, 3.12 e 3.14, `ruff` sem avisos, cobertura com piso e
  instalação testada em Debian, Ubuntu, Fedora, openSUSE e Arch.
- `CHANGELOG.md`, README em inglês, `CONTRIBUTING.md`, `SECURITY.md`, índice em
  `docs/README.md`; `tools/release.sh` confere as versões e publica a tag.

## [5.5.2] — Display no celular de qualquer lugar, pelo Tailscale

- **Acesso remoto pela VPN:** com o [Tailscale](https://tailscale.com) (ou Headscale/NetBird, faixa `100.64.0.0/10`) ligado no computador e no celular, o app conecta ao display longe de casa. Antes, o serviço descartava todo pacote da faixa do Tailscale e o celular só funcionava no mesmo Wi-Fi.
- **Sem digitar endereço:** o computador informa ao app, a cada conexão, os endereços da rede de casa e da VPN; o QR Code também já leva o endereço do Tailscale. Pareou em casa, funciona na rua.
- **Conexão rápida em qualquer lugar:** o app tenta todos os endereços conhecidos ao mesmo tempo (a rede local com uma pequena vantagem); antes tentava um por um, 4 s cada, e levava ~16 s para chegar ao Tailscale.
- O app reconecta assim que a VPN sobe, e a janela e o diagnóstico mostram o transporte **VPN**.
- **APK com assinatura oficial:** até a 5.5.1 cada versão saía com uma chave diferente e o Android recusava atualizar. Desta vez instale a 5.5.2 (aparece ao lado da antiga), pareie uma vez e desinstale a anterior; daqui em diante as atualizações instalam por cima.
- Passo a passo em [docs/android/04-conexao-rede.md](docs/android/04-conexao-rede.md#acesso-remoto-tailscale).
- **Pacote:** versões mínimas declaradas (`glib2>=2.80`, `libadwaita>=1.6`, `python>=3.10`) e `tailscale` como opcional. Corrigido: o Kojiro Studio usava `Adw.InlineViewSwitcher` (libadwaita 1.7) e não abria na 1.6, o mínimo declarado.

## [5.5.1] — App Android com download direto

- **Baixe o app do celular num link só, sempre a versão mais nova:** [`big-screen-monitor-display.apk`](https://github.com/ruscher/big-screen-monitor-display/releases/latest/download/big-screen-monitor-display.apk) — direto pelo navegador do Android, sem zip e sem conta no GitHub. Passo a passo em [App Android](README.md#android).
- Cada versão publicada (tag `v*`) anexa o APK à release do GitHub automaticamente, com uma cópia com a versão no nome e o `SHA256SUMS`.
- A janela *Adicionar Android…* e a instalação do pacote mostram o mesmo link.

## [5.5.0] — 28 idiomas

O Big Screen Monitor Display agora fala **28 idiomas**, com as 1731 mensagens traduzidas e revisadas em todos: português do Brasil, inglês, alemão, búlgaro, chinês (simplificado), coreano, croata, dinamarquês, eslovaco, espanhol, estoniano, finlandês, francês, grego, hebraico, holandês, húngaro, islandês, italiano, japonês, norueguês (bokmål), polonês, romeno, russo, sueco, tcheco, turco e ucraniano.

- **Preferências › Idioma** lista todos eles pelo nome nativo, além de "Como o sistema".
- **Plurais de verdade**: contagens como "3 displays encontrados" usam `ngettext`, com as formas certas para línguas de 3 ou 4 plurais (russo, polonês, tcheco, ucraniano, hebraico…).
- **Sem quadradinhos nos displays**: os temas desenham com fontes próprias, sem chinês, japonês e coreano. Agora o texto que a fonte não tem é desenhado com uma fonte do sistema (por exemplo `noto-fonts-cjk`) ou, sem nenhuma, em inglês.
- **Rótulos do painel SmartMonitor/FOSTON** medidos em pixels em todas as línguas por um teste.
- **Tradução sem travar o GitHub Actions**: o workflow não chama mais o tradutor automático, que exigia uma chave da OpenAI e ficava parado até o limite de 6 h. As traduções ficam no repositório e `tools/update-pot.sh` atualiza o modelo; veja [docs/i18n.md](docs/i18n.md).
- Corrigido: o catálogo norueguês se chamava `no` e nunca era encontrado (agora `nb`); o `.pot` estava desatualizado (1083 de 1731 mensagens); textos em inglês ambíguos ou desatualizados ("Video engine", a descrição do Big Media Player, "Other theme").

## [5.4.0] — Android como display, Big WindowMaker e bandeja

[Instale o aplicativo **Big Screen Monitor Display**](README.md#android) (Android 5.0+) e adicione o celular em **Meus Displays › Adicionar Android…** lendo o QR Code com a câmera, ou escolhendo o computador na lista e conferindo o mesmo código nas duas telas. O celular vira mais um display, com os mesmos temas (Padrão, GKrellM, Planet, Computador Antigo, Brother Away, Kojiro, Big Media Player), tema e ajustes próprios, e a tela sensível ao toque troca o tema, abre o menu com miniaturas reais e controla o Big Media Player (só o que o player oferece). Os temas continuam sendo desenhados no computador — uma implementação só —, e o celular recebe apenas as áreas que mudaram.

- **Wi-Fi/Ethernet** (desligado por padrão; TLS, aparelhos pareados, endereços públicos bloqueados) ou **cabo USB sem depuração** (acessório Android); ancoragem USB e `adb reverse` também funcionam.
- Mesma identidade em qualquer transporte: trocar do Wi-Fi para o cabo não cria outro display.
- Sem serviço em segundo plano nem permissões além de rede no celular; o computador nunca recebe mouse ou teclado do celular.
- Situação honesta: backend, janela e protocolo testados no computador (cliente de referência sobre TLS); o APK compila e passa no lint e nos testes no GitHub Actions; **falta validar em aparelhos** — veja [docs/android](docs/android/README.md) e o [relatório](docs/android/15-relatorio-final.md).

Também nesta versão: ícone oficial no **Big WindowMaker** (o `.desktop` agora tem o nome do `app_id`) e bandeja com **monitor symbolic** e ponto de estado verde/amarelo/vermelho/cinza, com escolha do display e "Todos os displays" ([docs/windowmaker](docs/windowmaker/)).

### 🧭 FOSTON FS-707DC vira display touch

Um navegador GPS de 2010 (Windows CE 5, MediaTek MT3351, 800×480 resistivo) passa a mostrar os temas do Big Screen Monitor **e a responder ao toque**, sem gravar firmware: o cliente `bsmd-ce` (32 KB, C) roda pelo menu "caminho da navegação", troca o USB para serial e fala o protocolo FSP com o serviço. Toque, deslize e segure na própria tela para trocar tema, abrir a galeria ou testar o toque — sem tocar no foco do teclado nem no mouse do computador. Medido no aparelho: 7 quadros completos/s, ~130 atualizações pequenas/s, PING de 2 ms. Detalhes em [docs/foston-fs707dc](docs/foston-fs707dc/13-relatorio-final.md).

## [5.3.1] — Bandeja nas Preferências

- **Preferências › Bandeja do sistema**: um interruptor para a bandeja das telas USB e outro para a dos coolers DeepCool. Ligado, a bandeja abre na hora e passa a iniciar com a sessão; desligado, ela fecha e sai do início automático. A página mostra se cada uma está rodando e avisa quando o desktop não tem bandeja (GNOME sem a extensão AppIndicator, Window Maker sem `big-wm-tray`) ou quando falta o PyQt, com o pacote certo.
- **Ao abrir o Big Screen Monitor Display** a bandeja ligada é iniciada se não estiver rodando; na primeira vez, num desktop com bandeja, a do tipo de aparelho conectado é ligada (também quando o aparelho é conectado com a janela já aberta) e um aviso diz onde desligar. Depois que você mexe num interruptor, essa escolha nunca é desfeita.
- Corrigido: a captura de temas do SmartMonitor deixava dois descritores abertos a cada troca de tema e podia travar se o processo escrevesse muito na saída; o agente de mídia usava APIs do GLib depreciadas; avisos de recurso agora fazem os testes falharem; desligar a bandeja enquanto ela ainda abria a deixava rodando; um comando dividido em duas leituras do socket se perdia.

## [5.3.0] — Bandejas do sistema e openSUSE/Regata OS

Contribuição de Marcos Queiroz Gomes ([PR #11](https://github.com/ruscher/big-screen-monitor-display/pull/11)), integrada e validada em máquinas virtuais e em hardware real.

- **Bandeja das telas USB** (`big-screen-monitor-tray`): galeria com miniaturas reais dos sete temas e suas variantes de cor, brilho com atalhos, desligar/religar a tela, quatro orientações e, com várias telas, a escolha de qual recebe a mudança. Acompanha a conexão e a desconexão pelo próprio serviço.
- **Bandeja DeepCool Digital** (`big-screen-monitor-deepcool`): temperatura da CPU no ícone (°C/°F, cor pelo limite de alarme), o que o cooler está mostrando, campo exibido, unidade e alarme conforme cada família (AK, AG, LS, AK PRO, LD, MYSTIQUE), aviso na área de trabalho quando o alarme acende e cor dos LEDs pelo OpenRGB — só no dispositivo escolhido. Sem sensor, mostra "—", nunca um número inventado.
- **Funciona onde há bandeja e onde não há**: KDE Plasma, Cinnamon, GNOME com a extensão AppIndicator e o Big WindowMaker mostram o ícone; no GNOME de fábrica e no Window Maker sem bandeja os mesmos controles abrem numa janela que explica como ter o ícone. Temas claro e escuro, Wayland e X11.
- **openSUSE, Regata OS, Debian/Ubuntu e Fedora**: `install-system.sh` reconhece a distribuição pelo `os-release`, instala os pacotes certos (com a versão do Python no openSUSE), nunca toca no `settings.json`, guarda uma cópia verificada antes de atualizar e registra o que instalou para o `uninstall-system.sh` remover exatamente isso.
- Validação: openSUSE Tumbleweed (Plasma Wayland), BigLinux (Plasma Wayland e X11), BigCommunity (GNOME), Arch Linux, Linux Mint (Cinnamon) e Big WindowMaker; matriz completa em [docs/20-compatibilidade](docs/20-compatibilidade.md), arquitetura em [docs/19-bandejas](docs/19-bandejas.md) e o relatório da integração em [docs/22-integracao-pr11](docs/22-integracao-pr11.md).

## [5.2.0] — SmartMonitor 3,5" e Big Media Player mais confiável

- **Novo display: SmartMonitor 3,5" HID** (`0483:0065`, vendido como "3.5 inch PC CPU Data Monitor" por llhmi.com / llTechCo e várias marcas). Ele não tem framebuffer: desenha uma imagem gravada na própria memória e só recebe números. O serviço grava ali uma versão do tema escolhido e envia os valores a cada segundo. **Validado em hardware (classe A)**, inclusive funcionando ao lado de uma Turing 3,5".
- **Todos os temas no SmartMonitor**: em vez de redesenhar cada tema à mão, o próprio tema é desenhado e o serviço descobre quais textos, barras, medidores, anéis e relógios mudam com cada dado. Esses viram elementos ao vivo do painel, com a mesma fonte, cor e alinhamento; o resto vira o fundo. Dados que o painel não consegue mostrar ao vivo são removidos, nunca congelados.
- **Brother Away no SmartMonitor** conta as histórias em cenas (começo, meio e fim, com o balão de fala), com personagem animado; a cena muda a cada 15, 30 ou 60 min, ou uma por período do dia.
- **Big Media Player no SmartMonitor**: tempo, progresso, volume, play/pausa, mudo e espectro ao vivo; opção de regravar a capa e o título a cada música. O painel continua ao vivo enquanto a imagem nova é preparada (antes congelava de 10 a 40 s).
- **Rodapé de telemetria** com posição fixa para cada valor (o "%" e o "°C" não pulam), GPU logo depois da CPU e linha do álbum nas skins modernas que não a tinham.
- **Agente de mídia dormente**: quando nenhum display usa o Big Media Player, o agente adormece em vez de sair e acorda sozinho quando o tema volta (antes, YouTube, mpv e outros só voltavam a aparecer no próximo login). Corrigidos também o `pactl subscribe` que vazava processos e o hub de mídia criado duas vezes, que deixava o player sem dados.
- **SmartMonitor mais robusto** (validado num PC real com ASRock A520M-HVS, em colaboração com Leandro Silva):
  - painel travado depois de reiniciar o PC é detectado na hora; a janela pede para reconectar o cabo e o serviço volta sozinho, sem reinícios em loop;
  - na **suspensão** o painel é protegido e volta sem reconectar;
  - **troca de tema em ~17 s**: os outros temas são preparados em segundo plano e a captura ficou 3,4× mais rápida; o Big Media Player atualiza ~5 vezes por segundo;
  - todos os valores são enviados a cada atualização (antes o painel podia congelar depois de uma gravação);
  - **data gravada na imagem** e renovada à meia-noite, liberando espaço para mais valores ao vivo (FAN, DN e UP voltaram ao Kojiro);
  - **Padrão**: números do painel de gráficos ao vivo e lista de processos opcional, como foto renovada a cada 30 min;
  - **Planet**: GPU Clock, CPU Freq, disco e rede ao vivo, e o planeta gira na hora real (a cada 30 min, 1 h ou 3 h);
  - tempo ligado e contagem de processos ao vivo em GKrellM, Computador Antigo e outros; números como "64.09%" e "3.6 GHz" exibidos corretamente;
  - ventoinha da CPU/placa-mãe com prioridade sobre a da GPU, e só orientações deitadas oferecidas para este painel.
- **Nome e logo da sessão ativa**: no Big WindowMaker (e em qualquer desktop com arquivo em `/usr/share/desktop-identity`), os temas mostram o nome e o logo do desktop em vez dos da distribuição. Detalhes em [docs/session-identity](docs/session-identity.md).

## [5.1.0] — Coolers DeepCool Digital

- **Coolers DeepCool com visor** controlados pelo próprio serviço: AK400/AK500/AK500S/AK620 DIGITAL (e SE), AG300/400/500/620 DIGITAL, LS520/LS720 SE DIGITAL, AK400/AK500/AK620 DIGITAL PRO, LD240/LD360 e MYSTIQUE 240/360 (modo de informações e rotação).
- **CPU em primeiro lugar**: temperatura (Tdie/Tctl/Package), uso, **potência** (RAPL, zenergy ou amd_energy) e frequência (núcleo mais rápido ou média). Um valor que o computador não mede nunca vira "0 W": fica indisponível, com o motivo no diagnóstico.
- **Presets** CPU Essencial, Avançado, Guardião, Desempenho, Mínimo e Personalizado, ou *Seguir o tema*: cada tema é representado no cooler, com matriz de compatibilidade na janela.
- **Meus Displays** mostra o cooler com a face desenhada (DEMO sem o serviço), modelo, tipo de visor, modo, alertas, desempenho e diagnóstico (USB, permissões, sensores, valores indisponíveis, outros programas DeepCool).
- **Seguro**: detecção só por VID/PID, identidade conferida antes do primeiro byte, trava exclusiva do dispositivo, regras udev restritas aos modelos suportados (sem `0666`), alarmes do firmware preservados e nenhum envio de imagens ao MYSTIQUE.
- Validação **B** (sem teste em hardware físico ainda). Detalhes em [docs/deepcool](docs/deepcool/08-relatorio-final.md).

## [5.0.0] — Nova janela de configuração

![Início da nova janela](docs/redesign/images/home-dark-1280.png)

- **Janela redesenhada** na linguagem visual do AshyWall: barra lateral com Início, Meus Displays, Galeria de Temas, Kojiro Design Studio, Big Media Player, Brother Away, Desempenho, Diagnóstico e Preferências; recolhe em janelas estreitas.
- **Início** com a prévia real do display, modelo, resolução, conexão, tema, estado e ações rápidas; telas próprias para primeiro uso, serviço parado, nenhum display, modelo a escolher e display sem resposta.
- **Galerias de cartões** desenhados pelo motor real: temas (com página de detalhe, prévia grande e opções), displays (cada um com sua página), as 15 skins do Big Media Player e as **14 histórias** do Brother Away.
- **Big Media Player** com cartão *Tocando agora* (capa real, progresso, controles e volume do sistema) e as opções numa página própria.
- **Barra de alterações pendentes** com Descartar e Aplicar (Ctrl+S); atalhos Ctrl+1…9 e Ctrl+F; estilo claro/escuro/sistema.
- **Mais leve**: abre em 0,5 s (antes 1,2 s) e usa 163 MB ao abrir (antes 278 MB); seções construídas sob demanda, varredura USB fora da thread da interface, prévias param fora da tela e com a janela em segundo plano. Detalhes em [docs/redesign](docs/redesign/05-relatorio-final.md).
- Tradução pt-BR completa (1303 mensagens).

## [4.4.0] — Big Media Player Modern Collection

![As oito skins modernas](docs/images/bmp-modern-gallery.png)

- **Oito skins modernas** no mesmo Big Media Player — agora são **15**: Big Vinyl (capa sobre um disco que gira), Big Pure (branco minimalista, também bege, cinza e grafite), Big Ember (preto premium com luz âmbar), Big Groove (couro e degradê magenta-laranja), Big Lounge (vidro quente sobre a capa desfocada), Big Wave (waveform que se pinta conforme a música), Big Flow (cartão de streaming) e Big Stage (capa cinematográfica de ponta a ponta).
- **Mesmos dados reais em todas**: MPRIS, volume e saída de áudio do sistema, telemetria, logo da distribuição — nada de favoritos, filas ou saídas inventadas.
- **Cores da capa** com contraste garantido, destaque próprio, monocromático e alto contraste; cantos, sombras, textura, disco, fonte e modo **Cinema**.
- **Animações em 5 níveis** (desligadas a fluidas), sempre limitadas pelo que o display aguenta; **volume ampliado** ao mudar o volume e faixa de **nova música**.
- **Galeria** com filtro Clássicas/Modernas e miniaturas ao vivo; skin por aplicativo e por horário aceitam as novas.
- Mesmo custo das clássicas (~1–3 ms por quadro, ~1 % dos pixels alterados por quadro), e as 7 clássicas renderizam pixel a pixel iguais à 4.3. Detalhes em [Modern Collection](docs/big-media-player-modern.md).

## [4.3.0] — Big Media Player

- **Big Media Player**: o display vira um reprodutor retrô que acompanha a mídia que toca no computador — Spotify, VLC, Rhythmbox, YouTube no navegador e qualquer aplicativo **MPRIS** — com capa, título, artista, álbum, progresso, tempos, estado e o **volume real do sistema** (PipeWire/PulseAudio).
- **Sete skins originais**: Bigamp, Bigmatch, Bigative, Bigalplayer, Big Media Player, BigXMMS2 e BIGX Multimedia System, inspiradas nos players dos anos 1990/2000 e desenhadas do zero.
- **Controles de verdade** na nova aba da janela (play/pause, anterior, próximo, busca, aleatório, repetir, volume, mudo, escolha do player) e por atalhos de teclado com `--media`.
- **Telemetria opcional** (hora, CPU, temperaturas, RAM, swap, disco, GPU) em 8 modos, telas de espera, modo vinil, cores da capa, modo noturno e visualizador decorativo ou espectro real.
- **Seguro**: o serviço continua isolado; um agente na sessão do usuário envia dados validados por um socket local autenticado.

## [4.2.1] — GKrellM completo e perfis de desempenho de verdade

- **GKrellM mostra todos os módulos ligados.** Em 480×320 só cabiam Relógio, CPU, Processos e Sensores — Discos, Memória, Swap, Rede e GPU sumiam sem aviso, e "Partições listadas" não tinha efeito. Agora o layout procura a maior fonte em que tudo cabe, acrescenta colunas (no modo automático) e achata os gráficos antes de abrir mão de qualquer módulo.
- **Partições de verdade.** `/` e `/home` em subvolumes btrfs aparecem separados, `/boot/efi` entra no fim da lista, e montagens internas (`@swapfile`, `/var/tmp`, as do próprio isolamento do serviço) não poluem mais a lista. O serviço passou a enxergar o `/home` (somente leitura).
- **Rede e E/S de disco não ficam mais congeladas.** Dentro do isolamento do serviço a leitura das interfaces falhava em todo ciclo, e as taxas viravam médias desde o início do serviço; a lista de interfaces do GKrellM ficava vazia. Agora o estado e a velocidade das interfaces vêm do `/sys`.
- **Perfis de desempenho valem para todos os temas.** Econômico, Equilibrado e Fluido mudam a frequência de coleta (2 s · 1 s · 0,5 s) e de desenho dos temas de painel (Padrão, GKrellM, Planet, Computador Antigo e o Kojiro estático), não só dos animados. A página Desempenho mostra o alvo real de cada tema.
- **Até 65% menos dados nos displays seriais lentos.** No Turing rev. A (~190 KB/s) só os pixels que mudaram vão para a tela, e não blocos inteiros de 48×20: no GKrellM 480×320, de 66 KB para 23 KB por atualização (~360 ms → ~125 ms).

## [4.2] — Kojiro

- **Kojiro — papel de parede e painel de hardware**: escolha qualquer imagem (ou uma das 8 artes incluídas) e posicione livremente 23 tipos de elemento — anéis, medidores com ponteiro, barras, gráficos, relógio digital, logotipo da distribuição…
- **Kojiro Design Studio**: editor visual na janela, com arrastar, redimensionar, encaixe, guias, grupos, camadas, desfazer/refazer e atalhos de teclado.
- **7 predefinições** (Cyberpunk, Minimalista, Gamer, Matrix, Retrô, Vidro, Industrial), predefinições suas e compartilhamento em `.json` ou `.kojiro.zip`.
- **Alterações visuais sem senha de administrador** para quem está no computador (Polkit por ação), aplicadas em até 1 s — ou *ao vivo* enquanto você edita.
- Sensores novos sob demanda: ventoinhas (RPM e PWM), discos por ponto de montagem com temperatura do disco físico, frequência e modelo da CPU, limites de temperatura informados pelo hardware.
- Configurações mais resistentes: cópia do último arquivo válido e nenhuma perda se o arquivo for corrompido.

## [4.1] — Universal Display Engine

- **8 famílias de displays USB**: AX206, Turing rev. A / UsbPCMonitor, XuanFang rev. B (com LEDs no flagship), Turing rev. C (2,1"/2,8"/5"/8,8"), Kipye rev. D, WeAct 3,5" e 0,96", e a nova linha Turing USB (2,8" redondo a 12,3").
- **Vários displays ao mesmo tempo**, cada um com seu tema, orientação (inclusive invertida), brilho e desempenho — e uma falha num deles não afeta os outros.
- **Detecção segura**: só lê os identificadores USB, mostra o nível de confiança e nunca manda comandos para "descobrir" um dispositivo desconhecido.
- **Meus Displays** na janela: detectar, nomear, escolher modelo, padrões de teste, identificar, reconectar e diagnóstico por display.
- **Telas minúsculas e redondas**: layout compacto para 80×160 e área segura para o 2,8" redondo.
- **Permissões mais restritas**: o serviço só alcança os nós dos displays conhecidos (saiu do grupo `uucp`).
- `--list-displays`, `--benchmark` e simulador com vários painéis, latência e vazão.

## [4.0]

<table>
<tr>
<td width="50%" valign="top">

### 🛡️ Fim dos congelamentos

A AX206 às vezes reinicia sozinha no USB. A versão antiga continuava escrevendo numa conexão morta e escondia os erros — a tela parava e o serviço parecia saudável. Agora o display **volta sozinho em 1–2 segundos** (comprovado no hardware, inclusive num reset espontâneo).

### 🐕 Watchdog de verdade

O serviço só diz ao systemd que está vivo quando **coleta, desenho e envio ao display estão progredindo**. Travou? É reiniciado em segundos, com intervalos crescentes — nunca em laço.

### ⚡ ~14× menos CPU

De **49,6% para ~3,5%** de um núcleo no tema de painel (AX206 800×480, medido). Só as áreas que mudam vão para o display.

</td>
<td width="50%" valign="top">

### 🏝️ Brother Away

Tema animado em pixel art com **14 histórias**, ciclo de dia e noite, clima, uma jangada que é construída ao longo dos dias e painel de telemetria estilo MangoHud.

### 🔐 Mais seguro

O serviço **não roda mais como root**, o display deixou de ser gravável por qualquer programa e o sudoers deu lugar a um **assistente Polkit** que só aceita operações validadas.

### 🧭 Nova janela de configuração

Prévia ao vivo, **aplicar sem reiniciar**, página de desempenho e o botão **"Diagnosticar meu display"**. Traduções funcionando.

### 🎨 Temas sem sobreposição
Escuro, Claro, Neon e Cyberpunk viraram o tema **Padrão** com 8 esquemas de cores; GKrellM foi reconstruído; Planet e Computador Antigo corrigidos. Cada tema tem **sua própria aba de opções**.

</td>
</tr>
</table>
