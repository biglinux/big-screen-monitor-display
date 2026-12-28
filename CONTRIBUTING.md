# Como contribuir

Obrigado por querer ajudar! *English speakers: issues and PRs in English are
welcome too.*

## Formas de ajudar (da mais fácil para a mais trabalhosa)

1. **Testar um display nível B.** A maioria dos drivers está implementada e
   conferida contra a referência, mas ninguém confirmou no aparelho. Se você tem
   um, abra uma issue com o formulário **Hardware**. Um relato confirmando que
   funciona vale tanto quanto um PR.
2. **Relatar bugs** com o relatório de diagnóstico (*Diagnóstico › Relatar um
   problema*, na janela).
3. **Traduções**: veja [docs/i18n.md](docs/i18n.md).
4. **Código**: temas, drivers, clientes de aparelho (`device-clients/`).

## Rodando a partir do código

```bash
./install-system.sh --print-deps    # pacotes que o programa usa neste sistema
./run-local.sh config               # janela de configuração
./run-local.sh --simulate 480x320 --snapshot /tmp/frame.png   # sem hardware
QT_QPA_PLATFORM=offscreen python -m pytest -q tests
```

O serviço instalado e o `run-local.sh` disputam o mesmo display, e só um pode
abri-lo: pare o serviço (`sudo systemctl stop big-screen-monitor-display`) antes de
testar um painel com o código local.

## Regras para um PR ser aceito

- **Testes verdes** (`pytest`) e, para código novo, `ruff check` sem avisos
  (configuração em `ruff.toml`). O CI roda os dois.
- **Driver novo vem com emulador e teste.** Veja `bsmd/displays/foston/emulator.py`
  e `tests/test_foston.py`: o protocolo é testado byte a byte sem o aparelho. No
  PR, diga se você testou no hardware (nível A) ou só no emulador (nível B).
- **Texto novo na interface passa pelo gettext** (`_()`), seguido de
  `tools/update-pot.sh`. O teste `tests/test_i18n_catalogs.py` exige os 28
  catálogos completos. Se você não traduz, diga no PR e as traduções entram
  antes do merge.
- **Sem número falso.** Um sensor que não existe aparece como "—", nunca como 0.
- **O serviço continua sem root e isolado.** Mudanças em
  `usr/lib/systemd/system/*.service`, nas regras udev ou no `bsm-helper` precisam
  explicar no PR por que a permissão é necessária.
- **Commits** curtos, em português ou inglês, no formato `área: o que mudou`
  (`palmos: …`, `janela: …`, `pacote: …`).

## Arquivos grandes

`runtime.py`, `legacy_themes.py`, `config_gui.py`, `kojiro_page.py` e
`smartmonitor/capture.py` têm perto de 1.400 linhas ou mais. **Divida um deles só quando já
for mexer nele por outro motivo**, num PR só de movimentação (sem mudar
comportamento), com os testes verdes antes e depois. Nunca reescreva tudo de uma
vez: o ganho não aparece para o usuário e o risco de regressão é alto.

## Arquivos gerados

- `docs/compatibilidade.md` sai de `bsmd/displays/registry.py`: rode
  `tools/make_compat.py` ao adicionar ou promover um driver.
- `pkgbuild/aur/` sai de `pkgbuild/PKGBUILD`: rode `tools/make_aur.py` ao mudar o
  PKGBUILD. Para publicar no AUR, siga o cabeçalho de `tools/make_aur.py`.

Os testes falham quando um deles fica desatualizado.

## Como os PRs são integrados

Os commits do PR entram como estão (autoria preservada). Se a revisão achar
problemas, as correções vêm num PR seguinte e ficam registradas em
`docs/NN-integracao-prXX.md` (exemplos: [PR #11](docs/22-integracao-pr11.md),
[PR #19](docs/23-integracao-pr19-palmos.md)).

## Publicando uma versão (mantenedores)

1. Atualize a versão em `bsmd/__init__.py`, `android/app/build.gradle.kts`
   (`versionName` e `versionCode = maior*10000 + menor*100 + correção`) e o selo
   do README. Mova a seção `## [Não lançado]` do `CHANGELOG.md` para
   `## [x.y.z]`. O `tests/test_version.py` confere tudo isso.
   Rode `tools/make_aur.py` e inclua no commit o `pkgbuild/aur/PKGBUILD` que ele
   gera; o `tests/test_docs.py` recusa o da versão anterior.
2. Faça o merge na `main` e espere o *Tests* ficar verde.
3. Rode `tools/release.sh` (ou `--dry-run` para só conferir). Ele envia a tag
   `vx.y.z`; o workflow *Android app* compila o APK, publica a release (título e
   notas vêm do CHANGELOG) e só então chama o *Mirror to biglinux*, que avança o
   `biglinux/big-screen-monitor-display`, de onde sai o pacote (precisa do segredo
   `BIGLINUX_SYNC_TOKEN`; veja o cabeçalho do workflow).
4. Na `main` atualizada do `biglinux/big-screen-monitor-display`, um mantenedor do
   BigLinux pede o pacote pelo gitrepo: `bpkg -o biglinux`, *Gerar pacote*,
   repositório `stable`. Precisa de escrita em `biglinux/build-package`; se *Gerar
   pacote* não aparecer, ligue *Ativar a geração de pacotes* na janela do gitrepo.
5. O workflow *Delivery* confere todo dia se o repositório do BigLinux tem a
   release e abre uma issue `entrega` quando não tem.

## Segurança

Vulnerabilidades: veja [SECURITY.md](SECURITY.md). Nunca numa issue pública.
