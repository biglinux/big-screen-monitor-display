<div align="center">

<img src="usr/share/icons/hicolor/scalable/apps/big-screen-monitor-display.svg" width="120" alt="Big Screen Monitor Display"/>

# Big Screen Monitor Display

**Seu hardware, suas músicas e um náufrago perplecto na telinha do gabinete. Monitor livre para displays USB, coolers DeepCool com visor e celulares Android no Linux.**

![Versão](https://img.shields.io/badge/vers%C3%A3o-5.7.0-2ea44f)
![Licença](https://img.shields.io/badge/licen%C3%A7a-GPL--3.0-blue)
[![Testes](https://github.com/ruscher/big-screen-monitor-display/actions/workflows/tests.yml/badge.svg)](https://github.com/ruscher/big-screen-monitor-display/actions/workflows/tests.yml)
[![Baixar o app Android (.apk)](https://img.shields.io/badge/Android-baixar%20o%20APK-3ddc84?logo=android&logoColor=white)](https://github.com/ruscher/big-screen-monitor-display/releases/latest/download/big-screen-monitor-display.apk)

<img src="docs/images/tour.gif" alt="Os temas em sequência: Padrão, Brother Away, Kojiro, Big Media Player, GKrellM, Planet, Computador Antigo e SegmentCrew" width="480"/>

🔧 [Instalar](#instalacao) ·
🚀 [Usar](#uso) ·
✨ [Novidades](#novidades) ·
🖥️ [Displays](#displays) ·
🎨 [Temas](#temas) ·
🌙 [Descanso de tela](#segmentcrew) ·
📱 [Android](#android) ·
🩺 [Problemas](#problemas) ·
📚 [Documentação](docs/README.md) ·
🤝 [Contribuir](CONTRIBUTING.md)

🇬🇧 [Read in English](README.en.md)

</div>

![Janela de configuração, seção Início: prévia do que o display mostra, dados do painel e estado do serviço](docs/images/janela/inicio.png)

## 💡 O que ele faz

- 📊 **Mostra o computador de verdade:** CPU, GPU (AMD, NVIDIA e Intel), memória, discos, rede, temperaturas e ventoinhas. O que o hardware não informa aparece como "—", nunca como um 0 inventado.
- 🎨 **Oito temas animados ou de painel,** do GKrellM clássico a uma ilha com um náufrago que reclama de tudo.
- 🎵 **Acompanha a música:** Spotify, VLC, navegador e qualquer player MPRIS, com 15 aparências.
- 🌙 **Descansa com você:** sem ninguém no computador, os displays viram um relógio com menos brilho e voltam no primeiro toque.
- 🔌 **Não trava:** se o painel cair do USB, a imagem volta em 1 a 2 segundos, sem reiniciar nada.
- 🔒 **Roda sem root,** isolado pelo systemd e sem acesso à Internet.

## 📋 Dados gerais

| | |
| --- | --- |
| 🏷️ **Versão** | 5.7.0 ([histórico](CHANGELOG.md) · [downloads](https://github.com/ruscher/big-screen-monitor-display/releases)) |
| 🐧 **Sistemas** | BigLinux, BigCommunity, Manjaro e Arch · Debian e Ubuntu · Fedora · openSUSE e Regata OS |
| 🪟 **Ambientes** | Wayland e X11: Plasma, GNOME, Window Maker e outros |
| 🖥️ **Displays** | AX206, Turing, XuanFang, Kipye, WeAct, SmartMonitor 3,5", FOSTON FS-707DC, coolers DeepCool e Android 5.0 ou mais novo |
| 🎨 **Conteúdo** | 8 temas · 15 aparências do Big Media Player · 14 histórias do Brother Away · 8 papéis de parede do Kojiro |
| 🌍 **Idiomas** | 28 traduções completas |
| ⚙️ **Tecnologia** | Python 3.10+, GTK 4 e libadwaita, Qt 6 nas bandejas, systemd, Polkit · app Android em Kotlin |
| 🪶 **Consumo** | 3 a 5 % de um núcleo com um AX206 800×480; menos de 0,1 % sem display conectado |
| 🧪 **Qualidade** | mais de 2.900 testes; a cada mudança, a CI roda os que não precisam do PyGObject (mais de 2.700) em Python 3.10, 3.12 e 3.14 |
| 📄 **Licença** | GPL-3.0-or-later ([detalhes](#licenca)) |

---

<a id="instalacao"></a>

## 🔧 Instalação

### BigLinux · Manjaro · Arch Linux

```bash
git clone https://github.com/ruscher/big-screen-monitor-display.git
cd big-screen-monitor-display/pkgbuild/aur
makepkg -si
```

O `makepkg` baixa a versão mais nova, instala todas as [dependências](#dependencias) e gera o pacote `big-screen-monitor-display-git`. A receita usada pelo BigLinux fica em [pkgbuild/PKGBUILD](pkgbuild/PKGBUILD).

### Debian · Ubuntu · Fedora · openSUSE · Regata OS

```bash
git clone https://github.com/ruscher/big-screen-monitor-display.git
cd big-screen-monitor-display
./install-system.sh --print-deps   # mostra os pacotes deste sistema
sudo ./install-system.sh           # instala dependências, arquivos e o serviço
```

Precisa do Python 3.10 ou mais novo, e a janela de configuração, da libadwaita 1.6: Debian 13, Ubuntu 25.04 ou mais novos. No Ubuntu 24.04 e no Linux Mint 22 funcionam só o serviço e as bandejas. Garantias e testes sem root: [docs/21-instalacao-manual](docs/21-instalacao-manual.md).

### O que a instalação faz

1. Cria o grupo `big-screen-monitor` e libera os displays suportados pelo udev, inclusive os que já estão conectados.
2. Importa as configurações da série 3.x, se houver.
3. Liga o serviço. As atualizações guardam suas configurações e **respeitam o serviço desativado**.

> Trocar o pacote do BigLinux por este (ou o contrário) liga o serviço de novo, mesmo que estivesse desativado.

### Atualizar

No Arch, Manjaro e BigLinux, dentro da pasta que você clonou:

```bash
git restore pkgbuild/aur/PKGBUILD   # o makepkg anota nele a versão compilada
git pull
cd pkgbuild/aur && makepkg -si
```

Na instalação manual: `git pull` e `sudo ./install-system.sh` de novo.

Depois, saia da sessão e entre de novo: as bandejas e a detecção de uso continuam na versão anterior até lá. Com display Android, atualize também o [app](#android).

### Remover

```bash
sudo pacman -R big-screen-monitor-display-git   # Arch, Manjaro e BigLinux
sudo ./uninstall-system.sh                      # instalação manual; --purge apaga também as configurações
```

<a id="dependencias"></a>

### 📦 Dependências

O PKGBUILD e o `install-system.sh` instalam as obrigatórias sozinhos. Os nomes abaixo são os do Arch.

| Para quê | Pacotes |
| --- | --- |
| ⚙️ Serviço | `bash` · `python` ≥ 3.10 · `python-pillow` · `python-numpy` · `python-psutil` · `python-pyusb` · `libusb` · `python-pyserial` · `pciutils` · `librsvg` · `fontconfig` · `systemd` · `polkit` · `openssl` |
| 🌙 Descanso de tela no X11 | `libx11` · `libxext` |
| 🪟 Janela | `python-gobject` · `python-cairo` · `glib2` ≥ 2.80 · `gtk4` · `libadwaita` ≥ 1.6 · `pango` · `hicolor-icon-theme` |
| 📌 Bandejas | `python-pyqt6` · `qt6-svg` |
| 🛠️ Compilar o pacote | `git` · `gettext` |

<details>
<summary><b>Opcionais: o que cada um acrescenta</b></summary>

| Pacote | O que acrescenta |
| --- | --- |
| `nvidia-utils` | uso, temperatura, memória e consumo das placas NVIDIA |
| `lm_sensors` | mais sensores e ventoinhas |
| `libpulse` | volume no Big Media Player (`pactl`), espectro real (`parec`) e sons do Brother Away |
| `wireplumber` | volume quando não há `pactl` |
| `alsa-utils` | volume e sons sem PulseAudio nem PipeWire |
| `pipewire-audio` | sons do Brother Away (`pw-play`) |
| `mpv-mpris` | mostrar o que o mpv toca |
| `playerctl` | música e botões de mídia nos clientes lite e Palm OS |
| `python-qrcode` | QR Code para adicionar celulares Android |
| `tailscale` | display Android longe de casa |
| `openrgb` | cor dos LEDs dos coolers DeepCool |
| `python-cryptography` | envio mais rápido nos Turing USB |
| `noto-fonts-cjk` | chinês, japonês e coreano nos displays |
| `adwaita-fonts` | fonte do tema GKrellM |
| `libcanberra` | som ao aplicar as configurações |
| `python-pystray` | ícone de bandeja na execução manual |

</details>

---

<a id="uso"></a>

## 🚀 Como usar

1. **Conecte o display.** Os reconhecidos começam sozinhos com o tema Padrão.
2. **Abra o Big Screen Monitor Display** no menu do sistema. A seção *Início* mostra o que está no painel.
3. **Escolha um tema** na *Galeria de Temas*, ajuste as opções vendo a prévia e pressione **Aplicar** (Ctrl+S). O painel muda em até 1 segundo.
4. **Tem mais de um display?** Em *Meus Displays*, cada um pode ter tema, orientação, brilho e descanso próprios.
5. **Algo errado?** *Diagnóstico → Diagnosticar* diz o que é e o que fazer.

Sem display? Um [celular ou tablet Android](#android) também serve.

### Janela de configuração

<table>
<tr>
<td align="center" width="50%"><img src="docs/images/janela/temas.png" alt="Galeria de Temas com os oito temas"/><br/><sub>🎨 Galeria de Temas: miniaturas do desenho real</sub></td>
<td align="center" width="50%"><img src="docs/images/janela/descanso.png" alt="Descanso de tela: quando descansar, brilho e relógio"/><br/><sub>🌙 Descanso de tela: prazo, brilho e relógio</sub></td>
</tr>
<tr>
<td align="center"><img src="docs/images/janela/display.png" alt="Página de um display com ajustes próprios"/><br/><sub>🖥️ Página de um display: ajustes só dele</sub></td>
<td align="center"><img src="docs/images/janela/kojiro.png" alt="Kojiro Design Studio com o editor visual"/><br/><sub>🖼️ Kojiro Design Studio: arraste e solte</sub></td>
</tr>
<tr>
<td align="center"><img src="docs/images/janela/big-media-player.png" alt="Página do Big Media Player"/><br/><sub>🎵 Big Media Player: controles e aparências</sub></td>
<td align="center"><img src="docs/images/janela/brother-away.png" alt="Página do Brother Away"/><br/><sub>🏝️ Brother Away: a ilha e as 14 histórias</sub></td>
</tr>
<tr>
<td align="center"><img src="docs/images/janela/desempenho.png" alt="Perfis de desempenho"/><br/><sub>⚡ Desempenho: quatro perfis e o consumo medido</sub></td>
<td align="center"><img src="docs/images/janela/diagnostico.png" alt="Diagnóstico com o serviço funcionando"/><br/><sub>🩺 Diagnóstico: estado e ferramentas</sub></td>
</tr>
</table>

<details>
<summary><b>O que tem em cada seção</b></summary>

| Seção | O que tem |
| --- | --- |
| **Início** | prévia do que o display mostra, nome, modelo, resolução, conexão, tema, estado e desempenho reais; ações rápidas; avisos com a próxima ação (primeiro uso, serviço parado, nenhum display, modelo a escolher, display sem resposta, celular pedindo para conectar) |
| **Meus Displays** | um cartão por display; a página de cada um tem nome, uso, tema, orientação, brilho e desempenho próprios (ou "igual ao padrão"), modelo/protocolo, dados do hardware, sensores e testes (identificar, padrões, reconectar); abaixo, os padrões para todos os displays |
| **Galeria de Temas** | os 8 temas em cartões, busca (Ctrl+F); cada tema abre com prévia grande, ampliação e todas as opções |
| **Kojiro Design Studio** | o editor visual: canvas, camadas, inspetor, predefinições, ao vivo |
| **Big Media Player** | Tocando agora (MPRIS real e volume do sistema), galeria das 15 skins com filtro Clássicas/Modernas, página *Personalizar* com todas as opções |
| **Brother Away** | prévia da ilha, as 14 histórias para assistir na prévia, animação, humor, som e telemetria |
| **Descanso de tela** | quando os displays descansam, brilho, relógio, prévia da troca de minuto e teste em cada display |
| **Desempenho** | perfis com o efeito de cada um e as medições do serviço |
| **Diagnóstico** | estado, *Diagnosticar*, recuperar, reiniciar, exportar relatório, eventos |
| **Preferências** | iniciar com o computador, estilo da janela, idioma, som ao aplicar, atalhos, restaurar padrões, sobre |

Cada alteração aparece na prévia na hora; a barra inferior mostra quantas
estão pendentes, com **Descartar** e **Aplicar** (Ctrl+S). Aplicar vale em até
1 s, sem reiniciar o serviço; fechar a janela com alterações pendentes pergunta
antes. Operações administrativas continuam pedindo autorização pelo Polkit. A janela segue o tema claro/escuro do sistema (ou o
escolhido em Preferências), funciona com teclado e leitor de tela e se adapta
a janelas estreitas.

</details>

### ⌨️ Comandos

| Ação | Comando / caminho |
| --- | --- |
| Abrir a configuração | menu do sistema → *Big Screen Monitor Display* · `big-screen-monitor-config.sh` |
| Adicionar celular Android (QR Code) | `big-screen-monitor-config.sh --add-android` |
| Abrir numa seção | `big-screen-monitor-config.sh --page diagnostics` (as seções: `--help`) |
| Bandeja das telas | menu → *Big Screen Monitor Tray* · `big-screen-monitor-tray` |
| Bandeja dos coolers DeepCool | menu → *DeepCool Digital* · `big-screen-monitor-deepcool` |
| Estado do serviço | `systemctl status big-screen-monitor-display` (a linha **Status** diz o que está acontecendo) |
| Diagnóstico no terminal | `python3 /usr/share/big-screen-monitor-display/main.py --diagnose` |
| Relatório JSON | `python3 /usr/share/big-screen-monitor-display/main.py --status` |
| Logs | `journalctl -u big-screen-monitor-display -f` |
| Forçar reconexão | `sudo systemctl kill -s SIGUSR1 big-screen-monitor-display` |
| Displays detectados | `python3 /usr/share/big-screen-monitor-display/main.py --list-displays` (somente leitura; `--json` para detalhes) |
| Testar sem display | `python3 /usr/share/big-screen-monitor-display/main.py --simulate 480x320,160x80,480x480:round --snapshot /tmp/frame.png` |
| Medir desempenho | `python3 /usr/share/big-screen-monitor-display/main.py --benchmark --bench-sizes 160x80 480x320 800x480` |
| Gerar uma imagem de tema | `python3 /usr/share/big-screen-monitor-display/main.py --render planet --size 800x480 --out planet.png` |
| Controlar a mídia (atalhos) | `big-screen-monitor-display.sh --media play_pause` (também `next`, `previous`, `volume_up`, `mute`…) |
| Agente da sessão manual (mídia e detecção de uso) | `python3 /usr/share/big-screen-monitor-display/main.py --media-agent --verbose` (normalmente iniciado com a sessão) |
| Ver uma história em imagem | `python3 /usr/share/big-screen-monitor-display/main.py --render brother_away --scene shark --hour 11 --at 15 --out tubarao.png` |

Exemplo de `systemctl status`:

```text
● big-screen-monitor-display.service - Big Screen Monitor Display - USB LCD hardware monitor
     Active: active (running)
     Status: "healthy: AX206 DPF 800x480, theme brother_away, 8.0 fps"
     Memory: 72.6M (high: 256M, max: 384M)
```

<details>
<summary><b>Onde ficam os arquivos</b></summary>

| Caminho | Conteúdo |
| --- | --- |
| `/etc/big-screen-monitor-display/settings.json` | configurações (fonte única, escrita pelo assistente Polkit; `settings.json.bak` = último arquivo válido; `settings.json.damaged` = arquivo que não pôde ser lido) |
| `/etc/big-screen-monitor-display/wallpapers/` | papéis de parede importados para o Kojiro (PNG verificados) |
| `~/.local/share/big-screen-monitor-display/kojiro/presets/` | suas predefinições do Kojiro |
| `/run/big-screen-monitor-display/status.json` | relatório de saúde, atualizado a cada 2 s (campo `displays` com cada display) |
| `/run/big-screen-monitor-display/commands/` | fila de comandos por display (padrões de teste, reconectar), escrita só via assistente Polkit |
| `/var/lib/private/big-screen-monitor-display/` | histórico de incidentes e progresso do Brother Away |

</details>

---

<a id="novidades"></a>

## ✨ Novidades da 5.7: o relógio, o descanso e uma revisão geral

- 👷 **Tema SegmentCrew:** um relógio grande cujos algarismos uma pequena equipe desmonta e remonta a cada minuto. [Veja](#segmentcrew).
- 🌙 **Descanso de tela:** qualquer tema dá lugar ao relógio, com menos brilho, quando ninguém usa o computador. Em atualizações começa desligado.
- 🪶 **Mais leve:** sem display o serviço gasta menos de 0,1 % de um núcleo, a janela minimizada para de trabalhar e os temas de painel são desenhados uma vez por segundo.
- 💾 **Configurações protegidas:** a janela e as bandejas não desfazem mais o que a outra salvou, e um arquivo danificado pode ser recuperado.
- 🔢 **SmartMonitor com os números certos:** 100 % não aparece mais como 10 %, e o painel é regravado muito menos.
- 📱 **Pareamento do Android mais seguro:** o código de 6 dígitos é confirmado nos dois lados. **Atualize o app e o programa juntos.**
- 📦 **Pacote completo:** entram `qt6-svg` (sem ele os ícones das bandejas ficavam vazios), `libx11`, `libxext` e `pango`.

Tudo o que mudou: [CHANGELOG.md](CHANGELOG.md).

---

<a id="displays"></a>

## 🖥️ Displays suportados

| Família | Modelos | Resolução | Transporte | Status |
| --- | --- | --- | --- | --- |
| **AX206 DPF** (dpf-ax) | GEMBIRD/QTKeJi "USB-Display", porta-retratos AX206 | informada pelo dispositivo (320×240 … 800×480) | USB · libusb | ✅ **A** — testado em hardware real |
| **Turing rev. A** | Turing 3,5", UsbPCMonitor 3,5"/5"/7" | 320×480 · 480×800 · 600×1024 | serial CDC-ACM | 🧪 **B** — conferido byte a byte com a referência |
| **XuanFang rev. B** | XuanFang 3,5", flagship com LEDs RGB | 320×480 | serial | 🧪 **B** |
| **Turing rev. C** | Turing 2,1", 2,8", 5", 8,8" | 480×480 · 480×800 · 480×1920 | serial (acorda o painel) | 🧪 **B** |
| **Kipye rev. D** | Kipye Qiye Smart Display 3,5" | 320×480 | serial | 🧪 **B** |
| **WeAct Studio FS V1** | 3,5" (com sensor de temperatura/umidade) e 0,96" | 320×480 · 80×160 | serial | 🧪 **B** |
| **Turing USB** | 2,8" redondo, 4,6", 5,2", 8", 8,8", 9,2", 12,3" | até 720×1920 | USB · libusb, PNG/JPEG | 🧪 **B** |
| **SmartMonitor HID** (`0483:0065`) | "3.5 inch PC CPU Data Monitor" (llhmi / llTechCo) | 480×320 | USB HID · imagem gravada + valores | ✅ **A** — testado em hardware real |
| **FOSTON FS-707DC Touch Display** (`045e:00ce`) | navegador GPS Windows CE 7" com o cliente `bsmd-ce` | 800×480 (informada pelo aparelho) | USB serial · FSP + **toque** | ✅ **A** — vídeo, toque e reconexão validados no aparelho ([docs](docs/foston-fs707dc/13-relatorio-final.md)) |

### ❄️ Coolers DeepCool Digital

| Família | Modelos | Visor | Transporte | Status |
| --- | --- | --- | --- | --- |
| **AK DIGITAL** | AK400, AK500, AK500S, AK620 (e SE) | 3 dígitos + barra de uso + alarme | USB HID | 🧪 **B** |
| **AG DIGITAL** | AG300, AG400, AG500, AG620 | 2 dígitos + alarme | USB HID | 🧪 **B** |
| **LS SE DIGITAL** | LS520 SE, LS720 SE | 3 dígitos (temp./potência) + barra | USB HID | 🧪 **B** |
| **AK DIGITAL PRO** | AK400 PRO; AK500 PRO e AK620 PRO (com frequência) | potência, temperatura, uso (e MHz) | USB HID | 🧪 **B** |
| **LD** | LD240, LD360 | potência, temperatura, uso | USB HID | 🧪 **B** |
| **MYSTIQUE** | 240, 360 | LCD 2,8" no modo de informações | USB (libusb) | 🧪 **B** |

Outros produtos DeepCool (gabinetes CH, LP, LQ, MORPHEUS, linha G2 NYX) são identificados e listados, mas nada é enviado a eles. Protocolos, permissões e testes pendentes em [docs/deepcool](docs/deepcool/03-protocolos.md).

**A** = validado em hardware real · **B** = driver implementado e verificado contra o projeto de referência e mocks; aguardando teste físico (um mock nunca conta como aprovação). Pesquisados e ainda não suportados: NXElec BeadaPanel (**C**, protocolo publicado), ACEMAGIC S1 e Fuldho (**D**), GUITION e Waveshare USB-Monitor (**E**). Detalhes, IDs USB e níveis de confiança em [docs/11](docs/11-compatibilidade-hardware.md); como testar o seu painel em [docs/17](docs/17-testes-hardware.md).

Todos os modelos, IDs USB e níveis numa só tabela: [docs/compatibilidade.md](docs/compatibilidade.md). Tem um aparelho nível **B**? [Conte se funciona](https://github.com/ruscher/big-screen-monitor-display/issues/new?template=1-hardware.yml).

A detecção só lê o `sysfs` (VID, PID, número de série): displays reconhecidos iniciam sozinhos; um caso ambíguo ou um dispositivo serial desconhecido espera você escolher o modelo em **Meus Displays**.

<details>
<summary><b>Como o SmartMonitor 3,5" funciona (ele é diferente dos outros)</b></summary>

O painel vendido como "3.5 inch PC CPU Data Monitor" (llhmi.com / llTechCo, várias
marcas) não tem framebuffer: ele desenha uma imagem gravada na própria memória e
recebe só números para os elementos ao vivo. Por isso ele funciona diferente dos
outros displays:

- **O tema é "fotografado".** O serviço desenha o tema escolhido variando cada
  dado (CPU, RAM, GPU, rede, relógio…) para descobrir o que depende de quê.
  Textos, barras, medidores, anéis e relógios de 7 segmentos viram elementos ao
  vivo do painel; o resto vira a imagem de fundo. Isso roda em um processo
  separado e o resultado fica em cache.
- **A gravação leva de 10 a 15 s** (a troca toda, com o reinício do painel, ~17 s) e só se repete quando a aparência muda (tema,
  opções, esquema, unidade, nome, orientação). Durante a preparação de uma
  imagem nova o painel continua mostrando os valores ao vivo.
- **O firmware tem limite de elementos.** Quando um tema tem mais dados do que
  cabem, saem primeiro as casas decimais, depois dados secundários; o que não é
  mostrado ao vivo é removido da imagem, nunca congelado com um valor antigo.
- **Brother Away** vira uma sequência de cenas das histórias, com o personagem
  animado; **Big Media Player** mostra o player com tempo, progresso, volume e
  espectro quando há música e a telemetria do tema quando não há.
- O brilho funciona normalmente; se o painel ficar preso numa transferência,
  o serviço o recupera sozinho.

</details>

---

<a id="temas"></a>

## 🎨 Temas

Oito temas, todos na horizontal e na vertical, em qualquer resolução (o [SegmentCrew](#segmentcrew), o [Big Media Player](#big-media-player), o [Kojiro](#kojiro) e o [Brother Away](#brother-away) têm seção própria abaixo). Cada um abre na *Galeria de Temas* com prévia grande e todas as suas opções.

### Padrão

Um painel limpo com oito esquemas de cores. Cada texto é medido antes de ser desenhado: nomes longos ganham reticências e itens opcionais saem por prioridade, então nada se sobrepõe.

<table>
<tr>
<td align="center"><img src="docs/images/theme-standard-dark.png" alt="Padrão Escuro"/><br/><sub>Escuro</sub></td>
<td align="center"><img src="docs/images/theme-standard-light.png" alt="Padrão Claro"/><br/><sub>Claro</sub></td>
<td align="center"><img src="docs/images/theme-standard-neon.png" alt="Padrão Neon"/><br/><sub>Neon</sub></td>
<td align="center"><img src="docs/images/theme-standard-cyberpunk.png" alt="Padrão Cyberpunk"/><br/><sub>Cyberpunk</sub></td>
</tr>
<tr>
<td align="center"><img src="docs/images/theme-standard-nord.png" alt="Padrão Nord"/><br/><sub>Nord</sub></td>
<td align="center"><img src="docs/images/theme-standard-dracula.png" alt="Padrão Dracula"/><br/><sub>Dracula</sub></td>
<td align="center"><img src="docs/images/theme-standard-solarized.png" alt="Padrão Solarized"/><br/><sub>Solarized</sub></td>
<td align="center"><img src="docs/images/theme-standard-high_contrast.png" alt="Padrão Alto contraste"/><br/><sub>Alto contraste</sub></td>
</tr>
</table>

<details>
<summary><b>Opções do tema Padrão</b> (gráficos no painel lateral, barras segmentadas, retrato)</summary>
<br/>
<p align="center">
<img src="docs/images/theme-standard-graphs.png" width="420" alt="Padrão com gráficos e barras segmentadas"/>
<img src="docs/images/theme-standard-portrait.png" height="280" alt="Padrão na vertical"/>
</p>

| Grupo | Opções |
| --- | --- |
| Aparência | 8 esquemas de cores · tamanho do texto · barras arredondadas, retas ou segmentadas · rótulos coloridos · cores de alerta (75%/90%) · histórico dos últimos 30 s ao fundo |
| Cabeçalho | mostrar/ocultar · logotipo da distribuição · host e kernel · data · relógio 24 h/12 h · segundos |
| Informações | CPU (uso e temperatura) · memória · swap · disco · GPU (uso e temperatura) · VRAM · rede · valores em usado/total ou % · °C/°F |
| Painel lateral | processos que mais consomem, gráficos (CPU, rede, GPU) ou nada · 5 a 12 processos · ordenar por CPU ou memória · rodapé com tempo ligado, carga, processos e perfil de energia |

Configurações antigas com Escuro, Claro, Neon ou Cyberpunk são migradas automaticamente para o Padrão com o mesmo esquema.
</details>

### GKrellM · Planet · Computador Antigo

<table>
<tr>
<td align="center" width="50%"><img src="docs/images/theme-gkrellm.png" alt="GKrellM"/><br/><b>GKrellM</b></td>
<td align="center" width="50%"><img src="docs/images/theme-planet-amber.png" alt="Planet em âmbar"/><br/><b>Planet</b> · destaque âmbar</td>
</tr>
<tr>
<td align="center"><img src="docs/images/theme-gkrellm-480.png" alt="GKrellM em 480×320 com quatro partições"/><br/><b>GKrellM</b> · 480×320 com 4 partições</td>
<td align="center"><img src="docs/images/theme-gkrellm-portrait.png" alt="GKrellM clássico em retrato"/><br/><b>GKrellM</b> · Clássico, retrato</td>
</tr>
<tr>
<td align="center"><img src="docs/images/theme-old_computer-slate.png" alt="Computador Antigo Ardósia com disco e swap"/><br/><b>Computador Antigo</b> · Ardósia, 6 cartões</td>
<td align="center"><img src="docs/images/theme-planet.png" alt="Planet azul"/><br/><b>Planet</b> · Sol e Lua nas posições reais</td>
</tr>
</table>

| Tema | Como é | Opções |
| --- | --- | --- |
| **GKrellM** | Módulos empilhados que medem a própria altura. O layout escolhe a maior letra em que todos os módulos ligados cabem, com partições, sensores, ventoinhas e interfaces reais. | 3 estilos (Urlicht, Clássico, Cyber-Red) · 1 a 4 colunas ou automático · tamanho do texto · altura dos gráficos · módulos ligados um a um |
| **Planet** | A Terra iluminada agora, com o Sol e a Lua nas posições reais e a telemetria ao lado. | cor de destaque · lado noturno · luzes das cidades · trajetórias · Lua · segundos |
| **Computador Antigo** | Uma janela de monitor do sistema da era clássica, com cartões que se adaptam à altura. | 4 paletas · barras de título e de status · segundos · cartões de GPU, VRAM, disco e swap |

---

<a id="segmentcrew"></a>

## 🌙 SegmentCrew e o descanso de tela

<p align="center"><img src="docs/images/segmentcrew/troca-de-minuto.png" width="90%" alt="Nove instantes da troca de 20:59 para 21:00: a equipe entra com escadas, retira e encaixa as barras dos algarismos e sai"/></p>

Um relógio grande cujos algarismos são desmontados e remontados por uma pequena equipe a cada minuto, com a faixa de telemetria do Big Media Player embaixo ([clipe](docs/images/segmentcrew/troca-de-minuto.webp)). Serve de duas formas:

- **Como tema:** *Galeria de Temas → SegmentCrew*. Opções: 12 ou 24 horas, separador, faixa de informações, movimento reduzido e proteção contra burn-in.
- **Como descanso de tela:** depois de um tempo sem teclado, mouse ou toque, qualquer tema dá lugar ao relógio e o brilho cai aos poucos (padrão: 5 minutos, até 10 % em 30 s). O tema volta no primeiro uso. Vale para todos os displays ou com ajuste próprio em cada um, em Wayland, X11 e GNOME. Em atualizações começa desligado; ligue em **Descanso de tela**.

A coreografia vem do projeto [SegmentCrew](https://github.com/ruscher/SegmentCrew) (MIT). Detalhes: [guia do usuário](docs/segmentcrew/05-guia-do-usuario.md) · [relógio e rodapé](docs/segmentcrew/02-relogio-e-rodape.md) · [ociosidade e brilho](docs/segmentcrew/03-ociosidade-e-brilho.md).

---

<a id="big-media-player"></a>

## 🎵 Big Media Player — 7 skins clássicas e 8 modernas

O display acompanha o player em uso no computador. Os botões desenhados no LCD
refletem o estado e as capacidades reais do player; os controles que funcionam
ficam na página **Big Media Player** da janela e, nos displays com toque (FOSTON e
Android), no próprio painel.

| | | |
| --- | --- | --- |
| ![Bigamp](docs/images/bmp-bigamp.png) | ![Bigmatch](docs/images/bmp-bigmatch.png) | ![Bigative](docs/images/bmp-bigative.png) |
| **Bigamp** | **Bigmatch** | **Bigative** |
| ![Bigalplayer](docs/images/bmp-bigalplayer.png) | ![Big Media Player](docs/images/bmp-bigmediaplayer.png) | ![BigXMMS2](docs/images/bmp-bigxmms2.png) |
| **Bigalplayer** | **Big Media Player** | **BigXMMS2** |
| ![BIGX](docs/images/bmp-bigx.png) | ![Retrato](docs/images/bmp-portrait.png) | ![Sem mídia](docs/images/bmp-idle.png) |
| **BIGX Multimedia System** | retrato 320×480 | sem reprodução |

As imagens usam os dados de demonstração da prévia (marcados **DEMO**).

### Modern Collection

| | | | |
| --- | --- | --- | --- |
| ![Big Vinyl](docs/images/bmp-modern-vinyl.png) | ![Big Pure](docs/images/bmp-modern-pure.png) | ![Big Ember](docs/images/bmp-modern-ember.png) | ![Big Groove](docs/images/bmp-modern-groove.png) |
| **Big Vinyl** | **Big Pure** | **Big Ember** | **Big Groove** |
| ![Big Lounge](docs/images/bmp-modern-lounge.png) | ![Big Wave](docs/images/bmp-modern-wave.png) | ![Big Flow](docs/images/bmp-modern-flow.png) | ![Big Stage](docs/images/bmp-modern-stage.png) |
| **Big Lounge** | **Big Wave** | **Big Flow** | **Big Stage** |

<details>
<summary><b>Players, volume, telemetria, atalhos e limitações</b></summary>

**Aplicativos**: qualquer um que publique `org.mpris.MediaPlayer2.*` — Spotify,
VLC, Rhythmbox, Elisa, Clementine, Strawberry, Audacious, Amarok, Lollypop, mpv
(com `mpv-mpris`), Firefox e Chrome/Chromium (sessões de mídia, como YouTube).
A miniatura de vídeo depende de o site fornecê-la.

**Requisitos**: sessão gráfica com D-Bus; para o volume, `pactl` (PipeWire com
`pipewire-pulse` ou PulseAudio), ou `wpctl`, ou `amixer`. O agente de mídia
inicia com a sessão (`/etc/xdg/autostart/big-screen-monitor-media.desktop`) e
fica dormente (sem consumir MPRIS nem áudio) quando nenhum display precisa dele (este tema, a
mídia do GKrellM ou o descanso de tela), acordando sozinho quando o tema volta a ser usado. O mpv precisa do plugin
`mpv-mpris` para aparecer.

**Escolher o player**: *Automático* (recomendado) mantém o que está tocando e
não deixa uma aba com um som curto roubar o display; *Último usado*; ou um
player fixo. Também dá para ignorar aplicativos e escolher um player
manualmente em *Tocando agora*.

**Volume**: por padrão, a saída padrão do sistema (acompanha teclado, Plasma,
GNOME e troca de saída para fone). Passo, máximo seguro (até 150 %) e uma
saída específica são configuráveis; o volume próprio do aplicativo é opcional e
rotulado `APP`.

**Telemetria**: *Personalizar → Telemetria*: modo (oculto, sempre, intermitente,
alternado, só pausado, ocioso, alertas, automático), posição (rodapé, topo,
sobre a capa) e itens.

**Atalhos de teclado** (configure no KDE/GNOME):
`big-screen-monitor-display.sh --media play_pause` · `next` · `previous` ·
`volume_up` · `volume_down` · `mute` · `volume_set --value 35`.

Documentação: [visão geral](docs/big-media-player-overview.md) ·
[arquitetura](docs/big-media-player-architecture.md) ·
[MPRIS](docs/big-media-player-mpris.md) · [volume](docs/big-media-player-volume.md) ·
[skins e como criar uma](docs/big-media-player-skins.md) ·
[configurações](docs/big-media-player-settings.md) ·
[telemetria](docs/big-media-player-telemetry.md) ·
[desempenho](docs/big-media-player-performance.md) ·
[testes](docs/big-media-player-testing.md) ·
[relatório final](docs/big-media-player-final-report.md).

**Limitações**: nos displays sem toque, o controle é pela janela ou por atalhos; MPRIS
não transporta áudio, então o visualizador padrão é decorativo (rotulado
`DECO`) e o espectro real (`FFT`) exige escolha explícita e `parec`; com
`wpctl`/ALSA o volume é lido a cada 2 s; não há descrição universal no MPRIS.

</details>

---

<a id="kojiro"></a>

## 🖼️ Kojiro — papel de parede e painel de hardware

Qualquer imagem vira um painel de hardware: o papel de parede fica embaixo e cada indicador é uma camada independente que você coloca onde quiser.

<p align="center"><img src="docs/images/kojiro-cyberpunk.png" width="80%" alt="Kojiro Cyberpunk: RAM e SWAP em barras segmentadas, CPU e GPU em anéis, ventoinha, HDD, download, upload, relógio e logotipo sobre uma cidade neon"/></p>

| | | |
| --- | --- | --- |
| ![Minimalista](docs/images/kojiro-minimal.png) | ![Gamer](docs/images/kojiro-gamer.png) | ![Matrix](docs/images/kojiro-matrix.png) |
| ![Retrô](docs/images/kojiro-retro.png) | ![Vidro](docs/images/kojiro-glass.png) | ![Industrial](docs/images/kojiro-industrial.png) |

- **Papéis de parede**: 8 artes originais geradas pelo próprio aplicativo, suas imagens (PNG, JPEG, WebP, BMP, GIF, TIFF, SVG), cor ou degradê; preencher, ajustar, esticar, centralizar, repetir, zoom, deslocamento, rotação, espelho, brilho, contraste, saturação, gama, desfoque, escurecimento, sobreposição de cor, vinheta e degradê de proteção para textos. A imagem é importada com segurança — o arquivo original nunca é alterado.
- **Elementos**: CPU, GPU, RAM, SWAP, VRAM, ventoinha (girando conforme o RPM), codificação de vídeo, disco, download, upload, relógio, logotipo e nome da distribuição, núcleos, processos, tempo ligado, nome do computador, kernel, IP local, bateria, perfil de energia, texto, separadores e molduras — cada um com estilos próprios, cores, brilho neon, fonte, painel, vidro fosco, alertas e intervalo de atualização.
- **Dados reais e honestos**: o que o hardware não informa aparece como "—" (ou some); a % da ventoinha só vem do PWM; limites de temperatura vêm do chip quando ele informa.
- **Responsivo**: âncoras mantêm cada elemento no seu canto em qualquer resolução; layout retrato automático; telas minúsculas mostram linhas legíveis; círculos nunca ficam ovais.
- **Leve**: 1,5% de CPU com conteúdo estático e 7,5% com animações no AX206 800×480; memória estável.

Detalhes: [visão geral](docs/kojiro-overview.md) · [editor](docs/kojiro-editor.md) · [elementos e como criar novos](docs/kojiro-widget-system.md) · [papéis de parede](docs/kojiro-wallpapers.md) · [formato das configurações](docs/kojiro-configuration.md).

---

<a id="brother-away"></a>

## 🏝️ Brother Away — O Náufrago Perplecto!

Um náufrago com opinião sobre tudo, morando na ilha que existe dentro do seu display. Ele dorme, pesca, constrói uma jangada, conversa com o coqueiro, foge de tubarões, discursa para extraterrestres e filosofa com o horizonte — enquanto, no canto, o relógio e os indicadores de **CPU, RAM, disco e GPU** continuam mostrando o estado real da máquina.

<table>
<tr>
<td align="center"><img src="docs/images/ba-coconut-away.png" alt="O coqueiro revoltado"/><br/><b>O coqueiro revoltado</b><br/><sub>três cocos depois… "AWAAAAAY!"</sub></td>
<td align="center"><img src="docs/images/ba-shark.png" alt="O tubarão debochado"/><br/><b>O tubarão debochado</b><br/><sub>a barbatana aparece no reflexo dos óculos</sub></td>
<td align="center"><img src="docs/images/ba-raft-perplexed.png" alt="A jangada impossível"/><br/><b>A jangada impossível</b><br/><sub>dias de construção, uma ondinha… "Eu tô perplecto!"</sub></td>
</tr>
<tr>
<td align="center"><img src="docs/images/ba-ufo.png" alt="O encontro extraterrestre"/><br/><b>O encontro extraterrestre</b><br/><sub>de madrugada, um discurso sobre a humanidade</sub></td>
<td align="center"><img src="docs/images/ba-philosopher.png" alt="O coqueiro filósofo"/><br/><b>O coqueiro filósofo</b><br/><sub>"Tu tá entendendo o que eu tô falando, morô?"</sub></td>
<td align="center"><img src="docs/images/ba-crab.png" alt="O caranguejo e os óculos"/><br/><b>O caranguejo e os óculos</b><br/><sub>sem óculos ele vê "realidade demais"</sub></td>
</tr>
</table>

**Mais histórias:** a gaivota que rouba o almoço · a mensagem na garrafa · a sereia que foge das reclamações · o navio que passa enquanto ele dorme · o tesouro · a noite de estrelas · a reclamação da chuva · o peixe que devolve a isca. Entre elas, ele passeia, cochila sob o coqueiro, pesca, nada, dança, sobe no coqueiro (e cai), senta na fogueira à noite e dá "Bom dia, ilha!".

<table>
<tr>
<td align="center"><img src="docs/images/ba-morning.png" alt="Manhã"/><br/><sub>Manhã</sub></td>
<td align="center"><img src="docs/images/ba-sunset.png" alt="Pôr do sol"/><br/><sub>Pôr do sol</sub></td>
<td align="center"><img src="docs/images/ba-night.png" alt="Noite"/><br/><sub>Noite (lua na fase real)</sub></td>
<td align="center"><img src="docs/images/ba-rain.png" alt="Chuva"/><br/><sub>Chuva</sub></td>
</tr>
</table>

| Recurso | Detalhes |
| --- | --- |
| 🌅 **Dia e noite** | segue o relógio do computador: madrugada, amanhecer, manhã, meio-dia, tarde, pôr do sol, anoitecer, noite; sol em arco, lua com a fase real |
| 🌦️ **Clima simulado** | céu limpo, ventania, chuva, tempestade com relâmpagos, mar agitado, neblina e arco-íris — sem nenhum serviço externo |
| 🧩 **Continuidade** | a jangada cresce entre sessões e as recordações (garrafa, baú) ficam na ilha |
| 📊 **Painel de telemetria** | relógio, CPU % e °C, RAM usada/total, DISK %, GPU % e °C; canto, tamanho, opacidade e sensores configuráveis; encolhe durante as histórias (nunca some) |
| 🔥 **Reage ao computador** | CPU alta → sol ardendo e ele se abana · temperatura alta → vai para a sombra · RAM cheia → caixas acumulam · disco lotado → baú transbordando · GPU ocupada → vulcão no horizonte |
| 💬 **Humor** | Familiar, Clássico ou Debochado; bordões ("AWAAAAAY!", "perplecto", "morô?") podem ser desligados |
| 🔊 **Som opcional** | efeitos retrô sintetizados, tocados pelo computador (o display não tem alto-falante); desligado por padrão |
| 🪫 **Modo estático** | desligue a animação: a ilha fica parada e só os dados são atualizados |

<details>
<summary><b>Retrato e telas maiores</b></summary>
<br/>
<p align="center">
<img src="docs/images/ba-portrait.png" height="360" alt="Brother Away na vertical"/>
<img src="docs/images/ba-big-800x480.png" height="360" alt="Brother Away em 800x480"/>
</p>
A arte é desenhada numa resolução lógica e ampliada por um fator inteiro (sem borrão): 320×240 e 480×320 usam ×2, 800×480 usa ×3.
</details>

**Como ativar:** abra *Big Screen Monitor Display* → **Galeria de Temas** → *Brother Away — O Náufrago Perplecto!* → **Aplicar** (ou, na página **Brother Away**, "Usar este tema"). O display muda em até um segundo, sem reiniciar nada. Na prévia você pode assistir a qualquer história, mesmo sem o display conectado.

> Personagem, arte, histórias e falas são **originais** deste projeto, uma homenagem ao humor brasileiro e aos protetores de tela narrativos dos anos 90. Nenhum recurso de terceiros é usado. Veja [docs/07](docs/07-brother-away-design.md).

---

<a id="android"></a>

## 📱 App Android (celulares e tablets como display)

**Download direto do APK (sempre a versão mais nova):**

**[⬇️ big-screen-monitor-display.apk](https://github.com/ruscher/big-screen-monitor-display/releases/latest/download/big-screen-monitor-display.apk)**

1. Abra o link acima no navegador do celular (Android 5.0 ou mais novo) e toque no arquivo baixado. O Android pede para **permitir instalar apps de fontes desconhecidas** para o navegador — é normal fora de uma loja.
2. No computador, abra **Big Screen Monitor Display › Meus Displays › Celulares e tablets Android**, ligue **Conectar pela rede** e aplique.
3. Toque em **Adicionar Android…** e leia o QR Code com a câmera do celular (ou abra o app e toque em **Ler o código**). O celular vira mais um display. Também funciona pelo **cabo USB, sem depuração**.
4. **Longe de casa:** com o [Tailscale](https://tailscale.com) ligado no computador e no celular (mesma conta), o app conecta de qualquer lugar — dados móveis, outro Wi-Fi. Pareie uma vez em casa; o app aprende o endereço `100.x.y.z` sozinho (ou use **Adicionar pelo endereço** com ele). Detalhes e firewall em [docs/android/04-conexao-rede.md](docs/android/04-conexao-rede.md#acesso-remoto-tailscale).

Outras versões, notas e o `SHA256SUMS` ficam nas [releases](https://github.com/ruscher/big-screen-monitor-display/releases). Desde a 5.5.2 o APK é assinado com a **chave oficial** do projeto (pacote `br.com.biglinux.bigscreen`) e as atualizações instalam por cima, mantendo o pareamento. Quem tem a versão de depuração da 5.5.1 ou anterior (`br.com.biglinux.bigscreen.debug`) instala a nova ao lado, pareia uma vez e desinstala a antiga. O app pede só permissões de rede. Compilar o APK, firewall e detalhes: [docs/android](docs/android/12-instalacao-e-apk.md).

---

<a id="problemas"></a>

## 🩺 Solução de problemas

| Sintoma | O que fazer |
| --- | --- |
| Display apagado ou parado | Janela → **Diagnóstico** → *Diagnosticar*. *Recuperar o display agora* reconecta sem reiniciar o serviço. |
| "Display não encontrado" | Confira o cabo, troque de porta, evite hubs sem fonte. `error -71` em `journalctl -k` indica problema elétrico (cabo, porta ou alimentação). |
| Display "aguardando a escolha do modelo" | O identificador USB é compartilhado (ex.: `1a86:5722` sem número de série conhecido) ou o dispositivo serial não é reconhecido. Em **Meus Displays**, escolha o modelo e pressione *Aplicar*. |
| Display atribuído manualmente dá "permissão" | Só os IDs da tabela recebem acesso pelo udev. Crie uma regra local para aquele dispositivo (veja [docs/14](docs/14-deteccao.md)). |
| "Dispositivo ocupado" | Outro programa usa o display (por exemplo, `main.py` aberto manualmente). Feche-o. |
| Cooler DeepCool "ocupado" ou piscando | Outro programa DeepCool (`deepcool-digital-linux`, `deepcool-digital-info`, …) controla o cooler. A página do cooler avisa no alto, e em *Diagnóstico* lista o que foi encontrado e o comando para desativar; o Big Screen Monitor nunca para serviços de terceiros sozinho. |
| Potência da CPU indisponível no cooler | O contador RAPL só é legível pelo grupo do serviço depois da regra udev do pacote: reinstale o pacote ou rode `sudo udevadm trigger --subsystem-match=powercap --action=change`. Sem RAPL/zenergy (algumas VMs), a potência fica indisponível — nunca 0 W. |
| Aviso de permissões | Uma regra udev local em `/etc/udev/rules.d/` pode estar sobrepondo a do pacote (por exemplo, `MODE="0666"`). Remova-a e reconecte o display. |
| Serviço sem watchdog/isolamento | Há uma cópia antiga em `/etc/systemd/system/big-screen-monitor-display.service`; remova-a e rode `sudo systemctl daemon-reload`. O diagnóstico avisa. |
| Quero gastar menos | **Desempenho → Econômico**, ou desligue a animação do Brother Away. |
| GKrellM com letras pequenas ou listas encurtadas | Há mais módulos ligados do que cabem na tela. Desligue módulos que não usa em **Galeria de Temas → GKrellM**, reduza "Partições listadas" ou use colunas automáticas. |
| Partição do `/home` não aparece | Confira se o serviço usa o arquivo do pacote: `systemctl show -p ProtectHome big-screen-monitor-display` deve dizer `read-only`. Uma cópia antiga em `/etc/systemd/system/` sobrepõe o pacote (veja acima). |
| Rede ou E/S de disco parados | `python3 /usr/share/big-screen-monitor-display/main.py --status`: o campo `sensor_errors` deve estar vazio. Desde a 4.2.1 as interfaces são lidas do `/sys`; atualize o pacote. |
| Prévia da janela diferente do display | A janela foi aberta antes de uma atualização: feche e abra de novo. |
| Big Media Player: "Agente de mídia não está rodando" | **Big Media Player → Diagnóstico → Iniciar**; confira se o tema está aplicado (o agente fica dormente quando nenhum display o usa). |
| Big Media Player: player não aparece | O aplicativo precisa publicar MPRIS. Firefox: `media.hardwaremediakeys.enabled` ligado. Veja a lista em *Diagnóstico → Players MPRIS*. |
| Big Media Player: display mostra outro player | Use *Player* em *Tocando agora*, ou *Reprodução → Player mostrado → Sempre o mesmo* / *Aplicativos ignorados*. |
| Big Media Player: YouTube/mpv sumiram depois de trocar de tema | Atualize o pacote: o agente de mídia fica dormente e acorda sozinho. No mpv, instale `mpv-mpris`. |
| SmartMonitor mostra o tema antigo por alguns segundos | Normal: a nova imagem leva de 10 a 15 s para ser gravada no painel; os valores continuam ao vivo enquanto isso. |
| SmartMonitor parado depois de reiniciar o PC | O firmware do painel deixa de aceitar dados depois de um reset de USB e só volta sem energia; no reinício a BIOS o configura e o kernel o reseta, e a placa-mãe mantém o USB energizado. A janela pede para **desconectar e conectar o cabo** e o serviço continua sozinho (sem reinícios em loop). Na **suspensão** o painel é protegido automaticamente (`big-screen-monitor-display-sleep`). Detalhes em [docs/smartmonitor-usb-reset](docs/smartmonitor-usb-reset.md). |
| SmartMonitor some do USB por ~4 s ao trocar de tema | Normal: o firmware só carrega um tema novo reiniciando. Para não reiniciar a cada ajuste, a imagem nova só é gravada quando as opções ficam 4 s sem mudar. |
| Ventoinha sem valor no Kojiro | O chip de sensores da placa-mãe precisa do driver certo. Rode `sudo sensors-detect` (pacote `lm_sensors`) ou carregue o módulo indicado (muitas placas ASRock/ASUS usam `nct6775`: `echo nct6775 \| sudo tee /etc/modules-load.d/nct6775.conf`). No modo automático a ventoinha da CPU/placa-mãe tem prioridade sobre a da placa de vídeo. |
| SmartMonitor: planeta do tema Planet parado | O planeta é desenhado na hora real e gira com uma nova imagem gravada no intervalo de **Meus Displays → SmartMonitor → Planet: posição do planeta** (30 min, 1 h ou 3 h; o painel reinicia ~17 s a cada vez). |
| SmartMonitor: gráficos do Padrão sem as linhas | O painel só recebe números: com *Painel lateral → Gráficos*, CPU, rede e GPU aparecem ao vivo, mas as linhas de histórico ficam de fora (nunca congeladas). O mesmo vale para os gráficos do GKrellM. |
| SmartMonitor sem a lista de processos no tema Padrão | O painel só recebe números ao vivo, então a lista não pode ser atualizada em tempo real. Em **Meus Displays → SmartMonitor → Padrão: lista de processos**, ligue a opção: a lista entra como uma foto gravada com o tema e renovada a cada 30 min (o painel reinicia ~17 s a cada vez e a memória dele se desgasta com o uso). |
| SmartMonitor sem algum dado do tema | O firmware tem um limite de elementos ao vivo; o que não cabe é removido (nunca congelado). Desligue itens que não usa nas opções do tema para liberar espaço. |
| Big Media Player: volume indisponível | Instale `libpulse` (`pactl`) ou `wireplumber` (`wpctl`); o diagnóstico mostra o sistema de áudio detectado. |
| O display não descansa | **Descanso de tela → Detecção de uso** diz se o ambiente informa o uso do computador. Depois de atualizar, saia da sessão e entre de novo. |
| Pedir ajuda | **Diagnóstico → Exportar diagnóstico** gera um relatório com o estado e os logs. |

---

<a id="detalhes-tecnicos"></a>

## 🔬 Detalhes técnicos

<details>
<summary><b>Arquitetura, systemd, segurança, desempenho e traduções</b></summary>

### Arquitetura

O diagrama mostra como o serviço se organiza por dentro: uma coleta de dados única alimenta uma sessão por display (cada uma com seu tema e seu transporte), e um supervisor só avisa o systemd que está tudo bem quando todas as partes estão realmente progredindo.

```mermaid
flowchart LR
    U["Descoberta<br/>aviso do udev, varredura a cada 10 s"] --> H
    T["Coleta<br/>telemetria 0,5–2 s (perfil)"] --> S[("SYSTEM_STATS<br/>compartilhado")]
    S --> R1["Sessão A: tema"] --> X1["Transporte A"] --> D1(["AX206"])
    S --> R2["Sessão B: tema"] --> X2["Transporte B"] --> D2(["WeAct 0,96 pol."])
    S --> R3["Sessão C: captura do tema"] --> X3["Valores ao vivo"] --> D3(["SmartMonitor 3,5 pol."])
    M["Agente de mídia<br/>sessão do usuário"] -- "socket local" --> S
    H["Supervisor"] -. heartbeats .-> T
    H -. heartbeats .-> X1
    H -. heartbeats .-> X2
    H -. heartbeats .-> X3
    H -- "WATCHDOG=1 só se tudo progride" --> SD["systemd"]
    H --> J["status.json · journald"]
```

- **Uma sessão por display + supervisor.** Cada display tem threads de render e transporte, estado, backoff e incidentes próprios; só o seu transporte fala com o dispositivo; a coleta é única e nunca atrasa a animação. Drivers por família em `bsmd/displays/` ([docs/13](docs/13-arquitetura-drivers.md)).
- **Drivers de telemetria.** Coolers DeepCool e o SmartMonitor não recebem imagens prontas: o driver monta o próprio "quadro" (números, ou a imagem gravada mais os valores ao vivo). Operações longas, como gravar a imagem no SmartMonitor, também informam progresso ao supervisor e param junto com o serviço.
- **Mídia isolada do serviço.** O agente de mídia roda na sessão do usuário (onde estão o MPRIS e o áudio) e envia dados validados ao serviço por um socket local autenticado; o serviço continua sem acesso ao D-Bus da sessão.
- **Backpressure e coalescência.** O render nunca fica mais de um quadro à frente do transporte; um quadro não enviado é trocado pelo mais novo.
- **Progresso, não pixels.** Tela estática não é travamento: cada subsistema informa iterações concluídas e operações em andamento. Operação presa > 30 s, ausência de progresso ou thread morta suspendem o watchdog.
- **Recuperação progressiva:**

```text
HEALTHY ⇄ DEGRADED → RECOVERING → HEALTHY
                       ↓     ↑
               DISCONNECTED → RETRYING → FAILED → systemd reinicia
```

Erro transitório degrada; dois seguidos ou desconexão reabrem o driver, redetectam o dispositivo, reaplicam o brilho e mandam um quadro completo. Ausente: espera sondando a cada 2 s. Presente mas mudo: backoff 1→30 s, reset USB **somente** do próprio display na 4ª tentativa, e após 8 falhas uma tentativa por minuto. Quando todos os displays chegam a esse ponto, o processo sai para o systemd reiniciar (atraso de 5 s a 5 min).

### systemd

```ini
Type=notify · WatchdogSec=30 · Restart=on-failure · RestartSteps=6 · RestartMaxDelaySec=300
DynamicUser=yes · SupplementaryGroups=big-screen-monitor · DevicePolicy=closed
ProtectSystem=strict · ProtectHome=read-only · CapabilityBoundingSet= · SystemCallFilter=@system-service
RestrictAddressFamilies=AF_UNIX AF_NETLINK AF_INET · IPAddressDeny=any · NoNewPrivileges=yes
Nice=10 · CPUWeight=20 · IOSchedulingClass=idle · MemoryHigh=256M · MemoryMax=384M
```

`ProtectHome=read-only` (o padrão do systemd para `DynamicUser`) deixa as montagens do `/home` visíveis para a lista de partições e os elementos de disco, sem permitir escrita. A rede serve ao FOSTON e aos celulares Android: por padrão o serviço escuta só em `127.0.0.1` (TCP 7717 e UDP 7718, para o celular no cabo com depuração USB), e nas interfaces da rede local só com **Conectar pela rede** ligado. `IPAddressAllow` limita as conversas a endereços locais, de redes privadas e de VPN; a Internet fica bloqueada nos dois casos.

Sinais: `SIGTERM` encerra mostrando "Monitoramento parado" (em vez de uma imagem congelada), `SIGUSR1` reconecta, `SIGHUP` recarrega as configurações.

### Segurança

| | 3.x | 4.0 em diante |
| --- | --- | --- |
| Usuário do serviço | root | usuário dinâmico sem privilégios |
| Acesso ao display | udev `0666` (qualquer processo) | `0660` + grupo do serviço + `uaccess`, só nos IDs/seriais dos displays e coolers suportados (no SmartMonitor, só o `hidraw` de `0483:0065`) |
| Dispositivos desconhecidos | — | nunca recebem comandos; só os identificadores USB são lidos |
| Mídia (MPRIS, áudio) | — | agente na sessão do usuário, socket local autenticado, dados validados |
| Operações administrativas | sudoers `NOPASSWD` | Polkit + `bsm-helper` com verbos fixos e JSON validado; pedem a senha de um administrador, menos para quem é do grupo `wheel` na sessão local ativa |
| Imagens do usuário | — | decodificadas só sem privilégios; o root confere apenas a estrutura PNG |
| Configurações | primeiro `/home/*` encontrado | `/etc/…/settings.json`, validado e gravado atomicamente |

### Desempenho (medido na AX206 800×480)

| | 3.x | 4.0 |
| --- | --- | --- |
| CPU, tema de painel (Escuro) | 49,6% | 3,2–3,5% |
| CPU, Brother Away 8 fps | — | 5,1% |
| Conversão RGB565 + diff | 110 ms | ~2 ms |
| Coleta de telemetria | 131 ms a cada 0,4 s | 2,9 ms a cada 1 s |
| Envio | quadro inteiro (768 KB, 115 ms) | só o que mudou (canto: ~4 ms) |
| Volta após desconexão | nunca | 1,1–2,1 s |

**Perfis de desempenho:**

| Perfil | Temas animados (Brother Away, Kojiro animado) | Temas de painel (Padrão, GKrellM, Planet, Computador Antigo) | Coleta de telemetria |
| --- | --- | --- | --- |
| Econômico | até 4 fps | 1 desenho/s | a cada 2 s |
| Automático | até 8 fps, adaptativo | 1/s | a cada 1 s |
| Equilibrado | até 8 fps | 1/s | a cada 1 s |
| Fluido | até 15 fps | 2/s | a cada 0,5 s |

O Automático limita os temas animados a 8 fps (as poses são desenhadas "em dois"), reduz para manter o pipeline abaixo de 60% de ocupação, respeita o limite de cada transporte lento e cai para 4 fps na bateria. Os desenhos dos temas de painel são alinhados ao relógio, então os segundos nunca atrasam. Com vários displays, vale o perfil mais rápido entre eles para a coleta.

**Displays seriais lentos (Turing rev. A, ~190 KB/s):** uma tela cheia de 480×320 leva ~1,6 s, por isso só os pixels que mudaram são enviados (retângulos recortados ao pixel). Medido no GKrellM 480×320: 23 KB e ~125 ms por atualização (antes 66 KB e ~360 ms).

### Traduções

Textos marcados com gettext (`locale/big-screen-monitor-display.pot`) e traduzidos em 28 idiomas em `locale/*.po`, compilados no PKGBUILD. Depois de mudar um texto, rode `tools/update-pot.sh`; os testes falham se o `.pot` não acompanhar o código ou se algum catálogo tiver mensagem sem tradução. Como as traduções são feitas e revisadas: [docs/i18n.md](docs/i18n.md).

</details>

---

## 🧪 Desenvolvimento

```bash
python3 -m pytest -q tests                                  # sem hardware (os de D-Bus usam um barramento privado)
./tools/make_screenshots.sh                                 # regenera docs/images
python3 usr/share/big-screen-monitor-display/main.py --simulate 480x320 --snapshot /tmp/f.png
BSM_CONFIG=/tmp/s.json python3 usr/share/big-screen-monitor-display/config_gui.py
```

Os testes cobrem configurações, conversão e retângulos, todos os temas em 10 resoluções nas duas orientações e em tela redonda, os bytes de cada protocolo comparados com a referência, o layout do GKrellM (todos os módulos e partições em 480×320, listas encurtadas sem sobreposição), partições btrfs dentro do isolamento do serviço, perfis de desempenho, retângulos recortados ao pixel, detecção e níveis de confiança, vários displays com hot-plug e falha isolada, drivers com USB/serial falsos, máquina de estados, pipeline com falhas injetadas (desconexão, timeout, travamento, falha persistente), assistente Polkit, as 14 histórias do Brother Away e um dia simulado, os protocolos e presets dos coolers DeepCool, a captura dos temas para o SmartMonitor, o agente de mídia (MPRIS, volume, dormência), a identidade da sessão, a publicação da release e o espelho para o BigLinux. A CI roda em `.github/workflows/tests.yml`.

<details>
<summary><b>Estrutura do código</b></summary>

```text
usr/share/big-screen-monitor-display/
├── main.py              ponto de entrada (serviço, --render, --diagnose, --status, --simulate, --list-displays, --benchmark)
├── config_gui.py        janela GTK4/libadwaita
├── displays_page.py     página "Meus Displays"
├── kojiro_page.py       página Kojiro (barra de ferramentas e inspetor)
├── kojiro_editor.py     Kojiro Design Studio (estado, desfazer/refazer, canvas Cairo)
├── media_player_page.py página Big Media Player (Tocando agora, skins, personalizar)
├── gui/                 páginas e componentes da janela (Início, temas, Brother Away, DeepCool, SmartMonitor, preferências)
└── bsmd/
    ├── runtime.py       descoberta, sessões por display, supervisor, recuperação
    ├── health.py        heartbeats, máquina de estados, backoff, incidentes
    ├── displays/        drivers por família, registro, descoberta, transporte serial, simulador
    │   ├── deepcool/    coolers DeepCool Digital (HID, MYSTIQUE, presets)
    │   └── smartmonitor/ SmartMonitor HID: protocolo, imagem gravada, captura dos temas
    ├── media/           agente de mídia, MPRIS, volume, espectro, hub e socket local
    ├── bigmedia/        tema Big Media Player: skins clássicas e modernas
    ├── segmentcrew/     tema SegmentCrew: plano da troca, cena (MIT, veja LICENSE na pasta)
    ├── rest.py          descanso de tela de um display
    ├── presence.py      desde quando ninguém usa o computador (agente da sessão)
    ├── kojiro/          tema Kojiro: modelo, layout, dados, desenho, elementos, papéis de parede, armazenamento, motor
    ├── drivers.py       compatibilidade com a API antiga
    ├── compact.py       layout para telas minúsculas
    ├── patterns.py      padrões de teste
    ├── benchmark.py     --benchmark
    ├── frames.py        RGB565, retângulos alterados, caixa de correio
    ├── telemetry.py     coletores
    ├── settings.py      esquema, validação, gravação atômica, migração
    ├── themes.py        registro de temas
    ├── dashboard.py     tema Padrão (8 esquemas de cores)
    ├── gkrellm.py       tema GKrellM em módulos
    ├── legacy_themes.py Planet, Computador Antigo e utilitários compartilhados
    ├── diagnostics.py   verificações da página Diagnóstico
    ├── sound.py         efeitos sonoros opcionais
    └── brother_away/    personagem, mundo, poses, narrativa, histórias, falas, overlay
usr/lib/big-screen-monitor-display/bsm-helper    assistente Polkit
usr/lib/{systemd,udev,sysusers.d} · usr/share/polkit-1    integração com o sistema
locale/ · pkgbuild/ · tests/ · tools/ · docs/
```

</details>

<details>
<summary><b>Toda a documentação técnica</b></summary>

| | |
| --- | --- |
| [01 · Auditoria técnica](docs/01-auditoria-tecnica.md) | [06 · Arquitetura de temas](docs/06-arquitetura-temas.md) |
| [02 · Análise dos travamentos](docs/02-analise-travamentos.md) | [07 · Brother Away: arte e personagem](docs/07-brother-away-design.md) |
| [03 · Watchdog e recuperação](docs/03-watchdog-recuperacao.md) | [08 · Brother Away: narrativa](docs/08-brother-away-narrativa.md) |
| [04 · Segurança e permissões](docs/04-seguranca-permissoes.md) | [09 · Testes e validação](docs/09-testes-validacao.md) |
| [05 · Desempenho](docs/05-performance-benchmarks.md) | [10 · Relatório final](docs/10-relatorio-final.md) |
| [11 · Compatibilidade de hardware](docs/11-compatibilidade-hardware.md) | [15 · Múltiplos displays](docs/15-multi-display.md) |
| [12 · Protocolos](docs/12-protocolos.md) | [16 · Benchmarks do Display Engine](docs/16-benchmarks.md) |
| [13 · Arquitetura dos drivers](docs/13-arquitetura-drivers.md) | [17 · Testes em hardware real](docs/17-testes-hardware.md) |
| [14 · Detecção universal](docs/14-deteccao.md) | [18 · Relatório do Universal Display Engine](docs/18-relatorio-universal-display-engine.md) |
| [Kojiro · visão geral](docs/kojiro-overview.md) | [Kojiro · configuração](docs/kojiro-configuration.md) |
| [Kojiro · arquitetura](docs/kojiro-architecture.md) | [Kojiro · predefinições](docs/kojiro-presets.md) |
| [Kojiro · papéis de parede](docs/kojiro-wallpapers.md) | [Kojiro · desempenho](docs/kojiro-performance.md) |
| [Kojiro · elementos](docs/kojiro-widget-system.md) | [Kojiro · testes](docs/kojiro-testing.md) |
| [Kojiro · editor](docs/kojiro-editor.md) | [Kojiro · relatório final](docs/kojiro-final-report.md) |
| [Big Media Player · visão geral](docs/big-media-player-overview.md) | [Big Media Player · arquitetura](docs/big-media-player-architecture.md) |
| [Big Media Player · MPRIS](docs/big-media-player-mpris.md) | [Big Media Player · volume](docs/big-media-player-volume.md) |
| [Big Media Player · skins](docs/big-media-player-skins.md) | [Big Media Player · configurações](docs/big-media-player-settings.md) |
| [Big Media Player · telemetria](docs/big-media-player-telemetry.md) | [Big Media Player · desempenho](docs/big-media-player-performance.md) |
| [Big Media Player · testes](docs/big-media-player-testing.md) | [Big Media Player · relatório final](docs/big-media-player-final-report.md) |
| [Modern Collection · skins e layouts](docs/big-media-player-modern.md) | [Modern Collection · configurações](docs/big-media-player-modern-settings.md) |
| [Modern Collection · desempenho, testes e relatório](docs/big-media-player-modern-report.md) | [Nome e logo da sessão ativa](docs/session-identity.md) |
| [DeepCool · auditoria](docs/deepcool/01-auditoria.md) | [DeepCool · arquitetura](docs/deepcool/02-arquitetura.md) |
| [DeepCool · protocolos](docs/deepcool/03-protocolos.md) | [DeepCool · implementação](docs/deepcool/04-implementacao.md) |
| [DeepCool · interface](docs/deepcool/05-interface.md) | [DeepCool · compatibilidade com temas](docs/deepcool/06-compatibilidade-temas.md) |
| [DeepCool · testes](docs/deepcool/07-testes.md) | [DeepCool · relatório final](docs/deepcool/08-relatorio-final.md) |
| [Janela · auditoria](docs/redesign/01-auditoria.md) | [Janela · design system](docs/redesign/02-design-system.md) |
| [Janela · arquitetura de UX](docs/redesign/03-arquitetura-ux.md) | [Janela · testes e benchmarks](docs/redesign/04-testes-benchmarks.md) |
| [Janela · relatório final](docs/redesign/05-relatorio-final.md) | [SegmentCrew · diagnóstico](docs/segmentcrew/01-diagnostico.md) |
| [SegmentCrew · relógio e rodapé](docs/segmentcrew/02-relogio-e-rodape.md) | [Descanso de tela · ociosidade e brilho](docs/segmentcrew/03-ociosidade-e-brilho.md) |
| [SegmentCrew e descanso · validação](docs/segmentcrew/04-validacao.md) | [SegmentCrew e descanso · guia do usuário](docs/segmentcrew/05-guia-do-usuario.md) |

</details>

---

## 📜 A história por trás do projeto

**Rafael Ruscher** queria um mini display no gabinete com as informações do hardware em tempo real. Encontrou uma telinha simples, mas ela só funcionava no Windows, com programas proprietários como o AIDA64. Usuário fiel de Linux, deixou a tela anos na gaveta. Ao reencontrá-la, uniu conhecimento técnico e o apoio de Inteligência Artificial para criar a própria solução, agora **software livre**.

> "Ele é excelente para quem, como eu, não sai do `htop` ou do `gkrellm` e quer um resumo visual sempre à mão." (*Rafael Ruscher*)

## 🙏 Créditos

| | |
| --- | --- |
| 👤 **Criação, desenvolvimento e melhorias de 2026** | **Rafael Ruscher** · [rruscher@gmail.com](mailto:rruscher@gmail.com) · [@ruscher](https://github.com/ruscher) |
| 🐧 **Projeto e distribuição** | Equipe [BigLinux](https://github.com/biglinux/big-screen-monitor-display) |
| 🧩 **Código** | Marcos Queiroz Gomes: openSUSE, Regata OS, instalação manual ([PR #11](https://github.com/ruscher/big-screen-monitor-display/pull/11)) e cliente Palm OS ([PR #19](https://github.com/ruscher/big-screen-monitor-display/pull/19)) · Bruno Gonçalves: commit inicial deste repositório |
| 🧪 **Testes** | Cristian Philipe (cristianphilipe1234@hotmail.com) · Reinaldo Nunes Rodrigues Junior (reinaldodeuseamor8@gmail.com) · Leandro Silva (leandroruizbrabo@ig.com), com o SmartMonitor 3,5" |

As melhorias de 2026 de Rafael Ruscher incluem a reconstrução do serviço (4.0), os drivers dos displays e coolers, o Kojiro, o Big Media Player, o Brother Away, o app Android, o SegmentCrew e o descanso de tela.

---

<a id="licenca"></a>

## 📄 Licença

**GPL-3.0-or-later.** Código aberto para estudo, modificação e distribuição, fortalecendo a comunidade de software livre brasileira.

Os protocolos Turing, XuanFang, Kipye, WeAct e Turing USB foram estudados no projeto [turing-smart-screen-python](https://github.com/mathoudebine/turing-smart-screen-python) (Copyright © 2021 Matthieu Houdebine e colaboradores, GPL-3.0-or-later) e reimplementados aqui; o protocolo AX206 vem do [dpf-ax](https://github.com/dreamlayers/dpf-ax). O relógio e a equipe do tema SegmentCrew vêm do [SegmentCrew](https://github.com/ruscher/SegmentCrew) (Copyright © 2026 SegmentCrew contributors, licença MIT). As fontes DejaVu incluídas usam a licença [Bitstream Vera](usr/share/big-screen-monitor-display/fonts/LICENSE). O texto das duas licenças acompanha o pacote. Este projeto não é afiliado às marcas citadas.
