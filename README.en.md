<div align="center">

<img src="usr/share/icons/hicolor/scalable/apps/big-screen-monitor-display.svg" width="120" alt="Big Screen Monitor Display"/>

# Big Screen Monitor Display

**Your hardware, your music and a very perplexed castaway on the little screen of your PC case. A free monitor for USB displays, DeepCool coolers with a screen and Android phones on Linux.**

![Version](https://img.shields.io/badge/version-5.7.0-2ea44f)
[![Tests](https://github.com/ruscher/big-screen-monitor-display/actions/workflows/tests.yml/badge.svg)](https://github.com/ruscher/big-screen-monitor-display/actions/workflows/tests.yml)
![License](https://img.shields.io/badge/license-GPL--3.0-blue)
![Python](https://img.shields.io/badge/python-%E2%89%A5%203.10-3776ab?logo=python&logoColor=white)

🇧🇷 [Leia em português](README.md) (full documentation) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

<img src="docs/images/tour.gif" alt="The themes in sequence: Standard panel, Brother Away, Kojiro, Big Media Player, GKrellM, Planet, Old Computer and SegmentCrew" width="480"/>

</div>

![The settings window: what the display shows, the panel and the state of the service](docs/images/janela/inicio.png)

## 💡 Why

Most of these little USB screens ship with Windows-only software (AIDA64 and
friends). This project drives them natively on Linux, as an unprivileged,
sandboxed `systemd` service with a real watchdog: if the panel resets on the
USB bus, the picture is back in 1 to 2 seconds. The app is translated into
28 languages.

- 📊 Real readings of CPU, GPU (AMD, NVIDIA and Intel), memory, disks, network, temperatures and fans. What the hardware does not report shows as "—".
- 🎨 Eight themes, from the classic GKrellM to an island with a castaway who complains about everything.
- 🎵 Whatever is playing in Spotify, VLC, the browser or any MPRIS player, in 15 skins.
- 🌙 Screen rest: while nobody uses the computer, the displays become a dimmed clock.
- 🔒 No root and no Internet access for the service.

## ✨ What is new in 5.7

- 👷 **SegmentCrew theme:** a large clock whose digits a small crew takes apart and rebuilds every minute.
- 🌙 **Screen rest** for any theme, on Wayland, X11 and GNOME. It starts switched off after an update.
- 🪶 **Lighter:** less than 0.1 % of a core without a display; panel themes are drawn once a second.
- 💾 **Safer settings:** the window and the trays no longer undo each other's changes, and a damaged file can be recovered.
- 📱 **Safer Android pairing:** the 6-digit code is confirmed on both sides. **Update the app and the program together.**

All changes: [CHANGELOG.md](CHANGELOG.md) (in Portuguese).

<img src="docs/images/segmentcrew/troca-de-minuto.png" alt="Nine moments of the change from 20:59 to 21:00: the crew walks in with ladders, moves the bars of the digits and leaves"/>

## 🖥️ Supported hardware

**A** = validated on real hardware · **B** = implemented and checked byte by
byte against the reference implementation; waiting for someone with the device
to confirm. **Own one of the B devices? Please
[report it](https://github.com/ruscher/big-screen-monitor-display/issues/new/choose).
That single report turns it into an A.**

| Family | Models | Status |
| --- | --- | --- |
| AX206 DPF | GEMBIRD/QTKeJi "USB-Display", AX206 photo frames | A |
| SmartMonitor HID (`0483:0065`) | "3.5 inch PC CPU Data Monitor" (llhmi / llTechCo) | A |
| FOSTON FS-707DC (`045e:00ce`) | Windows CE 7" GPS unit with the `bsmd-ce` client, with touch | A |
| Android phones and tablets | Android 5.0+, over Wi-Fi, USB cable (no debugging) or Tailscale | A |
| Turing rev. A / C, Turing USB | 2.1" to 12.3" | B |
| XuanFang rev. B, Kipye rev. D, WeAct Studio FS V1 | 3.5" and 0.96" | B |
| DeepCool Digital coolers | AK, AG, LS SE, AK PRO, LD, MYSTIQUE | B |

Every model, USB id and level: [docs/compatibilidade.md](docs/compatibilidade.md).

Experimental clients for vintage devices live in [`device-clients/`](device-clients/)
(Windows CE, Palm OS 5).

## 🔧 Install

**Arch Linux · BigLinux · Manjaro**

```bash
git clone https://github.com/ruscher/big-screen-monitor-display.git
cd big-screen-monitor-display/pkgbuild/aur
makepkg -si
```

`makepkg` installs every dependency. Required packages: `bash`, `python` ≥ 3.10,
`python-pillow`, `python-numpy`, `python-psutil`, `python-pyusb`, `libusb`,
`python-pyserial`, `python-gobject`, `python-cairo`, `python-pyqt6`, `qt6-svg`,
`gtk4`, `libadwaita` ≥ 1.6, `glib2` ≥ 2.80, `pango`, `librsvg`, `fontconfig`, `libx11`,
`libxext`, `hicolor-icon-theme`, `pciutils`, `openssl`, `polkit` and `systemd`. The
optional ones, and what each adds, are in the [PKGBUILD](pkgbuild/PKGBUILD).

**openSUSE · Debian/Ubuntu · Fedora**

```bash
git clone https://github.com/ruscher/big-screen-monitor-display.git
cd big-screen-monitor-display
./install-system.sh --print-deps   # packages for this system
sudo ./install-system.sh
```

The settings window needs libadwaita 1.6 (Debian 13, Ubuntu 25.04 or newer); on Ubuntu 24.04 and
Linux Mint 22 only the service and the trays work.

**Update** (Arch, BigLinux and Manjaro), inside the folder you cloned:

```bash
git restore pkgbuild/aur/PKGBUILD   # makepkg writes the built version into it
git pull
cd pkgbuild/aur && makepkg -si
```

For the manual installation: `git pull` and `sudo ./install-system.sh` again.

After either update, log out and in again: the trays and the usage detection stay on the previous
version until then. With an Android display, update the app too.

**Android app:** [download the APK](https://github.com/ruscher/big-screen-monitor-display/releases/latest/download/big-screen-monitor-display.apk),
then in the desktop app open *My Displays › Android phones and tablets › Add
Android…* and scan the QR code.

## 🚀 Use

1. Plug the display in. Known models start on their own with the Standard theme.
2. Open **Big Screen Monitor Display** from the app menu.
3. Pick a theme in the *Theme Gallery*, adjust it on the preview and press **Apply** (Ctrl+S).
4. With several displays, each one can have its own theme, orientation, brightness and rest in *My Displays*.

| | |
| --- | --- |
| ![Theme Gallery](docs/images/janela/temas.png) | ![Screen Rest](docs/images/janela/descanso.png) |
| ![Kojiro Design Studio](docs/images/janela/kojiro.png) | ![Big Media Player](docs/images/janela/big-media-player.png) |

| What | How |
| --- | --- |
| Settings window | app menu → *Big Screen Monitor Display* |
| Service state | `systemctl status big-screen-monitor-display` |
| Diagnose | `python3 /usr/share/big-screen-monitor-display/main.py --diagnose` |
| Detected displays | `python3 /usr/share/big-screen-monitor-display/main.py --list-displays` |
| Try without hardware | `python3 /usr/share/big-screen-monitor-display/main.py --simulate 480x320 --snapshot /tmp/frame.png` |
| Screen rest | *Screen Rest* in the settings window: while nobody uses the computer, the displays show the SegmentCrew clock with less light |
| Logs | `journalctl -u big-screen-monitor-display -f` |

## 🩺 Help and bugs

Open an [issue](https://github.com/ruscher/big-screen-monitor-display/issues/new/choose).
The settings window (*Diagnostics › Report a problem*) copies a full report you
can paste into it. Security issues: see [SECURITY.md](SECURITY.md).

## 🙏 Credits

- **Rafael Ruscher** ([rruscher@gmail.com](mailto:rruscher@gmail.com), [@ruscher](https://github.com/ruscher)): creation, development and the 2026 improvements.
- [BigLinux](https://github.com/biglinux/big-screen-monitor-display) team: project and distribution.
- Marcos Queiroz Gomes: openSUSE, Regata OS, manual installation and the Palm OS client.
- Testers: Cristian Philipe, Reinaldo Nunes Rodrigues Junior and Leandro Silva.

## 📄 License

GPL-3.0-or-later.

The Turing, XuanFang, Kipye, WeAct and Turing USB protocols were studied in
[turing-smart-screen-python](https://github.com/mathoudebine/turing-smart-screen-python)
(© 2021 Matthieu Houdebine and contributors, GPL-3.0-or-later) and reimplemented
here; the AX206 protocol comes from [dpf-ax](https://github.com/dreamlayers/dpf-ax).
The clock and crew of the SegmentCrew theme come from
[SegmentCrew](https://github.com/ruscher/SegmentCrew) (© 2026 SegmentCrew contributors, MIT).
The bundled DejaVu fonts use the
[Bitstream Vera license](usr/share/big-screen-monitor-display/fonts/LICENSE).
This project is not affiliated with any of the brands mentioned.
